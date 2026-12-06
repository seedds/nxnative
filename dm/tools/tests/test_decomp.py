"""Unit tests for shared zstd and LZ4 block decompression helpers (dm/tools/decomp.py)."""
import builtins
import importlib
from pathlib import Path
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


if __name__ == '__main__':
    unittest.main()
