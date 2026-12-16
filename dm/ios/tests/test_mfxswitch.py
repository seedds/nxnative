"""Registry and packaging tests. Runtime selection uses a test catalog."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

IOS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(IOS / 'tools'))
import mfxswitch


class RegistryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.registry = self.home / 'Library/Application Support/MFXSwitch'
        self.root = self.home / 'Test App.app/Contents/Resources/Provider'
        self.root.mkdir(parents=True)
        (self.registry / 'providers').mkdir(parents=True)
        (self.registry / 'providers/test.local').symlink_to(self.root)
        (self.registry / 'default').symlink_to('providers/test.local')
        self.sdk = self.root.parent / 'Shared'
        env = patch.dict(os.environ, DM_MFXSWITCH='1', DM_MFXSWITCH_IOS_PROVIDER='')
        env.start()
        self.addCleanup(env.stop)
        (self.root / 'iOS').symlink_to('../Shared')
        for path in ('lib/libMFXSwitchRuntime.a', 'include/MFXSwitchRuntime.h', 'include/internal/extra.h',
                     'Resources/arbitrary/deep/data', 'Resources/other'):
            target = self.sdk / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('test')
        self.manifest = dict(schemaVersion=2, id='test.local', name='Test', overrides=[],
                             ios=dict(runtimeABI=4, minimumOSVersion='26.0',
                                      overrides=['temporal-upscaling']))
        self.gen = self.home / 'Gen'

    def prepare(self, **changes):
        (self.root / 'manifest.json').write_text(json.dumps(self.manifest | changes))
        with contextlib.redirect_stdout(io.StringIO()) as config, contextlib.redirect_stderr(io.StringIO()) as messages:
            mfxswitch.prepare(self.registry, self.gen)
        self.messages = messages.getvalue()
        return config.getvalue()

    def register(self, registry, key, marker):
        root = registry / 'providers' / key
        root.mkdir(parents=True)
        (root / 'manifest.json').write_text(json.dumps(self.manifest | dict(id=key)))
        shutil.copytree(self.sdk, root / 'iOS')
        (root / 'iOS/lib/libMFXSwitchRuntime.a').write_text(marker)
        return root

    def test_offer_and_select(self):
        self.register(self.registry, 'alt.local', 'alternate')
        other = self.register(self.registry, 'other.local', 'other')
        (other / 'iOS/include/MFXSwitchRuntime.h').unlink()
        self.assertFalse(self.prepare(ios=None))
        self.assertIn('DM_MFXSWITCH_IOS_PROVIDER=alt.local', self.messages)
        self.assertNotIn('other.local', self.messages)
        self.assertFalse(self.gen.exists())
        os.environ['DM_MFXSWITCH_IOS_PROVIDER'] = 'alt.local'
        self.assertTrue(self.prepare(ios=None))
        self.assertEqual((self.gen / 'sdk/libMFXSwitchRuntime.a').read_text(), 'alternate')
        self.assertIn('"alt.local"', (self.gen / 'sdk/provider_id.h').read_text())
        self.assertEqual(os.readlink(self.registry / 'default'), 'providers/test.local')

    def test_override_requires_opt_in_and_registered_id(self):
        for key in ('../test.local', 'missing.local', str(self.root)):
            os.environ['DM_MFXSWITCH_IOS_PROVIDER'] = key
            self.assertFalse(self.prepare())
        os.environ.update(DM_MFXSWITCH='0', DM_MFXSWITCH_IOS_PROVIDER='test.local')
        self.assertFalse(self.prepare())
        self.assertFalse(self.messages)
        self.assertFalse(self.gen.exists())

    def test_snapshot(self):
        self.assertIn('libMFXSwitchRuntime.a', self.prepare())
        self.assertTrue((self.gen / 'sdk/include/internal/extra.h').is_file())
        self.assertEqual({p.relative_to(self.gen / 'MFXSwitch').as_posix()
                          for p in (self.gen / 'MFXSwitch').rglob('*') if p.is_file()},
                         {'arbitrary/deep/data', 'other'})

    def test_shared_resources(self):
        (self.sdk / 'Resources/alias').symlink_to('arbitrary')
        (self.sdk / 'Resources/empty').mkdir()
        self.assertTrue(self.prepare())
        copied = self.gen / 'MFXSwitch'
        self.assertEqual((copied / 'alias/deep/data').read_text(), 'test')
        self.assertFalse((copied / 'alias').is_symlink())
        self.assertTrue((copied / 'empty').is_dir())

    def test_fail_closed(self):
        for changes in (dict(id='wrong.id'), dict(schemaVersion=True), dict(schemaVersion=1), dict(schemaVersion=3), dict(ios=None)):
            self.assertFalse(self.prepare(**changes))
        for prop, value in [('runtimeABI', 3), ('runtimeABI', 4.0), ('minimumOSVersion', '26.1'), ('overrides', [])]:
            self.assertFalse(self.prepare(ios=self.manifest['ios'] | {prop: value}))
        (self.sdk / 'Resources/escape').symlink_to(self.home)
        self.assertFalse(self.prepare())
        (self.registry / 'default').unlink()
        self.assertFalse(self.prepare())
        self.assertFalse(self.gen.exists())

    def test_opt_in(self):
        for value in ('', '0', 'yes', '01', str(self.root)):
            os.environ['DM_MFXSWITCH'] = value
            self.assertFalse(self.prepare())
        self.assertFalse(self.gen.exists())

    def test_reject_legacy_api(self):
        self.assertFalse(self.prepare(ios=dict(api='mfxswitch-v1', minimumOSVersion='26.0',
                                               overrides=['temporal-upscaling'])))

    @unittest.skipUnless(sys.platform == 'darwin', 'Xcode resource phase')
    def test_ipa_resources(self):
        self.assertTrue(self.prepare())
        app = self.home / 'Test.app'
        app.mkdir()
        env = dict(os.environ, SRCROOT=str(self.home), TARGET_BUILD_DIR=str(self.home),
                   UNLOCALIZED_RESOURCES_FOLDER_PATH=app.name, DM_COPY_GAME_RESOURCES='NO')
        stage = ['bash', IOS / 'tools/stage_resources.sh']
        subprocess.run(stage, env=env, check=True)
        self.assertEqual((app / 'MFXSwitch/arbitrary/deep/data').read_text(), 'test')
        shutil.rmtree(self.gen / 'MFXSwitch')
        subprocess.run(stage, env=env, check=True)
        self.assertFalse((app / 'MFXSwitch').exists())

    @unittest.skipUnless(sys.platform == 'darwin', 'Mac host')
    def test_mac_host(self):
        # Exercise the build-time gate without requiring a provider or the SDK on CI.
        source = '#include "mfxswitch_mac.h"\nint main(void) { mfxswitch_load(); }'
        exe = self.home / 'renderer'
        cmd = ['clang', '-I', IOS.parent / 'gfx/nvn', '-x', 'objective-c', '-', '-o', exe]
        subprocess.run(cmd, input=source, check=True, text=True)
        self.assertEqual(subprocess.check_output([exe], stderr=subprocess.STDOUT), b'')
        (self.home / 'MFXSwitchRuntime.h').write_text("""
            enum { MFXSwitchSourceProvider = 2 };
            static int initialized;
            void MFXSwitchInitialize(void) { ++initialized; }
            unsigned MFXSwitchGetModelCountEx(int source) {
                return initialized == 1 && source == MFXSwitchSourceProvider ? 4 : 0;
            }
        """)
        subprocess.run(cmd + ['-DDM_MFXSWITCH=1', '-I', self.home], input=source, check=True, text=True)
        output = subprocess.check_output([exe], env=dict(os.environ, DM_MFXSWITCH='0'), stderr=subprocess.STDOUT)
        self.assertIn(b'MFXSwitch: 4 provider models', output)


    @unittest.skipUnless(sys.platform == 'darwin', 'Objective-C launcher')
    def test_adapter(self):
        self.assertTrue(self.prepare())
        subprocess.run(['clang', '-fobjc-arc', '-DDM_MFX_IOS=1', '-I', self.gen / 'sdk',
                        '-I', IOS.parent / 'third_party/mfxswitch/include', '-framework', 'Foundation',
                        IOS / 'tests/mfxswitch_adapter.m', '-o', self.gen / 'test'], check=True)
        subprocess.run([self.gen / 'test'], check=True)


if __name__ == '__main__':
    unittest.main()
