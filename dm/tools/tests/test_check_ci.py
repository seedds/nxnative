"""Unit tests for scripts/check_ci.py: diff-to-job selection, tests.yml parsing, command construction, and pre-push hook installation.
No compilers, linters, GPU, network, or game files needed."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location('check_ci', REPO / 'scripts/check_ci.py')
assert SPEC is not None and SPEC.loader is not None
check_ci = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = check_ci
SPEC.loader.exec_module(check_ci)


class JobSelection(unittest.TestCase):
    def test_docs_only_runs_docs_job_only(self):
        self.assertEqual(check_ci.select_jobs(['docs/agents/06-dev-loop.md', 'docs/reference/audio.md']), ['docs'])
        self.assertEqual(check_ci.select_jobs(['AGENTS.md', 'dm/games/README.md']), ['docs'])
        self.assertEqual(check_ci.select_jobs(['dm/games/010015100B514000/README.md']), ['docs'])
        self.assertEqual(check_ci.select_jobs(['dm/games/01009970122E4000/README.md']), ['docs'])
        self.assertEqual(check_ci.select_jobs(['dm/gfx/README.md', 'dm/gfx/nvn_metal_mapping.md']), ['docs'])
        self.assertEqual(check_ci.select_jobs(['dm/gfx/tex/README.md', 'dm/ios/tests/duo/README.md']), ['docs'])
        self.assertEqual(check_ci.select_jobs(['dm/host/.gitignore', 'dm/gfx/tests/.gitignore', 'dm/ios/.gitignore']), [])
        self.assertEqual(check_ci.select_jobs(['dm/gfx/tools/dmsh_xlate/Program.cs']), ['tool-tests'])
        self.assertEqual(check_ci.select_jobs(['dm/gfx/tests/ast_optimizer/Program.cs']), ['tool-tests'])

    def test_root_readme_and_docs_tables_run_focused_checks(self):
        plan = check_ci.select_tool_tests(['README.md'])
        self.assertEqual(plan.mode, 'focused')
        self.assertEqual(
            plan.files,
            ['dm/tools/tests/test_ci_toolchain.py', 'dm/tools/tests/test_docs.py', 'dm/tools/tests/test_env_switches.py'],
        )
        self.assertFalse(plan.warm_metal)
        self.assertEqual(check_ci.select_jobs(['README.md'], tool_plan=plan), ['tool-tests'])

        env_plan = check_ci.select_tool_tests(['docs/env_switches.tsv'])
        self.assertEqual(env_plan.mode, 'focused')
        self.assertEqual(env_plan.files, ['dm/tools/tests/test_env_switches.py', 'dm/tools/tests/test_launcher_settings.py', 'dm/tools/tests/test_player_env.py'])

        schema_plan = check_ci.select_tool_tests(['docs/launcher.schema.json'])
        self.assertEqual(schema_plan.files, ['dm/tools/tests/test_launcher_settings.py'])

    def test_python_tool_runs_lint_python_and_tool_tests(self):
        self.assertEqual(check_ci.select_jobs(['scripts/check_ci.py']), ['lint-python', 'tool-tests'])
        self.assertEqual(check_ci.select_jobs(['dm/gfx/tools/dmsh_pull.py']), ['lint-python', 'tool-tests'])

        # Provably leaf scripts/tools narrow to the tests referencing them (+ env switch check), without Metal warmup.
        script_plan = check_ci.select_tool_tests(['scripts/check_ci.py'])
        self.assertEqual(script_plan.mode, 'focused')
        self.assertEqual(
            script_plan.files,
            ['dm/tools/tests/test_check_ci.py', 'dm/tools/tests/test_env_switches.py'],
        )
        self.assertFalse(script_plan.warm_metal)

        # CI tools referenced only by check_ci.py / Makefile comments also narrow instead of running all 249 non-gfx tests.
        lint_c_plan = check_ci.select_tool_tests(['dm/tools/lint_c.py'])
        self.assertEqual(lint_c_plan.mode, 'focused')
        self.assertIn('dm/tools/tests/test_lint_c.py', lint_c_plan.files)
        self.assertIn('dm/tools/tests/test_host_headers.py', lint_c_plan.files)
        self.assertLess(len(lint_c_plan.files), 10)

        lint_py_plan = check_ci.select_tool_tests(['dm/tools/lint_python.py'])
        self.assertEqual(lint_py_plan.mode, 'focused')
        self.assertIn('dm/tools/tests/test_lint_python.py', lint_py_plan.files)
        self.assertLess(len(lint_py_plan.files), 10)

        # Shared non-gfx dm/tools modules still skip the 111 dm/gfx/tests shader suites.
        non_gfx_tool = check_ci.select_tool_tests(['dm/tools/ue_cvar.py'])
        self.assertEqual(non_gfx_tool.mode, 'focused')
        self.assertGreater(len(non_gfx_tool.files), 50)
        self.assertTrue(all(not f.startswith('dm/gfx/tests/') for f in non_gfx_tool.files))

        # Modules reachable from dm/gfx/{tools,tests} or under dm/gfx/tools fall back to full tool-tests.
        self.assertEqual(check_ci.select_tool_tests(['dm/tools/romfs.py']).mode, 'full')
        self.assertEqual(check_ci.select_tool_tests(['dm/gfx/tools/dmsh_pull.py']).mode, 'full')

    def test_own_compilers_and_host_msl_trigger_build(self):
        self.assertEqual(check_ci.select_jobs(['dm/gfx/tools/own_compilers.py']), ['lint-python', 'tool-tests', 'build'])
        self.assertEqual(check_ci.select_jobs(['dm/gfx/tools/own_compilers.py'], fast=True), ['lint-python', 'tool-tests'])
        self.assertEqual(
            check_ci.select_jobs(['dm/gfx/tools/host_msl.py']),
            ['lint-python', 'tool-tests', 'host-tests', 'sanitizers', 'build', 'ios-build'],
        )
        self.assertEqual(
            check_ci.select_jobs(['dm/tools/gen_arm32_bridges.py']),
            ['lint-python', 'tool-tests', 'lint-c', 'host-tests', 'sanitizers', 'build', 'ios-build'],
        )
        self.assertEqual(
            check_ci.select_jobs(['dm/tools/arm32_xlate.c']),
            ['tool-tests', 'host-tests', 'sanitizers', 'build'],
        )
        self.assertEqual(
            check_ci.select_jobs(['dm/host/Makefile']),
            ['tool-tests', 'lint-c', 'host-tests', 'sanitizers', 'build', 'ios-build'],
        )
        self.assertIn('dm/tools/tests/test_host_headers.py', check_ci.select_tool_tests(['dm/host/Makefile']).files)

    def test_host_c_change_triggers_full_c_pipeline_and_focused_tool_tests(self):
        self.assertEqual(
            check_ci.select_jobs(['dm/host/hle_hid.c']),
            ['tool-tests', 'lint-c', 'host-tests', 'sanitizers', 'build'],
        )
        self.assertEqual(
            check_ci.select_jobs(['dm/host/hle_hid.c'], fast=True),
            ['tool-tests', 'lint-c', 'host-tests'],
        )
        self.assertEqual(
            check_ci.select_jobs(['dm/host/hle_hid.c'], full=True),
            ['tool-tests', 'lint-c', 'host-tests', 'sanitizers', 'build', 'ios-build'],
        )
        plan = check_ci.select_tool_tests(['dm/host/hle_thread.c'])
        self.assertEqual(plan.mode, 'focused')
        self.assertEqual(
            plan.files,
            [
                'dm/tools/tests/test_architecture.py',
                'dm/tools/tests/test_docs.py',
                'dm/tools/tests/test_env_switches.py',
                'dm/tools/tests/test_usage.py',
            ],
        )
        self.assertFalse(plan.warm_metal)
        self.assertEqual(check_ci.select_tool_tests(['dm/host/hle_thread.c'], full=True).mode, 'full')

        romfs_h = check_ci.select_tool_tests(['dm/host/romfs_image.h'])
        self.assertEqual(romfs_h.mode, 'focused')
        self.assertIn('dm/tools/tests/test_romfs_image.py', romfs_h.files)
        self.assertIn('dm/tools/tests/test_shader_lib.py', romfs_h.files)

    def test_gfx_objc_change_triggers_c_pipeline_and_area_tests(self):
        self.assertEqual(
            check_ci.select_jobs(['dm/gfx/nvn/nvn_mtl.m']),
            ['tool-tests', 'lint-c', 'host-tests', 'sanitizers', 'build'],
        )
        self.assertEqual(
            check_ci.select_jobs(['dm/gfx/nvn/nvn_geometry.inc']),
            ['tool-tests', 'lint-c', 'host-tests', 'sanitizers', 'build'],
        )
        lint_c_wf = (REPO / '.github/workflows/lint-c.yml').read_text()
        self.assertEqual(lint_c_wf.count("'dm/gfx/**.inc'"), 2)
        nvn_plan = check_ci.select_tool_tests(['dm/gfx/nvn/nvn_mtl.m'])
        self.assertEqual(nvn_plan.mode, 'focused')
        self.assertIn('dm/tools/tests/test_residency_naming.py', nvn_plan.files)
        self.assertIn('dm/tools/tests/test_dmsh_abi.py', nvn_plan.files)
        self.assertTrue(all(not f.startswith('dm/gfx/tests/test_dmsh_') for f in nvn_plan.files))

        inc_plan = check_ci.select_tool_tests(['dm/gfx/nvn/nvn_geometry.inc'])
        self.assertEqual(inc_plan.mode, 'focused')
        self.assertIn('dm/tools/tests/test_residency_naming.py', inc_plan.files)
        self.assertIn('dm/tools/tests/test_dmsh_abi.py', inc_plan.files)
        self.assertIn('dm/tools/tests/test_launcher_settings.py', inc_plan.files)
        self.assertTrue(all(not f.startswith('dm/gfx/tests/test_dmsh_') for f in inc_plan.files))

        rt_plan = check_ci.select_tool_tests(['dm/gfx/nvn/hle_nvn.c'])
        self.assertIn('dm/gfx/tests/test_nvn_rt_api.py', rt_plan.files)
        self.assertIn('dm/gfx/tests/test_nvn_rt_program.py', rt_plan.files)

        ndve_plan = check_ci.select_tool_tests(['dm/gfx/msl/ndve_engine.metal'])
        self.assertIn('dm/gfx/tests/test_ndve_engine.py', ndve_plan.files)
        self.assertIn('dm/tools/tests/test_host_msl.py', ndve_plan.files)

        for p in ('dm/gfx/nvn/nvn_shader.m', 'dm/gfx/nvn/nvn_pso.m'):
            self.assertIn('dm/gfx/tests/test_dmsh_metalwa.py', check_ci.select_tool_tests([p]).files)

        # Shader-chain ABI/version headers always fall back to full tool-tests.
        self.assertEqual(check_ci.select_tool_tests(['dm/gfx/nvn/dmsh_chain.h']).mode, 'full')
        self.assertEqual(check_ci.select_tool_tests(['dm/gfx/nvn/dmsh_abi.h']).mode, 'full')

    def test_ios_and_mac_changes(self):
        self.assertEqual(check_ci.select_jobs(['dm/ios/Launcher.swift']), ['tool-tests', 'ios-build'])
        self.assertEqual(check_ci.select_jobs(['dm/ios/tools/build_smoke.py']), ['lint-python', 'tool-tests', 'ios-build'])
        self.assertEqual(check_ci.select_jobs(['dm/ios/tests/test_pack_ipa.py']), ['lint-python', 'tool-tests'])
        self.assertEqual(check_ci.select_tool_tests(['dm/ios/Launcher.swift']).mode, 'focused')
        self.assertEqual(check_ci.select_tool_tests(['dm/ios/tools/ios_metal.py']).mode, 'full')

        self.assertEqual(
            check_ci.select_jobs(['dm/mac/min_os.mk']),
            ['tool-tests', 'lint-c', 'host-tests', 'sanitizers', 'build'],
        )
        self.assertEqual(check_ci.select_tool_tests(['dm/mac/min_os.mk']).mode, 'full')
        self.assertEqual(check_ci.select_tool_tests(['dm/mac/pack_app.py']).mode, 'focused')

    def test_gui_only_change_runs_gui_only(self):
        self.assertEqual(check_ci.select_jobs(['gui/build_app.sh', 'gui/Sources/App.swift']), ['gui'])

    def test_game_profile_selection(self):
        self.assertEqual(check_ci.select_jobs(['dm/games/010015100B514000/game.tsv']), ['tool-tests', 'build'])
        self.assertEqual(check_ci.select_jobs(['dm/games/01009970122E4000/game.tsv']), ['tool-tests'])
        self.assertEqual(check_ci.select_jobs(['dm/games/010015100B514000/README.md']), ['docs'])
        self.assertEqual(check_ci.select_jobs(['dm/games/01009970122E4000/README.md']), ['docs'])
        self.assertEqual(check_ci.select_jobs(['dm/games/010015100B514000/pso_manifest.tsv.gz']), [])
        self.assertEqual(check_ci.select_jobs(['dm/games/01009970122E4000/pso_manifest.tsv.gz']), [])
        self.assertEqual(check_ci.select_jobs(['dm/games/010015100B514000/pso_manifest.tsv']), ['tool-tests'])

        # Ordinary game port: focused profile + docs checks and header validation, no Metal warmup.
        port_files = [
            'dm/games/01009F301D746000/README.md',
            'dm/games/01009F301D746000/game.tsv',
            'dm/games/README.md',
            'docs/agents/game-patches.md',
        ]
        plan = check_ci.select_tool_tests(port_files)
        self.assertEqual(plan.mode, 'focused')
        self.assertEqual(plan.profile_headers, ['01009F301D746000'])
        self.assertEqual(
            plan.files,
            [
                'dm/tools/tests/test_architecture.py',
                'dm/tools/tests/test_docs.py',
                'dm/tools/tests/test_game_profile.py',
                'dm/tools/tests/test_patches.py',
            ],
        )
        self.assertFalse(plan.warm_metal)
        self.assertFalse(plan.include_kpka)

        # Deleted game.tsv omits header generation but still runs profile/docs/patches checks.
        del_plan = check_ci.select_tool_tests(['dm/games/0100000000FFFFFF/game.tsv'])
        self.assertEqual(del_plan.mode, 'focused')
        self.assertEqual(del_plan.profile_headers, [])
        self.assertIn('dm/tools/tests/test_docs.py', del_plan.files)

        # Game patches dynamically pick up game-specific tests referencing that ID plus profile/shared suites.
        oot_plan = check_ci.select_tool_tests(['dm/games/0400486024DEC000/patches.py'])
        self.assertEqual(oot_plan.mode, 'focused')
        self.assertIn('dm/tools/tests/test_patches.py', oot_plan.files)
        self.assertIn('dm/tools/tests/test_profile_patches.py', oot_plan.files)
        self.assertIn('dm/tools/tests/test_shared_game_patches.py', oot_plan.files)
        self.assertIn('dm/tools/tests/test_frame_ratio_stub.py', oot_plan.files)
        self.assertIn('dm/tools/tests/test_ocarina_drs.py', oot_plan.files)

        # Plain pso_manifest.tsv still runs test_game_profile.py to reject uncompressed manifests.
        plain_plan = check_ci.select_tool_tests(['dm/games/010015100B514000/pso_manifest.tsv'])
        self.assertEqual(plain_plan.mode, 'focused')
        self.assertIn('dm/tools/tests/test_game_profile.py', plain_plan.files)

        # Profile table files map to their dedicated suites.
        self.assertEqual(check_ci.select_tool_tests(['dm/games/010015100B514000/smoke.tsv']).files, ['dm/tools/tests/test_regress.py'])
        self.assertEqual(check_ci.select_tool_tests(['dm/games/01007EF00011E000/bench.tsv']).files, ['dm/tools/tests/test_bench.py'])
        self.assertEqual(check_ci.select_tool_tests(['dm/games/01007EF00011E000/usage.tsv']).files, ['dm/tools/tests/test_usage.py'])

        # Patch package modules under dm/tools/patches/ trigger Python lint + focused non-gfx tool tests without Metal warmup.
        for path, want in (
            ('dm/tools/patches/__init__.py', ('dm/tools/tests/test_patches.py',)),
            ('dm/tools/patches/common.py', ('dm/tools/tests/test_patches.py', 'dm/tools/tests/test_engine_patches.py', 'dm/tools/tests/test_shared_game_patches.py')),
            ('dm/tools/patches/engine_misc.py', ('dm/tools/tests/test_patches.py', 'dm/tools/tests/test_engine_patches.py')),
            ('dm/tools/patches/game_misc.py', ('dm/tools/tests/test_patches.py', 'dm/tools/tests/test_shared_game_patches.py')),
        ):
            self.assertEqual(check_ci.select_jobs([path]), ['lint-python', 'tool-tests'], path)
            plan = check_ci.select_tool_tests([path])
            self.assertEqual(plan.mode, 'focused', path)
            for suite in (*want, 'dm/tools/tests/test_patch_classify.py', 'dm/tools/tests/test_docs.py'):
                self.assertIn(suite, plan.files, (path, suite))
            self.assertFalse(plan.include_kpka, path)

        # Shared non-test helper modules under dm/tools/tests/ trigger every consuming test suite without falling back to full CI.
        helper_plan = check_ci.select_tool_tests(['dm/tools/tests/patch_fixtures.py'])
        self.assertEqual(helper_plan.mode, 'focused')
        for suite in (
            'dm/tools/tests/test_patches.py',
            'dm/tools/tests/test_engine_patches.py',
            'dm/tools/tests/test_shared_game_patches.py',
            'dm/tools/tests/test_profile_patches.py',
            'dm/tools/tests/test_run_tool_tests.py',
        ):
            self.assertIn(suite, helper_plan.files, suite)
        self.assertFalse(helper_plan.warm_metal)

    def test_test_only_edits_use_reverse_import_closure(self):
        single = check_ci.select_tool_tests(['dm/tools/tests/test_check_ci.py'])
        self.assertEqual(single.mode, 'focused')
        self.assertEqual(single.files, ['dm/tools/tests/test_check_ci.py', 'dm/tools/tests/test_run_tool_tests.py'])
        self.assertFalse(single.warm_metal)

        shared = check_ci.select_tool_tests(['dm/tools/tests/test_nso_match.py'])
        self.assertEqual(shared.mode, 'focused')
        self.assertIn('dm/tools/tests/test_exclusive_windows.py', shared.files)
        self.assertIn('dm/tools/tests/test_jump_solver.py', shared.files)
        self.assertIn('dm/tools/tests/test_nro_header.py', shared.files)
        self.assertIn('dm/tools/tests/test_run_tool_tests.py', shared.files)

        # Python gfx test edits do not trigger C host-tests/sanitizers/build.
        self.assertEqual(check_ci.select_jobs(['dm/gfx/tests/test_dmsh_hmma.py']), ['lint-python', 'tool-tests'])
        hmma = check_ci.select_tool_tests(['dm/gfx/tests/test_dmsh_hmma.py'])
        self.assertEqual(hmma.mode, 'focused')
        self.assertIn('dm/gfx/tests/test_dmsh_hmma.py', hmma.files)
        self.assertIn('dm/gfx/tests/test_dmsh_ldsm_barriers.py', hmma.files)
        self.assertTrue(hmma.warm_metal)

        kpka = check_ci.select_tool_tests(['dm/gfx/tests/test_kpka.py'])
        self.assertTrue(kpka.include_kpka)

    def test_workflow_and_config_edits_stay_narrow(self):
        self.assertEqual(check_ci.select_jobs(['.github/workflows/lint-python.yml']), ['lint-python', 'tool-tests'])
        self.assertEqual(check_ci.select_tool_tests(['.github/workflows/lint-python.yml']).files, ['dm/tools/tests/test_lint_python.py'])
        self.assertEqual(check_ci.select_jobs(['.clang-tidy']), ['tool-tests', 'lint-c'])
        self.assertEqual(check_ci.select_tool_tests(['.clang-tidy']).files, ['dm/tools/tests/test_lint_c.py'])
        self.assertEqual(check_ci.select_tool_tests(['dm/tools/impact_map.tsv']).files, ['dm/tools/tests/test_usage.py'])

    def test_fast_lint_c_files_only_for_pure_sources(self):
        self.assertEqual(check_ci.fast_lint_c_files(['dm/host/hle_hid.c', 'docs/development.md']), ['dm/host/hle_hid.c'])
        self.assertIsNone(check_ci.fast_lint_c_files(['dm/host/hle_hid.c', 'dm/host/dm.h']))
        self.assertIsNone(check_ci.fast_lint_c_files(['.clang-tidy']))

    def test_c_subsystem_narrowing(self):
        # Isolated host C file: runs host-tests, skips gfx/tex tests and third-party iOS compile.
        hid = check_ci.select_c_scope(['dm/host/hle_hid.c'])
        self.assertEqual((hid.host_tests, hid.gfx_tests, hid.tex_tests, hid.skip_third_party_ios), (True, False, False, True))

        # Shared host header / source referenced by dm/gfx/tests enables both host and gfx tests.
        dm_h = check_ci.select_c_scope(['dm/host/dm.h'])
        self.assertEqual((dm_h.host_tests, dm_h.gfx_tests, dm_h.tex_tests), (True, True, False))
        crash = check_ci.select_c_scope(['dm/host/crash.c'])
        self.assertEqual((crash.host_tests, crash.gfx_tests, crash.tex_tests), (True, True, False))

        # Isolated gfx files skip dm/host/tests and dm/gfx/tex/tests.
        for p in ('dm/gfx/vk/hle_vk.m', 'dm/gfx/gl/hle_gl.m', 'dm/gfx/nvn/nvn_mtl.m'):
            sc = check_ci.select_c_scope([p])
            self.assertEqual((sc.host_tests, sc.gfx_tests, sc.tex_tests, sc.skip_third_party_ios), (False, True, False, True), p)

        # Shared gfx file referenced by dm/host/tests enables host-tests too.
        dirty = check_ci.select_c_scope(['dm/gfx/nvn/nvn_dirty.c'])
        self.assertEqual((dirty.host_tests, dirty.gfx_tests, dirty.tex_tests), (True, True, False))

        # Texture code runs tex + gfx tests; texture-test-only edits run tex tests only.
        deswz = check_ci.select_c_scope(['dm/gfx/tex/nvn_deswizzle.c'])
        self.assertEqual((deswz.host_tests, deswz.gfx_tests, deswz.tex_tests), (False, True, True))
        t_tex = check_ci.select_c_scope(['dm/gfx/tex/tests/t_tex.c'])
        self.assertEqual((t_tex.host_tests, t_tex.gfx_tests, t_tex.tex_tests), (False, False, True))

        # Global C build files and --full run everything including third-party iOS compile.
        mk = check_ci.select_c_scope(['dm/host/Makefile'])
        self.assertEqual((mk.host_tests, mk.gfx_tests, mk.tex_tests, mk.skip_third_party_ios), (True, True, True, False))
        full = check_ci.select_c_scope(['dm/host/hle_hid.c'], full=True)
        self.assertEqual((full.host_tests, full.gfx_tests, full.tex_tests, full.skip_third_party_ios), (True, True, True, False))


class WorkflowParsing(unittest.TestCase):
    def test_parses_real_tests_yml_and_gfx_makefile(self):
        yml_text = check_ci.TESTS_YML.read_text()
        game, profiles, cpu_gfx = check_ci.parse_tests_yml(yml_text)
        covered = check_ci.parse_covered_gfx_targets(yml_text)
        self.assertEqual(len(game), 16)
        self.assertEqual(len(profiles), 3)
        self.assertIn('t_yaz0', cpu_gfx)
        self.assertIn('t_gfx_suspend', cpu_gfx)
        self.assertTrue(set(cpu_gfx).issubset(covered))

        all_targets = check_ci.parse_gfx_test_targets(check_ci.GFX_TESTS_MK.read_text())
        self.assertTrue(set(cpu_gfx).issubset(set(all_targets)))

    def test_job_steps_match_ci_expectations(self):
        steps = check_ci.build_job_steps(
            'gui',
            game=check_ci.DEFAULT_GAME,
            profiles=check_ci.DEFAULT_BUILD_PROFILES,
            cpu_gfx=['t_yaz0'],
            all_gfx_targets=['t_yaz0'],
            parallel=4,
            base='origin/main',
            lint_python='/venv/bin/python3',
            tool_python='/venv/bin/python3',
        )
        self.assertEqual(steps[0].cmd, ['swift', 'test', '--package-path', 'gui'])
        self.assertEqual(steps[1].cmd, ['/venv/bin/python3', '-m', 'unittest', 'dm/tools/tests/test_gui_app.py'])
        self.assertEqual(steps[2].cmd, ['/bin/bash', './gui/build_app.sh'])
        self.assertEqual(steps[2].env, {'MAKE_DMG': '0'})

        py_steps = check_ci.build_job_steps(
            'lint-python',
            game=check_ci.DEFAULT_GAME,
            profiles=check_ci.DEFAULT_BUILD_PROFILES,
            cpu_gfx=['t_yaz0'],
            all_gfx_targets=['t_yaz0'],
            parallel=4,
            base='origin/main',
            lint_python='/venv/bin/python3',
            tool_python='/venv/bin/python3',
        )
        self.assertEqual(py_steps[0].cmd, ['/venv/bin/python3', 'dm/tools/lint_python.py', '--against', 'origin/main'])

        # Full tool-tests mode (explicit --jobs / default None plan).
        tool_steps = check_ci.build_job_steps(
            'tool-tests',
            game=check_ci.DEFAULT_GAME,
            profiles=check_ci.DEFAULT_BUILD_PROFILES,
            cpu_gfx=['t_yaz0'],
            all_gfx_targets=['t_yaz0'],
            parallel=4,
            base='origin/main',
            lint_python='/venv/bin/python3',
            tool_python='/venv/bin/python3',
        )
        kpka = next(s for s in tool_steps if 'dm/gfx/tests/test_kpka.py' in s.cmd)
        self.assertEqual(kpka.env, {'DM_GAME': None})
        warm = next((s for s in tool_steps if s.label == 'Warm Metal toolchain'), None)
        if sys.platform == 'darwin':
            assert warm is not None
            self.assertEqual(warm.cmd, ['xcrun', '--kill-cache', '-sdk', 'macosx', 'metal', '--version'])
        runner = next(s for s in tool_steps if 'dm/tools/run_tool_tests.py' in s.cmd)
        assert runner.env is not None
        self.assertEqual(runner.env['DM_GAME'], check_ci.DEFAULT_GAME)
        self.assertTrue(runner.env['DOTNET_ROLL_FORWARD'])

        # Focused tool-tests mode (game.tsv + README): validates header, skips Metal warmup and test_kpka.
        focused_plan = check_ci.ToolTestPlan(
            mode='focused',
            files=['dm/tools/tests/test_docs.py', 'dm/tools/tests/test_game_profile.py'],
            profile_headers=['01009F301D746000'],
            include_kpka=False,
            warm_metal=False,
        )
        focused_steps = check_ci.build_job_steps(
            'tool-tests',
            game=check_ci.DEFAULT_GAME,
            profiles=check_ci.DEFAULT_BUILD_PROFILES,
            cpu_gfx=['t_yaz0'],
            all_gfx_targets=['t_yaz0'],
            parallel=4,
            base='origin/main',
            lint_python='/venv/bin/python3',
            tool_python='/venv/bin/python3',
            tool_plan=focused_plan,
        )
        self.assertEqual(len(focused_steps), 2)
        self.assertEqual(
            focused_steps[0].cmd,
            ['/venv/bin/python3', 'dm/games/game.py', 'header', '01009F301D746000', '<tmp>/01009F301D746000_game.h'],
        )
        self.assertEqual(
            focused_steps[1].cmd,
            ['/venv/bin/python3', 'dm/tools/run_tool_tests.py', '-j', '4', 'dm/tools/tests/test_docs.py', 'dm/tools/tests/test_game_profile.py'],
        )

        # lint-c passes per-TU --cache-dir (shared via git-common-dir or explicit override).
        lint_c_steps = check_ci.build_job_steps(
            'lint-c',
            game=check_ci.DEFAULT_GAME,
            profiles=check_ci.DEFAULT_BUILD_PROFILES,
            cpu_gfx=['t_yaz0'],
            all_gfx_targets=['t_yaz0'],
            parallel=4,
            base='origin/main',
            lint_python='/venv/bin/python3',
            tool_python='/venv/bin/python3',
            lint_c_cache_dir='/shared/nxnative-lint-c-cache',
        )
        self.assertIn('--cache-dir', lint_c_steps[1].cmd)
        self.assertIn('/shared/nxnative-lint-c-cache', lint_c_steps[1].cmd)

        # host-tests passes CCACHE=ccache + cross-worktree ccache env to dm/host/tests and builds gfx tests in one make call.
        host_steps = check_ci.build_job_steps(
            'host-tests',
            game=check_ci.DEFAULT_GAME,
            profiles=check_ci.DEFAULT_BUILD_PROFILES,
            cpu_gfx=['t_yaz0', 't_dirty_reuse'],
            all_gfx_targets=['t_yaz0', 't_dirty_reuse', 't_nvn'],
            parallel=4,
            base='origin/main',
            lint_python='/venv/bin/python3',
            tool_python='/venv/bin/python3',
            use_ccache=True,
        )
        host_unit = next(s for s in host_steps if s.label == 'Host unit tests')
        self.assertIn('CCACHE=ccache', host_unit.cmd)
        assert host_unit.env is not None
        self.assertEqual(host_unit.env.get('CCACHE_NOHASHDIR'), '1')
        self.assertTrue(host_unit.env.get('CCACHE_BASEDIR'))
        run_bins = next(s for s in host_steps if '--run-bins' in s.cmd)
        parsed = check_ci.parse_args(run_bins.cmd[2:])
        self.assertEqual(parsed.parallel, 4)
        self.assertEqual(parsed.bin_dir, 'dm/gfx/tests')
        self.assertEqual(parsed.run_bins, ['t_yaz0', 't_dirty_reuse', 't_gpuarchiver', 't_present_history_tsan'])
        build_cpu = next(s for s in host_steps if s.label.startswith('Build ') and 'CPU-only and TSan gfx tests' in s.label)
        self.assertIn('CCACHE=ccache', build_cpu.cmd)
        self.assertIn('t_thermal_tsan', build_cpu.cmd)
        self.assertIn('t_gl_imports', build_cpu.cmd)

        # Narrowed host-only CScope omits gfx/tex steps from host-tests, sanitizers, and build, and skips 3p in compile_check.py.
        host_only = check_ci.CScope(host_tests=True, gfx_tests=False, tex_tests=False, skip_third_party_ios=True)
        narrow_host = check_ci.build_job_steps(
            'host-tests',
            game=check_ci.DEFAULT_GAME,
            profiles=check_ci.DEFAULT_BUILD_PROFILES,
            cpu_gfx=['t_yaz0'],
            all_gfx_targets=['t_yaz0', 't_nvn'],
            parallel=4,
            base='origin/main',
            lint_python='/venv/bin/python3',
            tool_python='/venv/bin/python3',
            c_scope=host_only,
            use_ccache=True,
        )
        self.assertEqual([s.label for s in narrow_host], ['Host unit tests', 'Host TSan (audio, HID, memory)'])
        narrow_san = check_ci.build_job_steps(
            'sanitizers',
            game=check_ci.DEFAULT_GAME,
            profiles=check_ci.DEFAULT_BUILD_PROFILES,
            cpu_gfx=['t_yaz0'],
            all_gfx_targets=['t_yaz0', 't_nvn'],
            parallel=4,
            base='origin/main',
            lint_python='/venv/bin/python3',
            tool_python='/venv/bin/python3',
            c_scope=host_only,
            use_ccache=True,
        )
        self.assertEqual([s.label for s in narrow_san], ['Host unit tests (ASan/UBSan)', 'Host threaded tests (TSan)'])
        self.assertTrue(all('CCACHE=ccache' in s.cmd for s in narrow_san))
        narrow_build = check_ci.build_job_steps(
            'build',
            game=check_ci.DEFAULT_GAME,
            profiles=check_ci.DEFAULT_BUILD_PROFILES,
            cpu_gfx=['t_yaz0'],
            all_gfx_targets=['t_yaz0', 't_nvn'],
            parallel=4,
            base='origin/main',
            lint_python='/venv/bin/python3',
            tool_python='/venv/bin/python3',
            c_scope=host_only,
            use_ccache=True,
        )
        self.assertFalse(any('gfx tests' in s.label for s in narrow_build))
        narrow_ios = next(s for s in narrow_build if 'dm/ios/tools/compile_check.py' in s.cmd)
        self.assertIn('--skip-third-party', narrow_ios.cmd)

        # build compiles remaining gfx targets with DEBUG= when host-tests/sanitizers run, and omits compile_check when ios-build runs.
        build_steps = check_ci.build_job_steps(
            'build',
            game=check_ci.DEFAULT_GAME,
            profiles=check_ci.DEFAULT_BUILD_PROFILES,
            cpu_gfx=['t_yaz0'],
            all_gfx_targets=['t_yaz0', 't_nvn'],
            parallel=4,
            base='origin/main',
            lint_python='/venv/bin/python3',
            tool_python='/venv/bin/python3',
            covered_gfx_targets={'t_yaz0'},
            selected_jobs={'host-tests', 'sanitizers', 'build'},
            use_ccache=True,
        )
        gfx_compile = next(s for s in build_steps if 'gfx tests' in s.label)
        self.assertEqual(build_steps[0].cmd[-2:], ['dm/gfx/tools/own_compilers.py', '--check-metal'])
        self.assertNotIn('--strict', build_steps[0].cmd)
        self.assertIn('DEBUG=', gfx_compile.cmd)
        self.assertIn('CCACHE=ccache', gfx_compile.cmd)
        self.assertIn('t_nvn', gfx_compile.cmd)
        self.assertNotIn('t_yaz0', gfx_compile.cmd)
        ios_compile = next(s for s in build_steps if 'dm/ios/tools/compile_check.py' in s.cmd)
        self.assertEqual(ios_compile.env, {'GAME': check_ci.DEFAULT_GAME})
        self.assertNotIn('--skip-third-party', ios_compile.cmd)

        build_with_ios = check_ci.build_job_steps(
            'build',
            game=check_ci.DEFAULT_GAME,
            profiles=check_ci.DEFAULT_BUILD_PROFILES,
            cpu_gfx=['t_yaz0'],
            all_gfx_targets=['t_yaz0', 't_nvn'],
            parallel=4,
            base='origin/main',
            lint_python='/venv/bin/python3',
            tool_python='/venv/bin/python3',
            selected_jobs={'build', 'ios-build'},
            use_ccache=False,
        )
        self.assertFalse(any('dm/ios/tools/compile_check.py' in s.cmd for s in build_with_ios))

        ios_steps = check_ci.build_job_steps(
            'ios-build',
            game=check_ci.DEFAULT_GAME,
            profiles=check_ci.DEFAULT_BUILD_PROFILES,
            cpu_gfx=['t_yaz0'],
            all_gfx_targets=['t_yaz0'],
            parallel=4,
            base='origin/main',
            lint_python='/venv/bin/python3',
            tool_python='/venv/bin/python3',
        )
        self.assertEqual(ios_steps[0].env, {'GAME': check_ci.DEFAULT_GAME})
        self.assertEqual(ios_steps[0].cmd[-2:], ['-j', '4'])

    def test_run_parallel_bins_reports_pass_and_failure(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            ok = root / 't_ok'
            bad = root / 't_bad'
            ok.write_text('#!/bin/sh\necho ok\n')
            bad.write_text('#!/bin/sh\necho boom\nexit 1\n')
            ok.chmod(0o755)
            bad.chmod(0o755)
            self.assertEqual(check_ci.run_parallel_bins(['t_ok'], cwd=root, parallel=2), 0)
            self.assertEqual(check_ci.run_parallel_bins(['t_ok', 't_bad'], cwd=root, parallel=2), 1)
            self.assertEqual(check_ci.main(['-j', '2', '--bin-dir', str(root), '--run-bins', 't_ok']), 0)


class PrePushHook(unittest.TestCase):
    def test_install_hook_and_refuse_custom_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d)
            subprocess.run(['git', 'init', '-q'], cwd=repo, check=True)
            hook = repo / '.git/hooks/pre-push'

            self.assertEqual(check_ci.install_pre_push_hook(repo=repo), 0)
            self.assertTrue(hook.is_file())
            self.assertIn(check_ci.HOOK_MARKER, hook.read_text())
            self.assertIn('--committed', hook.read_text())
            self.assertIn('unset GIT_DIR', hook.read_text())
            # Re-installing over our own hook succeeds without --force.
            self.assertEqual(check_ci.install_pre_push_hook(repo=repo), 0)

            # Custom hook is preserved unless --force is passed.
            hook.write_text('#!/bin/sh\necho custom\n')
            self.assertEqual(check_ci.install_pre_push_hook(repo=repo), 1)
            self.assertIn('echo custom', hook.read_text())
            self.assertEqual(check_ci.install_pre_push_hook(force=True, repo=repo), 0)
            self.assertIn(check_ci.HOOK_MARKER, hook.read_text())

            # default_lint_c_cache_dir resolves to <git-common-dir>/nxnative-lint-c-cache across worktrees.
            self.assertEqual(
                check_ci.default_lint_c_cache_dir(repo=repo),
                str((repo / '.git').resolve() / 'nxnative-lint-c-cache'),
            )


if __name__ == '__main__':
    unittest.main()
