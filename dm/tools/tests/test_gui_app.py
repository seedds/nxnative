#!/usr/bin/env python3
# The macOS GUI's Info.plist (gui/build_app.sh) against a packed game app's (dm/mac/pack_app.py): a game the GUI starts runs as its child,
# so macOS reads the privacy usage strings of the GUI, not of the game, and ends the game at a Bluetooth or microphone request the GUI has
# no string for (docs/frontends.md, Privacy permissions on Mac). Standard library only: the GUI release (gui-release.yml) runs it too.
import ast
import hashlib
import importlib.util
from pathlib import Path
import plistlib
import re
import sys
import tarfile
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
BUILD_APP = REPO / 'gui/build_app.sh'
PACK_APP = REPO / 'dm/mac/pack_app.py'

sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
import dmsh_chain


def load_bundle_repo():
    spec = importlib.util.spec_from_file_location('bundle_repo', REPO / 'gui/bundle_repo.py')
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bundle_repo = load_bundle_repo()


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


class GuiNotAGame(unittest.TestCase):
    def test_not_labelled_a_game(self):
        # The GUI is a build/launcher tool, not a game: a games category triggers macOS Game Mode
        # while the GUI is frontmost and starves background apps' audio (docs/reference/frame-rate.md).
        gui = gui_info_plist()
        category = gui.get('LSApplicationCategoryType')
        self.assertIsInstance(category, str)
        self.assertTrue(category.strip())
        self.assertNotIn('games', category.lower())
        self.assertIs(gui.get('LSSupportsGameMode'), False)


class GuiRepoBundle(unittest.TestCase):
    def test_required_build_files_are_included_and_non_runtime_files_excluded(self):
        included = {arc for _, arc in bundle_repo.iter_bundle_files(REPO)}
        required = {
            'LICENSE',
            'scripts/build_ipa_from_nsp.py',
            'scripts/pack_dump.py',
            'scripts/pack_nup.py',
            'dm/games/settings.tsv',
            'dm/games/settings.py',
            'dm/games/game.py',
            'dm/host/Makefile',
            'dm/mac/pack_app.py',
            'dm/mac/make_icon.swift',
            'dm/mac/min_os.mk',
            'dm/ios/project.yml',
            'dm/ios/tools/build_ipa.sh',
            'dm/gfx/nvn/dmsh_chain.h',
            'dm/gfx/tools/dmsh_xlate_bin/dmsh_xlate',
            'dm/gfx/tools/spirv_cross_bin/spirv-cross',
            'dm/tools/nx_extract_bin/nx_extract',
            'dm/tools/nx_extract/Program.cs',
            'dm/tools/nx_extract/nx_extract.csproj',
            'dm/third_party/ryujinx/LICENSE.txt',
            'dm/services/prewarm-inbox/endpoint.txt',
        }
        # Every file hashed by dmsh_chain.version() must be present so shader chain checks succeed.
        for rel in dmsh_chain.FILES:
            norm = (REPO / 'dm/gfx' / rel).resolve().relative_to(REPO.resolve()).as_posix()
            required.add(norm)
        missing = sorted(required - included)
        self.assertEqual(missing, [], f'bundle_repo.py missed required files: {missing}')

        forbidden_prefixes = (
            'dm/host/tests/', 'dm/host/gen/', 'dm/gfx/tests/',
            'dm/tools/tests/', 'dm/tools/fuzz/', 'dm/ios/tests/',
            'dm/ios/Gen/', 'dm/sanitizers/',
        )
        for arc in included:
            self.assertFalse(arc.startswith(forbidden_prefixes), f'excluded path leaked into bundle: {arc}')
            self.assertNotIn('/__pycache__/', f'/{arc}/')
            self.assertFalse(arc.endswith('.pyc'))
            self.assertFalse(arc.endswith(('/pso_manifest.tsv.gz', '/pso_manifest.tsv')), f'prewarm list leaked into bundle: {arc}')
            if arc.startswith('dm/games/') and arc != 'dm/games/README.md':
                self.assertFalse(arc.endswith('/README.md'), f'per-game README leaked into bundle: {arc}')

    def test_bundle_repo_writes_archive_stamp_and_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_repo = root / 'repo'
            (fake_repo / 'scripts').mkdir(parents=True)
            (fake_repo / 'dm/games/010015100B514000').mkdir(parents=True)
            (fake_repo / 'dm/host/tests').mkdir(parents=True)
            (fake_repo / 'dm/host/gen').mkdir(parents=True)
            (fake_repo / 'LICENSE').write_text('MIT\n', encoding='utf-8')
            script = fake_repo / 'scripts/build_ipa_from_nsp.py'
            script.write_text('#!/usr/bin/env python3\n', encoding='utf-8')
            script.chmod(0o755)
            (fake_repo / 'dm/games/settings.tsv').write_text('k\tv\n', encoding='utf-8')
            (fake_repo / 'dm/games/010015100B514000/game.tsv').write_text('name\tTest\n', encoding='utf-8')
            (fake_repo / 'dm/games/010015100B514000/README.md').write_text('# ignored\n', encoding='utf-8')
            (fake_repo / 'dm/games/010015100B514000/c1_full.tsv').write_text('# ignored\n', encoding='utf-8')
            (fake_repo / 'dm/games/010015100B514000/pso_manifest.tsv.gz').write_bytes(b'ignored')
            (fake_repo / 'dm/games/010015100B514000/pso_manifest.tsv').write_text('# ignored\n', encoding='utf-8')
            (fake_repo / 'dm/host/tests/t_fake.c').write_text('int main(){}\n', encoding='utf-8')
            (fake_repo / 'dm/host/gen/foo.o').write_bytes(b'obj')
            (fake_repo / '.nxnative-commit').write_text('abcdef012345\n', encoding='utf-8')

            out_arc = root / 'out/nxnative-repo.tar.gz'
            out_stamp = root / 'out/nxnative-repo.stamp'
            count, digest = bundle_repo.bundle_repo(fake_repo, out_arc, out_stamp)

            self.assertEqual(digest, hashlib.sha256(out_arc.read_bytes()).hexdigest())
            self.assertEqual(out_stamp.read_text(encoding='utf-8').strip(), digest)
            with tarfile.open(out_arc, 'r:gz') as tf:
                names = set(tf.getnames())
                self.assertEqual(count, len(names))
                self.assertEqual(names, {
                    'LICENSE',
                    'scripts/build_ipa_from_nsp.py',
                    'dm/games/settings.tsv',
                    'dm/games/010015100B514000/game.tsv',
                    '.nxnative-commit',
                })
                info = tf.getmember('scripts/build_ipa_from_nsp.py')
                self.assertTrue(info.mode & 0o111)
                commit_f = tf.extractfile('.nxnative-commit')
                assert commit_f is not None
                self.assertEqual(commit_f.read().decode('utf-8').strip(), 'abcdef012345')


if __name__ == '__main__':
    unittest.main()
