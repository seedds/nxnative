"""The shaders of RomFS mod folders join a split beside the game's own, with no game files."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from dm.tools.tests.test_split_appledouble import shader_file
from dm.tools.tests.test_split_unreadable import index

REPO = Path(__file__).resolve().parents[3]
TABLES = ('pkg', 'map.tsv', 'facts.tsv', 'pairs.tsv', 'pso.tsv')


class ModShaders(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = dict(os.environ, DM_GAME='01007BB017812000', J='1')
        for name in ('DM_GLSLC_CAPTURE', 'DM_UE_SHADERS', 'DM_GAMES_DIR'): self.env.pop(name, None)
        (self.root / 'main').write_bytes(b'NSO0' + bytes(0xfc))
        self.put('RomFS', 'game.bin', shader_file('glslc', 1))

    def put(self, folder, name, data):
        path = self.root / folder / name; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(data)

    def tool(self, *args):
        done = subprocess.run([sys.executable, REPO / 'dm/gfx/tools' / ('mod_shaders.py' if 'mod-shaders' in str(args[0]) else 'shader_split.py'), *args], env=self.env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout

    def scan(self, *mods):
        out = self.root / 'mods.json'
        lists = [[self.root / 'RomFS'], [self.root / 'main'], [self.root / mod for mod in mods]]
        said = self.tool('--write-mod-shaders', out, *(json.dumps(list(map(str, paths))) for paths in lists))
        return out, said

    def split(self, *flags):
        out = self.root / 'out'
        self.tool(*flags, self.root / 'RomFS', self.root / 'main', *(out / name for name in TABLES))
        rows = [line.split('\t') for line in (out / 'map.tsv').read_text().splitlines() if '.bin\t' in line]
        return {row[3]: row[4] for row in rows}

    def test_a_replaced_file_adds_its_shader_and_keeps_the_games(self):
        (self.root / 'out').mkdir()
        game = self.split()
        self.put('mod', 'game.bin', shader_file('glslc', 2))
        found, _ = self.scan('mod')
        both = self.split('--mod-shaders', found)
        self.assertEqual({key: both[key] for key in game}, game)
        added = [source for key, source in both.items() if key not in game]
        self.assertEqual(len(added), 1)
        self.assertTrue(added[0].startswith('/mods/game.bin'), added)

    def test_a_shader_the_mod_leaves_alone_stays_the_games(self):
        (self.root / 'out').mkdir()
        self.put('mod', 'game.bin', shader_file('glslc', 1))
        self.assertEqual(self.split('--mod-shaders', self.scan('mod')[0]), self.split())

    def test_the_first_folder_wins_a_path(self):
        self.put('first', 'a.bin', shader_file('glslc', 2))
        self.put('second', 'a.bin', shader_file('glslc', 3))
        self.put('second', 'b.bin', shader_file('glslc', 4))
        alone = json.loads(self.scan('first')[0].read_text())['shaders']
        both = json.loads(self.scan('first', 'second')[0].read_text())['shaders']
        self.assertEqual(len(both), 2)
        self.assertIn(alone[0], both)

    def test_other_files_leave_the_result_as_it_is(self):
        self.put('mod', 'game.bin', shader_file('glslc', 2))
        before = self.scan('mod')[0].read_bytes()
        self.put('mod', 'texture.bin', bytes(64))
        self.assertEqual(self.scan('mod')[0].read_bytes(), before)

    def test_a_file_no_reader_reads_is_named_and_left_out(self):
        self.put('mod', 'good.bin', shader_file('glslc', 2))
        self.put('mod', 'bad.dict', index(5, 2)[:0x28])
        found, said = self.scan('mod')
        self.assertEqual(len(json.loads(found.read_text())['shaders']), 1)
        self.assertRegex(said, r'mod shaders: 1; unread: 1 \(first: .*mods/bad\.dict')


if __name__ == '__main__': unittest.main()
