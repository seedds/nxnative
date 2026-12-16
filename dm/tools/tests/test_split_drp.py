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

    def test_pack_record_stream(self):
        table = bytes(range(128))
        encoded = bytes.fromhex('00010203194f81ed9b95bc2f6972106a')
        self.assertEqual(drp.unpack_words(encoded, table), bytes(range(16)))

    def test_pack_skips_non_shader_and_excludes_padding(self):
        table = bytes(range(128))
        def record(name):
            payload = b'\xba\x98-\xe4compressed'
            name += bytes(4 - len(name) % 4)
            size = (24 + len(name) + len(payload) + 3) & ~3
            header = struct.pack('<6I', 123, 0xe0a331b4, size, 0, len(payload), 64)
            return drp.unpack_words((header + name + payload).ljust(size, b'\0'), table)

        header = drp.unpack_words(struct.pack('<4I', 456, 0xc65753e8, 144, 2), table)
        archive = drp.PACK_MAGIC + header + table + record(b'other') + record(b'a.nushdb')
        decode = lambda data, size: (data, size)
        self.assertEqual(list(drp.shader_members(BytesIO(archive), decode)),
                         [('a.nushdb', (b'compressed', 64))])
        with self.assertRaisesRegex(ValueError, 'invalid DRP pack entry'):
            list(drp.shader_members(BytesIO(archive[:-4]), decode))
