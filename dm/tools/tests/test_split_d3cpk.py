"""Diablo III's console packages (d3cpk.py) decode their sub-blocks through table 3 — including cut eof=False sub-block streams, 0x8000 CBC-XOR scrambled records, byte-offset
patch headers, v6/BE headers and uncompressed packages — stitch shaders across sub-block and job boundaries, and name truncated control sections or damaged sub-blocks. Synthetic bytes only."""
import contextlib
import io
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

from dm.tools.tests.test_split_gzip import REPO, fz, ss

sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
import d3cpk  # noqa: E402

CTL_LEN = 0x850   # 2.7.7's control sections


def stage(sph_type):
    ctl, code = fz.stage(sph_type)
    ctl = bytearray(ctl[:CTL_LEN]); struct.pack_into('<I', ctl, 0x20, CTL_LEN)
    return bytes(ctl), code


VS, PS = stage(0x0461), stage(0x1462)
PS2 = stage(0x1462 | 0x10000)


def sno(*stages, pad=0x24):
    """An SNO asset: its 0xdeadbeef header, other data, then each stage's control section directly followed by its code area."""
    body = bytearray(struct.pack('<4I', 0xdeadbeef, 37, 1, 0) + bytes(pad))
    for ctl, code in stages: body += ctl + code + bytes(0x10)
    return bytes(body)


def scramble(buf):
    """Forward 8-byte CBC-XOR matching main+0x762f8c (inverse of d3cpk.unscramble)."""
    out = bytearray(len(buf))
    key = struct.unpack('<Q', d3cpk.XOR_KEY)[0]
    for i, p in enumerate(buf):
        c = p ^ (key & 0xff)
        out[i] = c
        key = ((key >> 8) | (c << 56)) & 0xffffffffffffffff
    return bytes(out)


def pack_bits(vals, width):
    """Pack MSB-first width-bit unsigned integers (inverse of d3cpk._unpack_bits)."""
    total_bits = len(vals) * width
    out = bytearray((total_bits + 7) >> 3)
    bp = 0
    for v in vals:
        for shift in range(width - 1, -1, -1):
            if (v >> shift) & 1:
                out[bp >> 3] |= 1 << (7 - (bp & 7))
            bp += 1
    return bytes(out)


def rec(data, *, scrambled=False, cut=False, trailing_byte=False, be=False):
    """One {u32 decoded_len, u16 stored_raw, zlib} record. cut=True emits an eof=False stream (Z_SYNC_FLUSH); trailing_byte adds extra deflate payload past decoded_len."""
    if cut:
        co = zlib.compressobj(9)
        z = co.compress(data + (b'\x55' if trailing_byte else b'')) + co.flush(zlib.Z_SYNC_FLUSH)
    else:
        z = zlib.compress(data, 9)
    st = len(z)
    if scrambled:
        z = scramble(z)
        st |= 0x8000
    return struct.pack('>IH' if be else '<IH', len(data), st) + z


def package(subblocks, *, flags=2, version=7, be=False, b4=24, sec=0x10000, sub=0x4000):
    """Build a synthetic Diablo III console package from [(decoded_len, raw_subblock_bytes), ...]."""
    e = '>' if be else '<'
    head_len = d3cpk.HEAD_V7 if version == 7 else d3cpk.HEAD_V6
    offs = []
    cur = 0
    for n, _ in subblocks:
        offs.append(cur)
        cur += n
    total_sz = cur
    t3 = pack_bits(offs, b4) if (flags & 2) and subblocks else b''
    if flags & 8:
        data_start = head_len + len(t3)
        doff = data_start
    else:
        doff = max(1, (head_len + len(t3) + sec - 1) // sec)
        data_start = doff * sec
    head = bytearray(head_len)
    magic = d3cpk.MAGIC_BE if be else d3cpk.MAGIC
    head[:4] = magic
    struct.pack_into(e + 'IQIIIIIIIIIII', head, 4, version, total_sz, flags, 0, 0, doff, 0, 0, 0, b4, 0, 0, 0)
    if version == 7:
        struct.pack_into(e + 'II', head, 0x3c, sec, sub)
    out = bytearray(head) + t3
    out += bytes(data_start - len(out))
    for i, (_, raw) in enumerate(subblocks):
        if len(raw) > sub: raise ValueError('sub-block overflows subblock size')
        out += raw
        if i + 1 < len(subblocks) or (flags & 2):
            out += bytes(sub - len(raw))
    return bytes(out)


class D3Package(unittest.TestCase):
    def scan(self, data, ranges=None, name='ClientCommon.cpk'):
        with tempfile.TemporaryDirectory() as t, contextlib.redirect_stdout(io.StringIO()) as log:
            path = Path(t) / name; path.write_bytes(data)
            jobs, paths = ss.d3cpk_jobs([(str(path), f'CPKs/{name}')])
            self.assertEqual(paths, {str(path)})
            if ranges is not None: jobs = [(str(path), f'CPKs/{name}', (ss.D3CPK, a, b)) for a, b in ranges]
            keys = {}
            for job in jobs:
                _, found, _, extra = ss.scan_file(job)
                self.assertEqual(extra, {})
                keys.update(found)
        return keys, log.getvalue()

    def test_shaders_across_subblocks_and_xor(self):
        # Mix plain, 0x8000 XOR-scrambled, and eof=False sub-block-cut streams (plus a duplicate PS).
        s1 = sno(VS, PS)
        s2 = sno(PS, pad=0x200)
        s3 = sno(PS2, pad=0x40)
        half = len(s3) // 2
        data = package([
            (len(s1), rec(s1)),
            (len(s2), rec(s2, scrambled=True)),
            (half, rec(s3[:half], cut=True, trailing_byte=True)),
            (len(s3) - half, rec(s3[half:], scrambled=True)),
        ])
        keys, log = self.scan(data)
        self.assertEqual(sorted(v[1] for v in keys.values()), ['ps', 'ps', 'vs'])
        self.assertEqual(log, '')
        self.assertTrue(all('#D3@' in v[0] for v in keys.values()))

    def test_straddling_subblock_and_job_boundaries(self):
        # Place three shaders so CTL_MAGIC, a control section, and a code area each straddle a sub-block boundary.
        blob = bytearray(sno(VS, pad=0x20))
        ctl_at_1 = len(blob)
        blob += PS[0] + PS[1] + bytes(0x30)
        ctl_at_2 = len(blob)
        blob += PS2[0] + PS2[1] + bytes(0x10)
        # Sub-block cuts: 2 bytes into PS's CTL_MAGIC, mid-control of PS2, mid-code of PS2.
        cuts = [ctl_at_1 + 2, ctl_at_2 + 0x200, ctl_at_2 + CTL_LEN + 0x40]
        parts = [bytes(blob[:cuts[0]]), bytes(blob[cuts[0]:cuts[1]]), bytes(blob[cuts[1]:cuts[2]]), bytes(blob[cuts[2]:])]
        data = package([
            (len(parts[0]), rec(parts[0], cut=True)),
            (len(parts[1]), rec(parts[1], cut=True, scrambled=True, trailing_byte=True)),
            (len(parts[2]), rec(parts[2], cut=True)),
            (len(parts[3]), rec(parts[3])),
        ])
        whole, log = self.scan(data, [(0, 4)])
        self.assertEqual(len(whole), 3); self.assertEqual(log, '')
        # Single-sub-block jobs and every 2-way split must produce the exact same keys and labels.
        per_sub, log = self.scan(data, [(i, i + 1) for i in range(4)])
        self.assertEqual(per_sub, whole); self.assertEqual(log, '')
        for cut in range(1, 4):
            with self.subTest(cut=cut):
                split, log = self.scan(data, [(0, cut), (cut, 4)])
                self.assertEqual(split, whole); self.assertEqual(log, '')

    def test_patch_byte_offset_v6_uncompressed_and_be(self):
        body = sno(VS, PS)
        # Patch CPK (flags=0xa: byte-offset doff + compressed) with b4=30.
        keys, log = self.scan(package([(len(body), rec(body, scrambled=True))], flags=0xa, b4=30))
        self.assertEqual(sorted(v[1] for v in keys.values()), ['ps', 'vs']); self.assertEqual(log, '')
        # Version 6 (0x40 header) and big-endian magic.
        for version, be in ((6, False), (7, True)):
            with self.subTest(version=version, be=be):
                keys, log = self.scan(package([(len(body), rec(body, be=be))], version=version, be=be))
                self.assertEqual(sorted(v[1] for v in keys.values()), ['ps', 'vs']); self.assertEqual(log, '')
        # Uncompressed package (flags=0): raw bytes across two sub-blocks.
        mid = len(body) // 2
        keys, log = self.scan(package([(mid, body[:mid]), (len(body) - mid, body[mid:])], flags=0, sub=mid))
        self.assertEqual(sorted(v[1] for v in keys.values()), ['ps', 'vs']); self.assertEqual(log, '')

    def test_cut_code_area_named(self):
        ctl, code = VS
        good = sno(PS)
        trunc = struct.pack('<4I', 0xdeadbeef, 37, 1, 0) + ctl + code[:0x40]
        data = package([(len(good), rec(good)), (len(trunc), rec(trunc))])
        keys, log = self.scan(data)
        self.assertEqual([v[1] for v in keys.values()], ['ps'])
        self.assertIn('[RED] /CPKs/ClientCommon.cpk', log)
        self.assertIn('1 control section(s) not followed by their code area', log)

    def test_damaged_subblock_named(self):
        good = sno(VS)
        bad_rec = struct.pack('<IH', len(good) + 1, len(zlib.compress(good, 9))) + zlib.compress(good, 9)
        data = package([(len(good) + 1, bad_rec)])
        keys, log = self.scan(data)
        self.assertEqual(keys, {})
        self.assertIn('[RED] /CPKs/ClientCommon.cpk', log)

    def test_not_a_package(self):
        self.assertTrue(d3cpk.is_d3cpk(d3cpk.MAGIC + struct.pack('<I', 7)))
        self.assertTrue(d3cpk.is_d3cpk(d3cpk.MAGIC_BE + struct.pack('>I', 6)))
        self.assertFalse(d3cpk.is_d3cpk(b'CPK \0\0\0\0'))
        self.assertFalse(d3cpk.is_d3cpk(d3cpk.MAGIC + struct.pack('<I', 8)))


if __name__ == '__main__':
    unittest.main()
