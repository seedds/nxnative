"""Exercise the preparation pipeline with synthetic inputs, and stage tiny resources."""
from contextlib import ExitStack, redirect_stdout
import io
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[3]
for folder in ('scripts', 'dm/games', 'dm/tools', 'dm/ios/tools'):
    sys.path.insert(0, str(REPO / folder))
import build_ipa_from_nsp as build
import game
import gen_resources
import nacp
import profile_guess
import xcode_projects


class XcodePipelineTests(unittest.TestCase):
    def test_prepare_preserves_upstream_options_and_graphics_paths(self):
        for graphics in ('nvn', 'vulkan', 'gl'):
            for derived in (False, True):
                with self.subTest(graphics=graphics, derived=derived):
                    self.prepare_fixture(graphics, derived)

    def prepare_fixture(self, graphics, derived):
        with tempfile.TemporaryDirectory() as temporary, ExitStack() as stack:
            root = Path(temporary).resolve()
            (root / 'prod.keys').touch()
            base = root / 'base.nsp'
            update = root / 'update.nsp'
            base.touch()
            update.touch()
            registered = game.load('0100A6301214E000')
            profile_dir = root / 'profile' / registered.id
            profile = SimpleNamespace(id=registered.id, title_id=registered.title_id, dir=profile_dir, table=lambda name: profile_dir / name,
                                      get=registered.get, words=registered.words, modules_in=registered.modules_in,
                                      builds=lambda: {'v0': {'display': '1.0.0', 'main': 'other-build'}})
            sources = {key: (False, '') for key in ('glslc_capture', 'vk_capture', 'gl_capture', 'gl_fixed', 'ue_decode', 'oodle_packs', 'ue_legacy')}
            sources['graphics'] = (graphics, 'fixture')
            fam = {'base': base, 'updates': [] if derived else [(327680, update)], 'dlc': []}
            version = 'v0' if derived else 'v327680'
            extraction = root / 'extracted' / version
            (extraction / 'RomFS').mkdir(parents=True)
            (extraction / 'ExeFS').mkdir()
            def fake_run(cmd, log, **kwargs):
                log.parent.mkdir(parents=True, exist_ok=True)
                log.write_text('')  # a successful command with no diagnostic output

            mocks = {}
            for name, value in {
                'scan_nsps': (int(registered.id, 16), fam), 'check_prereqs': None, 'check_metal': None,
                'free_gb': 10000, 'find_nx_extract': root / 'nx_extract',
                'extract': extraction, 'check_formats': None, 'can_clone': False, 'build_mismatch': [],
                'extract_aoc': None, 'rewrite': profile, 'split_shaders': 'fixture-key',
                'build_shaders': root / 'shaders', 'build_vk_shaders': root / 'shaders',
                'build_gl_shaders': root / 'shaders', 'provisional_prep': None, 'chain_header': None,
                'derive_profile': '1.0.0',
            }.items():
                mocks[name] = stack.enter_context(patch.object(build, name, return_value=value))
            mocks['run'] = stack.enter_context(patch.object(build, 'run', side_effect=fake_run))
            overlay = root / 'mod [1]'
            overlay.mkdir()
            extra_cli = ['--romfs-overlay', str(overlay)] if not derived else []
            stack.enter_context(patch.dict(os.environ, {'DM_IOS_ROMFS_OVERLAY': '/stale-env'}))  # derived profiles change the tool search environment; stale caller env must not leak
            stack.enter_context(patch.object(game, 'by_title', return_value=registered))
            stack.enter_context(patch.object(game, 'load', return_value=profile))
            stack.enter_context(patch.object(profile_guess, 'build_sources', return_value=sources))
            stack.enter_context(patch.object(nacp, 'name', return_value='Fixture Game'))
            stack.enter_context(patch.object(nacp, 'version', return_value='1.0.0'))
            stack.enter_context(patch.object(nacp, 'languages', return_value=['en-US', 'ja']))
            stack.enter_context(patch.object(xcode_projects, 'signing_settings', return_value={
                'PRODUCT_BUNDLE_IDENTIFIER': 'com.example.saved', 'DEVELOPMENT_TEAM': 'ABCDEFGHIJ'}))
            register = stack.enter_context(patch.object(xcode_projects, 'register_project'))
            progress = build.Progress()
            stack.enter_context(patch.object(build, 'PROG', progress))
            output = io.StringIO()
            try:
                with redirect_stdout(output):
                    code = build.cli([str(root), '-k', str(root / 'prod.keys'), '--prepare-xcode',
                                      '--language', 'ja', '--no-show-fps', '--no-motion', '--progress', 'json', *extra_cli])
            finally:
                progress.close()
            self.assertEqual(code, 0)
            events = [json.loads(line) for line in output.getvalue().splitlines()]
            self.assertTrue(any(event.get('name') == 'prepare Xcode' for event in events))
            self.assertFalse(any(event.get('name') == 'app build' for event in events))
            command = mocks['run'].call_args.args[0]
            self.assertEqual(command[-1], '--prepare-xcode')
            environment = mocks['run'].call_args.kwargs['env']
            self.assertEqual(environment['DM_LANG'], 'ja')
            self.assertEqual(environment['DM_SHOW_FPS'], '0')
            self.assertIn('DM_ENV_FILE', environment)   # --no-motion bakes DM_MOTION=0 into the app's dm/env.txt
            self.assertEqual(Path(environment['DM_ENV_FILE']).read_text(), 'DM_MOTION=0\n')
            self.assertEqual(environment['GFXAPI'], graphics)
            self.assertEqual(environment['DM_PYTHON'], sys.executable)
            self.assertNotIn('FONT_PY', environment)
            if not derived:
                self.assertEqual(environment['DM_IOS_ROMFS_OVERLAY'], str(overlay))
            else:
                self.assertNotIn('DM_IOS_ROMFS_OVERLAY', environment)
            self.assertEqual(environment['DM_BUNDLE_ID'], 'com.example.saved')
            self.assertEqual(environment['DM_TEAM_ID'], 'ABCDEFGHIJ')
            self.assertEqual(Path(environment['DM_XCODE_PROJECT_DIR']), root / f'{registered.id}_build/xcode')
            register.assert_called_once()
            derive_profile = mocks['derive_profile']
            if derived or graphics == 'nvn':
                derive_profile.assert_called_once()
                self.assertEqual(derive_profile.call_args.kwargs.get('shader_only', False), not derived)
            else:
                derive_profile.assert_not_called()
            if graphics == 'nvn':
                split_shaders = mocks['split_shaders'].call_args
                self.assertEqual(split_shaders.args[8], derived)
                self.assertTrue(split_shaders.kwargs['write_tables'])
            else:
                builder = mocks['build_vk_shaders' if graphics == 'vulkan' else 'build_gl_shaders']
                self.assertTrue(builder.call_args.kwargs.get('reuse', True))   # reused (the default): a damaged copy is keyed by its files' times, not refused
            warnings = [event.get('msg', '') for event in events]
            self.assertEqual(any('this Xcode project uses' in message for message in warnings), derived)
            if derived:
                self.assertTrue(any('main is a build' in message for message in warnings))

    def test_provisional_warning_stays_json(self):
        output = io.StringIO()
        profile = SimpleNamespace(dir=Path('/external/profile/fixture'), id='fixture')
        with patch.object(build, 'PROG', build.Progress('json')), redirect_stdout(output):
            build.report_profile_status(profile, profile, 'v0', False, True, 'Xcode project')
        events = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertIn('Xcode project was built from a provisional', events[0]['msg'])

    def test_romfs_overlay_resolution_and_platform_check(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            m1, m2 = root / 'mod [1]', root / 'mod 2'
            m1.mkdir(); m2.mkdir()
            self.assertEqual(build.resolve_romfs_overlays([f'{m1}:{m2}', str(m1)]), f'{m1}:{m2}:{m1}')
            self.assertEqual(build.resolve_romfs_overlays(None), '')
            with self.assertRaises(build.BuildError):
                build.resolve_romfs_overlays([str(root / 'missing')])
            for platform in ('ios', 'mac', 'mac-app'):
                with self.subTest(platform=platform):
                    args = build.parse_args([str(root), '--platform', platform, '--romfs-overlay', str(m1)])
                    self.assertEqual(args.romfs_overlay, [str(m1)])


class BuildEnvFileTests(unittest.TestCase):
    def test_no_motion_keeps_the_env_files_switches(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            mine = work / 'mine.txt'
            mine.write_text('# diagnostics\nDM_MOTION_LOG=1\nDM_MOTION=1\n')
            self.assertEqual(build.build_env_file(work, str(mine), True), str(mine))
            self.assertEqual(Path(build.build_env_file(work, str(mine), False)).read_text(), 'DM_MOTION_LOG=1\nDM_MOTION=0\n')


class ResourceStagingTests(unittest.TestCase):
    def test_external_dlc_updates_even_when_size_and_mtime_match(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            ios, romfs, shader, aoc = [root / name for name in ('xcode', 'romfs', 'gl', 'aoc')]
            for folder in (ios / 'Gen', romfs, shader, aoc): folder.mkdir(parents=True)
            (ios / 'Gen/dm.xcconfig').touch()
            (romfs / 'marker').touch()
            (shader / 'k.metallib').touch()
            image = aoc / '1.img'; image.write_bytes(b'original')
            retired = aoc / '2.img'; retired.write_bytes(b'remove')
            app = root / 'products/Game.app'
            environment = dict(os.environ, SRCROOT=str(ios), TARGET_BUILD_DIR=str(app.parent),
                               UNLOCALIZED_RESOURCES_FOLDER_PATH=app.name, PLATFORM_NAME='iphoneos')

            def stage(source):
                argv = ['gen_resources.py', str(ios), str(romfs), 'marker', str(shader), 'gl', source, str(root / 'dd'), 'unused']
                with patch.object(sys, 'argv', argv), patch.dict(os.environ, {'DM_RESOURCE_AOC_CHECKSUM': 'YES'}):
                    gen_resources.main()
                result = subprocess.run(['bash', str(REPO / 'dm/ios/tools/stage_resources.sh')],
                                        env=environment, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)

            stage(str(aoc))
            self.assertEqual((app / 'aoc/1.img').read_bytes(), b'original')
            self.assertTrue((app / 'aoc/2.img').is_file())
            previous = image.stat()
            image.write_bytes(b'replaced')
            os.utime(image, ns=(previous.st_atime_ns, previous.st_mtime_ns))
            retired.unlink()
            stage(str(aoc))
            self.assertEqual((app / 'aoc/1.img').read_bytes(), b'replaced')
            self.assertFalse((app / 'aoc/2.img').exists())
            stage('')
            self.assertFalse((app / 'aoc').exists())

    def test_nvn_vulkan_gl_and_incremental_cleanup(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve() / "Game's $ literal `ticks`"
            ios, romfs, shaders, aoc = [root / name for name in ('xcode', 'romfs', 'shaders', 'aoc')]
            for folder in (ios / 'Gen', romfs, aoc / '1'):
                folder.mkdir(parents=True)
            (ios / 'Gen/dm.xcconfig').touch()
            (romfs / 'marker').write_text('game')
            (aoc / '1/content').write_text('dlc')
            chain_h = root / 'dmsh_chain.h'
            chain_h.write_text('#define DMSH_CHAIN "fixture"\n')
            app = root / 'products/DmIOS.app'
            environment = dict(os.environ, SRCROOT=str(ios), TARGET_BUILD_DIR=str(app.parent),
                               UNLOCALIZED_RESOURCES_FOLDER_PATH=app.name, PLATFORM_NAME='iphoneos')
            for chain in ('b-fixture', 'vk', 'gl'):
                with self.subTest(chain=chain):
                    shader = shaders / chain
                    shader.mkdir(parents=True)
                    (shader / 'fixture.metallib').write_text(chain)
                    arguments = ['gen_resources.py', str(ios), str(romfs), 'marker', str(shader), chain, str(aoc), str(root / 'dd'), str(chain_h)]
                    with patch.object(sys, 'argv', arguments):
                        gen_resources.main()
                    result = subprocess.run(['bash', str(REPO / 'dm/ios/tools/stage_resources.sh')],
                                            env=environment, capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual((app / 'romfs/marker').read_text(), 'game')
                    self.assertEqual((app / 'msl' / chain / 'fixture.metallib').read_text(), chain)
                    self.assertEqual([p.name for p in (app / 'msl').iterdir()], [chain])
                    self.assertEqual((app / 'aoc/1/content').read_text(), 'dlc')
            # Quick reinstalls omit only RomFS, including removing an old bundled copy; restoring the default stages it again.
            environment['DM_COPY_ROMFS'] = 'NO'
            result = subprocess.run(['bash', str(REPO / 'dm/ios/tools/stage_resources.sh')], env=environment, capture_output=True)
            self.assertEqual(result.returncode, 0); self.assertFalse((app / 'romfs').exists())
            self.assertTrue((app / 'msl/gl/fixture.metallib').is_file()); self.assertTrue((app / 'aoc/1/content').is_file())
            environment.pop('DM_COPY_ROMFS')
            result = subprocess.run(['bash', str(REPO / 'dm/ios/tools/stage_resources.sh')], env=environment, capture_output=True)
            self.assertEqual(result.returncode, 0); self.assertEqual((app / 'romfs/marker').read_text(), 'game')
            # Sources moved to another shader chain since preparing: stop before copying anything.
            arguments = ['gen_resources.py', str(ios), str(romfs), 'marker', str(shaders / 'b-fixture'), 'b-fixture', str(aoc), str(root / 'dd'), str(chain_h)]
            with patch.object(sys, 'argv', arguments):
                gen_resources.main()
            chain_h.write_text('#define DMSH_CHAIN "newer"\n')
            result = subprocess.run(['bash', str(REPO / 'dm/ios/tools/stage_resources.sh')],
                                    env=environment, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('prepare the game again', result.stderr)
            self.assertEqual([p.name for p in (app / 'msl').iterdir()], ['gl'])
            # A disconnected drive fails before deleting the last good app's resources.
            (romfs / 'marker').unlink()
            result = subprocess.run(['bash', str(REPO / 'dm/ios/tools/stage_resources.sh')],
                                    env=environment, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue((app / 'romfs/marker').exists())
            self.assertTrue((app / 'msl/gl/fixture.metallib').exists())
            # Unsigned IPA mode bypasses staging even without a device or mounted data.
            environment.update(DM_COPY_GAME_RESOURCES='NO', PLATFORM_NAME='iphonesimulator')
            result = subprocess.run(['bash', str(REPO / 'dm/ios/tools/stage_resources.sh')], env=environment)
            self.assertEqual(result.returncode, 0)

    def test_pipeline_archive(self):   # the archive made offline goes to <App>/pso when build_ipa.sh names one, and leaves when it no longer does
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            ios, romfs, shader, pso = root / 'xcode', root / 'romfs', root / 'shaders/b-fixture', root / 'pso'
            for folder in (ios / 'Gen', romfs, shader, pso):
                folder.mkdir(parents=True)
            (ios / 'Gen/dm.xcconfig').touch(); (romfs / 'marker').write_text('game'); (shader / 'k_bp.metallib').write_text('lib')
            (pso / 'prebuilt.tsv').write_text('chain\tfixture\n'); (pso / 'applegpu_g18p.mtl4a').write_text('archive')
            chain_h = root / 'dmsh_chain.h'; chain_h.write_text('#define DMSH_CHAIN "fixture"\n')
            app = root / 'products/DmIOS.app'
            environment = dict(os.environ, SRCROOT=str(ios), TARGET_BUILD_DIR=str(app.parent), UNLOCALIZED_RESOURCES_FOLDER_PATH=app.name, PLATFORM_NAME='iphoneos')
            def stage(*pso_arg):
                with patch.object(sys, 'argv', ['gen_resources.py', str(ios), str(romfs), 'marker', str(shader), 'b-fixture', '', str(root / 'dd'), str(chain_h), *pso_arg]):
                    gen_resources.main()
                return subprocess.run(['bash', str(REPO / 'dm/ios/tools/stage_resources.sh')], env=environment, capture_output=True, text=True)
            result = stage(str(pso))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((app / 'pso/applegpu_g18p.mtl4a').read_text(), 'archive')
            self.assertTrue((app / 'msl/b-fixture/k_bp.metallib').exists())   # the pulling libraries the bases are made of
            (pso / 'prebuilt.tsv').unlink()   # an archive folder without its stamp: stop before copying
            self.assertNotEqual(stage(str(pso)).returncode, 0)
            self.assertTrue((app / 'pso/applegpu_g18p.mtl4a').exists())
            result = stage('')   # built without an archive (DM_PSO_GPUS=none)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((app / 'pso').exists())

    def test_packed_mods_stage_incrementally_and_clear(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            ios, romfs, shader = root / 'xcode', root / 'romfs', root / 'shaders/gl'
            mod0, mod1 = root / 'mod [1]', root / 'mod two'
            for folder in (ios / 'Gen', romfs, shader, mod0, mod1 / 'sub'):
                folder.mkdir(parents=True)
            (ios / 'Gen/dm.xcconfig').touch(); (romfs / 'marker').write_text('game'); (shader / 'k.metallib').write_text('lib')
            (mod0 / 'text.txt').write_text('first')
            (mod1 / 'sub/text.txt').write_text('second')
            app = root / 'products/DmIOS.app'
            environment = dict(os.environ, SRCROOT=str(ios), TARGET_BUILD_DIR=str(app.parent), UNLOCALIZED_RESOURCES_FOLDER_PATH=app.name, PLATFORM_NAME='iphoneos')

            def stage(mods_env):
                with patch.object(sys, 'argv', ['gen_resources.py', str(ios), str(romfs), 'marker', str(shader), 'gl', '', str(root / 'dd'), 'unused']), \
                     patch.dict(os.environ, {'DM_RESOURCE_MODS': mods_env}):
                    gen_resources.main()
                return subprocess.run(['bash', str(REPO / 'dm/ios/tools/stage_resources.sh')], env=environment, capture_output=True, text=True)

            result = stage(f'{mod0}:{mod1}')
            self.assertEqual(result.returncode, 0, result.stderr)
            staged0 = app / 'mods/000/text.txt'
            self.assertEqual(staged0.read_text(), 'first')
            self.assertEqual((app / 'mods/001/sub/text.txt').read_text(), 'second')
            inode0 = staged0.stat().st_ino
            # Repeat stage keeps unchanged mod files in place via sync_dir instead of wiping mods/.
            result = stage(f'{mod0}:{mod1}')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(staged0.stat().st_ino, inode0)
            # Removing a mod updates the remaining slot and deletes stale slots.
            result = stage(str(mod1))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((app / 'mods/000/text.txt').exists())
            self.assertEqual((app / 'mods/000/sub/text.txt').read_text(), 'second')
            self.assertFalse((app / 'mods/001').exists())
            # A missing mod folder fails before deleting already-staged mods.
            bad = stage(str(root / 'missing'))
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn('Mod folder unavailable', bad.stderr)
            self.assertEqual((app / 'mods/000/sub/text.txt').read_text(), 'second')
            # Clearing DM_RESOURCE_MODS removes the mods directory.
            result = stage('')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((app / 'mods').exists())


class ImageStaging(unittest.TestCase):
    def test_prepared_tools_symlink_stages_image_without_expanding_it(self):
        import romfs_image
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve(); ios = root / 'xcode'; (ios / 'Gen').mkdir(parents=True)
            (ios / 'tools').symlink_to(REPO / 'dm/ios/tools', target_is_directory=True)
            (ios / 'Gen/dm.xcconfig').touch()
            source = root / 'source'; source.mkdir(); (source / 'marker').write_text('resource')
            image = root / 'RomFS.img'; romfs_image.pack(source, image)
            shader = root / 'shaders/gl'; shader.mkdir(parents=True); (shader / 'k.metallib').touch()
            with patch.object(sys, 'argv', ['gen_resources.py', str(ios), str(image), 'marker', str(shader), 'gl', '', str(root / 'dd'), 'unused']):
                gen_resources.main()
            app = root / 'products/Game.app'
            environment = dict(os.environ, SRCROOT=str(ios), TARGET_BUILD_DIR=str(app.parent), UNLOCALIZED_RESOURCES_FOLDER_PATH=app.name, PLATFORM_NAME='iphoneos')
            def stage():
                result = subprocess.run(['bash', str(ios / 'tools/stage_resources.sh')], env=environment, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
            stage(); self.assertEqual((app / 'romfs.img').read_bytes(), image.read_bytes()); self.assertFalse((app / 'romfs').exists())
            self.assertFalse((app / 'romfs.id').exists())   # the default build has no identity
            environment['DM_COPY_ROMFS'] = 'NO'; stage(); self.assertFalse((app / 'romfs.img').exists())
            self.assertTrue(romfs_image.same_identity((app / 'romfs.id').read_text(), romfs_image.identity(image)))   # the slim build names the image it needs
            environment.pop('DM_COPY_ROMFS'); stage(); self.assertTrue((app / 'romfs.img').is_file()); self.assertFalse((app / 'romfs.id').exists())
            # the other programs' RomFS beside the image (scripts/pack_nup.py), where the host mounts them by program index: staged with the RomFS, also in the slim build (main.m names it)
            programs = root / 'romfs_programs'; programs.mkdir(); (programs / '0.img').write_bytes(b'switch 1 data')
            stage(); self.assertEqual((app / 'romfs_programs/0.img').read_bytes(), b'switch 1 data')
            (programs / '0.img').write_bytes(b'switch 1 data, updated'); environment['DM_COPY_ROMFS'] = 'NO'; stage()
            self.assertEqual((app / 'romfs_programs/0.img').read_bytes(), b'switch 1 data, updated')
            environment.pop('DM_COPY_ROMFS'); shutil.rmtree(programs); stage(); self.assertFalse((app / 'romfs_programs').exists())

    def test_one_library_file_is_staged_as_it_is(self):   # an NVN game's libraries (dm/tools/shader_lib.py), and the folder of a build from before them, each replacing the other
        import romfs_image
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve(); ios = root / 'xcode'; (ios / 'Gen').mkdir(parents=True)
            (ios / 'tools').symlink_to(REPO / 'dm/ios/tools', target_is_directory=True)
            (ios / 'Gen/dm.xcconfig').touch()
            source = root / 'source'; source.mkdir(); (source / 'marker').write_text('resource')
            image = root / 'RomFS.img'; romfs_image.pack(source, image)
            header = root / 'dmsh_chain.h'; header.write_text('#define DMSH_CHAIN "abc"\n')
            shaders = root / 'shaders'; shaders.mkdir(); packed = shaders / 'b-abc.img'; packed.write_bytes(b'library file')
            folder = root / 'old/b-abc'; folder.mkdir(parents=True); (folder / 'k_b.metallib').write_text('loose')
            app = root / 'products/Game.app'
            environment = dict(os.environ, SRCROOT=str(ios), TARGET_BUILD_DIR=str(app.parent), UNLOCALIZED_RESOURCES_FOLDER_PATH=app.name, PLATFORM_NAME='iphoneos')
            def stage(libraries):
                with patch.object(sys, 'argv', ['gen_resources.py', str(ios), str(image), 'marker', str(libraries), 'b-abc', '', str(root / 'dd'), str(header)]):
                    gen_resources.main()
                result = subprocess.run(['bash', str(ios / 'tools/stage_resources.sh')], env=environment, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
            stage(packed)
            staged_romfs, staged_shaders = app / 'romfs.img', app / 'msl/b-abc.img'
            self.assertEqual([p.name for p in (app / 'msl').iterdir()], ['b-abc.img'])
            self.assertEqual(staged_shaders.read_bytes(), b'library file')
            romfs_inode, shader_inode = staged_romfs.stat().st_ino, staged_shaders.stat().st_ino
            stage(packed)
            self.assertEqual(staged_romfs.stat().st_ino, romfs_inode)
            self.assertEqual(staged_shaders.stat().st_ino, shader_inode)

            previous = image.stat()
            (source / 'marker').write_text('updated!')
            romfs_image.pack(source, image)
            self.assertEqual(image.stat().st_size, previous.st_size)
            os.utime(image, ns=(previous.st_atime_ns, previous.st_mtime_ns + 2_000_000_000))
            packed.write_bytes(b'newer')
            stage(packed)
            self.assertEqual(staged_romfs.read_bytes(), image.read_bytes())
            self.assertEqual(staged_shaders.read_bytes(), b'newer')
            stage(folder); self.assertEqual([p.name for p in (app / 'msl').iterdir()], ['b-abc']); self.assertEqual((app / 'msl/b-abc/k_b.metallib').read_text(), 'loose')
            stage(packed); self.assertEqual([p.name for p in (app / 'msl').iterdir()], ['b-abc.img'])


class BuildStampTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == 'darwin' and shutil.which('plutil'), 'needs macOS plutil')
    def test_build_stamps_insert_and_overwrite_existing_entries(self):
        script = (REPO / 'dm/ios/tools/build_ipa.sh').read_text()
        stamp = script[script.index('# DMCommit / DMChain:'):script.index('\nRP=;')]
        preamble = 'set -u\nt() { echo "$*"; }; die() { echo "FAIL: $*" >&2; exit 1; }\n'
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            repo = root / 'repo'
            dm = repo / 'dm'
            dm.mkdir(parents=True)
            tracked = dm / 'marker.txt'
            tracked.write_text('clean\n')
            for args in (['init', '-q'], ['config', 'user.name', 'Test'], ['config', 'user.email', 'test@example.com'],
                         ['add', '.'], ['commit', '-q', '-m', 'init']):
                subprocess.run(['git', *args], cwd=repo, check=True, capture_output=True)
            commit = subprocess.run(['git', 'rev-parse', '--short=12', 'HEAD'], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
            work = root / 'work'
            (work / 'Gen').mkdir(parents=True)
            plist = work / 'Gen/Info.plist'

            def run_stamp(initial, msldir='b-fixture123456', metal_capture=None):
                plist.write_bytes(plistlib.dumps(initial))
                env = {k: v for k, v in os.environ.items() if not k.startswith('DM_')}
                env.update(DM=str(dm), MSLDIR=msldir)
                if metal_capture is not None:
                    env['DM_METAL_CAPTURE'] = metal_capture
                return subprocess.run(['/bin/bash', '-c', preamble + stamp], cwd=work, env=env, capture_output=True, text=True)

            cases = [
                ('absent', {}),
                ('existing_same_type', {'DMCommit': 'oldcommit000', 'DMChain': 'oldchain0000', 'MetalCaptureEnabled': False}),
                ('existing_wrong_type', {'DMCommit': 123456789012, 'DMChain': 987654321098, 'MetalCaptureEnabled': 'no'}),
            ]
            for name, initial in cases:
                with self.subTest(case=name):
                    result = run_stamp(initial, metal_capture='1')
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(result.stderr, '')
                    stamped = plistlib.loads(plist.read_bytes())
                    self.assertEqual(stamped['DMCommit'], commit)
                    self.assertIsInstance(stamped['DMCommit'], str)
                    self.assertEqual(stamped['DMChain'], 'fixture123456')
                    self.assertIsInstance(stamped['DMChain'], str)
                    self.assertIs(stamped['MetalCaptureEnabled'], True)

            # Dirty tracked checkout appends +dirty; non-NVN shaders and unset DM_METAL_CAPTURE leave those keys untouched.
            tracked.write_text('dirty\n')
            result = run_stamp({'CFBundleName': 'DmIOS'}, msldir='vk', metal_capture='0')
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(result.stderr, '')
            stamped = plistlib.loads(plist.read_bytes())
            self.assertEqual(stamped['DMCommit'], f'{commit}+dirty')
            self.assertNotIn('DMChain', stamped)
            self.assertNotIn('MetalCaptureEnabled', stamped)

    @unittest.skipUnless(sys.platform == 'darwin' and shutil.which('plutil'), 'needs macOS plutil')
    def test_dm_title_id_uses_profile_title_id_for_derived_alias(self):
        script = (REPO / 'dm/ios/tools/build_ipa.sh').read_text()
        title_lines = script[script.index('TITLE_ID='):script.index('\nNACP=')]
        stamp_line = next(ln for ln in script.splitlines() if 'plutil -replace DMTitleID ' in ln)
        preamble = 'set -u\ndie() { echo "FAIL: $*" >&2; exit 1; }\n'
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            games = root / 'games'
            prof = games / '0100AAAA00000000'
            prof.mkdir(parents=True)
            work = root / 'work'
            (work / 'Gen').mkdir(parents=True)
            plist = work / 'Gen/Info.plist'

            def run_title(tsv):
                (prof / 'game.tsv').write_text(tsv)
                plist.write_bytes(plistlib.dumps({}))
                env = {k: v for k, v in os.environ.items() if not k.startswith('DM_')}
                env.update(DM=str(REPO / 'dm'), GAME=prof.name, GD=str(prof),
                           DM_GAMES_DIR=str(games), DM_GAMES_FIRST='1', DM_PYTHON=sys.executable)
                return subprocess.run(['/bin/bash', '-c', f'{preamble}{title_lines}\n{stamp_line}\n'],
                                      cwd=work, env=env, capture_output=True, text=True)

            for raw, want in (('0100AAAA00FFF000', '0100AAAA00FFF000'),
                              ('0100aaaa00fff000', '0100AAAA00FFF000'),
                              ('0100AAAA00000000', '0100AAAA00000000')):
                with self.subTest(title_id=raw):
                    result = run_title(f'title_id\t{raw}\n')
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(plistlib.loads(plist.read_bytes())['DMTitleID'], want)

            missing = run_title('name\tNo Title ID\n')
            self.assertNotEqual(missing.returncode, 0)
            self.assertIn('title_id', missing.stderr)

    @unittest.skipUnless(sys.platform == 'darwin' and shutil.which('plutil'), 'needs macOS plutil')
    def test_microphone_usage_description_stamped_only_for_audio_input_modules(self):
        import struct
        script = (REPO / 'dm/ios/tools/build_ipa.sh').read_text()
        mic_block = script[script.index('MIC_DIRS='):script.index('\nPREWARM_URL=')]
        preamble = 'set -u\nt() { :; }\ndie() { echo "FAIL: $*" >&2; exit 1; }\n'

        def elf64_mod(symbol, defined=False):
            img = bytearray(0x200)
            struct.pack_into('<I', img, 4, 0x10)
            img[0x10:0x14] = b'MOD0'
            struct.pack_into('<i', img, 0x14, 0x40 - 0x10)
            struct.pack_into('<qQqQqQ', img, 0x40, 5, 0x130, 6, 0x100, 0, 0)
            struct.pack_into('<IBBHQQ', img, 0x118, 1, 0x12, 0, 1 if defined else 0, 0, 0)
            return bytes(img[:0x131]) + symbol.encode() + b'\0'

        def elf32_mod(symbol):
            strtab = b'\0' + symbol.encode() + b'\0'
            img = bytearray(0x100)
            struct.pack_into('<I', img, 4, 0x10)
            img[0x10:0x14] = b'MOD0'
            struct.pack_into('<i', img, 0x14, 0x40 - 0x10)
            for idx, (tag, val) in enumerate(((5, 0xc0), (6, 0x80), (11, 16), (0, 0))):
                struct.pack_into('<iI', img, 0x40 + idx * 8, tag, val)
            struct.pack_into('<IIIBBH', img, 0x80 + 16, 1, 0, 0, 1 << 4, 0, 0)
            img[0xc0:0xc0 + len(strtab)] = strtab
            return bytes(img)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            work = root / 'work'
            (work / 'Gen').mkdir(parents=True)
            plist = work / 'Gen/Info.plist'

            def run_stamp(patched, extra_programs=None):
                plist.write_bytes(plistlib.dumps({}))
                env = {k: v for k, v in os.environ.items() if not k.startswith('DM_')}
                env.update(DM=str(REPO / 'dm'), DM_DISPLAY_NAME='Ocarina', DM_PYTHON=sys.executable,
                           PATCHED=str(patched))
                setup = ''
                if extra_programs is not None:
                    env['PROGRAMS_TSV'] = '1'
                    joined = ' '.join(f'"{p}"' for p in extra_programs)
                    setup = f'XP=({joined})\n'
                res = subprocess.run(['/bin/bash', '-c', preamble + setup + mic_block + '\n'],
                                     cwd=work, env=env, capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                return plistlib.loads(plist.read_bytes())

            p_none = root / 'none'; p_none.mkdir()
            (p_none / 'main.patched.bin').write_bytes(elf64_mod('_ZN2nn5audio12ListAudioInsEPNS0_11AudioInInfoEi'))
            self.assertNotIn('NSMicrophoneUsageDescription', run_stamp(p_none))

            p_is = root / 'is'; p_is.mkdir()
            (p_is / 'main.patched.bin').write_bytes(elf64_mod(
                '_ZN2nn5audio15OpenInputStreamEPNS0_15InputStreamTypeEPvmRKNS0_15AudioDeviceNameERKNS0_12StreamFormatEi'))
            stamped = run_stamp(p_is)
            self.assertEqual(stamped['NSMicrophoneUsageDescription'], 'Ocarina uses the microphone for in-game audio input.')

            # Multi-program app: capability on sibling program stamps Info.plist.
            self.assertIn('NSMicrophoneUsageDescription', run_stamp(p_none, extra_programs=[p_none, p_is]))

            # ARM32: .tr.bin is ignored; .bin stamps Info.plist.
            p32 = root / 'arm32'; p32.mkdir()
            (p32 / 'main.tr.bin').write_bytes(elf32_mod('_ZN2nn5audio11OpenAudioInEPNS0_7AudioInEPKcRKNS0_16AudioInParameterE'))
            self.assertNotIn('NSMicrophoneUsageDescription', run_stamp(p32))
            (p32 / 'main.bin').write_bytes(elf32_mod('_ZN2nn5audio11OpenAudioInEPNS0_7AudioInEPKcRKNS0_16AudioInParameterE'))
            self.assertIn('NSMicrophoneUsageDescription', run_stamp(p32))


if __name__ == '__main__':
    unittest.main()
