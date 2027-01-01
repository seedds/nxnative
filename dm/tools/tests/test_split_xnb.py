#!/usr/bin/env python3
"""Unit and integration tests for MonoGame XNB/LZX decompression (dm/gfx/tools/split/mgfx.py)."""
import contextlib
import io
from pathlib import Path
import struct
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
sys.path[:0] = [
    str(REPO / 'dm/gfx/tools'),
    str(REPO / 'dm/tools'),
    str(REPO / 'dm/tools/fuzz'),
]
import fuzz_shader_split as fz   # noqa: E402
import tool_inputs   # noqa: E402
from split import mgfx as split_mgfx   # noqa: E402

ss = fz.ss


class _BitWriter:
    """Pack LZX big-endian bits into 16-bit little-endian words (inverse of LzxState._ensure)."""
    def __init__(self):
        self.words = bytearray()
        self.buf = 0
        self.nbits = 0

    def put(self, val, n):
        self.buf = (self.buf << n) | (val & ((1 << n) - 1))
        self.nbits += n
        while self.nbits >= 16:
            shift = self.nbits - 16
            word = (self.buf >> shift) & 0xffff
            self.words += struct.pack('<H', word)
            self.nbits -= 16
            self.buf &= (1 << self.nbits) - 1

    def align_16(self):
        if self.nbits:
            self.put(0, 16 - self.nbits)

    def bytes(self):
        self.align_16()
        return bytes(self.words)


def _lzx_uncompressed_frame(payload: bytes, *, first: bool) -> bytes:
    """Encode one XNB 0xff-framed LZX block using LZX block type 3 (uncompressed)."""
    bw = _BitWriter()
    if first:
        bw.put(0, 1)  # no Intel E8 filesize header
    bw.put(3, 3)  # block_type = 3 (uncompressed)
    bw.put(len(payload), 24)
    # LzxState._ensure(16) + align consumes the next 16-bit word boundary; pad with R0/R1/R2 + raw bytes.
    raw = bw.bytes() + struct.pack('<III', 1, 1, 1) + payload
    if len(payload) & 1:
        raw += b'\x00'
    return b'\xff' + struct.pack('>HH', len(payload), len(raw)) + raw


def _make_lzx_xnb(frames: list[bytes], dec_size: int) -> bytes:
    body = b''.join(frames)
    return b'XNBS\x05\x80' + struct.pack('<II', 14 + len(body), dec_size) + body


def _make_lz4_literals(payload: bytes) -> bytes:
    """Encode payload as a single raw LZ4 literal-only block."""
    n = len(payload)
    if n < 15:
        return bytes([n << 4]) + payload
    rem = n - 15
    ext = bytearray()
    while rem >= 255:
        ext.append(255)
        rem -= 255
    ext.append(rem)
    return bytes([0xf0]) + bytes(ext) + payload


def _net_str(raw: bytes) -> bytes:
    out, n = bytearray(), len(raw)
    while True:
        b = n & 0x7f
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out) + raw


def _mgfx_v10_effect() -> bytes:
    """Build a spec-accurate MonoGame MGFX v10 effect holding one vertex shader and one pixel shader."""
    out = bytearray(b'MGFX')
    out += struct.pack('<BBI', 10, 0x28, 0x12345678)
    out += struct.pack('<i', 1) + _net_str(b'global') + struct.pack('<hi', 16, 1) + struct.pack('<iH', 0, 0)
    out += struct.pack('<i', 2)
    for is_vs, (ctl, code) in ((1, fz.VS), (0, fz.PS)):
        bc = struct.pack('<I', len(ctl)) + ctl + struct.pack('<I', len(code)) + code
        out += struct.pack('<BI', is_vs, len(bc)) + bc + bytes((0, 1, 0, 0))
    out += struct.pack('<i', 1) + bytes((0, 3)) + _net_str(b'Tint') + _net_str(b'') + struct.pack('<i', 0) + bytes((1, 4))
    out += struct.pack('<ii', 0, 0) + bytes(16)
    out += struct.pack('<i', 1) + _net_str(b'Main') + struct.pack('<ii', 0, 1)
    out += _net_str(b'P0') + struct.pack('<iii', 0, 0, 1) + bytes((0, 0, 0))
    out += b'MGFX'
    return bytes(out)


class SplitXnbTests(unittest.TestCase):
    def test_identity_and_package_wiring(self):
        self.assertIs(ss.LzxError, split_mgfx.LzxError)
        self.assertIs(ss.LzxState, split_mgfx.LzxState)
        self.assertIs(ss.xnb_decompress, split_mgfx.xnb_decompress)
        tracked = set(tool_inputs.shader_split_files(REPO))
        self.assertIn(REPO / 'dm/gfx/tools/split/__init__.py', tracked)
        self.assertIn(REPO / 'dm/gfx/tools/split/mgfx.py', tracked)

    def test_two_block_lzx_first_block_vs_full(self):
        b1 = b'HEADER-BLOCK-1:' + b'A' * 31
        b2 = b'BODY-BLOCK-2:' + b'B' * 45
        xnb = _make_lzx_xnb([
            _lzx_uncompressed_frame(b1, first=True),
            _lzx_uncompressed_frame(b2, first=False),
        ], len(b1) + len(b2))
        self.assertEqual(split_mgfx.xnb_decompress(xnb, first_block=True), b1)
        self.assertEqual(split_mgfx.xnb_decompress(xnb, first_block=False), b1 + b2)

    def test_lz4_and_uncompressed_xnb(self):
        payload = b'MonoGame.Effect.Payload' * 4
        lz4_body = _make_lz4_literals(payload)
        xnb_lz4 = b'XNBS\x05\x40' + struct.pack('<II', 14 + len(lz4_body), len(payload)) + lz4_body
        self.assertEqual(split_mgfx.xnb_decompress(xnb_lz4), payload)
        xnb_raw = b'XNBS\x05\x00' + struct.pack('<II', 14 + len(payload), len(payload)) + payload
        self.assertEqual(split_mgfx.xnb_decompress(xnb_raw), payload)

    def test_invalid_or_truncated_lzx_raises_lzx_error(self):
        # Block type 0 is invalid in LZX.
        bw = _BitWriter()
        bw.put(0, 1)  # no E8
        bw.put(0, 3)  # invalid block type 0
        bw.put(16, 24)
        bad_raw = bw.bytes()
        bad_frame = b'\xff' + struct.pack('>HH', 16, len(bad_raw)) + bad_raw
        with self.assertRaises(split_mgfx.LzxError):
            split_mgfx.xnb_decompress(_make_lzx_xnb([bad_frame], 16))

        # Truncated uncompressed LZX payload raises LzxError.
        good_frame = _lzx_uncompressed_frame(b'0123456789abcdef', first=True)
        trunc_raw = good_frame[5:-6]
        trunc_frame = b'\xff' + struct.pack('>HH', 16, len(trunc_raw)) + trunc_raw
        with self.assertRaises(split_mgfx.LzxError):
            split_mgfx.xnb_decompress(_make_lzx_xnb([trunc_frame], 16))

    def test_scan_file_lzx_first_block_probe_and_effect_handling(self):
        # 1. Non-effect with corrupt second block is skipped cleanly on the first-block probe.
        non_eff_b1 = b'\x01' + _net_str(b'Microsoft.Xna.Framework.Content.Texture2DReader') + bytes(16)
        bw = _BitWriter(); bw.put(0, 3); bw.put(16, 24)
        bad_b2 = b'\xff' + struct.pack('>HH', 16, len(bw.bytes())) + bw.bytes()
        non_eff_xnb = _make_lzx_xnb([
            _lzx_uncompressed_frame(non_eff_b1, first=True),
            bad_b2,
        ], len(non_eff_b1) + 16)

        # 2. Valid 2-block LZX EffectReader file decodes both blocks and extracts VS + PS.
        effect = _mgfx_v10_effect()
        eff_hdr = b'\x01' + _net_str(b'Microsoft.Xna.Framework.Content.EffectReader, MonoGame.Framework') + bytes(4) + b'\x00\x01' + struct.pack('<I', len(effect))
        eff_b1 = eff_hdr + effect[:64]
        eff_b2 = effect[64:]
        eff_xnb = _make_lzx_xnb([
            _lzx_uncompressed_frame(eff_b1, first=True),
            _lzx_uncompressed_frame(eff_b2, first=False),
        ], len(eff_b1) + len(eff_b2))

        # 3. Damaged 2-block LZX EffectReader file fails closed as unreadable with [RED].
        bad_eff_xnb = _make_lzx_xnb([
            _lzx_uncompressed_frame(eff_hdr, first=True),
            bad_b2,
        ], len(eff_hdr) + 16)

        with tempfile.TemporaryDirectory() as tmp:
            p_tex = Path(tmp) / 'Sprite.xnb'
            p_eff = Path(tmp) / 'Shader.xnb'
            p_bad = Path(tmp) / 'Broken.xnb'
            p_tex.write_bytes(non_eff_xnb)
            p_eff.write_bytes(eff_xnb)
            p_bad.write_bytes(bad_eff_xnb)

            with contextlib.redirect_stdout(io.StringIO()) as log_tex:
                _, s_tex, p_pairs, e_tex = ss.scan_file((str(p_tex), 'Content/Sprite.xnb'))
            self.assertEqual((s_tex, p_pairs, e_tex, log_tex.getvalue()), ({}, set(), {}, ''))

            with contextlib.redirect_stdout(io.StringIO()) as log_eff:
                _, s_eff, _, e_eff = ss.scan_file((str(p_eff), 'Content/Shader.xnb'))
            self.assertEqual({row[1] for row in s_eff.values()}, {'vs', 'ps'})
            self.assertEqual((e_eff, log_eff.getvalue()), ({}, ''))

            with contextlib.redirect_stdout(io.StringIO()) as log_bad:
                _, s_bad, p_bad_pairs, e_bad = ss.scan_file((str(p_bad), 'Content/Broken.xnb'))
            self.assertEqual((s_bad, p_bad_pairs), ({}, set()))
            self.assertIsInstance(e_bad, tuple)
            self.assertEqual(e_bad[0], 'unreadable')
            self.assertIn('[RED]', log_bad.getvalue())


if __name__ == '__main__':
    unittest.main()
