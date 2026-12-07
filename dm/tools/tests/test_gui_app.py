#!/usr/bin/env python3
# The macOS GUI's Info.plist (gui/build_app.sh) against a packed game app's (dm/mac/pack_app.py): a game the GUI starts runs as its child,
# so macOS reads the privacy usage strings of the GUI, not of the game, and ends the game at a Bluetooth or microphone request the GUI has
# no string for (docs/frontends.md, Privacy permissions on Mac). Standard library only: the GUI release (gui-release.yml) runs it too.
import ast
from pathlib import Path
import plistlib
import re
import unittest

REPO = Path(__file__).resolve().parents[3]
BUILD_APP = REPO / 'gui/build_app.sh'
PACK_APP = REPO / 'dm/mac/pack_app.py'


def gui_info_plist():
    # the Info.plist build_app.sh writes: its here-document, with the shell's version variables filled in
    text = BUILD_APP.read_text(encoding='utf-8')
    m = re.search(r'^cat > "\$APP_BUNDLE/Contents/Info\.plist" << EOF\n(.*?)^EOF$', text, re.M | re.S)
    assert m, 'build_app.sh no longer writes Info.plist from a here-document'
    body = m.group(1).replace('${BUILD_NUMBER}', '202612070000').replace('${APP_VERSION}', '1.0.202612070000')
    assert '${' not in body and '$(' not in body, 'build_app.sh fills in a variable this test does not know'
    return plistlib.loads(body.encode())


class GuiPrivacyKeys(unittest.TestCase):
    def setUp(self):
        self.gui = gui_info_plist()
        self.pack_app = PACK_APP.read_text(encoding='utf-8')

    def test_every_usage_string_a_game_app_can_carry(self):
        # pack_app.py writes some in info_plist() and some only for a game that needs them (NSMicrophoneUsageDescription for audio input)
        keys = set(re.findall(r"'(NS\w+UsageDescription)'", self.pack_app))
        self.assertTrue({'NSBluetoothAlwaysUsageDescription', 'NSMicrophoneUsageDescription', 'NSLocalNetworkUsageDescription'} <= keys)
        for key in sorted(keys):
            with self.subTest(key=key):
                self.assertIsInstance(self.gui.get(key), str)
                self.assertTrue(self.gui[key].strip())

    def test_bonjour_services_cover_the_game_apps(self):
        m = re.search(r"'NSBonjourServices': (\[[^\]]*\])", self.pack_app)
        assert m, 'pack_app.py no longer lists NSBonjourServices as a literal'
        game = ast.literal_eval(m.group(1))
        self.assertTrue(game)
        self.assertLessEqual(set(game), set(self.gui.get('NSBonjourServices', [])))


if __name__ == '__main__':
    unittest.main()
