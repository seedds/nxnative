"""Synthetic launch and current Smash ARC tables: both storage layouts, regional data, redirects and NRR-based collection."""
from pathlib import Path
import hashlib
import struct
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'gfx/tools'))
import smash_arc as arc
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_nro_collect import nrr, nro


def launch(shared=False, nregion=2):
    dirs = 0x68 + nregion * 12
    offsets = dirs + 0x34
    infos = offsets + (3 + int(shared)) * 0x1c
    data = infos + 3 * 40
    fs = bytearray(data + (4 + int(shared)) * 16)
    struct.pack_into('<12I', fs, 0, len(fs), 1, 3, 3, 4, 0, 0, 3, int(shared), int(shared), 0x10, 0x10)
    fs[0x30] = nregion
    struct.pack_into('<I', fs, dirs + 4, 3)  # offset index 0, directory path length 3
    for i, off in enumerate((0, 0x100, 0x180)):
        struct.pack_into('<Q', fs, offsets + i * 0x1c, off)
    for i, (name, ext, regional, fdi, flags) in enumerate((('a.nro', 'nro', 0, 0, 0), ('r.bin', 'bin', 1, 1, 0), ('alias.nro', 'nro', 0, 3, 0x300000))):
        struct.pack_into('<10I', fs, infos + 40 * i, arc.hash40(name) & 0xffffffff, len(name),
                         arc.hash40(ext) & 0xffffffff, regional << 8 | len(ext), 0, 0, 0, 0, fdi, flags)
    body = nro(1)
    for i, (size, flags) in enumerate(((len(body), 0), (4, 0), (4, 0), (0, 0))):
        struct.pack_into('<4I', fs, data + 16 * i, 0, size, size, flags)
    if shared:
        struct.pack_into('<Q5I', fs, offsets + 3 * 0x1c, 0x200, len(body), len(body), 0, 1, 0)
        struct.pack_into('<I', fs, data + 12, 0x0b000000)
        struct.pack_into('<4I', fs, data + 4 * 16, 0, len(body), len(body), 0x0b000000)
    return fs, infos, body


def current(body):
    p = 0x58 + 12 + 16 + 8
    idx = p + 32; dirs = idx + 8; offsets = dirs + 8 + 0x34
    infos = offsets + 0x1c; f2d = infos + 16; data = f2d + 12
    fs = bytearray(data + 16)
    struct.pack_into('<14I', fs, 0, len(fs), 1, 1, 1, 1, 0, 1, 1, 1, 0, 0, 0, 0x10, 0x10)
    fs[0x38] = 1; struct.pack_into('<I', fs, 0x3c, 0xd0005)
    struct.pack_into('<4I', fs, p, arc.hash40('a.nro') & 0xffffffff, 5, arc.hash40('nro') & 0xffffffff, 3)
    struct.pack_into('<4I', fs, data, 0, len(body), len(body), 0)
    return fs


class SmashArc(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def archive(self, table, compressed=False):
        body = nro(1)
        stored = arc.zstd_mod().compress(table) if compressed else table
        if compressed: stored = struct.pack('<4I', 0x10, len(table), len(stored), len(stored) + 16) + stored
        blob = bytearray(0x400 + len(stored))
        struct.pack_into('<7Q', blob, 0, 0xABCDEF9876543210, 0x38, 0x100, 0, 0x400, 0, 0)
        blob[0x100:0x100 + len(body)] = body
        blob[0x300:0x300 + len(body)] = body
        blob[0x200:0x204] = b'one!'; blob[0x280:0x284] = b'two!'
        blob[0x400:] = stored
        p = self.root / 'data.arc'; p.write_bytes(blob)
        return p

    def test_launch_regional_files_and_redirect_deduplication(self):
        fs, _, body = launch(); p = self.archive(fs)
        first = arc.files(p); all_regions = arc.files(p, regions=True)
        assert first is not None and all_regions is not None
        self.assertEqual([e[1] for e in first], [0x100, 0x200])
        self.assertEqual([e[1] for e in all_regions], [0x100, 0x200, 0x280])
        self.assertEqual(first[0], (arc.hash40('a.nro'), 0x100, len(body), len(body), arc.hash40('nro')))
        self.assertEqual(arc.read(p.read_bytes(), first[0]), body)

    def test_compressed_current_table_keeps_existing_lookup(self):
        body = nro(1); p = self.archive(current(body), compressed=True)
        self.assertEqual(arc.files(p), [(arc.hash40('a.nro'), 0x100, len(body), len(body), arc.hash40('nro'))])

    def test_launch_shared_data_uses_its_own_directory_and_offset(self):
        fs, _, body = launch(shared=True); p = self.archive(fs)
        entries = arc.files(p)
        assert entries is not None
        e = next(e for e in entries if e[4] == arc.hash40('nro'))
        self.assertEqual(e[1], 0x300)
        self.assertEqual(arc.read(p.read_bytes(), e), body)

    def test_launch_shared_index_must_belong_to_a_shared_directory(self):
        fs, infos, _ = launch(shared=True)
        struct.pack_into('<I', fs, infos + 3 * 40 + 12, 0x0bffffff)
        with self.assertRaisesRegex(ValueError, 'shared data index'): arc.files(self.archive(fs))

    def test_launch_cycle_and_bounds_are_rejected(self):
        fs, infos, _ = launch()
        struct.pack_into('<II', fs, infos + 32, 3, 0x300000)
        with self.assertRaisesRegex(ValueError, 'cyclic'): arc.files(self.archive(fs))
        fs, infos, _ = launch(); struct.pack_into('<I', fs, infos + 32, 99)
        with self.assertRaisesRegex(ValueError, 'index out of bounds'): arc.files(self.archive(fs))
        fs, _, _ = launch(); struct.pack_into('<I', fs, 4, 1000)
        with self.assertRaisesRegex(ValueError, 'exceed'): arc.files(self.archive(fs))
        fs, _, _ = launch(nregion=0)
        with self.assertRaisesRegex(ValueError, 'zero regions'): arc.files(self.archive(fs), regions=True)
        short = self.root / 'short.arc'; short.write_bytes(arc.MAGIC + b'\0' * 8)
        self.assertIsNone(arc.files(short))

    def test_launch_nro_collection_matches_nrr_hash(self):
        fs, _, body = launch(); self.archive(fs)
        (self.root / '.nrr').mkdir()
        digest = hashlib.sha256(body).digest()
        (self.root / '.nrr/game.nrr').write_bytes(nrr([digest], 0))
        out = self.root / 'out'
        run = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / 'nro_collect.py'), str(self.root), str(out)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn(digest.hex(), (out / 'nro.tsv').read_text())
        self.assertEqual((out / 'nro0.nro').read_bytes(), body)


if __name__ == '__main__': unittest.main()
