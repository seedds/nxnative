"""Creation Engine shader packs inside BSA version 105 archives."""
import struct
import sys
import tempfile
import unittest
from pathlib import Path

import lz4.frame

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/tools/fuzz'))
import fuzz_shader_split as fz

ss = fz.ss


def record(stage, header_size):
    ctl, code = stage
    header = struct.pack('<III', 0x11223344, 16 + len(ctl) + len(code), 0)
    ranges = struct.pack('<4I', 16, len(ctl), 16 + len(ctl), len(code))
    return header.ljust(header_size, b'\0') + ranges + ctl + code


VS, PS = fz.stage(0x0461), fz.stage(0x1462)
CS = VS[0], ss.CS_MAGIC + VS[1][4:]
PACK = struct.pack('<II', 1, 1) + record(VS, 0x28) + record(PS, 0x50) + struct.pack('<I', 1) + record(CS, 0x30)


def nvn2_stage(sph, stage=0):
    code = struct.pack('<I', sph).ljust(0x100, b'\0')
    ctl = bytearray(0xe0)
    ctl[:8] = ss.CTL_MAGIC + b'\xc9\0\0\0'
    struct.pack_into('<I', ctl, 0x30, len(ctl))
    struct.pack_into('<I', ctl, 0x44, len(code))
    ctl[0x56] = stage
    return bytes(ctl), code


def archive(body, compressed=False, *, name_padding=b''):
    folders = (b'shadersfx\0', b'textures\0')
    names = b'effects.fxp\0unrelated.dds\0' + name_padding
    prefix = b'\x0ashadersfx\0' if compressed else b''
    member = prefix + (struct.pack('<I', len(body)) + lz4.frame.compress(body) if compressed else body)
    flags = 0x103 if compressed else 3
    header = struct.pack('<4s8I', b'BSA\0', 105, 36, flags, 2, 2, sum(map(len, folders)), len(names), 0)
    first_folder = len(header) + 48
    first_data = first_folder + sum(1 + len(name) + 16 for name in folders) + len(names)
    records = bytearray()
    dirs = bytearray()
    for i, name in enumerate(folders):
        dirs += struct.pack('<QI4xQ', 0, 1, first_folder + len(records) + len(names))
        records += bytes([len(name)]) + name
        if i == 0:
            records += struct.pack('<QII', 0, len(member) | ((1 << 30) if compressed else 0), first_data)
        else:
            records += struct.pack('<QII', 0, 0, first_data + len(member))
    return header + dirs + records + names + member


class BsaShaders(unittest.TestCase):
    def test_dispatch_reads_both_stored_and_lz4_members(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'resources.bsa'
            for compressed in (False, True):
                with self.subTest(compressed=compressed):
                    path.write_bytes(archive(PACK, compressed))
                    _, keys, pairs, _ = ss.scan_file_in((str(path), path.name))
                    self.assertEqual(set(keys), {ss.skey(*shader) for shader in (VS, PS, CS)})
                    self.assertTrue(all('/effects.fxp#FXP@' in row[0] for row in keys.values()))
                    self.assertFalse(pairs)

    def test_nvn2_records_use_the_nvn2_control_length_and_stage(self):
        vertex = nvn2_stage(0x481)
        pixel = nvn2_stage(0x1482)
        compute = nvn2_stage(0, stage=5)
        pack = (struct.pack('<II', 1, 1) + record(vertex, 0x28) + record(pixel, 0x50)
                + struct.pack('<I', 1) + record(compute, 0x30))
        rows = ss.fxp_shaders(pack, 'effects.fxp')
        self.assertEqual([row[1:] for row in rows], [('vs', *vertex), ('ps', *pixel), ('cs', *compute)])

        ctl = bytearray(vertex[0])
        struct.pack_into('<I', ctl, 0x30, len(ctl) - 8)
        with self.assertRaisesRegex(SystemExit, 'control length or stage disagrees'):
            ss.fxp_shaders(struct.pack('<II', 1, 0) + record((ctl, vertex[1]), 0x28), 'invalid.fxp')

    def test_truncated_record_cannot_read_past_its_member(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'resources.bsa'
            path.write_bytes(archive(PACK[:-1]))
            with self.assertRaisesRegex(SystemExit, 'effects.fxp#FXP@.*outside'):
                ss.scan_file_in((str(path), path.name))

    def test_filename_table_allows_only_zero_padding(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'resources.bsa'
            path.write_bytes(archive(PACK, name_padding=bytes(9)))
            self.assertEqual(len(ss.bsa_shaders(path, path.name)), 3)
            path.write_bytes(archive(PACK, name_padding=b'extra\0'))
            with self.assertRaisesRegex(SystemExit, 'invalid BSA filename table'):
                ss.bsa_shaders(path, path.name)

    def test_inline_nvn2_payload_requires_matching_ranges_at_any_alignment(self):
        ctl, code = nvn2_stage(0x481)
        payload = record((ctl, code), 0x28)[0x28:]
        img = b'\0' + payload
        self.assertEqual(ss.raw_shaders(img, 'main'), [('main#RAW@0x11', 'vs', ctl, code)])
        self.assertEqual(ss.raw_shaders(img, 'main', {ctl}), [])
        self.assertEqual(ss.raw_shaders(img[:-1], 'main'), [])
        self.assertEqual(ss.raw_shaders(img[:1] + b'\0' + img[2:], 'main'), [])


if __name__ == '__main__':
    unittest.main()
