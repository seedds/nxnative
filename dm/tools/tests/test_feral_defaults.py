#!/usr/bin/env python3
# dm/tools/feral_defaults.py: build defaults in Feral's specifications.xml, on a document written here. What the
# packager depends on: only an unconditional integer default is touched, a conditional spec's copy of the same
# setting is left alone, and a document that already says what it should says so unchanged, byte for byte.
import importlib.util
from pathlib import Path
import unittest
from xml.etree import ElementTree as ET

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('feral_defaults', REPO / 'dm/tools/feral_defaults.py')
assert spec and spec.loader   # a path that exists: narrows the Optional for the type checker
feral = importlib.util.module_from_spec(spec); spec.loader.exec_module(feral)

PATH = r'HKCU\Software\Feral\Game'
DOC = b'''<?xml version="1.0" encoding="UTF-8"?>
<gameinfo name="Game">
  <!-- the defaults the game writes on its first run -->
  <spec>
    <regkey path="''' + PATH.encode() + b'''">
      <value name="VSync" type="integer">1</value>
      <value name="FrameLimit" type="integer">30</value>
    </regkey>
  </spec>
  <spec>
    <conditions><!-- a comment only: the spec stays unconditional --></conditions>
    <regkey path="''' + PATH.encode() + b'''">
      <value name="Quality" type="integer">2</value>
    </regkey>
  </spec>
  <spec>
    <conditions><condition cpu="intel"/></conditions>
    <regkey path="''' + PATH.encode() + b'''">
      <value name="VSync" type="integer">0</value>
    </regkey>
  </spec>
</gameinfo>
'''


def pairs(data):
    """every <value> in document order: the first spec's are the unconditional defaults, the last is the conditional copy"""
    return [(v.get('name'), v.text) for v in ET.fromstring(data).iter('value')]


class Apply(unittest.TestCase):
    def test_sets_the_unconditional_default_and_leaves_the_conditional_copy(self):
        self.assertEqual(pairs(feral.apply(DOC, [(PATH, 'VSync', '2')])), [('VSync', '2'), ('FrameLimit', '30'), ('Quality', '2'), ('VSync', '0')])
        self.assertEqual(pairs(feral.apply(DOC, [(PATH, 'Quality', '1')])), [('VSync', '1'), ('FrameLimit', '30'), ('Quality', '1'), ('VSync', '0')])

    def test_two_rules_at_once(self):
        self.assertEqual(pairs(feral.apply(DOC, [(PATH, 'FrameLimit', '60'), (PATH, 'Quality', '1')])),
                         [('VSync', '1'), ('FrameLimit', '60'), ('Quality', '1'), ('VSync', '0')])

    def test_the_value_written_is_an_integer(self):
        self.assertEqual(pairs(feral.apply(DOC, [(PATH, 'FrameLimit', '0060')]))[1], ('FrameLimit', '60'))
        self.assertEqual(feral.apply(DOC, [(PATH, 'FrameLimit', 30)]), DOC)   # already that: the document does not move

    def test_a_document_that_is_already_right_comes_back_as_it_went_in(self):
        self.assertEqual(feral.apply(DOC, [(PATH, 'VSync', '1')]), DOC)   # no re-serialisation: no churn in the package
        once = feral.apply(DOC, [(PATH, 'VSync', '0')])
        self.assertEqual(feral.apply(once, [(PATH, 'VSync', '0')]), once)

    def test_the_comments_of_the_document_survive(self):
        self.assertIn(b'<!-- a comment only: the spec stays unconditional -->', feral.apply(DOC, [(PATH, 'VSync', '0')]))


class Guards(unittest.TestCase):
    def apply(self, settings, data=DOC):
        return feral.apply(data, settings)

    def test_a_setting_the_document_has_no_unconditional_default_for_is_an_error(self):
        for settings in ([(PATH, 'Absent', '1')], [('HKCU\\Other', 'VSync', '1')]):
            with self.assertRaises(ValueError, msg=str(settings)):
                self.apply(settings)

    def test_a_default_of_another_kind_is_not_a_default(self):
        for doc in (DOC.replace(b'<value name="Quality" type="integer">2</value>', b'<value name="Quality" type="string">2</value>'),
                    DOC.replace(b'<value name="Quality" type="integer">2</value>', b'<value name="Quality" type="integer"><v>2</v></value>'),
                    DOC.replace(b'<value name="Quality" type="integer">2</value>', b'<value name="Quality">2</value>')):
            with self.assertRaises(ValueError):
                self.apply([(PATH, 'Quality', '1')], doc)

    def test_a_setting_doubled_in_the_unconditional_specs_is_an_error(self):
        doubled = DOC.replace(b'<value name="Quality" type="integer">2</value>', b'<value name="Quality" type="integer">2</value>\n      <value name="Quality" type="integer">3</value>')
        with self.assertRaises(ValueError):
            self.apply([(PATH, 'Quality', '1')], doubled)

    def test_the_document_has_to_be_the_one_the_game_reads(self):
        with self.assertRaises(ValueError):
            self.apply([(PATH, 'VSync', '0')], b'<notgameinfo/>')
        with self.assertRaises(ValueError):
            self.apply([(PATH, 'VSync', '0')], b'<gameinfo><spec><regkey>')
        with self.assertRaises(ValueError):   # int() of the new value is the last guard
            self.apply([(PATH, 'VSync', 'on')])


if __name__ == '__main__':
    unittest.main()
