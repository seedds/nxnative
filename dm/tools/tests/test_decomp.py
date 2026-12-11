"""Unit tests for shared zstd and LZ4 block decompression helpers (dm/tools/decomp.py)."""
import builtins
import importlib
from pathlib import Path
import struct
import sys
import unittest
from unittest import mock

import lz4.block

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/tools'))
import decomp


class ZstdModTests(unittest.TestCase):
    def setUp(self):
        self._saved = decomp._ZSTD
        self.addCleanup(setattr, decomp, '_ZSTD', self._saved)

    def test_caches_resolved_module(self):
        decomp._ZSTD = None
        sentinel = object()
        real_import = builtins.__import__

        def fake_import(name, *args, **kwargs):
            if name == 'compression':
                raise ImportError('no stdlib compression')
            return real_import(name, *args, **kwargs)

        with mock.patch.object(builtins, '__import__', side_effect=fake_import), \
             mock.patch.object(importlib, 'import_module', return_value=sentinel) as imp:
            self.assertIs(decomp.zstd_mod(), sentinel)
            self.assertIs(decomp.zstd_mod(), sentinel)
            imp.assert_called_once_with('backports.zstd')

    def test_missing_raises_or_exits(self):
        decomp._ZSTD = None
        real_import = builtins.__import__

        def fake_import(name, *args, **kwargs):
            if name == 'compression':
                raise ImportError('no stdlib compression')
            return real_import(name, *args, **kwargs)

        with mock.patch.object(builtins, '__import__', side_effect=fake_import), \
             mock.patch.object(importlib, 'import_module', side_effect=ImportError('no backports.zstd')):
            with self.assertRaises(ImportError):
                decomp.zstd_mod()
            with self.assertRaisesRegex(SystemExit, r'^\[RED\] Python \d+\.\d+ has no compression\.zstd'):
                decomp.zstd_mod(exit_on_missing=True)


class ZstdBlockTests(unittest.TestCase):
    def _zstd(self):
        try:
            return decomp.zstd_mod()
        except ImportError:
            self.skipTest('zstd module not installed in this Python')

    def test_round_trip_and_no_content_size(self):
        zstd = self._zstd()
        raw = b'LSLG' + bytes(range(256)) * 4
        self.assertEqual(decomp.zstd_block(zstd.compress(raw), len(raw)), raw)
        c = zstd.ZstdCompressor()
        stream = c.compress(raw) + c.flush()
        self.assertEqual(decomp.zstd_block(stream, len(raw)), raw)
        self.assertEqual(decomp.zstd_block(zstd.compress(b''), 0), b'')

    def test_rejects_bad_sizes_and_frames(self):
        zstd = self._zstd()
        raw = b'abcdef0123456789' * 32
        frame = zstd.compress(raw)
        for data, size in (
            (frame, -1),
            (frame, len(raw) - 1),
            (frame, len(raw) + 1),
            (frame[:-1], len(raw)),
            (frame + b'extra', len(raw)),
            (zstd.compress(b''), 1),
        ):
            with self.subTest(stored=len(data), size=size), self.assertRaises(zstd.ZstdError):
                decomp.zstd_block(data, size)


class Lz4BlockTests(unittest.TestCase):
    def test_round_trip_and_empty(self):
        raw = b'shader-bytes-' * 64
        comp = lz4.block.compress(raw, store_size=False)
        self.assertEqual(decomp.lz4_block(comp, len(raw)), raw)
        self.assertEqual(decomp.lz4_block(b'', 0), b'')
        self.assertEqual(decomp.lz4_block(lz4.block.compress(b'', store_size=False), 0), b'')

    def test_zero_size_rejects_corrupt_input(self):
        with self.assertRaisesRegex(ValueError, 'invalid LZ4 block'):
            decomp.lz4_block(b'garbage', 0)

    def test_rejects_negative_and_bomb_before_allocation(self):
        with mock.patch.object(lz4.block, 'decompress', side_effect=AssertionError('must reject before allocation')):
            with self.assertRaisesRegex(ValueError, 'negative LZ4 block size'):
                decomp.lz4_block(b'\x00', -1)
            with self.assertRaisesRegex(ValueError, 'file.pak:.*would expand to 256.*255 to 1'):
                decomp.lz4_block(b'\x00', decomp.LZ4_MAX_RATIO + 1, where='file.pak')
            with self.assertRaisesRegex(ValueError, 'of 0 bytes that would expand to 1'):
                decomp.lz4_block(b'', 1)

    def test_corrupt_block_raises_value_error(self):
        with self.assertRaisesRegex(ValueError, 'test.bin: invalid LZ4 block'):
            decomp.lz4_block(b'\xff\xff\xff', 64, where='test.bin')

    def test_check_size_flag(self):
        raw = b'hello world! ' * 16
        comp = lz4.block.compress(raw, store_size=False)
        with self.assertRaisesRegex(ValueError, 'expected'):
            decomp.lz4_block(comp, len(raw) + 16, check_size=True)
        self.assertEqual(decomp.lz4_block(comp, len(raw) + 16, check_size=False), raw)

    def test_dictionary_parameter(self):
        preset = b'common-prefix-dictionary-data-' * 8
        raw = preset + b'tail-payload-1234567890'
        comp = lz4.block.compress(raw, store_size=False, dict=preset)
        self.assertEqual(decomp.lz4_block(comp, len(raw), dictionary=preset), raw)

    def test_base_exception_propagates(self):
        class FakeOversized(BaseException):
            pass

        with mock.patch.object(lz4.block, 'decompress', side_effect=FakeOversized('too big')):
            with self.assertRaises(FakeOversized):
                decomp.lz4_block(b'\x00' * 8, 8)

    def test_uepak_lz4_error_keeps_pak_context(self):
        gfx_tools = str(REPO / 'dm/gfx/tools')
        if gfx_tools not in sys.path:
            sys.path.insert(0, gfx_tools)
        import uepak

        pak = object.__new__(uepak.Pak)
        pak.path = 'test.pak'
        entry = dict(off=0, raw=64, size=3, method='LZ4', encrypted=False, block_size=64, blocks=[(0, 3)])
        with mock.patch.object(pak, 'entry', return_value=entry), \
             mock.patch.object(pak, 'read_at', return_value=b'\xff\xff\xff'):
            with self.assertRaisesRegex(ValueError, r'^test\.pak: a/b\.bin block 0 does not decode \(invalid LZ4 block:'):
                pak.read('a/b.bin')


def _sarc(members, order='<'):
    names = bytearray()
    entries = bytearray()
    payload = bytearray()
    for name, body in members:
        name_off = len(names)
        names.extend(name + b'\0')
        names.extend(bytes((-len(names)) & 3))
        start = len(payload)
        payload.extend(body)
        payload.extend(bytes((-len(payload)) & 7))
        entries.extend(struct.pack(order + 'IIII', 0, (1 << 24) | (name_off // 4), start, start + len(body)))
    sfnt = b'SFNT' + struct.pack(order + 'HH', 8, 0) + bytes(names)
    data_off = (0x14 + 12 + len(entries) + len(sfnt) + 7) & ~7
    out = bytearray(data_off + len(payload))
    out[:4] = b'SARC'
    struct.pack_into(order + 'HHIII', out, 4, 0x14, 0xfeff, len(out), data_off, 0x100)
    out[0x14:0x18] = b'SFAT'
    struct.pack_into(order + 'HHI', out, 0x18, 12, len(members), 0x65)
    out[0x20:0x20 + len(entries)] = entries
    out[0x20 + len(entries):0x20 + len(entries) + len(sfnt)] = sfnt
    out[data_off:data_off + len(payload)] = payload
    return bytes(out)


class ZstdDictHelpersTests(unittest.TestCase):
    def test_zs_dict_id_layouts_and_truncation(self):
        magic = decomp.ZSTD_MAGIC
        self.assertEqual(decomp.zs_dict_id(b''), 0)
        self.assertEqual(decomp.zs_dict_id(b'NOPE\x23\x01\x02\x03\x04'), 0)
        # Single-segment flag set (bit 5): dict ID starts at offset 5.
        self.assertEqual(decomp.zs_dict_id(magic + bytes([0x20])), 0)
        self.assertEqual(decomp.zs_dict_id(magic + bytes([0x21, 0x2a])), 0x2a)
        self.assertEqual(decomp.zs_dict_id(magic + bytes([0x22]) + struct.pack('<H', 0x1234)), 0x1234)
        self.assertEqual(decomp.zs_dict_id(magic + bytes([0x23]) + struct.pack('<I', 0x01020304)), 0x01020304)
        # Window descriptor present (bit 5 clear): dict ID starts at offset 6.
        self.assertEqual(decomp.zs_dict_id(magic + bytes([0x01, 0xaa, 0x07])), 7)
        self.assertEqual(decomp.zs_dict_id(magic + bytes([0x03, 0xaa]) + struct.pack('<I', 0xdeadbeef)), 0xdeadbeef)
        # Truncated dictionary ID returns 0 instead of raising or reading short bytes.
        self.assertEqual(decomp.zs_dict_id(magic + bytes([0x23, 0x01, 0x02])), 0)
        self.assertEqual(decomp.zs_dict_id(magic + bytes([0x01, 0xaa])), 0)

    def test_sarc_zs_dicts_endianness_and_validation(self):
        d1 = decomp.ZDICT_MAGIC + struct.pack('<I', 1) + b'dict-one'
        d2 = decomp.ZDICT_MAGIC + struct.pack('<I', 99) + b'dict-ninety-nine'
        for order in ('<', '>'):
            with self.subTest(order=order):
                arc = _sarc([(b'zs.zsdic', d1), (b'readme.txt', b'not a dict'), (b'pack.zsdic', d2)], order=order)
                self.assertEqual(decomp.sarc_zs_dicts(arc), {1: d1, 99: d2})
        # Reject non-SARC, bad BOM, bad SFAT, and out-of-bounds member ranges.
        with self.assertRaisesRegex(ValueError, 'not a SARC'):
            decomp.sarc_zs_dicts(b'NOPE' + bytes(0x20))
        bad_bom = bytearray(_sarc([(b'zs.zsdic', d1)]))
        bad_bom[6:8] = b'\x12\x34'
        with self.assertRaisesRegex(ValueError, 'byte-order mark'):
            decomp.sarc_zs_dicts(bytes(bad_bom))
        bad_range = bytearray(_sarc([(b'zs.zsdic', d1)]))
        struct.pack_into('<I', bad_range, 0x2c, 0x10000)
        with self.assertRaisesRegex(ValueError, 'lies outside'):
            decomp.sarc_zs_dicts(bytes(bad_range))


class Yaz0Tests(unittest.TestCase):
    @staticmethod
    def _yaz0_literals(data):
        out = bytearray(b'Yaz0' + struct.pack('>III', len(data), 0, 0))
        for i in range(0, len(data), 8):
            chunk = data[i:i + 8]
            out.append(0xff)
            out += chunk
        return bytes(out)

    def test_round_trip_and_backreference_native_and_python(self):
        # 4 literals 'ABCD', then back-reference distance 4 length 12 (overlapping repeat -> 'ABCD' * 4), plus extended length 0x14 (distance 2 -> 'CD' * 10).
        stream = b'Yaz0' + struct.pack('>III', 36, 0, 0) + bytes([0xf0, 65, 66, 67, 68, 0xa0, 0x03, 0x00, 0x01, 0x02])
        expected = b'ABCD' * 4 + b'CD' * 10
        self.assertEqual(decomp.yaz0_decompress(stream), expected)
        with mock.patch.object(decomp, '_yaz0_native', return_value=None):
            self.assertEqual(decomp.yaz0_decompress(stream), expected)
        lit = self._yaz0_literals(b'hello yaz0 world!')
        self.assertEqual(decomp.yaz0_decompress(lit), b'hello yaz0 world!')
        self.assertEqual(decomp.yaz0_decompress(b'Yaz0' + bytes(12)), b'')

    def test_rejects_bad_magic_bomb_and_truncation(self):
        with self.assertRaisesRegex(ValueError, 'not a Yaz0'):
            decomp.yaz0_decompress(b'NOPE' + bytes(16))
        with self.assertRaisesRegex(ValueError, 'exceeds'):
            decomp.yaz0_decompress(b'Yaz0' + struct.pack('>III', 1000, 0, 0) + b'\xff\x00', where='a.snro')
        with self.assertRaisesRegex(ValueError, 'truncated'):
            decomp.yaz0_decompress(b'Yaz0' + struct.pack('>III', 10, 0, 0) + b'\xff\x41', where='b.snro')


if __name__ == '__main__':
    unittest.main()
