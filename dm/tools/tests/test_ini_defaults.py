#!/usr/bin/env python3
# dm/tools/ini_defaults.py: guarded integer defaults in a loose INI file, on text written here. What the packager
# depends on: one uniquely named setting per rule, a value it recognises, the rest of the line (a comment, the
# spacing) left alone, and a second run over its own output changing nothing.
import importlib.util
from pathlib import Path
import unittest

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('ini_defaults', REPO / 'dm/tools/ini_defaults.py')
assert spec and spec.loader   # a path that exists: narrows the Optional for the type checker
ini_defaults = importlib.util.module_from_spec(spec); spec.loader.exec_module(ini_defaults)


def applied(data, settings):
    """ini_defaults.apply over rules that name this INI file first (its own usage): the file's new text"""
    return ini_defaults.apply(data, [('Game.ini',), *settings]).decode()


class Apply(unittest.TestCase):
    def test_sets_the_value_and_keeps_the_rest_of_the_line(self):
        self.assertEqual(applied(b'resolution = 720p\n[Quality]\nVsync=1 ; off on the Switch\n', [('Vsync', '1', '0')]),
                         'resolution = 720p\n[Quality]\nVsync=0 ; off on the Switch\n')
        self.assertEqual(applied(b'\tFrameRate  =  30\t\n', [('FrameRate', '30', '60')]), '\tFrameRate  =  60\t\n')

    def test_a_second_run_over_its_own_output_changes_nothing(self):
        once = applied(b'Vsync=1\n', [('Vsync', '1', '0')])
        self.assertEqual(applied(once.encode(), [('Vsync', '1', '0')]), once)   # the guard takes either value

    def test_rules_do_not_collide_and_their_order_does_not_matter(self):
        settings = [('Vsync', '1', '0'), ('FrameRate', '30', '60'), ('Quality', '2', '1')]
        data = b'[a]\nQuality=2\n[b]\nVsync=1\nFrameRate=30 ; a rule per setting, applied back to front\n'
        want = '[a]\nQuality=1\n[b]\nVsync=0\nFrameRate=60 ; a rule per setting, applied back to front\n'
        self.assertEqual(applied(data, settings), want)
        self.assertEqual(applied(data, list(reversed(settings))), want)

    def test_a_name_only_matches_itself(self):
        got = applied(b'resolution=1080\nres=720\n', [('res', '720', '60')])
        self.assertEqual(got, 'resolution=1080\nres=60\n')   # `^` plus the `=` ends the name: a longer setting is not a match


class Guards(unittest.TestCase):
    def test_a_setting_the_file_does_not_have_exactly_once_is_an_error(self):
        for data, name in ((b'Vsync=1\nVsync=0\n', 'Vsync'), (b'vsync=1\n', 'Vsync'), (b'[Quality]\n', 'Vsync')):
            self.assertRaises(ValueError, applied, data, [(name, '1', '0')])

    def test_a_value_it_does_not_understand_is_an_error(self):
        for value in (b'auto', b'1x', b'0x1', b'', b'"1"'):
            self.assertRaises(ValueError, applied, b'Vsync=' + value + b'\n', [('Vsync', '1', '0')])

    def test_duplicate_and_unusable_rules_are_errors(self):
        for settings in ([('Vsync', '1', '0'), ('Vsync', '1', '0')], [('Vsync', 'one', '0')], [('Vsync', '1', 'zero')], [('', '1', '0')]):
            self.assertRaises(ValueError, applied, b'Vsync=1\n', settings)

    def test_the_ini_path_stays_inside_the_package(self):
        self.assertEqual(ini_defaults.config_path([('System/Game.ini',), ('Vsync', '1', '0')]), 'System/Game.ini')
        for name in ('/Game.ini', '../Game.ini', 'sounds/../Game.ini'):
            with self.assertRaises(ValueError, msg=name):
                ini_defaults.config_path([(name,), ('Vsync', '1', '0')])
        self.assertEqual(ini_defaults.config_path([('./Game.ini',), ('Vsync', '1', '0')]), 'Game.ini')   # a leading ./ is dropped, not an escape
        self.assertRaises(ValueError, ini_defaults.config_path, [('Game.ini',)])   # a path with no rules to apply


if __name__ == '__main__':
    unittest.main()
