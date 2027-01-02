from io import BytesIO
from pathlib import Path
import struct
import sys
import unittest

import lz4.block

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'gfx/tools'))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools'))
import shader_binary
import simp_pack


def make_nvn2_stage(stage, code_len=0x100, ctl_len=0xe0):
    ctl = bytearray(ctl_len)
    ctl[:4] = shader_binary.CTL_MAGIC
    ctl[4:8] = b'\xc9\0\0\0'
    struct.pack_into('<I', ctl, 0x30, ctl_len)
    struct.pack_into('<I', ctl, 0x44, code_len)
    code = bytearray(code_len)
    if stage == 'cs':
        ctl[0x56] = 5
    else:
        sph_type = {'vs': 1, 'ps': 5}[stage]
        struct.pack_into('<I', code, 0, (sph_type << 10) | 1)
    return bytes(ctl), bytes(code)


def make_shader_blob(payload):
    comp = lz4.block.compress(payload, store_size=False)
    hdr = simp_pack.SHADER_HEADER.pack(
        2, 64, simp_pack.SHADER_CODEC_LZ4, simp_pack.SHADER_HEADER.size,
        len(payload) + simp_pack.SHADER_HEADER.size, simp_pack.SHADER_MAGIC,
    )
    return hdr + comp


def make_simp_archive(members):
    body = bytearray(simp_pack.HEADER_SIZE)
    toc_entries = bytearray()
    for name, payload in members:
        off = len(body)
        body.extend(payload)
        raw_name = name.encode('utf-8')
        toc_entries.extend(struct.pack('<I', len(raw_name)))
        toc_entries.extend(raw_name + b'\0')
        toc_entries.extend(struct.pack('<QQ', len(payload), off))
    toc_off = len(body)
    struct.pack_into('<4sIQQ', body, 0, simp_pack.MAGIC, 1, 0, toc_off)
    toc_hdr = bytearray(simp_pack.TOC_HEADER_SIZE)
    struct.pack_into('<4sIQ', toc_hdr, 0, simp_pack.TOC_MAGIC, 0, len(members))
    return BytesIO(bytes(body + toc_hdr + toc_entries))


class SimpPackTests(unittest.TestCase):
    def test_extracts_shader_stages_and_skips_non_shader_members(self):
        ps_ctl, ps_code = make_nvn2_stage('ps', code_len=0x100)
        vs_ctl, vs_code = make_nvn2_stage('vs', code_len=0x80)
        cs_ctl, cs_code = make_nvn2_stage('cs', code_len=0x100)
        gfx_payload = b'\x00' * 0x40 + ps_ctl + ps_code + vs_ctl + vs_code
        cs_payload = b'\x00' * 0x20 + cs_ctl + cs_code
        empty_payload = b'\x00' * 0x40
        arc = make_simp_archive([
            ('data-switch2/sample--43008.shader', make_shader_blob(gfx_payload)),
            ('data-switch2/compute--43008.shader', make_shader_blob(cs_payload)),
            ('data-switch2/include_c--43008.shader', make_shader_blob(empty_payload)),
            ('data/other.material', b'not compressed shader data'),
        ])
        stages = simp_pack.shader_stages(arc, '/data/shaders.package')
        self.assertEqual(len(stages), 3)
        self.assertEqual([(w, st) for w, st, _, _ in stages], [
            ('/data/shaders.package#data-switch2/sample--43008.shader#var0', 'ps'),
            ('/data/shaders.package#data-switch2/sample--43008.shader#var0', 'vs'),
            ('/data/shaders.package#data-switch2/compute--43008.shader#var0', 'cs'),
        ])
        self.assertEqual(stages[0][2], ps_ctl)
        self.assertEqual(stages[0][3], ps_code)
        self.assertEqual(stages[1][2], vs_ctl)
        self.assertEqual(stages[1][3], vs_code)
        self.assertEqual(stages[2][2], cs_ctl)
        self.assertEqual(stages[2][3], cs_code)

    def test_non_shader_archive_only_reads_header_and_toc(self):
        arc = make_simp_archive([
            ('data/level1.entities', b'x' * 4096),
            ('data/mat.material', b'y' * 2048),
        ])
        self.assertEqual(simp_pack.shader_stages(arc, '/data/levels.package'), [])

    def test_rejects_trailing_garbage_after_stages(self):
        cs_ctl, cs_code = make_nvn2_stage('cs', code_len=0x100)
        arc = make_simp_archive([
            ('data-switch2/bad--43008.shader', make_shader_blob(b'\x00' * 0x10 + cs_ctl + cs_code + b'\x01' * 16)),
        ])
        with self.assertRaisesRegex(ValueError, 'expected NVN2 control section'):
            simp_pack.shader_stages(arc, '/data/shaders.package')

    def test_rejects_bad_shader_wrapper(self):
        arc = make_simp_archive([
            ('data-switch2/bad--43008.shader', b'\x00' * 32),
        ])
        with self.assertRaisesRegex(ValueError, 'unsupported shader wrapper'):
            simp_pack.shader_stages(arc, '/data/shaders.package')
