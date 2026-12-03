"""The shader package's records carry their keys, and dmsh_build.py finds a map row's record by its key, not by the row's index (issue #1841: a package from an older shader_split.py run
than the map translated every row after a dropped one from its neighbour's bytes; Ocarina of Time's present pass ran a terrain pixel shader and showed black). shader_split.py writes the
key at record +0x08; dmsh_build.py's record_index indexes a package by it and rec_of stops on a key the package does not hold. No game files."""
import ast
import builtins
import collections
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import threading
from typing import Any
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
TOOLS = REPO / 'dm/gfx/tools'
sys.path.insert(0, str(REPO / 'dm/tools/fuzz'))
import fuzz_shader_split as fz  # noqa: E402


def record(key, body=b''):   # a record as shader_split.py writes it: the marker, the key at +0x08, a header to +0x38, then the shader's bytes
    return b'BTCDBTCD' + bytes.fromhex(key) + bytes(0x28) + body


def u8(name, data):   # one file in a Wii U8 archive (as Shaders/Shaders.arc)
    names = b'\0' + name + b'\0'; data_offset = 0x60
    header = struct.pack('>4I', 0x55aa382d, 0x20, 24 + len(names), data_offset) + bytes(16)
    nodes = struct.pack('>6I', 0x01000000, 0, 2, 1, data_offset, len(data)) + names
    return header + nodes + bytes(data_offset - len(header) - len(nodes)) + data


class Lookup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        tree = ast.parse((TOOLS / 'dmsh_build.py').read_text())
        nodes: list[ast.stmt] = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ('record_index', 'rec_of')]
        self.assertEqual(len(nodes), 2)
        self.ns: dict[str, Any] = dict(os=os, re=re, sys=sys, mmap=__import__('mmap'), packs={}, packs_lock=threading.Lock(), dm_dir=self.tmp.name, loc={})
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(TOOLS / 'dmsh_build.py'), 'exec'), self.ns)
        self.addCleanup(lambda: [os.close(fd) for fd, _ in self.ns['packs'].values()])

    def package(self, recs, name='ps_lib.bin'):
        (Path(self.tmp.name) / name).write_bytes(b''.join(recs)); self.ns['packs'].clear()

    def test_records_are_read_from_the_file_at_their_offsets(self):   # record_index keeps no package in memory (GitHub issue #1036); a record runs from its marker to the next, the last to the end
        recs = [record('11' * 8, b'\x01' * 40), record('22' * 8, b'\x02' * 7), record('33' * 8, b'\x03' * 100)]
        path = Path(self.tmp.name) / 'pkg.bin'
        for data, want in ((b'header' + b''.join(recs), {'11' * 8: recs[0], '22' * 8: recs[1], '33' * 8: recs[2]}), (b'', {})):
            path.write_bytes(data)
            fd, index = self.ns['record_index'](str(path))
            try: self.assertEqual({k: os.pread(fd, e - o, o) for k, (o, e) in index.items()}, want)
            finally: os.close(fd)

    def test_a_row_finds_its_record_by_key_whatever_its_index(self):   # #1841: the map's rows renumbered after a dropped shader, the package from the split before
        recs = [record('aa' * 8, b'a'), record('bb' * 8, b'b'), record('cc' * 8, b'c')]
        self.package(recs)
        self.ns['loc'].update({'aa' * 8: ('ps_lib.bin', 0), 'cc' * 8: ('ps_lib.bin', 1)})
        self.assertEqual(self.ns['rec_of']('cc' * 8), ('ps_lib.bin', recs[2]))
        self.assertEqual(self.ns['rec_of']('aa' * 8), ('ps_lib.bin', recs[0]))

    def test_a_key_the_package_does_not_hold_stops_the_build(self):   # a map row added by a later split
        self.package([record('aa' * 8, b'a')])
        self.ns['loc']['dd' * 8] = ('ps_lib.bin', 0)
        with self.assertRaisesRegex(SystemExit, r'^\[RED\] ps_lib\.bin holds no record of shader d{16}, which the shader map names: the package and the map come from different '
                                                r'shader_split\.py runs; split the shaders again') as cm:
            self.ns['rec_of']('dd' * 8)
        self.assertNotIn('carry no keys', str(cm.exception.code))

    def test_a_package_from_before_records_carried_keys_stops_the_build(self):   # the old layout: 0x30 zero bytes after the marker
        self.package([b'BTCDBTCD' + bytes(0x30) + b'a', b'BTCDBTCD' + bytes(0x30) + b'b'])
        self.ns['loc']['aa' * 8] = ('ps_lib.bin', 0)
        with self.assertRaisesRegex(SystemExit, r'come from different shader_split\.py runs \(its records carry no keys: it was split before they did\)'):
            self.ns['rec_of']('aa' * 8)


class Split(unittest.TestCase):
    def test_each_record_carries_the_key_of_its_map_row(self):   # the whole split of one GLSLC program (a vertex and a pixel shader) in a U8 archive
        with tempfile.TemporaryDirectory() as t:
            t = Path(t); rom = t / 'RomFS'; (rom / 'Shaders').mkdir(parents=True)
            (rom / 'Shaders/Shaders.arc').write_bytes(u8(b'program.glslc', fz.glslc([fz.VS, fz.PS])))
            main = t / 'main'; main.write_bytes(b'NSO0' + bytes(0xfc))   # an NSO header of three empty segments
            out = [t / n for n in ('pkg', 'map.tsv', 'facts.tsv', 'pairs.tsv', 'pso.tsv')]
            r = subprocess.run([sys.executable, TOOLS / 'shader_split.py', rom, main, *out], capture_output=True, text=True, env=dict(os.environ, DM_GAME='01007BB017812000', J='1'))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertNotIn('[RED]', r.stdout)
            rows = [ln.split('\t') for ln in out[1].read_text().splitlines() if not ln.startswith('#') and ln.split('\t')[0].endswith('.bin')]
            self.assertEqual(len(rows), 2)
            for name, k, _, key, _ in rows:
                recs = re.split(b'(?=BTCDBTCD)', (out[0] / name).read_bytes())[1:]
                rec = recs[int(k)]
                self.assertEqual(rec[8:16].hex(), key)
                self.assertEqual(rec.find(fz.ss.CTL_MAGIC, 0x38), 0x38 + struct.unpack_from('<I', rec, 0x2c)[0])   # the control section right after the code area, as before

    def test_write_packages_streams_per_group_and_cleans_up_on_error(self):
        ss = fz.ss
        def make_ctl(cs_local=None, shared=0):
            ctl = bytearray(0x880)
            ctl[:len(ss.CTL_MAGIC)] = ss.CTL_MAGIC
            if cs_local is not None:
                struct.pack_into('<3I', ctl, 0x748, *cs_local)
                struct.pack_into('<I', ctl, 0x754, shared)
            return bytes(ctl)

        k1, k2, k3, k4 = '11' * 8, '22' * 8, '33' * 8, '44' * 8
        keys = {
            k1: ('/Alpha/a.bfsha#BNSH@0', 'vs', make_ctl(), b'\x01' * 32),
            k2: ('/Alpha/b.bfsha#BNSH@0', 'vs', make_ctl(), b'\x02' * 48),
            k3: ('/Alpha/a.bfsha#BNSH@0', 'ps', make_ctl(), b'\x03' * 40),
            k4: ('main#BNSH@0', 'cs', make_ctl((8, 4, 1), 20), b'\x04' * 24),
        }
        self.assertEqual({ss.group(v[0]) for v in keys.values()}, {'other', 'main'})
        with tempfile.TemporaryDirectory() as t:
            pkg = Path(t) / 'pkg'
            pkg.mkdir(); (pkg / 'stale.bin').write_bytes(b'old')
            real_open = builtins.open
            open_now = set(); max_open = 0

            class TrackedFile:
                def __init__(self, path, fh):
                    self._path = path; self._fh = fh
                def write(self, data): return self._fh.write(data)
                def close(self):
                    open_now.discard(self._path)
                    return self._fh.close()

            def tracked_open(path, mode='r', *a, **kw):
                nonlocal max_open
                fh = real_open(path, mode, *a, **kw)
                if 'w' in mode and str(path).endswith('.bin'):
                    open_now.add(str(path))
                    max_open = max(max_open, len(open_now))
                    return TrackedFile(str(path), fh)
                return fh

            with mock.patch.object(builtins, 'open', side_effect=tracked_open):
                rows, facts, stat = ss.write_packages(str(pkg), keys)

            self.assertFalse(open_now, 'all package writers closed')
            self.assertLessEqual(max_open, 2, 'only active source group stages are open simultaneously')
            self.assertFalse((pkg / 'stale.bin').exists())
            self.assertEqual(stat, collections.Counter({'vs': 2, 'ps': 1, 'cs': 1}))
            self.assertEqual(facts, {k4: {'local': [8, 4, 1], 'shared': 32}})

            # Verify exact byte layout and ordinals for every emitted package.
            expected = collections.defaultdict(bytearray)
            expected_rows = []
            counts = collections.Counter()
            for key in sorted(keys, key=lambda k: (ss.group(keys[k][0]), keys[k][0], k)):
                where, st, ctl, code = keys[key]
                name = f'{st}_{ss.group(where)}.bin'
                rec = bytearray(b'BTCDBTCD' + bytes.fromhex(key) + bytes(0x28))
                struct.pack_into('<2I', rec, 0x28, len(ctl), len(code))
                rec += code + ctl
                expected[name] += rec
                expected_rows.append((name, counts[name], ss.STAGE_NAME[st], key, where))
                counts[name] += 1
            self.assertEqual(rows, expected_rows)
            self.assertEqual({p.name for p in pkg.glob('*.bin')}, set(expected))
            for name, want in expected.items():
                self.assertEqual((pkg / name).read_bytes(), bytes(want), name)

            # A bad record in a later group must abort via red() and remove all partial .bin outputs.
            bad_keys = dict(keys)
            bad_keys['55' * 8] = ('/Gamma/bad.bfsha#BNSH@0', 'cs', make_ctl((0, 1, 1)), b'\x05' * 16)
            with self.assertRaises(SystemExit) as cm:
                ss.write_packages(str(pkg), bad_keys)
            self.assertIn('thread group is 0', str(cm.exception.code))
            self.assertEqual(list(pkg.glob('*.bin')), [], 'partial package files must be removed on failure')


if __name__ == '__main__':
    unittest.main()
