"""Exercise the IGA block table without requiring game data."""
import io
import lzma
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'dm/gfx/tools'))
import iga


def archive(virtual_name):
    sector = 0x800
    shader = b'S' * iga.BLOCK
    tail = b'stored tail'
    filters = [{'id': lzma.FILTER_LZMA1, 'dict_size': iga.BLOCK}]
    packed = lzma.compress(shader + b'encoded padding', format=lzma.FORMAT_RAW, filters=filters)
    first = struct.pack('<IBI', len(packed), 0x5d, iga.BLOCK) + packed
    second_at = 2 * sector
    names_at = 3 * sector
    names = struct.pack('<I', 4) + b'physical/path.igz\0' + virtual_name + b'\0'
    toc = struct.pack('<5I', 0, sector, 0, len(shader) + len(tail), 0x20000000) + bytes((0x80, 1, 2))
    head = struct.pack('<8s8IQ2I', b'IGA\x1a\x0d\0\0\0', len(toc), 1, sector, 0, 0, 0, 0, 3, names_at, len(names), 1)
    data = (head + toc).ljust(sector, b'\0') + first
    data = data.ljust(second_at, b'\0') + tail
    return data.ljust(names_at, b'\0') + names, shader + tail


class IgaShaders(unittest.TestCase):
    def test_virtual_name_and_mixed_compression(self):
        data, shader = archive(b'Shaders\\Example.IGZ')
        self.assertEqual(list(iga.shader_members(io.BytesIO(data), '/bundle.pak')), [('Shaders/Example.IGZ', shader)])

    def test_both_versions_share_one_layout(self):
        data, shader = archive(b'shaders/example.igz')
        for magic in iga.MAGICS:
            with self.subTest(magic=magic):
                members = list(iga.shader_members(io.BytesIO(magic + data[8:]), '/bundle.pak'))
                self.assertEqual(members, [('shaders/example.igz', shader)])
        with self.assertRaisesRegex(ValueError, 'invalid IGA table layout'):
            list(iga.shader_members(io.BytesIO(b'IGA\x1a\x0b\0\0\0' + data[8:]), '/bundle.pak'))

    def test_other_members_are_not_decoded(self):
        data, _ = archive(b'models/example.igz')
        data = bytearray(data)
        struct.pack_into('<I', data, 0x800, 0xffffffff)
        self.assertEqual(list(iga.shader_members(io.BytesIO(data), '/bundle.pak')), [])

    def test_packed_size_cannot_read_into_the_next_block(self):
        data, _ = archive(b'shaders/example.igz')
        data = bytearray(data)
        struct.pack_into('<I', data, 0x800, 0x800)
        with self.assertRaisesRegex(ValueError, 'outside its section'):
            list(iga.shader_members(io.BytesIO(data), '/bundle.pak'))
