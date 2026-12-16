"""Synthetic PARC shader members and the embedded SLLZ v1 form."""

import io
import struct
import sys
import unittest
from pathlib import Path

from dm.tools.tests.test_split_glslc_section import SEC, output, ss

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'dm/gfx/tools'))
from parc import embedded_shaders, shader_members, sllz_v1


DECODED = b'GSVS4ABABABA!'


def compressed_shader():
    # Seven literals, then a distance-2 copy of five bytes, then another literal.
    # The next flag byte lies between the seventh literal and the copy token.
    payload = b'\x01GSVS4AB\x00\x12\x00!'
    return b'SLLZ\0\x01' + struct.pack('<HII', 16, len(DECODED), 16 + len(payload)) + payload


def archive(endian):
    packed = compressed_shader()
    file_table, data_start = 0xc0, 0x100
    header = b'PARC' + bytes((2, endian == '>', 0, 0))
    header += struct.pack(endian + '6I', 0x20001, 0, 1, 0xa0, 1, file_table)
    names = b'.'.ljust(64, b'\0') + b'shader.vso'.ljust(64, b'\0')
    entry = struct.pack(endian + '8I', 0x80000000, len(DECODED), len(packed), data_start, 0, 0, 0, 0)
    return (header + names).ljust(file_table, b'\0') + entry.ljust(64, b'\0') + packed


class Parc(unittest.TestCase):
    def test_archive_and_embedded_members(self):
        for endian in ('<', '>'):
            with self.subTest(endian=endian):
                data = archive(endian)
                self.assertEqual(list(shader_members(io.BytesIO(data), data[:32])),
                                 [('shader.vso', 0x100, DECODED)])
        image = b'prefix' + compressed_shader() + b'suffix'
        self.assertEqual(dict(embedded_shaders(image)), {6: DECODED})
        self.assertIsInstance(next(embedded_shaders(image))[1], bytes)
        for magic in (b'GSVS5', b'GSPS5', b'GSCS5', b'GSFX5'):
            self.assertEqual(dict(embedded_shaders(image.replace(b'GSVS4', magic))), {6: magic + DECODED[5:]})
        self.assertEqual(list(embedded_shaders(image.replace(b'GSVS4', b'GSVS6'))), [])

    def test_rejects_invalid_sizes_and_distance(self):
        data = archive('>')
        with self.assertRaisesRegex(ValueError, 'member bounds'):
            list(shader_members(io.BytesIO(data[:-1]), data[:32]))
        bad = bytearray(compressed_shader())
        bad[-2] = 255
        with self.assertRaisesRegex(ValueError, 'back-reference'):
            sllz_v1(bad, len(DECODED))

    def test_effect_keeps_its_graphics_and_geometry_pairs(self):
        effect = bytearray(0x50)
        keys = {}
        for index, (stage, sph) in enumerate((('vs', 0x461), ('ps', 0x1462), ('gs', 0x1061))):
            binary = bytearray(output(0x880, 0x880))
            code = SEC + 0x880
            binary[code:code + 4] = ss.GFX_MAGIC
            struct.pack_into('<I', binary, code + 0x30, sph)
            if stage == 'ps':
                binary[code + 0x48] = 1
            keys[stage] = ss.skey(binary[SEC:code], binary[code:])
            struct.pack_into('<II', effect, 0x30 + 8 * index, len(effect), len(binary))
            effect.extend(binary)
        struct.pack_into('<I', effect, 0x0c, len(effect))
        for magic in (b'GSFX4', b'GSFX5'):
            effect[:5] = magic
            self.assertEqual(ss.var_pairs(ss.parc_shaders(effect, 'test')),
                             {(keys['vs'], keys['ps']), (keys['vs'], keys['gs'], 'geo')})
