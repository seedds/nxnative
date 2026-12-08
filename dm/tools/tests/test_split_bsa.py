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


def archive(body, compressed=False):
    folders = (b'shadersfx\0', b'textures\0')
    names = b'effects.fxp\0unrelated.dds\0'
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

    def test_truncated_record_cannot_read_past_its_member(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'resources.bsa'
            path.write_bytes(archive(PACK[:-1]))
            with self.assertRaisesRegex(SystemExit, 'effects.fxp#FXP@.*outside'):
                ss.scan_file_in((str(path), path.name))


if __name__ == '__main__':
    unittest.main()
