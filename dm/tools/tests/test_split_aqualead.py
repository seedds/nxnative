"""shader_split: the Aqualead engine's ALLZ files and the ALLZ members of its ALAR archives (GitHub issue #4158) are decoded and searched for GLSLC outputs. No game files needed:
the streams are two worked out by hand from the format's description and random ones from the encoder below, which writes tokens and never reads the decoder."""
import contextlib
import io
import random
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/tools/fuzz'))
import fuzz_shader_split as fz
ss = fz.ss
import aqualead

LIMIT = 1 << 20


class Bits:
    """The stream: bits from the lowest of each byte up, literal bytes put after the last byte a bit went into"""
    def __init__(self): self.out, self.at, self.free = bytearray(), 0, 0

    def bit(self, v):
        if not self.free: self.at, self.free = len(self.out), 8; self.out.append(0)
        self.out[self.at] |= v << 8 - self.free; self.free -= 1

    def number(self, v, base):
        k, low = 0, 0   # k one bits cover the 2^(k + base) values from low
        while v >= low + (1 << k + base): low += 1 << k + base; k += 1
        for _ in range(k): self.bit(1)
        self.bit(0)
        for i in range(k + base): self.bit(v - low >> i & 1)


def stream(tokens, version, widths=(0, 10, 1), size=None):
    """→ (an ALLZ stream, what it decodes to). tokens: (run of bytes or b'', (distance, length) or None at the end); widths: length, distance, run"""
    b, plain = Bits(), bytearray()
    for i, (run, match) in enumerate(tokens):
        if i or not version: b.bit(0 if run else 1)
        if run: b.number(len(run) - 1, widths[2]); b.out += run; plain += run
        if match:
            b.number(match[0] - 1, widths[1]); b.number(match[1] - 3, widths[0])
            for _ in range(match[1]): plain.append(plain[-match[0]])
    return b'ALLZ' + bytes((version, *widths)) + struct.pack('<I', len(plain) if size is None else size) + b.out, bytes(plain)


def packed(data, version=0):   # data as an ALLZ stream with matches wherever the last 8 bytes occurred before
    tokens, run, seen, i = [], 0, {}, 0
    while i < len(data):
        j = seen.get(data[i:i + 8]); seen[data[i:i + 8]] = i
        if j is None or i + 8 > len(data) or not i: i += 1; continue
        n = 8
        while i + n < len(data) and data[j + n] == data[i + n]: n += 1
        tokens.append((data[run:i], (i - j, n))); i += n; run = i
    if run < len(data): tokens.append((data[run:], None))
    z, plain = stream(tokens, version); assert plain == data and len(z) < len(data)
    return z


class Decode(unittest.TestCase):
    def test_streams_worked_out_by_hand(self):
        # 'abc', a match 3 back of 6 bytes, 'd', with base widths 0 (length), 2 (distance) and 1 (run). In the order the bits are read:
        #   run 3 - 1 = 2      width 1 covers 0..1 with no one bit and 2..5 with one: 1, 0, then 0 in two bits: 0 0
        #   distance 3 - 1 = 2 width 2 covers 0..3 with no one bit: 0, then 2 in two bits, lowest first: 0 1
        #   length 6 - 3 = 3   width 0 covers 0, then 1..2, then 3..6 with two one bits: 1 1 0, then 0 in two bits: 0 0
        #   run 1 - 1 = 0      0, then 0 in one bit: 0
        # Version 0 has a 0 in front of the first run: 0 1000 001 | 'abc' | 11000 0 00 | 'd', the lowest bit first: 0x82 and 0x03
        # Version 1 has not: 1000 001 1 | 'abc' | 1000 0 00 . | 'd': 0xc1 and 0x01
        for version, body in ((0, b'\x82abc\x03d'), (1, b'\xc1abc\x01d')):
            z = b'ALLZ' + bytes((version, 0, 2, 1)) + b'\x0a\0\0\0' + body
            self.assertEqual(aqualead.decompress(z, 0, LIMIT), (b'abcabcabcd', len(z)))
            self.assertEqual(aqualead.decompress(b'before' + z + b'after', 6, LIMIT), (b'abcabcabcd', 6 + len(z)))
            self.assertEqual(stream([(b'abc', (3, 6)), (b'd', None)], version, (0, 2, 1)), (z, b'abcabcabcd'))

    def streams(self, count):
        rnd = random.Random(4158)
        for _ in range(count):
            tokens, o = [], 0
            for i in range(rnd.randint(1, 30)):
                run = rnd.randbytes(rnd.choice((0, 1, 2, 3, 9, 200))) if i else rnd.randbytes(rnd.randint(1, 40)); o += len(run)
                match = (rnd.randint(1, rnd.choice((1, min(o, 9), o))), rnd.choice((3, 4, 5, 20, 700))); tokens.append((run, match)); o += match[1]
            if rnd.random() < 0.5: tokens.append((rnd.randbytes(rnd.randint(1, 9)), None))
            yield rnd, *stream(tokens, rnd.randint(0, 1), [rnd.randint(0, 12) for _ in range(3)])

    def test_random_streams(self):
        for _, z, plain in self.streams(300): self.assertEqual(aqualead.decompress(z + b'\xff' * 30, 0, LIMIT), (plain, len(z)))

    def test_damaged_streams_are_named(self):
        for rnd, z, plain in self.streams(40):
            for n in (*range(12), *rnd.sample(range(12, len(z)), min(20, len(z) - 12))):
                with self.assertRaises(ValueError): aqualead.decompress(z[:n], 0, LIMIT)
            for _ in range(40):
                d = bytearray(z); d[rnd.randrange(4, len(d))] = rnd.randrange(256)
                with contextlib.suppress(ValueError): self.assertEqual(len(aqualead.decompress(bytes(d), 0, LIMIT)[0]), struct.unpack_from('<I', d, 8)[0])

    def test_each_refusal(self):
        ok = [(b'abc', (3, 6)), (b'd', None)]
        cases = [('no ALLZ header', b'ALAR' + bytes(20)), ('ALLZ version 2; 0 and 1 are known', stream(ok, 2)[0]), ('invalid ALLZ base widths 0, 25 and 1', stream(ok, 0, (0, 25, 1))[0]),
                 ('over its budget of 0x100000', stream(ok, 0, size=LIMIT + 1)[0]), ('run of 0x3 bytes passes the decoded size', stream(ok, 0, size=2)[0]),
                 ('match of 0x6 bytes passes the decoded size', stream(ok, 0, size=8)[0]), ('the ALLZ stream ends', stream(ok, 0, size=11)[0]),
                 ('too many bits', b'ALLZ' + bytes((1, 0, 0, 0)) + b'\x09\0\0\0' + b'\xff' * 30), ('reaches 0x1 bytes before the start', b'ALLZ' + bytes((1, 0, 0, 0)) + b'\x09\0\0\0' + b'\x02a' + bytes(4))]
        for why, z in cases:
            with self.subTest(why), self.assertRaisesRegex(ValueError, why): aqualead.decompress(z, 0, LIMIT)


VS, PS = fz.glslc([fz.VS]), fz.glslc([fz.PS])
KEYS = {ss.skey(*fz.VS): 'vs', ss.skey(*fz.PS): 'ps'}


def alar(*members): return b'ALAR\x03\0' + struct.pack('<H', len(members)) + bytes(56) + b''.join(m + bytes(-len(m) % 16) for m in members)


class Scan(unittest.TestCase):
    def scan(self, data, rel='shader/a.aar'):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / 'a.aar'; p.write_bytes(data); out = io.StringIO()
            with contextlib.redirect_stdout(out): _, uniq, _, extra = ss.scan_file((str(p), rel))
        return {k: (v[0], v[1]) for k, v in uniq.items()}, extra, out.getvalue()

    def test_a_compressed_archive_reads_as_the_stored_one(self):
        d = alar(VS, PS); stored = self.scan(d)
        self.assertEqual({k: st for k, (_, st) in stored[0].items()}, KEYS)
        for version in (0, 1): self.assertEqual(self.scan(packed(d, version)), stored)

    def test_compressed_members(self):
        d = alar(VS, packed(PS)); at = d.index(b'ALLZ'); want = {ss.skey(*fz.VS): (f'/shader/a.aar#GLSLC@{d.index(VS):#x}', 'vs'), ss.skey(*fz.PS): (f'/shader/a.aar#ALLZ@{at:#x}#GLSLC@0x0', 'ps')}
        self.assertEqual(self.scan(d), (want, {}, ''))
        with mock.patch.object(ss, 'GENERIC_READ_MAX', 64): self.assertEqual(self.scan(d), (want, {}, ''))       # a large file is mapped, not read

    def test_no_signature_stands_plain_in_the_file(self):
        head = VS[2:5]; z, plain = stream([(head + VS[:2], (5, 3)), (VS[5:], None)], 1); d = alar(z)   # the magic is half literal bytes, half a match
        self.assertEqual(plain, head + VS); self.assertFalse(any(n in d for n in ss.GENERIC_NEEDLES))
        for big in (ss.GENERIC_READ_MAX, 64):
            with mock.patch.object(ss, 'GENERIC_READ_MAX', big): self.assertEqual(self.scan(d), ({ss.skey(*fz.VS): ('/shader/a.aar#ALLZ@0x40#GLSLC@0x3', 'vs')}, {}, ''))

    def test_archives_in_archives(self):
        inner = alar(packed(VS), packed(PS)); z = stream([(inner, None)], 1)[0]   # the inner archive's streams stand whole among the literal bytes of the outer one: not read twice
        with mock.patch.object(ss, 'allz', wraps=ss.allz) as reads: found, extra, out = self.scan(alar(z, b'text ALLZ, no stream'))
        self.assertEqual(reads.call_count, 3)
        self.assertEqual(({k: st for k, (_, st) in found.items()}, extra, out), (KEYS, {}, ''))
        self.assertTrue(all(where.count('#ALLZ@') == 2 for where, _ in found.values()))

    def test_a_damaged_member_costs_only_itself(self):
        bad = bytearray(packed(VS)); bad[4] = 7
        found, extra, out = self.scan(alar(bad, VS, packed(PS)))
        self.assertEqual({k: st for k, (_, st) in found.items()}, KEYS)
        why = '/shader/a.aar#ALLZ@0x40: ALLZ version 7; 0 and 1 are known'
        self.assertEqual((extra, out), (('unreadable', why, 1), f'[RED] {why} (its shaders are left out)\n'))

    def test_a_damaged_file_is_named(self):
        found, extra, out = self.scan(packed(alar(VS, PS))[:-40])
        assert isinstance(extra, tuple)
        self.assertEqual((found, extra[0], extra[2]), ({}, 'unreadable', 1))
        self.assertRegex(out, r'^\[RED\] /shader/a\.aar: the ALLZ stream ends at 0x[0-9a-f]+, with 0x[0-9a-f]+ of the 0x[0-9a-f]+ bytes decoded \(its shaders are left out\)\n$')

    def test_the_budget_and_the_depth(self):
        with mock.patch.object(ss, 'GZIP_FLOOR', 0), mock.patch.object(ss, 'NEST', 1):
            self.assertRegex(self.scan(packed(alar(VS, PS)))[2], r'over its budget')
        with mock.patch.object(ss, 'GZIP_FLOOR', len(VS) + 9), mock.patch.object(ss, 'NEST', 1):   # room for one of the two members: a file's streams share it
            found, extra, _ = self.scan(alar(packed(VS), packed(PS)))
        assert isinstance(extra, tuple); self.assertEqual((len(found), extra[2]), (1, 1))
        d = alar(packed(VS))
        for _ in range(3): d = alar(stream([(d, None)], 0)[0])
        with mock.patch.object(ss, 'NEST', 2): self.assertRegex(self.scan(d)[2], r'archives nested more than 2 deep')
        self.assertEqual(len(self.scan(d)[0]), 1)


if __name__ == '__main__':
    unittest.main()
