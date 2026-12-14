"""Registry and packaging tests. Only the optional ABI test needs an installed SDK."""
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
        self.machine = self.home / 'machine'
        env = patch.dict(os.environ, DM_MFXSWITCH='1', DM_MFXSWITCH_IOS_PROVIDER='')
        env.start()
        self.addCleanup(env.stop)
        (self.root / 'iOS').symlink_to('../Shared')
        for path in ('lib/libMFXSwitch.a', 'include/mfxswitch.h', 'include/internal/extra.h',
                     'Resources/arbitrary/deep/data', 'Resources/other'):
            target = self.sdk / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('test')
        self.manifest = dict(schemaVersion=1, id='test.local', name='Test', overrides=[],
                             ios=dict(api='mfxswitch-v1', minimumOSVersion='26.0',
                                      overrides=['temporal-upscaling']))
        self.gen = self.home / 'Gen'

    def prepare(self, **changes):
        (self.root / 'manifest.json').write_text(json.dumps(self.manifest | changes))
        with contextlib.redirect_stdout(io.StringIO()) as config, contextlib.redirect_stderr(io.StringIO()) as messages:
            mfxswitch.prepare(self.registry, self.machine, self.gen)
        self.messages = messages.getvalue()
        return config.getvalue()

    def register(self, registry, key, marker):
        root = registry / 'providers' / key
        root.mkdir(parents=True)
        (root / 'manifest.json').write_text(json.dumps(self.manifest | dict(id=key)))
        shutil.copytree(self.sdk, root / 'iOS')
        (root / 'iOS/lib/libMFXSwitch.a').write_text(marker)
        return root

    def test_offer_and_select(self):
        self.register(self.machine, 'alt.local', 'machine')
        other = self.register(self.registry, 'other.local', 'other')
        (other / 'iOS/include/mfxswitch.h').unlink()
        self.assertFalse(self.prepare(ios=None))
        self.assertIn('DM_MFXSWITCH_IOS_PROVIDER=alt.local', self.messages)
        self.assertNotIn('other.local', self.messages)
        self.assertFalse(self.gen.exists())
        os.environ['DM_MFXSWITCH_IOS_PROVIDER'] = 'alt.local'
        self.assertTrue(self.prepare(ios=None))
        self.assertEqual((self.gen / 'sdk/libMFXSwitch.a').read_text(), 'machine')
        self.assertIn('"alt.local"', (self.gen / 'sdk/provider_id.h').read_text())
        self.assertEqual(os.readlink(self.registry / 'default'), 'providers/test.local')

    def test_shadowed_alternative(self):
        self.register(self.machine, 'alt.local', 'machine')
        entry = self.registry / 'providers/alt.local'
        entry.symlink_to('missing')
        self.assertFalse(self.prepare(ios=None))
        self.assertNotIn('alt.local', self.messages)
        os.environ['DM_MFXSWITCH_IOS_PROVIDER'] = 'alt.local'
        self.assertFalse(self.prepare())
        entry.unlink()
        self.register(self.registry, 'alt.local', 'user')
        self.assertTrue(self.prepare())
        self.assertEqual((self.gen / 'sdk/libMFXSwitch.a').read_text(), 'user')

    def test_override_requires_opt_in_and_registered_id(self):
        for key in ('../test.local', 'missing.local', str(self.root)):
            os.environ['DM_MFXSWITCH_IOS_PROVIDER'] = key
            self.assertFalse(self.prepare())
        os.environ.update(DM_MFXSWITCH='0', DM_MFXSWITCH_IOS_PROVIDER='test.local')
        self.assertFalse(self.prepare())
        self.assertFalse(self.messages)
        self.assertFalse(self.gen.exists())

    def test_snapshot(self):
        self.assertIn('libMFXSwitch.a', self.prepare())
        self.assertTrue((self.gen / 'sdk/include/internal/extra.h').is_file())
        self.assertEqual({p.relative_to(self.gen / 'dm/MFXSwitch').as_posix()
                          for p in (self.gen / 'dm').rglob('*') if p.is_file()},
                         {'arbitrary/deep/data', 'other'})

    def test_shared_resources(self):
        (self.sdk / 'Resources/alias').symlink_to('arbitrary')
        (self.sdk / 'Resources/empty').mkdir()
        self.assertTrue(self.prepare())
        copied = self.gen / 'dm/MFXSwitch'
        self.assertEqual((copied / 'alias/deep/data').read_text(), 'test')
        self.assertFalse((copied / 'alias').is_symlink())
        self.assertTrue((copied / 'empty').is_dir())

    def test_fail_closed(self):
        for changes in (dict(id='wrong.id'), dict(schemaVersion=True), dict(schemaVersion=2), dict(ios=None)):
            self.assertFalse(self.prepare(**changes))
        for prop, value in [('api', 'unknown'), ('minimumOSVersion', '26.1'), ('overrides', [])]:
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

    def test_machine_only_when_absent(self):
        self.registry.rename(self.machine)
        self.registry.mkdir()
        user_default = self.registry / 'default'
        user_default.symlink_to('providers/missing.local')
        self.assertFalse(self.prepare())
        user_default.unlink()
        user_default.write_text('invalid')
        self.assertFalse(self.prepare())
        user_default.unlink()
        self.assertTrue(self.prepare())

    @unittest.skipUnless(sys.platform == 'darwin', 'Mac loader')
    def test_mac_loader(self):
        exe = self.home / 'renderer'
        lib = self.root.parents[1] / 'Frameworks/libMFXSwitch.dylib'
        lib.parent.mkdir()
        (self.root / 'lib').mkdir()
        (self.root / 'lib/libMFXSwitch.dylib').symlink_to('../../../Frameworks/libMFXSwitch.dylib')
        disabled = self.home / 'disabled'
        for target, flags in ((exe, ['-DDM_MFXSWITCH=1']), (disabled, [])):
            subprocess.run(['clang', '-fobjc-arc', '-framework', 'Foundation', '-I', IOS.parent / 'gfx/nvn',
                            *flags, '-x', 'objective-c', '-', '-o', target], check=True, text=True,
                           input='#include "mfxswitch_mac.h"\nint main(void) { @autoreleasepool { mfxswitch_load(); } }')
        subprocess.run(['clang', '-dynamiclib', '-x', 'c', '-', '-o', lib], input=b'int test;', check=True)

        def loaded(target=exe, flag="0"):
            env = dict(os.environ, CFFIXED_USER_HOME=str(self.home), HOME=str(self.home), DM_MFXSWITCH=flag)
            return b'MFXSwitch: loaded test.local' in subprocess.run([target], env=env, capture_output=True, check=True).stderr

        path = self.root / 'manifest.json'
        for changes in ({}, {'schemaVersion': True}, {'id': 'other.id'}, {'overrides': ['frame-generation']}):
            path.write_text(json.dumps(self.manifest | {'overrides': ['temporal-upscaling']} | changes))
            self.assertEqual(loaded(), not changes)
        path.write_text(json.dumps(self.manifest | {'overrides': ['temporal-upscaling']}))
        self.assertTrue(loaded(flag="0"))
        self.assertFalse(loaded(disabled, flag="1"))
        lib.rename(self.home / 'outside')
        lib.symlink_to(self.home / 'outside')
        self.assertFalse(loaded())
        path.write_text('[]')
        self.assertFalse(loaded())


class AdapterTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get('DM_MFXSWITCH') == '1', 'requires installed SDK headers')
    def test_adapter(self):
        with tempfile.TemporaryDirectory() as tmp:
            gen = Path(tmp)
            mfxswitch.prepare(Path.home() / 'Library/Application Support/MFXSwitch', Path('/Library/Application Support/MFXSwitch'), gen)
            if not (gen / 'sdk').exists():
                self.skipTest('no compatible SDK')
            nvn = IOS.parent / 'gfx/nvn'
            subprocess.run(['clang', '-fobjc-arc', '-mmacosx-version-min=26', '-I', gen / 'sdk', '-I', gen / 'sdk/include',
                            '-I', nvn, '-I', nvn / 'include', '-framework', 'Foundation', '-framework', 'MetalFX',
                            '-framework', 'Metal', IOS / 'tests/mfxswitch_adapter.m', '-o', gen / 'test'], check=True)
            subprocess.run([gen / 'test'], check=True)


if __name__ == '__main__':
    unittest.main()
