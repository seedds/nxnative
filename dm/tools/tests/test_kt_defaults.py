#!/usr/bin/env python3
# dm/tools/kt_defaults.py: the VSyncMode default in KT Engine's Switch device table, on a settings file written
# here. What the packager depends on: the value changes in the Switch device of the Engine.Device table and
# nowhere else, and a file whose shape the tool does not recognise is an error rather than a silent miss.
import importlib.util
from pathlib import Path
import unittest

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('kt_defaults', REPO / 'dm/tools/kt_defaults.py')
assert spec and spec.loader   # a path that exists: narrows the Optional for the type checker
kt = importlib.util.module_from_spec(spec); spec.loader.exec_module(kt)

CFG = (b'System = { VSyncMode = "E_VSYNCMODE_30FPS" }\n'      # a value of the same shape outside the device table
       b'Engine.Device = \n{\n'
       b'\tSwitch = \n\t{\n\t\tVSyncMode = "E_VSYNCMODE_30FPS"\n\t\tThreadHint = "1"\n\t}\n'
       b'\tPS5 = \n\t{\n\t\tVSyncMode = "E_VSYNCMODE_30FPS"\n\t}\n'
       b'}\n')
SETTINGS = [('VSyncMode', 'E_VSYNCMODE_60FPS')]


class Apply(unittest.TestCase):
    def test_the_switch_device_is_the_one_that_changes(self):
        self.assertEqual(kt.apply(CFG, SETTINGS),
                         b'System = { VSyncMode = "E_VSYNCMODE_30FPS" }\n'
                         b'Engine.Device = \n{\n'
                         b'\tSwitch = \n\t{\n\t\tVSyncMode = "E_VSYNCMODE_60FPS"\n\t\tThreadHint = "1"\n\t}\n'
                         b'\tPS5 = \n\t{\n\t\tVSyncMode = "E_VSYNCMODE_30FPS"\n\t}\n'
                         b'}\n')   # the other device's copy, and the value outside the table, stay as they were

    def test_a_file_already_at_the_value_comes_back_unchanged(self):
        once = kt.apply(CFG, SETTINGS)
        self.assertEqual(kt.apply(once, SETTINGS), once)
        self.assertEqual(kt.apply(CFG, [('VSyncMode', 'E_VSYNCMODE_30FPS')]), CFG)

    def test_either_native_mode_is_accepted(self):
        self.assertIn(b'E_VSYNCMODE_30FPS', kt.apply(kt.apply(CFG, SETTINGS), [('VSyncMode', 'E_VSYNCMODE_30FPS')]))


class Guards(unittest.TestCase):
    def apply(self, data, settings=SETTINGS):
        return kt.apply(data, settings)

    def test_the_table_and_the_device_have_to_be_there_once(self):
        for data in (b'System = { VSyncMode = "E_VSYNCMODE_30FPS" }\n',      # no Engine.Device table at all
                     CFG + b'Engine.Device = \n{\n\tSwitch = \n\t{\n\t\tVSyncMode = "E_VSYNCMODE_30FPS"\n\t}\n}\n',   # a second table
                     CFG.replace(b'\tPS5 = ', b'\tSwitch = ')):               # a second Switch device in the one table
            with self.assertRaises(ValueError, msg=data[-40:]):
                self.apply(data)

    def test_the_switch_device_has_to_say_the_value_the_way_the_engine_reads_it(self):
        for body in (b'', b'\t\tVSyncMode = E_VSYNCMODE_30FPS\n', b'\t\tVSyncMode = "E_VSYNCMODE_120FPS"\n',
                     b'\t\tVSyncMode = "E_VSYNCMODE_30FPS"\n\t\tVSyncMode = "E_VSYNCMODE_60FPS"\n'):
            data = CFG.replace(b'\t\tVSyncMode = "E_VSYNCMODE_30FPS"\n\t\tThreadHint = "1"\n', body)
            with self.assertRaises(ValueError, msg=body[:30]):
                self.apply(data)

    def test_only_the_two_modes_the_table_knows_may_be_written(self):
        for value in ('E_VSYNCMODE_120FPS', '60', 'vsync_off', ''):
            with self.assertRaises(ValueError, msg=value):
                self.apply(CFG, [('VSyncMode', value)])

    def test_the_rule_is_one_VSyncMode_and_nothing_else(self):
        for settings in ([], SETTINGS * 2, [('VsyncMode', 'E_VSYNCMODE_60FPS')], [('VSyncMode', 'E_VSYNCMODE_60FPS'), ('ThreadHint', '1')]):
            with self.assertRaises(ValueError, msg=str(settings)):
                self.apply(CFG, settings)


if __name__ == '__main__':
    unittest.main()
