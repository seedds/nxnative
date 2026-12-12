"""Build and run the Mac settings window's controller test check (controller_test_check.swift): synthetic keys, mouse movement and controller states through the real
mapping (input_map.h via keymap_bridge.c, the game's mouse look) and the real drawing, read back as values and pixels. macOS only; no window, keyboard or controller needed."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/mac'))
import pack_app


@unittest.skipUnless(sys.platform == 'darwin' and shutil.which('xcrun'), 'needs the macOS Swift toolchain')
class ControllerTestCheck(unittest.TestCase):
    def test_inputs_reach_the_drawing_as_the_game_gets_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            objs = []
            for src in (u for u in pack_app.launcher_sources() if u.suffix in ('.c', '.m') and u.name != 'launcher.c'):   # what the settings window's sources call, as the app links them (not launcher.c's main)
                obj = tmp / (src.stem + '.o'); objs.append(obj)
                r = subprocess.run(['xcrun', '-sdk', 'macosx', 'clang', *(['-fobjc-arc'] if src.suffix == '.m' else []), '-I', str(REPO / 'dm/host'), '-c', '-o', str(obj), str(src)],
                                   capture_output=True, text=True, timeout=300)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            exe = tmp / 'controller_test_check'
            r = subprocess.run(['xcrun', '-sdk', 'macosx', 'swiftc', '-swift-version', '5', '-parse-as-library', '-module-cache-path', str(tmp / 'module-cache'), '-o', str(exe),
                                *map(str, pack_app.swift_sources()), str(Path(__file__).with_name('controller_test_check.swift')), *map(str, objs),
                                '-framework', 'Foundation', '-framework', 'Network', '-framework', 'GameController', '-framework', 'IOKit'], capture_output=True, text=True, timeout=300)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn('controller test: ', r.stdout)
            self.assertIn(' 0 failed', r.stdout)


if __name__ == '__main__':
    unittest.main()
