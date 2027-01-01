"""Unit tests for DxLib LZ-compressed GLSL extraction and DM_GLSLC_SERVE shader splitting."""
import os
import stat
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
sys.path.insert(0, str(REPO / 'dm/games'))

import dxlib_shaders
import profile_guess as pg


def dxlib_lz_encode_simple(raw, key=0xFD):
    """Minimal valid DxLib NS_Decode encoder (literals + 1-byte/2-byte backrefs)."""
    out = bytearray()
    i = 0
    n = len(raw)
    while i < n:
        # Try a back-reference match of at least 4 bytes within 4096 bytes.
        best_len, best_off = 0, 0
        win_start = max(0, i - 4096)
        if i + 4 <= n:
            needle = raw[i:i + 4]
            pos = raw.rfind(needle, win_start, i)
            if pos >= 0:
                mlen = 4
                max_len = min(n - i, 35)
                while mlen < max_len and raw[pos + mlen] == raw[i + mlen]:
                    mlen += 1
                best_len, best_off = mlen, i - pos
        if best_len >= 4:
            idx = best_off - 1
            idx_sz = 0 if idx < 256 else 1
            code = ((best_len - 4) << 3) | idx_sz
            if code >= key:
                code += 1
            out.append(key)
            out.append(code)
            if idx_sz == 0:
                out.append(idx)
            else:
                out.extend(struct.pack('<H', idx))
            i += best_len
        else:
            b = raw[i]
            out.append(b)
            if b == key:
                out.append(key)
            i += 1
    src_sz = 9 + len(out)
    return struct.pack('<IIB', len(raw), src_sz, key) + bytes(out)


class DxLibShadersTest(unittest.TestCase):
    def test_lz_roundtrip_literals_key_escape_and_backrefs(self):
        payload = (
            b'#version 440 core\n'
            + bytes([0xFD, 0xFD, 0x00, 0xFE])
            + b'layout(location = 0) in vec4 aPos;\n' * 12
            + b'void main() { gl_Position = aPos; }\n\x00'
        )
        encoded = dxlib_lz_encode_simple(payload, key=0xFD)
        decoded = dxlib_shaders.dxlib_lz_decode(encoded, 0)
        self.assertIsNotNone(decoded)
        assert decoded is not None
        raw, src_sz = decoded
        self.assertEqual(raw, payload)
        self.assertEqual(src_sz, len(encoded))

    def test_lz_rejects_truncation_and_invalid_backref(self):
        payload = b'#version 440 core\n' + b'A' * 120 + b'void main() {}\n\x00'
        encoded = dxlib_lz_encode_simple(payload, key=0xFE)
        self.assertIsNone(dxlib_shaders.dxlib_lz_decode(encoded[:-1], 0))
        # Header claiming larger output than stream produces
        bad_dest = struct.pack('<IIB', len(payload) + 10, len(encoded), 0xFE) + encoded[9:]
        self.assertIsNone(dxlib_shaders.dxlib_lz_decode(bad_dest, 0))
        # Back-reference beyond current output buffer
        bad_ref = struct.pack('<IIB', 100, 13, 0xFF) + bytes([0xFF, 0x00, 0x05, 0x41])
        self.assertIsNone(dxlib_shaders.dxlib_lz_decode(bad_ref, 0))

    def test_structural_discovery_and_stage_classification(self):
        vs_src = b'#version 440 core\nlayout(location=0) in vec4 p;\nvoid main() { gl_Position = p; }\n'
        ps_src = b'#version 440 core\nout vec4 c;\nvoid main() { c = vec4(1.0); }\n'
        gs_src = b'#version 440 core\nvoid main() { gl_Position = vec4(0.0); EmitVertex(); }\n'
        preamble = b'#version 440 core\n#define ONLY_PREAMBLE 1\n'
        blob_raw = (
            struct.pack('<HHHH', len(vs_src) + 1, len(ps_src) + 1, len(gs_src) + 1, len(ps_src) + 1)
            + vs_src + b'\x00'
            + ps_src + b'\x00'
            + gs_src + b'\x00'
            + ps_src + b'\x00'   # duplicate PS must be deduplicated
            + preamble + b'\x00'  # preamble without void main() must be skipped
        )
        encoded = dxlib_lz_encode_simple(blob_raw, key=0xFD)
        # Surround with noise and an uncompressed #version string (which has no valid DxLib header)
        plain = b'\x00#version 440 core\nvoid main() {}\x00'
        img = b'\x55' * 313 + plain + b'\xAA' * 71 + encoded + b'\x00' * 64
        found = dxlib_shaders.dxlib_glsl_sources(img)
        self.assertEqual(len(found), 3)
        stages = {st: src for _, st, src in found}
        self.assertEqual(stages[0], vs_src)
        self.assertEqual(stages[1], ps_src)
        self.assertEqual(stages[2], gs_src)
        self.assertEqual(dxlib_shaders.dxlib_glsl_count(img), 3)

    def test_profile_guess_selects_glslc_serve(self):
        imports = {'nvnBootstrapLoader', 'glslcCompile'}
        s = pg.shader_sources(imports, 0, ['subsdk0'], 0, 0, dxlib_glsl=12)
        self.assertEqual(s['graphics'][0], 'nvn')
        self.assertTrue(s['glslc_serve'][0])
        self.assertFalse(s['glslc_capture'][0])
        # Without a loaded GLSLC module, glslc_serve stays False
        s_nomod = pg.shader_sources(imports, 0, [], 0, 0, dxlib_glsl=12)
        self.assertFalse(s_nomod['glslc_serve'][0])

    def test_shader_split_dxlib_glsl_serve_protocol(self):
        vs_src = b'#version 440 core\nlayout(location=0) in vec4 p;\nvoid main() { gl_Position = p; }\n'
        ps_src = b'#version 440 core\nout vec4 c;\nvoid main() { c = vec4(1.0); }\n'
        blob_raw = vs_src + b'\x00' + ps_src + b'\x00'
        img = b'\x00' * 37 + dxlib_lz_encode_simple(blob_raw, key=0xFD) + b'\x00' * 16

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            mock_host = tdp / 'mock_dmhost.py'
            # Echo a deterministic sentinel payload for each (stage, src) request
            mock_host.write_text(
                f'#!{sys.executable}\n'
                'import os, struct, sys\n'
                'assert os.environ.get("DM_GLSLC_SERVE") == "1"\n'
                'inp, out = sys.stdin.buffer, sys.stdout.buffer\n'
                'while True:\n'
                '    hdr = inp.read(8)\n'
                '    if not hdr: break\n'
                '    stage, slen = struct.unpack("<II", hdr)\n'
                '    src = inp.read(slen)\n'
                '    resp = struct.pack("<II", stage, len(src))\n'
                '    out.write(struct.pack("<I", len(resp)) + resp)\n'
                '    out.flush()\n'
            )
            mock_host.chmod(mock_host.stat().st_mode | stat.S_IEXEC)

            os.environ['DM_GAME'] = '010015100B514000'
            import shader_split as ss
            seen = []

            def fake_glslc_shaders(data, label, need=True, offsets=None):
                stage, slen = struct.unpack('<II', data)
                seen.append((stage, slen, label))
                return [(label, 'vs' if stage == 0 else 'ps', b'ctl', b'code')]

            env = {'DM_OODLE_HOST': str(mock_host), 'DM_OODLE_MODULES': 'unused', 'J': '2'}
            with mock.patch.dict(os.environ, env), mock.patch.object(ss._glslc, 'glslc_shaders', side_effect=fake_glslc_shaders):
                res = ss.dxlib_glsl_shaders(img, 'main')
            self.assertEqual(len(res), 2)
            self.assertEqual({(st, ln) for st, ln, _ in seen}, {(0, len(vs_src)), (1, len(ps_src))})


if __name__ == '__main__':
    unittest.main()
