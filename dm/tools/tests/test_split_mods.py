"""RomFS mod folder shaders join shader_split.py beside the game's own, with no game files."""
import json
import os
from pathlib import Path
import re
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
        done = subprocess.run([sys.executable, REPO / 'dm/gfx/tools/shader_split.py', *args], env=self.env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout

    def check(self, *mods):
        lists = [[self.root / 'RomFS'], [self.root / 'main'], [self.root / mod for mod in mods]]
        return self.tool('--check-mods', *(json.dumps(list(map(str, paths))) for paths in lists))

    def split(self, *mods, dlc=()):
        out = self.root / 'out'; out.mkdir(exist_ok=True)
        flags = ['--mods', json.dumps([str(self.root / mod) for mod in mods])] if mods else []
        extra = [','.join(str(self.root / d) for d in dlc)] if dlc else []
        said = self.tool(*flags, self.root / 'RomFS', self.root / 'main', *(out / name for name in TABLES), *extra)
        rows = [line.split('\t') for line in (out / 'map.tsv').read_text().splitlines() if '.bin\t' in line]
        return {row[3]: row[4] for row in rows}, said

    def digest(self, said):
        m = re.search(r'; digest: ([0-9a-f]+)$', said.strip())
        return m.group(1) if m else None

    def test_a_replaced_file_adds_its_shader_and_keeps_the_games(self):
        game, _ = self.split()
        self.put('mod', 'game.bin', shader_file('glslc', 2))
        both, _ = self.split('mod')
        self.assertEqual({key: both[key] for key in game}, game)
        added = [source for key, source in both.items() if key not in game]
        self.assertEqual(len(added), 1)
        self.assertTrue(added[0].startswith('/mods/game.bin'), added)

    def test_a_shader_the_mod_leaves_alone_stays_the_games(self):
        self.put('mod', 'game.bin', shader_file('glslc', 1))
        self.assertEqual(self.split('mod')[0], self.split()[0])

    def test_dlc_takes_precedence_over_mods(self):
        self.put('dlc1', 'dlc.bin', shader_file('glslc', 2))
        self.put('mod', 'mod.bin', shader_file('glslc', 2))
        both, _ = self.split('mod', dlc=('dlc1',))
        sources = [src for src in both.values() if '/aoc/' in src or '/mods/' in src]
        self.assertEqual(len(sources), 1)
        self.assertTrue(sources[0].startswith('/aoc/dlc1/dlc.bin'), sources)

    def test_the_first_folder_wins_a_path(self):
        self.put('first', 'a.bin', shader_file('glslc', 2))
        self.put('second', 'a.bin', shader_file('glslc', 3))
        self.put('second', 'b.bin', shader_file('glslc', 4))
        alone, _ = self.split('first')
        both, _ = self.split('first', 'second')
        first_only = {k for k, v in alone.items() if v.startswith('/mods/')}
        both_mods = {k: v for k, v in both.items() if v.startswith('/mods/')}
        self.assertEqual(len(both_mods), 2)
        self.assertTrue(first_only < set(both_mods))
        self.assertTrue(any(v.startswith('/mods/b.bin') for v in both_mods.values()))

    def test_check_mods_ignores_non_shader_files_and_detects_shader_changes(self):
        self.put('mod', 'texture.bin', bytes(64))
        empty = self.check('mod')
        self.assertIn('mod shaders: 0; deferred: 0; unread: 0', empty)
        self.assertIsNone(self.digest(empty))
        self.put('mod', 'game.bin', shader_file('glslc', 2))
        before = self.digest(self.check('mod'))
        self.assertIsNotNone(before)
        self.put('mod', 'texture.bin', bytes(128))
        self.assertEqual(self.digest(self.check('mod')), before)
        self.put('mod', 'game.bin', shader_file('glslc', 3))
        self.assertNotEqual(self.digest(self.check('mod')), before)

    def test_an_unreadable_mod_file_is_named_and_left_out_without_failing_the_split(self):
        self.put('mod', 'good.bin', shader_file('glslc', 2))
        self.put('mod', 'bad.dict', index(5, 2)[:0x28])
        said_check = self.check('mod')
        self.assertRegex(said_check, r'mod shaders: 1; deferred: 0; unread: 1 \(first: .*mods/bad\.dict')
        both, said_split = self.split('mod')
        self.assertEqual(len([v for v in both.values() if v.startswith('/mods/')]), 1)
        self.assertNotIn('file(s) could not be read', said_split)
        self.assertRegex(said_split, r'mod shaders unread: 1 \(first: .*mods/bad\.dict')

    def test_deferred_unity_mod_triggers_full_split_and_never_aborts_when_unresolved(self):
        import struct
        from dm.gfx.tests.test_unity_compute import compute_2021_3
        ro = b'AABB\0AnimationClip\0AnimationCurve\0\0'
        hdr = bytearray(b'NSO0' + bytes(0xfc))
        struct.pack_into('<III', hdr, 0x20, 0x100, 0, len(ro))
        struct.pack_into('<III', hdr, 0x30, 0x100 + len(ro), 0x1000, 0)
        struct.pack_into('<I', hdr, 0x64, len(ro))
        (self.root / 'main').write_bytes(bytes(hdr) + ro)
        data, type_hash, _, _ = compute_2021_3()
        unknown = data.replace(struct.pack('<i?iiBh', 38, False, 1, 72, 0, -1) + type_hash,
                               struct.pack('<i?iiBh', 38, False, 1, 48, 0, -1) + b'\xaa' * 16, 1)
        self.put('mod', 'stripped.assets', unknown)
        said_check = self.check('mod')
        self.assertIn('mod shaders: 0; deferred: 1; unread: 0', said_check)
        self.assertIsNotNone(self.digest(said_check))
        both, said_split = self.split('mod')
        self.assertEqual(len(both), 1)   # game shader kept
        self.assertNotIn('file(s) could not be read', said_split)
        self.assertRegex(said_split, r'mod shaders unread: 1 \(first: mods/stripped\.assets: Unity serialized file without type trees\)')


if __name__ == '__main__': unittest.main()
