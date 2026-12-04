"""Compile and run the launcher's real settings model on macOS; no simulator or UI required."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/mac'))
sys.path.insert(0, str(REPO / 'dm/games'))
import pack_app
import settings


class SettingSymbolTests(unittest.TestCase):
    def test_every_setting_has_its_symbol(self):
        """The shared Switch-style rows (Symbols.rows in dm/ios/Sources/LauncherRow.swift) draw a symbol before every setting:
        every row of settings.tsv (Mac and iOS) has one, and the table names no variable the list lacks."""
        import re
        swift = (REPO / 'dm/ios/Sources/LauncherRow.swift').read_text()
        table = swift[swift.index('enum Symbols {'):]
        symbols = dict(re.findall(r'"(DM_[A-Z0-9_]+)": "([a-z0-9.]+)"', table[:table.index('\n}\n')]))
        rows = [line.split('\t') for line in (REPO / 'dm/games/settings.tsv').read_text().splitlines() if line and not line.startswith('#')]
        all_vars = {r[0] for r in rows}
        self.assertGreater(len(all_vars), 10)
        self.assertEqual(sorted(all_vars - set(symbols)), [], 'a setting in settings.tsv has no symbol in Symbols.rows')
        self.assertEqual(sorted(set(symbols) - all_vars), [], 'Symbols.rows names a variable no row of settings.tsv sets')


@unittest.skipUnless(sys.platform == 'darwin' and shutil.which('xcrun'), 'needs the macOS Swift toolchain')
class LauncherStorageTests(unittest.TestCase):
    def test_only_changed_choices_are_stored(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / 'patched').mkdir()
            (tmp / 'patched/main.fixups.tsv').write_text('# RENDER_SCALE\t1\n')   # the render-scale row, a range
            with patch.dict(os.environ, {'GFXAPI': 'nvn'}), patch.object(settings.nacp, 'languages', return_value=['en-US', 'ja']):
                (tmp / 'launcher.json').write_text(json.dumps(settings.build('01007EF00011E000', tmp / 'patched', tmp / 'control.nacp')))
                with patch.dict(os.environ, {'SETTINGS_PLATFORM': 'mac'}):   # the Mac window's list: Display mode, the render scale's base size
                    (tmp / 'launcher_mac.json').write_text(json.dumps(settings.build('01007EF00011E000', tmp / 'patched', tmp / 'control.nacp')))
            exe = tmp / 'launcher_storage_check'
            sync, sync_apple, lan, users, km, pads = tmp / 'save_sync.o', tmp / 'save_sync_apple.o', tmp / 'lan_discovery.o', tmp / 'hle_account_users.o', tmp / 'keymap_bridge.o', tmp / 'pad_bridge.o'
            # the window's cloud-save check calls the host's save_sync_report_user (save_sync.o + save_sync_apple.o), LAN play dm_lan_* (lan_discovery.o), local accounts dm_account_*
            # (hle_account_users.o), its keyboard map keymap_bridge.c's
            # dm_km_* and the controllers pad_bridge.m's, which the app links the same way (dm/mac/pack_app.py)
            for obj, src in ((sync, REPO / 'dm/host/save_sync.c'), (sync_apple, REPO / 'dm/host/save_sync_apple.m'), (lan, REPO / 'dm/host/lan_discovery.m'), (users, REPO / 'dm/host/hle_account_users.c'),
                             (km, REPO / 'dm/mac/keymap_bridge.c'), (pads, REPO / 'dm/mac/pad_bridge.m')):
                extra = ['-fobjc-arc'] if src.suffix == '.m' else []
                compile_result = subprocess.run(['xcrun', '-sdk', 'macosx', 'clang', *extra, '-I', str(REPO / 'dm/host'), '-c', '-o', str(obj), str(src)], capture_output=True, text=True, timeout=300)
                self.assertEqual(compile_result.returncode, 0, compile_result.stdout + compile_result.stderr)
            compile_result = subprocess.run(['xcrun', '-sdk', 'macosx', 'swiftc', '-swift-version', '5', '-parse-as-library', '-module-cache-path', str(tmp / 'module-cache'),
                            '-o', str(exe), *map(str, pack_app.swift_sources()),
                            str(Path(__file__).with_name('launcher_layout_check.swift')), str(Path(__file__).with_name('launcher_storage_check.swift')), str(sync), str(sync_apple), str(lan), str(users), str(km), str(pads),
                            '-framework', 'Foundation', '-framework', 'Network', '-framework', 'GameController', '-framework', 'IOKit'],
                            capture_output=True, text=True, timeout=300)
            self.assertEqual(compile_result.returncode, 0, compile_result.stdout + compile_result.stderr)
            r = subprocess.run([str(exe), str(tmp / 'launcher.json'), str(tmp / 'launcher_mac.json')], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn('launcher storage: 0 failed', r.stdout)
            self.assertNotIn('launcher: save sync:', r.stderr)


if __name__ == '__main__':
    unittest.main()
