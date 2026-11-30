"""Unit tests for ARM64 ADRP helpers in dm/tools/loader_census.py."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import loader_census
from nso_asm import ADRP


def encode_adrp(rd, page_delta):
    """Encode ADRP x<rd>, #(page_delta << 12) for a signed 21-bit page delta."""
    imm = page_delta & 0x1FFFFF
    return 0x90000000 | ((imm & 3) << 29) | ((imm >> 2) << 5) | (rd & 31)


class AdrpHelpers(unittest.TestCase):
    def test_is_adrp_matches_and_filters_rd(self):
        for rd in (0, 1, 8, 19, 30, 31):
            w = ADRP(rd, 0x1000, 0x5000)
            self.assertTrue(loader_census.is_adrp(w))
            self.assertTrue(loader_census.is_adrp(w, rd))
            self.assertFalse(loader_census.is_adrp(w, (rd + 1) & 31))

    def test_is_adrp_rejects_non_adrp(self):
        adr = 0x10000000 | (1 << 5) | 0   # adr x0, #4 (op=0, not adrp)
        add = 0x91000400                  # add x0, x0, #1
        ldr = 0xF9400000                  # ldr x0, [x0]
        nop = 0xD503201F
        ret = 0xD65F03C0
        for w in (0, adr, add, ldr, nop, ret):
            self.assertFalse(loader_census.is_adrp(w), f'{w:#x}')
            self.assertFalse(loader_census.is_adrp(w, w & 31), f'{w:#x}')
            self.assertIsNone(loader_census.adrp(w, 0x4000), f'{w:#x}')

    def test_adrp_page_positive_zero_and_negative_offsets(self):
        cases = [
            (0x10000, 0),
            (0x10000, 1),
            (0x10000, 2),
            (0x10000, 3),
            (0x10000, 0x1234),
            (0x10000, (1 << 20) - 1),       # max positive 21-bit signed page delta
            (0x100000, -1),
            (0x100000, -2),
            (0x100000, -3),
            (0x100000, -4),
            (0x1000000, -0x5432),
            (0x200000000, -(1 << 20)),      # min negative 21-bit signed page delta
        ]
        for pc, delta in cases:
            w = encode_adrp(7, delta)
            expected = (pc & ~0xFFF) + (delta << 12)
            self.assertEqual(loader_census.adrp_page(w, pc), expected, (hex(pc), delta))
            self.assertEqual(loader_census.adrp(w, pc), (7, expected), (hex(pc), delta))

    def test_adrp_page_masks_pc_low_bits(self):
        for off in (0x0, 0x4, 0x124, 0x800, 0xFFC):
            pc = 0x40000 + off
            w_fwd = ADRP(2, pc, 0x45000)
            w_bwd = ADRP(3, pc, 0x3A000)
            self.assertEqual(loader_census.adrp_page(w_fwd, pc), 0x45000)
            self.assertEqual(loader_census.adrp_page(w_bwd, pc), 0x3A000)
            self.assertEqual(loader_census.adrp(w_fwd, pc), (2, 0x45000))
            self.assertEqual(loader_census.adrp(w_bwd, pc), (3, 0x3A000))


if __name__ == '__main__':
    unittest.main()
