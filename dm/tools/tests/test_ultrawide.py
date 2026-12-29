"""Shared camera stubs, including an alternate layout width. No game image required."""
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ultrawide as wide   # noqa: E402
from nso_asm import ADRP, B   # noqa: E402


class UltrawideTests(unittest.TestCase):
    def test_float_sites_use_the_destination_register_and_resume_after_the_original(self):
        for width, field, value in [(1280, wide.ASPECT, 16 / 9), (1280, wide.WIDTH, 1280), (1920, wide.LEFT, -960)]:
            with self.subTest(field=field):
                self.check_site(width, field, value)

    def check_site(self, width, field, value):
        at, start, page, reg = 0x1000, 0x3000, 0x8000, 12
        sites, words, puts = [], [], []
        ctx = SimpleNamespace(ultrawide_width=width, state=page, here=lambda: start + len(words) * 4,
                              emit=words.append, site=lambda a, s: sites.append((a, s)),
                              put=lambda a, w, why: puts.append((a, w)))
        wide.literal(ctx, at, reg, field)
        self.assertEqual(puts, [(at, [B(at, start)])])
        self.assertEqual(sites[0][0], at)
        original = bytes.fromhex(sites[0][1])
        bits = 0
        for (word,) in struct.iter_unpack('<I', original):
            self.assertEqual(word & 31, reg)
            bits |= ((word >> 5) & 0xffff) << (16 if word & (1 << 21) else 0)
        self.assertEqual(struct.pack('<I', bits), struct.pack('<f', value))
        self.assertEqual(words, [ADRP(reg, start, page), 0xb940018c | (field // 4) << 10,
                                 B(start + 8, at + len(original))])
