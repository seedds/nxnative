from io import BytesIO
from pathlib import Path
import struct
import sys
import unittest
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'gfx/tools'))
import drp


def entry(name, kind, payload, declared_size=None):
    compressed = zlib.compress(payload)
    part = struct.pack('>I', len(payload) if declared_size is None else declared_size) + compressed
    part += bytes(-len(part) % 4)
    header = bytearray(0x60)
    header[:len(name)] = name
    struct.pack_into('>HHIHH', header, 0x40, 0x1000, kind, len(header) + len(part), 1, 1)
    struct.pack_into('>I', header, 0x50, len(part))
    return header + part


def archive(*entries):
    header = bytearray(0x60)
    struct.pack_into('>H', header, 0x16, len(entries))
    struct.pack_into('>I', header, 0x1c, 0x5a010033)
    return BytesIO(drp.decode(header + b''.join(entries)))


class DrpShaderTests(unittest.TestCase):
    def test_word_stream_preserves_seed_and_matches_reference(self):
        ciphertext = bytes.fromhex(
            '0b048b35c3897b709fb78c75a8ee5439139939b633de9f7123bc6c8c5a010033'
            '671f5d0f98e0683384edbcfec8410c0c')
        expected = bytearray(range(48))
        struct.pack_into('>I', expected, 28, 0x5a010033)
        self.assertEqual(drp.decode(ciphertext), expected)

    def test_extracts_multiple_shader_entries_and_skips_other_members(self):
        source = archive(entry(b'font', 2, b'NSNXfont shaders'),
                         entry(b'texture', 1, b'NTWDtexture'),
                         entry(b'effects', 0x18, b'NSNXeffect shaders'))
        self.assertEqual(list(drp.shader_members(source)),
                         [('font', b'NSNXfont shaders'), ('effects', b'NSNXeffect shaders')])

    def test_rejects_wrong_inflated_length(self):
        source = archive(entry(b'font', 2, b'NSNXfont shaders', declared_size=4))
        with self.assertRaisesRegex(ValueError, 'invalid DRP shader inflated size'):
            list(drp.shader_members(source))

    def test_non_shader_archive_only_reads_header(self):
        source = archive(entry(b'texture', 1, b'NTWDtexture'))
        self.assertEqual(list(drp.shader_members(source)), [])
        self.assertEqual(source.tell(), 0xc0)
