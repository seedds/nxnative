"""shader_split: Shift / Marvelous big-endian .pkh / .pk archives holding KPKy BNSH shader containers. Synthetic bytes only."""
import os
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/tools'))
sys.path.insert(0, str(REPO / 'dm/tools/fuzz'))
import fuzz_shader_split as fz

ss = fz.ss


def stage(original, word):
    ctl, code = original
    return ctl, code[:0x80] + bytes.fromhex(word) * 8


def make_bnsh(st):
    """Build a minimal 1-variation, 1-vertex-stage BNSH container."""
    ctl, code = st
    d = bytearray(0x300)
    d[:8] = b'BNSH\0\0\0\0'
    d[0x60:0x64] = b'grsc'
    struct.pack_into('<IQ', d, 0x7c, 1, 0x100)
    struct.pack_into('<Q', d, 0x110, 0x140)
    struct.pack_into('<Q', d, 0x148, 0x200)
    at = len(d)
    d += ctl + code
    struct.pack_into('<QQII', d, 0x208, at, at + len(ctl), len(code), len(ctl))
    struct.pack_into('<I', d, 0x1c, len(d))
    return bytes(d)


def make_kpky(blobs):
    """Minimal KPKy container wrapping BNSH shader blobs."""
    hdr = bytearray(0x40)
    hdr[:4] = b'KPKy'
    struct.pack_into('<I', hdr, 4, len(blobs))
    body = bytearray()
    for i, blob in enumerate(blobs):
        struct.pack_into('<I', hdr, 12 + i * 4, 0x40 + len(body))
        body += blob
    return bytes(hdr) + bytes(body)


def build_pkh_pk(entries):
    """Build a Shift/Marvelous (pkh_bytes, pk_bytes) pair.
    entries: [(hash_u32, raw_bytes, compress_bool, flags_u32)]."""
    pkh = bytearray(ss.SHIFT_PKH + struct.pack('>I', len(entries)))
    pk = bytearray()
    for h, raw, comp, flg in entries:
        off = len(pk)
        if comp:
            packed = zlib.compress(raw)
            pk += packed
            csize = len(packed)
        else:
            pk += raw
            csize = 0
        pkh += struct.pack('>IIQII', h, flg, off, len(raw), csize)
    return bytes(pkh), bytes(pk)


class ShiftPkhTest(unittest.TestCase):
    def test_extracts_compressed_kpky_and_stored_bnsh_and_skips_assets(self):
        st0 = stage(fz.VS, '1111222233334444')
        st1 = stage(fz.VS, '5555666677778888')
        st2 = stage(fz.VS, '9999aaaabbbbcccc')
        kpky = make_kpky([make_bnsh(st0), make_bnsh(st1)])
        stored_bnsh = make_bnsh(st2)
        bntx_fake = b'BNTX' + b'\0' * 32 + make_bnsh(stage(fz.VS, 'ddddeeeeffff0000'))
        pkh, pk = build_pkh_pk([
            (0x00010001, bntx_fake, True, 0),
            (0x00020002, kpky, True, 0),
            (0x00030003, stored_bnsh, False, 0),
            (0x00040004, b'', False, 0),
        ])
        with tempfile.TemporaryDirectory() as td:
            pkh_path = os.path.join(td, 'archive00.pkh')
            pk_path = os.path.join(td, 'archive00.pk')
            pfs_path = os.path.join(td, 'archive00.pfs')
            Path(pkh_path).write_bytes(pkh)
            Path(pk_path).write_bytes(pk)
            Path(pfs_path).write_bytes(b'\0' * 16)
            files = [
                (pkh_path, 'pack/archive00.pkh'),
                (pk_path, 'pack/archive00.pk'),
                (pfs_path, 'pack/archive00.pfs'),
            ]
            heads = {p: Path(p).read_bytes()[:64] for p, _ in files}
            jobs, consumed = ss.shift_pkh_jobs(files, heads, parts=2)
            self.assertEqual(consumed, {pkh_path, pk_path, pfs_path})
            found = []
            for path, rel, spec in jobs:
                self.assertEqual(spec[0], ss.SHIFT_PKH)
                ss.shift_pkh_shaders(path, rel, spec[1], found)
            got = ss.uniq_keys(found)
            want = ss.uniq_keys([('a', 'vs', *st0), ('b', 'vs', *st1), ('c', 'vs', *st2)])
            self.assertEqual(set(got), set(want))

    def test_rejects_malformed_pkh(self):
        cases = [
            ('short', ss.SHIFT_PKH + b'\0\0', 'shorter than its header'),
            ('size_mismatch', ss.SHIFT_PKH + struct.pack('>I', 2) + bytes(24), 'expected 56 for 2 entries'),
            ('flags', ss.SHIFT_PKH + struct.pack('>IIIQII', 1, 0x1, 1, 0, 4, 0), 'unexpected flags'),
            ('oob', ss.SHIFT_PKH + struct.pack('>IIIQII', 1, 0x1, 0, 100, 16, 0), 'lies outside .pk'),
        ]
        with tempfile.TemporaryDirectory() as td:
            pk_path = os.path.join(td, 'bad.pk')
            Path(pk_path).write_bytes(b'\0' * 32)
            for label, bad_pkh, expected in cases:
                with self.subTest(label=label):
                    pkh_path = os.path.join(td, 'bad.pkh')
                    Path(pkh_path).write_bytes(bad_pkh)
                    files = [(pkh_path, 'bad.pkh'), (pk_path, 'bad.pk')]
                    heads = {p: Path(p).read_bytes()[:64] for p, _ in files}
                    jobs, consumed = ss.shift_pkh_jobs(files, heads)
                    self.assertEqual(consumed, {pkh_path, pk_path})
                    self.assertEqual(len(jobs), 1)
                    self.assertIsNone(jobs[0][2][1])
                    self.assertIn(expected, jobs[0][2][2])


if __name__ == '__main__':
    unittest.main()
