"""The Thumb half of the mixed-mode program executed by t_arm32_xlate.c."""
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import arm32_thumb as thumb


class Thumb(unittest.TestCase):
    def test_interworking(self):
        text = struct.pack('<9I', 0xe1a0400e, 0xfa000001, 0xe12fff14, 0,
                           0x3001b510, 0xe802f000, 0xbd103004, 0xe2800002, 0xe12fff1e)
        self.assertEqual(list(struct.iter_unpack('<4I', thumb.records(thumb.decode(text)))), [
            (16, 0, 0, 0xe92d4010), (18, 0, 0, 0xe2900001), (20, 2, 4, 28),
            (24, 0, 0, 0xe2900004), (26, 0, 0, 0xe8bd8010),
        ])

    def test_literal_is_not_a_thumb_entry(self):
        self.assertEqual(thumb.decode(struct.pack('<3I', 0xfa000000, 0, 0xe12fff1e)), {})
