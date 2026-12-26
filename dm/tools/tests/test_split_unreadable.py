"""shader_split: a file no reader can read is left out with a red line, and the split goes on (PR #282: one Next Level Games archive of a revision nlg_dict does not
know ended a whole split with nothing written). nlg_dict checks its layout before reading it, so such an index is named, not an IndexError. An Unreal shader code archive loses only the
records no reader takes (issue #3474). No game files needed."""
import contextlib
import io
import os
import re
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(REPO / 'dm/gfx/tools'), str(REPO)]
_had = os.environ.get('DM_GAME'); os.environ['DM_GAME'] = '01007BB017812000'   # shader_split loads a profile at import; other tests expect no default game
import shader_split as ss
if _had is None: del os.environ['DM_GAME']
else: os.environ['DM_GAME'] = _had
from dm.tools.tests.test_split_representatives import archive, game, nso, nsp, nvn2_stage


def index(nchunk, nrec, recs=None, chunks=None, names=b'.data\0'):   # nlg_dict's layout: header, 0x18-byte records, 0x10-byte chunks, names
    d = ss.NLG_DICT + bytes([4, 1, 1, 0]) + struct.pack('<I', 0x1000) + bytes([nchunk, nrec, names.count(b'\0'), 0])
    for r in (recs if recs is not None else [bytes(16)] * nrec): d += struct.pack('<IHH', 0, 0, 0) + r
    for c in (chunks if chunks is not None else [(0, 0, 0, 0)] * nchunk): d += struct.pack('<3IHBB', *c[:3], 0, c[3], 0)
    return d + names


class NlgLayout(unittest.TestCase):
    def test_known_layout_reads(self):
        self.assertEqual(ss.nlg_dict(index(2, 1, [bytes([0, 1]) + bytes(14)]), '/a.dict'), (1, [(0, [0, 1] + [0] * 14)], [(0, 0, 0, 0), (0, 0, 0, 0)], ['.data']))

    def test_other_layouts_are_named(self):
        for name, d in (('cut short', index(5, 2)[:0x28]), ('header only', ss.NLG_DICT + bytes(4)),
                        ('section chunk out of range', index(2, 1, [bytes([0, 2]) + bytes(14)])), ('more records than chunks', index(1, 2))):
            with self.subTest(name), self.assertRaisesRegex(SystemExit, r"^\[RED\] /a\.dict: the index .* is not in the layout of Luigi's Mansion 3's archives"):
                ss.nlg_dict(d, '/a.dict')


class ScanFile(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); self.addCleanup(lambda: __import__('shutil').rmtree(self.tmp))

    def scan(self, path, rel):
        out = io.StringIO()
        with contextlib.redirect_stdout(out): r = ss.scan_file((str(path), rel))
        return r, out.getvalue()

    def test_red_line_of_a_reader(self):
        p = self.tmp / 'a.dict'; p.write_bytes(index(5, 2)[:0x28])
        (rel, keys, pairs, extra), out = self.scan(p, 'sub/a.dict')
        assert isinstance(extra, tuple)
        self.assertEqual((rel, keys, pairs, extra[0]), ('sub/a.dict', {}, set(), 'unreadable'))
        self.assertTrue(extra[1].startswith('/sub/a.dict: the index'))
        self.assertEqual(out.count('/sub/a.dict'), 1); self.assertTrue(out.startswith('[RED] /sub/a.dict: the index') and out.endswith('(its shaders are left out)\n'))

    def test_an_unreal_pak_whose_footer_is_not_read_is_named(self):
        # GitHub issue #2134: a pak whose footer uepak.footer does not read (there, a version 9 footer before that layout was read) went to the generic scan, which
        # read it whole and dropped it with no word, so a game whose shaders are in it ended its split with none and nothing pointed at the pak
        def pak(back, version, ioff=0, isz=0):
            tail = bytearray(0x100); struct.pack_into('<IIQQ', tail, 0x100 - back, 0x5A6F12E1, version, ioff, isz)
            return bytes(0x1000) + tail
        cases = (
            ('magic where no footer has it', pak(0xd5, 13), 'no pak footer'),
            ('a version not read', pak(0x2c, 13), 'pak version 13'),
            ('index runs past the end', pak(0x2c, 4, ioff=0x2000, isz=0x100), 'runs past the end'),
        )
        for what, data, why in cases:
            with self.subTest(what):
                p = self.tmp / 'pakchunk0-Switch.pak'; p.write_bytes(data)
                (rel, keys, pairs, extra), out = self.scan(p, 'Content/Paks/pakchunk0-Switch.pak')
                assert isinstance(extra, tuple)
                self.assertEqual((rel, keys, pairs, extra[0]), ('Content/Paks/pakchunk0-Switch.pak', {}, set(), 'unreadable'))
                self.assertRegex(out, rf'^\[RED\] /Content/Paks/pakchunk0-Switch\.pak: an Unreal pak whose footer this reader does not read \(.*{why}.*\) \(its shaders are left out\)\n$')
        q = self.tmp / 'data.pak'; q.write_bytes(bytes(0x1100))   # another engine's .pak, no Unreal magic: scanned as before, quietly
        (_, keys, _, extra), out = self.scan(q, 'data.pak')
        self.assertEqual((keys, extra, out), ({}, {}, ''))
        with mock.patch.object(ss.uepak, 'footer', side_effect=OSError('I/O error')):
            (_, keys, _, extra), out = self.scan(q, 'data.pak')
        self.assertEqual(extra, ('unreadable', 'data.pak: OSError: I/O error', 1))
        self.assertEqual(out, '[RED] data.pak: OSError: I/O error (its shaders are left out)\n')

    def test_exception_of_a_reader(self):
        p = self.tmp / 'a.dict'; p.write_bytes(index(1, 1))
        with mock.patch.object(ss, 'nlg_shaders', side_effect=IndexError('list index out of range')):
            (_, _, _, extra), out = self.scan(p, 'a.dict')
        self.assertEqual(extra, ('unreadable', 'a.dict: IndexError: list index out of range', 1))
        self.assertEqual(out, '[RED] a.dict: IndexError: list index out of range (its shaders are left out)\n')

    def test_interrupt_is_not_taken(self):
        p = self.tmp / 'a.dict'; p.write_bytes(index(1, 1))
        with mock.patch.object(ss, 'nlg_shaders', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt): self.scan(p, 'a.dict')

    def test_split_goes_on(self):   # the whole split: the unreadable archive is reported once more at the end, the tables are written and the split exits 0
        rom = self.tmp / 'RomFS'; (rom / 'sub').mkdir(parents=True)
        (rom / 'sub/a.dict').write_bytes(index(5, 2)[:0x28]); (rom / 'sub/a.data').write_bytes(bytes(64)); (rom / 'b.bin').write_bytes(b'no shaders')
        main = self.tmp / 'main'; main.write_bytes(b'NSO0' + bytes(0xfc))   # an NSO header of three empty segments
        out = [self.tmp / n for n in ('pkg', 'map.tsv', 'facts.tsv', 'pairs.tsv', 'pso.tsv')]
        r = subprocess.run([sys.executable, REPO / 'dm/gfx/tools/shader_split.py', rom, main, *out], capture_output=True, text=True,
                           env=dict(os.environ, DM_GAME='01007BB017812000', J='2'))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('\n[RED] 1 file(s) could not be read, their shaders are left out (first: /sub/a.dict: the index', '\n' + r.stdout)
        self.assertIn('shaders: 0 (', r.stdout)
        for p in out: self.assertTrue(p.exists(), p)


class UnrealArchive(unittest.TestCase):
    """GitHub issue #3474: one record of 4,908 in a layout no reader takes ended the whole split, exit 1 and no tables"""
    NAME = 'ShaderArchive-Game.ushaderbytecode'
    WHY = (r"shader {} has no recognized Unreal shader record layout \(0x167 bytes, frequency 0, "
           r"control section at 0x7b: length 0x1000e0, \+0x30 0x0, \+0x44 0x20, code length 0x20\)")   # the word before the control section is what does not fit

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.tmp = Path(tmp.name).resolve()
        for d in ('RomFS', '12'): (self.tmp / d).mkdir()
        (self.tmp / 'main').write_bytes(nso(b''))
        self.env = dict(os.environ, DM_GAME='01007BB017812000', J='1', DM_SPLIT_REGISTERED_MAP='', DM_GLSLC_CAPTURE=str(self.tmp / 'none'),
                        DM_UE_SHADERS=str(self.tmp / 'ue_shaders'), DM_AOC_UE_SHADERS=str(self.tmp / 'aoc'))

    def write(self, folder, first, count, bad=()):   # count vertex shaders told apart by their last code byte, those numbered in bad with a control length that runs past the record
        ctl, _ = nvn2_stage(0)
        data = bytearray(archive([(ctl, struct.pack('<I', 0x461) + bytes(27) + bytes([first + i])) for i in range(count)]))
        at = [m.start() for m in re.finditer(re.escape(struct.pack('<I', len(ctl)) + ctl[:8]), data)]
        for i in bad: struct.pack_into('<I', data, at[i], len(ctl) + 0x100000)
        path = self.tmp / folder / self.NAME; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(data)
        return path

    def split(self):
        out = [self.tmp / n for n in ('pkg', 'map.tsv', 'facts.tsv', 'pairs.tsv', 'pso.tsv')]
        r = subprocess.run([sys.executable, REPO / 'dm/gfx/tools/shader_split.py', self.tmp / 'RomFS', self.tmp / 'main', *out, self.tmp / '12'], capture_output=True, text=True, env=self.env)
        return r, [ln.split('\t')[4] for ln in out[1].read_text().splitlines() if ln.startswith('vs_')] if out[1].exists() else None

    def test_a_refused_record_costs_only_itself(self):
        self.write('ue_shaders', 0, 5, bad=[2]); self.write('aoc/12', 5, 3, bad=[1])
        r, sources = self.split()
        self.assertEqual(r.returncode, 0, r.stderr)
        base, dlc = f'/ue_shaders/{self.NAME}', f'/aoc/12/ue_shaders/{self.NAME}'
        self.assertEqual(sources, [f'{dlc}#UE{i}' for i in (0, 2)] + [f'{base}#UE{i}' for i in (0, 1, 3, 4)])   # the others keep their numbers in the archive
        red = [ln for ln in r.stdout.splitlines() if ln.startswith('[RED]')]
        self.assertEqual(len(red), 3, red)
        self.assertRegex(red[0], rf'^\[RED\] {re.escape(base)}: {self.WHY.format(2)} \(this shader is left out\)$')
        self.assertRegex(red[1], rf'^\[RED\] {re.escape(dlc)}: {self.WHY.format(1)} \(this shader is left out\)$')
        self.assertRegex(red[2], rf'^\[RED\] 2 file\(s\) could not be read, their shaders are left out \(first: {re.escape(base)}: 1 shader\(s\) left out, 4 read; {self.WHY.format(2)}\)$')

    def test_an_archive_with_no_shader_that_reads_still_stops_the_split(self):   # its layout is unknown as a whole: a split that exits 0 would pack a game without its shaders
        self.write('ue_shaders', 0, 3); self.write('aoc/12', 3, 2, bad=[0, 1])
        r, sources = self.split()
        self.assertEqual((r.returncode, sources), (1, None))
        self.assertRegex(r.stderr, rf"^\[RED\] /aoc/12/ue_shaders/{re.escape(self.NAME)}: {self.WHY.format(0)}; none of the archive's 2 shaders can be read\n$")

    def test_only_the_first_refused_records_get_a_line(self):
        path, out = self.write('ue_shaders', 0, 12, bad=range(1, 12)), io.StringIO()
        with contextlib.redirect_stdout(out): found, rows = ss.ue_archive(path, 'A')
        self.assertEqual([where for where, *_ in found], ['A#UE0'])
        lines = out.getvalue().splitlines()
        self.assertEqual([ln.split(' has ')[0] for ln in lines[:-1]], [f'[RED] A: shader {i}' for i in range(1, 9)])
        self.assertEqual(lines[-1], '[RED] A: 3 more shaders are left out')
        (label, keys, pairs, (kind, why, files)), = rows
        self.assertEqual((label, keys, pairs, kind, files), ('A', {}, set(), 'unreadable', 1))
        self.assertTrue(why.startswith('A: 11 shader(s) left out, 1 read; shader 1 has no recognized'), why)

    def test_a_whole_archive_adds_no_row(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out): found, rows = ss.ue_archive(self.write('ue_shaders', 0, 3), 'A')
        self.assertEqual((len(found), rows, out.getvalue()), (3, [], ''))

    def test_packing_goes_on_for_a_provisional_game_only(self):
        self.write('ue_shaders', 0, 5, bad=[2])
        profile, pkg, said = self.tmp / 'profile', self.tmp / 'pkg', []
        profile.mkdir(); (profile / 'game.tsv').write_text('modules\tmain\n')
        args = (sys.executable, REPO, [self.tmp / 'RomFS'], [self.tmp / 'main'], pkg, self.env, self.tmp / 'logs', game.Game(profile))
        with mock.patch.object(nsp, 'PROG'), mock.patch.object(nsp, 'say', said.append):
            with self.assertRaisesRegex(nsp.BuildError, r'^1 file\(s\) could not be read'): nsp.split_shaders(*args)
            self.assertEqual((pkg.exists(), said), (False, []))
            nsp.split_shaders(*args, provisional=True)
        self.assertEqual(len([s for s in said if s.startswith('[RED] 1 file(s) could not be read') and 'shader 2 has no recognized' in s]), 1, said)
        self.assertEqual((profile / 'shader_map.tsv').read_text().count(f'/ue_shaders/{self.NAME}#UE'), 4)


if __name__ == '__main__': unittest.main()
