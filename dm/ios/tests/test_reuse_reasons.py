import contextlib, io, os, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[3]
for folder in ('scripts', 'dm/games', 'dm/tools', 'dm/ios/tools'):
    sys.path.insert(0, str(REPO / folder))
import build_ipa_from_nsp as build


class ReuseReasonTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        (self.dir / 'src' / 'sub').mkdir(parents=True)
        (self.dir / 'src' / 'a.txt').write_text('alpha'); (self.dir / 'src' / 'sub' / 'b.txt').write_text('beta!')

    def items(self, extra='plain'):
        src = self.dir / 'src'
        return [('files', [src / 'a.txt', src / 'sub' / 'b.txt', src / 'gone.txt']), ('tree', src), extra, ('cmd', ['/bin/echo', 'hi'])]

    def test_a_key_made_before_the_input_lists_is_unchanged(self):
        self.assertEqual(build.fingerprint(*self.items()), '1fa4f2ccb8a757f0eefb4ff55b25ebe14828df09a0999a8f15a73a87f5382887')

    def run_stage(self, keyfile, key_items):
        said = []
        with patch.object(build, 'say', said.append):
            key = build.fingerprint(*key_items)
            note = build.reused(keyfile, key)
        return key, note, said

    def test_a_changed_input_is_named_beside_the_stage_that_ran_again(self):
        kf = self.dir / 'stage.key'
        key, note, said = self.run_stage(kf, self.items())
        self.assertIsNone(note); self.assertEqual(said, [])
        kf.write_text(f'{key}\nfine\n')
        key, note, said = self.run_stage(kf, self.items())
        self.assertEqual(note, 'fine'); self.assertEqual(said, [])
        (self.dir / 'src' / 'a.txt').write_text('alpha two')
        key2, note, said = self.run_stage(kf, self.items('other'))
        self.assertIsNone(note)
        self.assertEqual(len(said), 1)
        self.assertTrue(said[0].startswith('[NOTE] stage.key: built again, inputs changed: '), said)
        for part in ('file a.txt (changed)', 'tree src (changed)', "value 'other' (added)", "value 'plain' (gone)"):
            self.assertIn(part, said[0])
        self.assertNotIn('file b.txt', said[0])

    def test_a_key_with_no_record_says_so(self):
        kf = self.dir / 'stage.key'
        kf.write_text('0123\nold\n')
        key, note, said = self.run_stage(kf, self.items())
        self.assertIsNone(note)
        self.assertIn('no input list was recorded then', said[0])
        key, note, said = self.run_stage(kf, self.items())
        self.assertEqual(said and 'recorded' in said[0], True)

    def test_a_long_file_list_is_one_part(self):
        files = []
        for n in range(build.FILES_LISTED + 5):
            f = self.dir / f'f{n}.txt'; f.write_text(str(n)); files.append(f)
        key = build.fingerprint(('files', files))
        self.assertEqual(len(build.INPUT_PARTS[key]), 1)


if __name__ == '__main__':
    unittest.main()
