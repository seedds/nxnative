"""Saber's indexed and combined Switch shader caches, including ZIP padding."""
import io
import struct
import sys
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'fuzz'))
import fuzz_shader_split as fz

ss = fz.ss


def record(stage, control_tail=b''):
    control, code = stage
    control += control_tail
    return struct.pack('<4Q', 0x20, len(control), len(code), 0x20 + len(control)) + control + code


def indexed(bodies, suffix=b''):
    chunks = [zlib.compress(body) for body in bodies]
    header = struct.pack('<4I', len(chunks), len(chunks), sum(map(len, chunks)), 28 if suffix else 1)
    index = b''.join(struct.pack('<5I', len(chunk), 1, 0, len(body), len(suffix)) + suffix
                     for chunk, body in zip(chunks, bodies))
    return header + index + b''.join(chunks)


def combined(body):
    packed = zlib.compress(body)
    return struct.pack('<3I', 20230112, len(packed), len(body)) + packed


def padded_archive(members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        for name, payload in members:
            z.writestr(name, payload + bytes(7))
    data = bytearray(buf.getvalue())
    with zipfile.ZipFile(buf) as z:
        central = z.start_dir
        for info, (name, payload) in zip(z.infolist(), members):
            for offset in (info.header_offset + 14, central + 16):
                struct.pack_into('<I', data, offset, zlib.crc32(payload))
                struct.pack_into('<I', data, offset + 8, len(payload))
            central += 46 + len(name)
    return data


class SaberShaders(unittest.TestCase):
    def test_padded_members_reach_the_split(self):
        control, code = fz.PS
        code = bytearray(code)
        struct.pack_into('<I', code, 0x48, 1)  # Pixel input location 0.
        pixel = control, bytes(code)
        records = [
            (r'[project]\prebuild\nx64\common_nx64_ui.sdc', indexed([record(fz.VS)])),
            (r'[project]\prebuild\nx64\nx64_glt.sdc', indexed([record(pixel, bytes(24))])),
            (r'[project]\prebuild\shadercachenx.sdc', combined(b'index' + record(fz.VS))),
        ]
        with tempfile.TemporaryDirectory() as root:
            archive = Path(root) / 'shader.pak'
            archive.write_bytes(padded_archive(records))
            jobs, consumed = ss.zip_jobs([(str(archive), 'paks/shader.pak')], parts=1)
            self.assertEqual(consumed, {str(archive)})
            found = []
            for path, label, (_, names) in jobs:
                ss.zip_shaders(path, label, names, found)
        self.assertEqual([stage for _, stage, _, _ in found], ['vs', 'ps', 'vs'])
        self.assertEqual([ss.skey(control, code) for _, _, control, code in found],
                         [ss.skey(*stage) for stage in (fz.VS, pixel, fz.VS)])
        pixel_key = ss.skey(*pixel)
        self.assertEqual(ss.separable_pairs(ss.uniq_keys(found)), ({(ss.skey(*fz.VS), pixel_key)}, [pixel_key]))

    def test_indexed_cache_skips_variable_hash_suffixes(self):
        data = indexed([record(fz.VS), record(fz.PS)], suffix=bytes([1, 2, 5]))
        stages = ss.saber_sdc_shaders(data, 'fixture.sdc', combined=False)
        self.assertEqual([stage for _, stage, _, _ in stages], ['vs', 'ps'])

    def test_indexed_cache_bounds_hash_suffix(self):
        data = bytearray(indexed([record(fz.VS)]))
        struct.pack_into('<I', data, 32, 1)
        with self.assertRaisesRegex(SystemExit, 'invalid shader cache block 0'):
            ss.saber_sdc_shaders(data, 'fixture.sdc', combined=False)

    def test_indexed_cache_bounds_each_block(self):
        data = bytearray(indexed([record(fz.VS)]))
        struct.pack_into('<I', data, 20, 2)
        with self.assertRaisesRegex(SystemExit, 'invalid shader cache block 0'):
            ss.saber_sdc_shaders(data, 'fixture.sdc', combined=False)

    def test_combined_cache_checks_decoded_length(self):
        data = bytearray(combined(record(fz.VS)))
        struct.pack_into('<I', data, 8, 100)
        with self.assertRaisesRegex(SystemExit, 'zlib stream does not match'):
            ss.saber_sdc_shaders(data, 'fixture.sdc', combined=True)

    def test_ounce_nvn2_caches_and_asset_pak_filtering(self):
        def nvn2_stage(stage_id, code_word):
            ctl = bytearray(0xe0)
            ctl[0:4] = ss.CTL_MAGIC
            struct.pack_into('<I', ctl, 4, 0xc9)
            struct.pack_into('<I', ctl, 0x30, len(ctl))
            code = struct.pack('<I', code_word) + bytes(0x7c)
            struct.pack_into('<I', ctl, 0x44, len(code))
            ctl[0x56] = stage_id
            return bytes(ctl), code

        vs2 = nvn2_stage(0, 0x020c0481)
        ps2 = nvn2_stage(4, 0x000c5482)
        shader_records = [
            (r'[project]\prebuild\ounce64\common_ounce64_ui.sdc', indexed([record(vs2)])),
            (r'[project]\prebuild\shaders_cache_mr\shadercacheounce.sdc', combined(b'index' + record(ps2))),
        ]
        with tempfile.TemporaryDirectory() as root:
            shader_pak = Path(root) / 'shader.pak'
            shader_pak.write_bytes(padded_archive(shader_records))
            tex_pak = Path(root) / 'shared_textures.pak'
            tex_pak.write_bytes(padded_archive([('albedo.pct', b'\0' * 128)]))
            jobs, consumed = ss.zip_jobs([
                (str(shader_pak), 'paks/shader.pak'),
                (str(tex_pak), 'paks/shared_textures.pak'),
            ], parts=1)
            self.assertEqual(consumed, {str(shader_pak), str(tex_pak)})
            self.assertEqual([nm for _, _, (_, nms) in jobs for nm in nms],
                             [r'[project]\prebuild\ounce64\common_ounce64_ui.sdc',
                              r'[project]\prebuild\shaders_cache_mr\shadercacheounce.sdc'])
            found = []
            for path, label, (_, names) in jobs:
                ss.zip_shaders(path, label, names, found)
        self.assertEqual([stage for _, stage, _, _ in found], ['vs', 'ps'])


if __name__ == '__main__':
    unittest.main()
