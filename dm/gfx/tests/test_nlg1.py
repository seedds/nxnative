"""Revision 1 material programs store all code areas before the controls."""
from pathlib import Path
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import shader_split as split


class MaterialPrograms(unittest.TestCase):
    def test_program_after_unrelated_chunk(self):
        codes = [split.GFX_MAGIC + bytes(44) + struct.pack('<I', stage << 10) + bytes(n)
                 for stage, n in [(1, 12), (4, 28), (5, 44)]]
        controls = []
        for code in codes:
            ctl = bytearray(0x880)
            ctl[:4] = split.CTL_MAGIC
            struct.pack_into('<I', ctl, 0x20, len(ctl))
            struct.pack_into('<I', ctl, 0x704, len(code))
            controls.append(bytes(ctl))
        header = struct.pack('<4sIII', b'HSOG', 0, sum(map(len, codes)), sum(map(len, controls)))
        program = header.ljust(128, b'\0') + b''.join(codes + controls)
        index = bytearray(36)
        index[:6] = split.NLG_DICT + b'\x01\x01'
        struct.pack_into('<I', index, 8, 3)
        struct.pack_into('<HBB', index, 16, 1, 1, 1)
        struct.pack_into('<HH', index, 32, 1, 0)
        data = struct.pack('<III', 0x1c01b400, len(program), 16)
        index_data = bytearray()
        for chunk in [data, bytes(len(program) + 16), bytes(16) + program]:
            index.extend(struct.pack('<3I2xBx', len(index_data), len(chunk), 0, 0))
            index_data.extend(chunk)
        with tempfile.TemporaryDirectory() as directory:
            stem = Path(directory) / 'archive'
            stem.with_suffix('.dict').write_bytes(index + b'.data\0')
            stem.with_suffix('.data').write_bytes(index_data)
            found = []
            split.nlg_shaders(str(stem) + '.dict', 'archive', found)
            self.assertEqual([row[1:] for row in found], list(zip(('vs', 'gs', 'ps'), controls, codes)))
            vs, gs, ps = [split.skey(ctl, code) for ctl, code in zip(controls, codes)]
            self.assertEqual(split.var_pairs(found), {(vs, ps), (vs, gs, 'geo')})
        with self.assertRaisesRegex(SystemExit, 'invalid HSOG stage lengths'):
            broken = bytearray(program)
            struct.pack_into('<I', broken, len(program) - 0x880 + 0x704, len(program))
            split.nlg_hsog(broken, 'broken', [])
