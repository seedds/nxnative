"""Synthetic indexes for the two Halley asset database layouts."""
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools'))
from halley_pack import shader_entries


def words(*values):
    return struct.pack(f'<{len(values)}I', *values)


def string(value):
    return words(len(value)) + value


class HalleyPackTests(unittest.TestCase):
    def test_legacy_count_can_equal_type(self):
        shader = string(b'sprite:glsl') + string(b'12:32') + words(0)
        other = string(b'other:hlsl') + string(b'44:32') + words(1) + string(b'language') + string(b'hlsl')
        index = words(1, 4, 4) + shader + other * 3
        self.assertEqual(shader_entries(index, 76), [('sprite:glsl', 12, 32)])

    def test_typed_metadata_and_shader_kind(self):
        image = string(b'image:glsl') + string(b'0:32') + words(3, 2)
        image += string(b'width') + words(4, 4) + string(b'streaming') + words(16) + b'\x01'
        shader = string(b'sprite:glsl') + string(b'32:32') + words(3, 0)
        other = string(b'sprite:glsl410') + string(b'64:32') + words(3, 1)
        other += string(b'language') + words(1) + string(b'glsl410')
        index = words(2, 4, 4, 1) + image + words(5, 5, 2) + shader + other
        self.assertEqual(shader_entries(index, 96), [('sprite:glsl', 32, 32)])
        with self.assertRaisesRegex(ValueError, 'truncated asset database'):
            shader_entries(index[:-1], 96)
        with self.assertRaisesRegex(ValueError, 'shader asset lies outside the pack'):
            shader_entries(index, 63)
