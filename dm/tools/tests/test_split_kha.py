"""shader_split: Kha / Kinc NVN shaders embedded in main as Haxe Unserializer Bytes strings (kha_shaders). No game files needed."""
import struct
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/tools/fuzz'))
import fuzz_shader_split as fz

ss = fz.ss
HAXE_B64 = b'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789%:'


def haxe_b64_encode(data: bytes) -> bytes:
    """Encode bytes using Haxe Serializer's unpadded A-Za-z0-9%: alphabet."""
    out = bytearray()
    n = len(data)
    i = 0
    while i + 2 < n:
        a, b, c = data[i], data[i + 1], data[i + 2]
        out.append(HAXE_B64[a >> 2])
        out.append(HAXE_B64[((a & 3) << 4) | (b >> 4)])
        out.append(HAXE_B64[((b & 15) << 2) | (c >> 6)])
        out.append(HAXE_B64[c & 63])
        i += 3
    rem = n - i
    if rem == 1:
        a = data[i]
        out.append(HAXE_B64[a >> 2])
        out.append(HAXE_B64[(a & 3) << 4])
    elif rem == 2:
        a, b = data[i], data[i + 1]
        out.append(HAXE_B64[a >> 2])
        out.append(HAXE_B64[((a & 3) << 4) | (b >> 4)])
        out.append(HAXE_B64[(b & 15) << 2])
    return bytes(out)


def kha_blob(ctl: bytes, code: bytes, tail: bytes = b'\x01\x00tex\x00\x00') -> bytes:
    raw = struct.pack('<I', len(ctl)) + ctl + struct.pack('<I', len(code)) + code + tail
    enc = haxe_b64_encode(raw)
    return f's{len(enc)}:'.encode() + enc + b'\x00'


class KhaShaders(unittest.TestCase):
    def test_haxe_b64_roundtrip_all_remainders(self):
        for payload in (b'', b'a', b'ab', b'abc', bytes(range(256))):
            self.assertEqual(ss.haxe_b64_decode(haxe_b64_encode(payload)), payload)
        with self.assertRaises(ValueError):
            ss.haxe_b64_decode(b'A')

    def test_extracts_vertex_and_pixel_shaders_from_main(self):
        img = b'\x00prefix\x00' + kha_blob(*fz.VS) + b'gap' + kha_blob(*fz.PS) + b'\x00suffix'
        self.assertIn(ss.KHA_SHADER_MAGIC, img)
        rows = ss.kha_shaders(img, 'main')
        self.assertEqual([stage for _, stage, _, _ in rows], ['vs', 'ps'])
        self.assertEqual(rows[0][2:], fz.VS)
        self.assertEqual(rows[1][2:], fz.PS)

    def test_non_shader_haxe_strings_are_ignored(self):
        other = haxe_b64_encode(b'not a shader payload at all' * 20)
        img = f's{len(other)}:'.encode() + other + b'\x00'
        self.assertEqual(ss.kha_shaders(img, 'main'), [])

    def test_truncated_code_span_reports_red(self):
        ctl, code = fz.VS
        bad = struct.pack('<I', len(ctl)) + ctl + struct.pack('<I', len(code) + 0x100) + code
        enc = haxe_b64_encode(bad)
        img = f's{len(enc)}:'.encode() + enc + b'\x00'
        with self.assertRaises(SystemExit) as ctx:
            ss.kha_shaders(img, 'main')
        self.assertIn('[RED]', str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
