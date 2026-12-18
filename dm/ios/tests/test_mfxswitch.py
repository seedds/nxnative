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
sys.path.insert(0, str(IOS.parent / 'tools'))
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
        env = patch.dict(os.environ, DM_MFXSWITCH='1', DM_MFXSWITCH_IOS_PROVIDER='', DM_MFXSWITCH_PROVIDER='')
        env.start()
        self.addCleanup(env.stop)
        (self.root / 'iOS').symlink_to('../Shared')
        self.gen = self.home / 'Gen'
        self.framework = self.sdk / 'MFXSwitchRuntime.framework'
        self.bundle = self.gen / 'sdk/MFXSwitchRuntime.framework/MFXSwitch.bundle'
        for path in ('MFXSwitchRuntime', 'Info.plist', 'Headers/MFXSwitchRuntime.h', 'Modules/module.modulemap',
                     'MFXSwitch.bundle/arbitrary/deep/data', 'MFXSwitch.bundle/Info.plist'):
            target = self.framework / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('test')
        self.manifest = dict(schemaVersion=2, id='test.local', name='Test', overrides=[],
                             ios=dict(runtimeABI=4, minimumOSVersion='26.0',
                                      overrides=['temporal-upscaling']))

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
        (root / 'iOS/MFXSwitchRuntime.framework/MFXSwitchRuntime').write_text(marker)
        return root

    def test_compatible_fallback(self):
        self.register(self.registry, 'alt.local', 'alternate')
        other = self.register(self.registry, 'other.local', 'other')
        (other / 'iOS/MFXSwitchRuntime.framework/Headers/MFXSwitchRuntime.h').unlink()
        self.assertTrue(self.prepare(ios=None))
        self.assertIn('linking alt.local', self.messages)
        self.assertEqual((self.gen / 'sdk/MFXSwitchRuntime.framework/MFXSwitchRuntime').read_text(), 'alternate')
        self.assertIn('"alt.local"', (self.gen / 'sdk/provider_id.h').read_text())
        self.assertEqual(os.readlink(self.registry / 'default'), 'providers/test.local')

    def test_explicit_root(self):
        os.environ['DM_MFXSWITCH_PROVIDER'] = str(self.home / 'missing')
        self.assertFalse(self.prepare())
        os.environ['DM_MFXSWITCH_PROVIDER'] = str(self.root)
        self.assertTrue(self.prepare())

    def test_platform_specific_registrations(self):
        other = self.register(self.registry, 'mac.local', 'host')
        (other / 'iOS').rename(other / 'macOS')
        (other / 'manifest.json').write_text(json.dumps(dict(
            schemaVersion=2, name='Host', id='mac.local', overrides=['temporal-upscaling'])))
        self.assertTrue(self.prepare())
        self.assertIn('linking test.local', self.messages)
        selected = mfxswitch.select('macOS', os.environ, self.registry)
        self.assertTrue(selected and selected.root == other)
        os.environ['DM_MFXSWITCH_PROVIDER'] = str(self.root)
        self.assertIsNone(mfxswitch.select('macOS', os.environ, self.registry))

    def test_named_provider(self):
        self.register(self.registry, 'alt.local', 'alternate')
        os.environ['DM_MFXSWITCH_IOS_PROVIDER'] = 'alt.local'
        self.assertTrue(self.prepare())
        self.assertIn('linking alt.local', self.messages)

    def test_override_requires_opt_in_and_registered_id(self):
        for key in ('../test.local', 'missing.local', str(self.root)):
            os.environ['DM_MFXSWITCH_IOS_PROVIDER'] = key
            self.assertFalse(self.prepare())
        os.environ.update(DM_MFXSWITCH='0', DM_MFXSWITCH_IOS_PROVIDER='test.local')
        self.assertFalse(self.prepare())
        self.assertFalse(self.messages)
        self.assertFalse(self.gen.exists())

    def test_snapshot(self):
        self.assertIn('-framework MFXSwitchRuntime', self.prepare())
        subprocess.run(['diff', '-qr', self.framework, self.bundle.parent], check=True)

    def test_missing_bundle(self):
        (self.framework / 'MFXSwitch.bundle/Info.plist').unlink()
        self.assertFalse(self.prepare())
        self.assertFalse(self.gen.exists())

    def test_shared_resources(self):
        (self.framework / 'MFXSwitch.bundle/alias').symlink_to('arbitrary')
        (self.framework / 'MFXSwitch.bundle/empty').mkdir()
        self.assertTrue(self.prepare())
        copied = self.bundle
        self.assertEqual((copied / 'alias/deep/data').read_text(), 'test')
        self.assertFalse((copied / 'alias').is_symlink())
        self.assertTrue((copied / 'empty').is_dir())

    def test_fail_closed(self):
        for changes in (dict(id='wrong.id'), dict(schemaVersion=True), dict(schemaVersion=1), dict(schemaVersion=3), dict(ios=None)):
            self.assertFalse(self.prepare(**changes))
        for prop, value in [('runtimeABI', 3), ('runtimeABI', 4.0), ('minimumOSVersion', '26.1'), ('overrides', [])]:
            self.assertFalse(self.prepare(ios=self.manifest['ios'] | {prop: value}))
        (self.framework / 'MFXSwitch.bundle/escape').symlink_to(self.home)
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
        (app / 'MFXSwitch').mkdir(parents=True)
        env = dict(os.environ, SRCROOT=str(self.home), TARGET_BUILD_DIR=str(self.home),
                   UNLOCALIZED_RESOURCES_FOLDER_PATH=app.name, DM_COPY_GAME_RESOURCES='NO')
        stage = ['bash', IOS / 'tools/stage_resources.sh']
        subprocess.run(stage, env=env, check=True)
        self.assertFalse((app / 'MFXSwitch').exists())
        self.assertEqual((app / 'MFXSwitch.bundle/arbitrary/deep/data').read_text(), 'test')
        shutil.rmtree(self.bundle)
        subprocess.run(stage, env=env, check=True)
        self.assertFalse((app / 'MFXSwitch.bundle').exists())

    @unittest.skipUnless(sys.platform == 'darwin', 'Mac host')
    def test_mac_host(self):
        # Exercise the build-time gate without requiring a provider or the SDK on CI.
        source = '#include "mfxswitch_mac.h"\nint main(void) { mfxswitch_load(); }'
        exe = self.home / 'renderer'
        cmd = ['clang', '-I', IOS.parent / 'gfx/nvn', '-x', 'objective-c', '-', '-o', exe]
        subprocess.run(cmd, input=source, check=True, text=True)
        self.assertEqual(subprocess.check_output([exe], stderr=subprocess.STDOUT), b'')
        (self.framework / 'Headers/MFXSwitchRuntime.h').write_text("""
            #include <stdio.h>
            void MFXSwitchInitialize(void) { puts("initialized"); }
        """)
        subprocess.run(cmd + ['-DDM_MFXSWITCH=1', '-F', self.sdk], input=source, check=True, text=True)
        output = subprocess.check_output([exe], env=dict(os.environ, DM_MFXSWITCH='0'))
        self.assertEqual(output.strip(), b'initialized')

    @unittest.skipUnless(sys.platform == 'darwin', 'Objective-C launcher')
    def test_adapter(self):
        (self.framework / 'Headers/MFXSwitchRuntime.h').write_text("""
            #define MFXSWITCH_MODEL_SYSTEM "system"
            typedef struct { const char *identifier, *name, *derivedFrom; } MFXSwitchModel;
            void MFXSwitchInitialize(void);
            uint32_t MFXSwitchGetModelCount(void);
            const MFXSwitchModel *MFXSwitchGetModel(uint32_t);
            bool MFXSwitchSelectModel(const char *);
        """)
        self.assertTrue(self.prepare())
        subprocess.run(['clang', '-fobjc-arc', '-DDM_MFX_IOS=1', '-I', self.gen / 'sdk',
                        '-F', self.gen / 'sdk', '-framework', 'Foundation',
                        IOS / 'tests/mfxswitch_adapter.m', '-o', self.gen / 'test'], check=True)
        subprocess.run([self.gen / 'test'], check=True)


if __name__ == '__main__':
    unittest.main()
