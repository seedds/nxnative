"""ini_defaults: guarded integer defaults for = and whitespace-delimited INI files, with optional section scope."""
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/tools'))
import ini_defaults


class IniDefaultsTest(unittest.TestCase):
    def test_equals_setting_and_idempotency(self):
        raw = b'[Display]\r\nRefreshRate_Switch = 30 ; stock\r\nPresentationInterval_Switch=2\r\n'
        rules = [('Config/BGE.ini',), ('RefreshRate_Switch', '30', '60'), ('PresentationInterval_Switch', '2', '1')]
        out = ini_defaults.apply(raw, rules)
        self.assertEqual(out, b'[Display]\r\nRefreshRate_Switch = 60 ; stock\r\nPresentationInterval_Switch=1\r\n')
        self.assertEqual(ini_defaults.apply(out, rules), out)

    def test_section_scoped_tab_delimited_boot_config(self):
        raw = (
            b'FPS\t30\r\n'
            b'SoundCore\t150\r\n'
            b'\r\n'
            b'[WINDOWS]\r\n'
            b'FPS\t60\r\n'
            b'\r\n'
            b'[SWITCH]\r\n'
            b'SoundCore\t100\r\n'
        )
        rules = [('resource/common/boot_config.ini',), ('[] FPS', '30', '60')]
        out = ini_defaults.apply(raw, rules)
        self.assertIn(b'FPS\t60\r\nSoundCore\t150\r\n', out)
        self.assertIn(b'[WINDOWS]\r\nFPS\t60\r\n', out)
        self.assertEqual(ini_defaults.apply(out, rules), out)

    def test_named_section_scope(self):
        raw = b'FPS\t30\r\n[SWITCH]\r\nFPS\t30\r\n[WINDOWS]\r\nFPS\t60\r\n'
        rules = [('boot_config.ini',), ('[SWITCH] FPS', '30', '60')]
        out = ini_defaults.apply(raw, rules)
        self.assertEqual(out, b'FPS\t30\r\n[SWITCH]\r\nFPS\t60\r\n[WINDOWS]\r\nFPS\t60\r\n')

    def test_rejects_ambiguous_or_unexpected_values(self):
        dup = b'FPS\t30\r\n[WINDOWS]\r\nFPS\t60\r\n'
        with self.assertRaises(ValueError):
            ini_defaults.apply(dup, [('boot_config.ini',), ('FPS', '30', '60')])
        with self.assertRaises(ValueError):
            ini_defaults.apply(b'FPS\t45\r\n', [('boot_config.ini',), ('[] FPS', '30', '60')])
        with self.assertRaises(ValueError):
            ini_defaults.apply(b'[WINDOWS]\r\nFPS\t30\r\n', [('boot_config.ini',), ('[] FPS', '30', '60')])


if __name__ == '__main__':
    unittest.main()
