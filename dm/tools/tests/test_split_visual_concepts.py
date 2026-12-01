import io
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'gfx/tools'))
from shader_binary import CTL_MAGIC, GFX_MAGIC
import visual_concepts as vc


def shader_entry():
    ctl = bytearray(0x7d1)
    ctl[:4] = CTL_MAGIC
    struct.pack_into('<I', ctl, 0x20, len(ctl))
    struct.pack_into('<I', ctl, 0x704, len(GFX_MAGIC))
    body = struct.pack('<4I8x', 0xc69e1ce8, 0, len(ctl), len(GFX_MAGIC)) + ctl + GFX_MAGIC
    compressed = zlib.compress(body, wbits=-15)
    name = b'VS.0000000000000000.shader'
    header = vc.LOCAL.pack(20, 0, 8, zlib.crc32(body), len(compressed), len(body), len(name), 0)
    return b'PK\x03\x04' + header + name + compressed, bytes(ctl)


class VisualConceptsTests(unittest.TestCase):
    def test_header_crossing_block_and_job_boundary(self):
        entry, ctl = shader_entry()
        data = bytes(58) + entry
        for middle in (len(data), 64):
            with self.subTest(middle=middle), patch.object(vc, 'BLOCK', 64):
                stream = io.BytesIO(data)
                found = list(vc.shaders(stream, 0, middle, '/0C', self.fail))
                found += vc.shaders(stream, middle, len(data), '/0C', self.fail)
                self.assertEqual(found, [('/0C#VC@0x3a/VS.0000000000000000.shader', 'vs', ctl, GFX_MAGIC)])

    def test_bad_zip_crc(self):
        entry, _ = shader_entry()
        damaged = entry[:14] + bytes(4) + entry[18:]
        with self.assertRaisesRegex(ValueError, 'decoded shader length or CRC'):
            list(vc.embedded(damaged, 'main', self.fail))
