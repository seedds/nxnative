"""Run the iOS startup's environment selection with synthetic app resources."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]


@unittest.skipUnless(sys.platform == 'darwin', 'Foundation required')
class VariantStartup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        root = Path(scratch.name)
        source = (REPO / 'dm/ios/Sources/main.m').read_text()
        switches = source[source.index('static bool boot_switches'):source.index('static NSString *program_env(void);')]
        fixture = root / 'boot.m'
        fixture.write_text(
            '#import <Foundation/Foundation.h>\n#define DM_PLAYER_BUILD 1\n'
            'extern char **environ;\nstatic char g_boot_message[640];\n'
            'static bool dm_player_diagnostic_key(const char *key) { return !strcmp(key, "DM_TEST_DIAGNOSTIC"); }\n'
            + switches + '\n'
            'int main(int argc, char **argv) { @autoreleasepool {\n'
            '  if (!boot_switches(@(argv[1]), @(argv[2]))) return 1;\n'
            '  for (int i = 3; i < argc; ++i) printf("%s=%s\\n", argv[i], getenv(argv[i]) ?: "");\n'
            '  return 0;\n'
            '}}\n'
        )
        cls.exe = root / 'boot'
        subprocess.run(['clang', '-fobjc-arc', '-Wall', '-Werror', str(fixture),
                        '-framework', 'Foundation', '-o', str(cls.exe)], check=True)

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.doc = Path(scratch.name) / 'Documents'
        self.app = Path(scratch.name) / 'app'
        self.doc.mkdir()
        (self.app / 'dm').mkdir(parents=True)
        self.variant = self.app / 'dm/variant'
        (self.app / 'dm/launcher.json').write_text('{"settings":[{"env":"DM_FPS_TARGET"}]}')
        (self.app / 'dm/env.txt').write_text('DM_TEST_OPTION=bundle\nDM_OTHER=bundle\n')
        (self.doc / 'env.txt').write_text('DM_TEST_OPTION=documents\nDM_TEST_DIAGNOSTIC=ignored\n')

    def boot(self, **values):
        env = {key: value for key, value in os.environ.items() if not key.startswith('DM_')}
        env.update(values)
        keys = ('DM_FPS_TARGET', 'DM_TEST_OPTION', 'DM_OTHER', 'DM_TEST_DIAGNOSTIC',
                'DM_ROMFS_OVERLAY', 'DM_ENV_FILE_KEYS')
        return subprocess.run([str(self.exe), str(self.doc), str(self.app), *keys],
                              text=True, capture_output=True, env=env)

    def test_stock_precedence(self):
        result = self.boot(DM_OTHER='launch')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            'DM_FPS_TARGET=', 'DM_TEST_OPTION=documents', 'DM_OTHER=launch',
            'DM_TEST_DIAGNOSTIC=', 'DM_ROMFS_OVERLAY=', 'DM_ENV_FILE_KEYS=DM_TEST_OPTION',
        ])

    def test_variant_locks_settings_and_puts_its_data_first(self):
        (self.variant / 'romfs').mkdir(parents=True)
        (self.variant / 'env.txt').write_text('DM_FPS_TARGET=0\nDM_TEST_DIAGNOSTIC=required\n')
        result = self.boot(DM_FPS_TARGET='30', DM_ROMFS_OVERLAY='/other-mod')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            'DM_FPS_TARGET=0', 'DM_TEST_OPTION=documents', 'DM_OTHER=bundle',
            'DM_TEST_DIAGNOSTIC=required', f'DM_ROMFS_OVERLAY={self.variant / "romfs"}:/other-mod',
            'DM_ENV_FILE_KEYS=DM_FPS_TARGET DM_TEST_DIAGNOSTIC DM_TEST_OPTION DM_OTHER',
        ])

    def test_missing_overlay_stops_startup(self):
        self.variant.mkdir()
        (self.variant / 'env.txt').write_text('DM_FPS_TARGET=0\n')
        result = self.boot()
        self.assertEqual(result.returncode, 1)
        self.assertIn('missing its settings or game data', result.stderr)

    def test_packed_mods_follow_the_variant_and_a_set_overlay(self):
        (self.variant / 'romfs').mkdir(parents=True)
        (self.variant / 'env.txt').write_text('DM_FPS_TARGET=0\n')
        for name in ('001', '000'): (self.app / 'mods' / name).mkdir(parents=True)
        (self.app / 'mods/.DS_Store').write_text('')
        result = self.boot(DM_ROMFS_OVERLAY='/other-mod')
        self.assertEqual(result.returncode, 0, result.stderr)
        mods = self.app / 'mods'
        self.assertIn(f'DM_ROMFS_OVERLAY={self.variant / "romfs"}:/other-mod:{mods / "000"}:{mods / "001"}', result.stdout.splitlines())

    def test_packed_mods_alone(self):
        (self.app / 'mods/000').mkdir(parents=True)
        result = self.boot()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f'DM_ROMFS_OVERLAY={self.app / "mods/000"}', result.stdout.splitlines())

    def test_dedicated_ios_launcher_keys_and_pad_map(self):
        (self.doc / 'env.txt').write_text(
            'DM_USER=2\nDM_LAN_PEERS=10.0.0.2\nDM_SAVE_SYNC=/tmp/sync\nDM_PAD_MAP=A=B\n'
        )
        env = {key: value for key, value in os.environ.items() if not key.startswith('DM_')}
        keys = ('DM_USER', 'DM_LAN_PEERS', 'DM_SAVE_SYNC', 'DM_PAD_MAP')
        result = subprocess.run([str(self.exe), str(self.doc), str(self.app), *keys],
                                text=True, capture_output=True, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            'DM_USER=', 'DM_LAN_PEERS=', 'DM_SAVE_SYNC=', 'DM_PAD_MAP=A=B',
        ])
