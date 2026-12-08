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

    def test_python_tool_runs_lint_python_and_tool_tests(self):
        self.assertEqual(check_ci.select_jobs(['scripts/check_ci.py']), ['lint-python', 'tool-tests'])
        self.assertEqual(check_ci.select_jobs(['dm/gfx/tools/dmsh_pull.py']), ['lint-python', 'tool-tests'])

    def test_own_compilers_also_triggers_build(self):
        self.assertEqual(check_ci.select_jobs(['dm/gfx/tools/own_compilers.py']), ['lint-python', 'tool-tests', 'build'])
        self.assertEqual(check_ci.select_jobs(['dm/gfx/tools/own_compilers.py'], fast=True), ['lint-python', 'tool-tests'])

    def test_host_c_change_triggers_full_c_pipeline(self):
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

    def test_gfx_objc_change_triggers_c_pipeline(self):
        self.assertEqual(
            check_ci.select_jobs(['dm/gfx/nvn/nvn_mtl.m']),
            ['tool-tests', 'lint-c', 'host-tests', 'sanitizers', 'build'],
        )

    def test_ios_change_triggers_ios_build(self):
        self.assertEqual(check_ci.select_jobs(['dm/ios/Launcher.swift']), ['tool-tests', 'build', 'ios-build'])
        self.assertEqual(check_ci.select_jobs(['dm/ios/tools/build_smoke.py']), ['lint-python', 'tool-tests', 'build', 'ios-build'])

    def test_gui_only_change_runs_gui_only(self):
        self.assertEqual(check_ci.select_jobs(['gui/build_app.sh', 'gui/Sources/App.swift']), ['gui'])

    def test_game_profile_selection(self):
        self.assertEqual(check_ci.select_jobs(['dm/games/010015100B514000/game.tsv']), ['tool-tests', 'build'])
        self.assertEqual(check_ci.select_jobs(['dm/games/010015100B514000/README.md']), ['tool-tests'])
        self.assertEqual(check_ci.select_jobs(['dm/games/01009970122E4000/README.md']), ['tool-tests'])
        self.assertEqual(check_ci.select_jobs(['dm/games/010015100B514000/pso_manifest.tsv.gz']), [])
        self.assertEqual(check_ci.select_jobs(['dm/games/01009970122E4000/pso_manifest.tsv.gz']), [])
        self.assertEqual(check_ci.select_jobs(['dm/games/010015100B514000/pso_manifest.tsv']), ['tool-tests'])

    def test_fast_lint_c_files_only_for_pure_sources(self):
        self.assertEqual(check_ci.fast_lint_c_files(['dm/host/hle_hid.c', 'docs/development.md']), ['dm/host/hle_hid.c'])
        self.assertIsNone(check_ci.fast_lint_c_files(['dm/host/hle_hid.c', 'dm/host/dm.h']))
        self.assertIsNone(check_ci.fast_lint_c_files(['.clang-tidy']))


class WorkflowParsing(unittest.TestCase):
    def test_parses_real_tests_yml_and_gfx_makefile(self):
        game, profiles, cpu_gfx = check_ci.parse_tests_yml(check_ci.TESTS_YML.read_text())
        self.assertEqual(len(game), 16)
        self.assertEqual(len(profiles), 3)
        self.assertIn('t_yaz0', cpu_gfx)
        self.assertIn('t_gfx_suspend', cpu_gfx)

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
        self.assertEqual(steps[1].cmd, ['/bin/bash', './gui/build_app.sh'])
        self.assertEqual(steps[1].env, {'MAKE_DMG': '0'})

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

        build_steps = check_ci.build_job_steps(
            'build',
            game=check_ci.DEFAULT_GAME,
            profiles=check_ci.DEFAULT_BUILD_PROFILES,
            cpu_gfx=['t_yaz0'],
            all_gfx_targets=['t_yaz0'],
            parallel=4,
            base='origin/main',
            lint_python='/venv/bin/python3',
            tool_python='/venv/bin/python3',
        )
        ios_compile = next(s for s in build_steps if 'dm/ios/tools/compile_check.py' in s.cmd)
        self.assertEqual(ios_compile.env, {'GAME': check_ci.DEFAULT_GAME})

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


if __name__ == '__main__':
    unittest.main()
