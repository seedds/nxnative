"""A target frame rate the game steps by, found by its readers and stores (dm/tools/fps_target.py), on synthetic code, no game files: readers through the global itself (adrp + add) and
through its GOT slot (a relative relocation), the conversion into another register, too few readers, no store of 30, a dividend other than 60.0, and two fields that qualify."""
import struct
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nso_asm import ADRP, ADDI, BL, LDRX
import fps_target

RET = 0xd65f03c0
TEXT, RO, DATA, END = 0x8000, 0x8000, 0xa000, 0xc000
MOD0, DYN, RELA, GOT, GLOBAL, GLOBAL2, FIELD = 0x40, 0x9000, 0x9100, 0xa008, 0xa5d8, 0xa600, 0x1dc


def movz(d, v): return 0x52800000 | (1 << 21 if v > 0xffff else 0) | ((v >> 16 if v > 0xffff else v) & 0xffff) << 5 | d
def fmov_s_w(d, n): return 0x1E270000 | n << 5 | d
def scvtf(d, n): return 0x5E21D800 | n << 5 | d
def fdiv(d, n, m): return 0x1E201800 | m << 16 | n << 5 | d
def ldr_s(t, n, off): return 0xBD400000 | (off // 4) << 10 | n << 5 | t
def str_w(t, n, off): return 0xB9000000 | (off // 4) << 10 | n << 5 | t


def obj(at, g, got):
    """x8 = the object: the global's value, its address made by adrp + add, or read from its GOT slot (adrp + ldr)"""
    if got: return [ADRP(8, at, GOT), LDRX(8, 8, (GOT & 0xfff) // 8), LDRX(8, 8)]
    return [ADRP(8, at, g), ADDI(8, 8, g & 0xfff), LDRX(8, 8)]


def reader(at, g=GLOBAL, got=False, sixty=0x42700000, conv_to=0):
    w = obj(at, g, got)
    return w + [ldr_s(0, 8, FIELD), movz(9, sixty), fmov_s_w(1, 9), scvtf(conv_to, 0), fdiv(2, 1, conv_to), RET]


def store(at, value, g=GLOBAL, got=False): return [movz(9, value)] + obj(at + 4, g, got) + [str_w(9, 8, FIELD), RET]


def image(*seqs):
    img = bytearray(END)
    struct.pack_into('<I', img, 4, MOD0); img[MOD0:MOD0 + 4] = b'MOD0'; struct.pack_into('<i', img, MOD0 + 4, DYN - MOD0)
    struct.pack_into('<qQqQqQ', img, DYN, 7, RELA, 8, 24, 0, 0)             # DT_RELA, DT_RELASZ: one relocation
    struct.pack_into('<QQq', img, RELA, GOT, 1027, GLOBAL)                 # R_AARCH64_RELATIVE: the GOT slot holds the global's address
    at = 0x1000
    for s in seqs:
        words = s(at)
        struct.pack_into('<' + 'I' * len(words), img, at, *words)
        at += 4 * len(words) + 0x20
    return img


def find(img): return fps_target.find(bytes(img), TEXT, RO, DATA)


N = fps_target.MIN_READERS


class FindTest(unittest.TestCase):
    def test_readers_and_a_store_of_30(self):
        g, f, why = find(image(*[reader] * N, lambda a: store(a, 60), lambda a: store(a, 30)))
        self.assertEqual((g, f), (GLOBAL, FIELD), why)
        self.assertIn('set to 60 at', why)

    def test_through_the_got_slot(self):
        g, f, why = find(image(*[lambda a: reader(a, got=True)] * N, lambda a: store(a, 30, got=True)))
        self.assertEqual((g, f), (GLOBAL, FIELD), why)

    def test_conversion_into_another_register(self):
        g, f, why = find(image(*[lambda a: reader(a, conv_to=3)] * N, lambda a: store(a, 30)))
        self.assertEqual((g, f), (GLOBAL, FIELD), why)

    def test_too_few_readers(self):
        g, f, why = find(image(*[reader] * (N - 1), lambda a: store(a, 30)))
        self.assertIsNone(g, why)

    def test_no_store_of_30(self):
        g, f, why = find(image(*[reader] * N, lambda a: store(a, 60)))
        self.assertIsNone(g, why)

    def test_another_dividend(self):
        g, f, why = find(image(*[lambda a: reader(a, sixty=0x41f00000)] * N, lambda a: store(a, 30)))   # 30.0 / field
        self.assertIsNone(g, why)

    def test_two_fields_fail_closed(self):
        g, f, why = find(image(*[reader] * N, lambda a: store(a, 30), *[lambda a: reader(a, g=GLOBAL2)] * N, lambda a: store(a, 30, g=GLOBAL2)))
        self.assertIsNone(g)
        self.assertTrue(why.startswith('[RED] '), why)


class LiquidEngineTest(unittest.TestCase):
    def test_only_the_named_render_wait_with_both_verified_calls_matches(self):
        present, sleep = 0x500, 0x700
        for start in (0x1000, 0x2040):
            at = start + 0x10
            img = image()
            words = (0x528aaaa8, 0x72a840a8, 0x1e624000, 0x1e210800, 0x1e270101, 0x1e212000, 0x5400012a,
                     0x528aaaa9, 0x72a840a9, 0x1e270121, 0x52807d08, 0x1e203820, 0x1e390009, 0x1b087d20,
                     BL(at + 0x38, sleep), LDRX(0, 19, 0x4e0 // 8), BL(at + 0x40, present))
            struct.pack_into('<17I', img, at, *words)
            symbols = {'_ZN14LiquidRenderer17_OnProcessMessageEP13MessageHeader': (start, 0x100),
                       '_ZN18RenderingDeviceNvn7PresentEP8RDWindow': (present, 4)}
            with patch('nso_syms.defined', return_value=symbols), patch('nso_code.fde_ranges', return_value=[]), \
                 patch('nso_match.Image._plt_import', side_effect=lambda target: 'usleep' if target == sleep else None):
                self.assertEqual(fps_target.liquid_render_limit(img, TEXT), (at, at + 0x1c))
                struct.pack_into('<I', img, at + 0x3c, LDRX(0, 19, 0x4f0 // 8))
                self.assertEqual(fps_target.liquid_render_limit(img, TEXT), (at, at + 0x1c))
                struct.pack_into('<I', img, at + 0x38, BL(at + 0x38, sleep + 0x10))
                self.assertEqual(fps_target.liquid_render_limit(img, TEXT), ())
                struct.pack_into('<I', img, at + 0x38, words[14])
                struct.pack_into('<I', img, at + 0x40, BL(at + 0x40, present + 0x10))
                self.assertEqual(fps_target.liquid_render_limit(img, TEXT), ())


class REEngineTest(unittest.TestCase):
    LOOP = 0x1000
    ACCESSORS = 0x2000

    def make_image(self, *, other_slot=False, other_fixed_rate=False):
        img = image()
        names = b'via.Application\0get_MaxFps\0set_MaxFps\0'
        img[RO:RO + len(names)] = names
        limit = FIELD + 4
        loop = [ldr_s(13, 19, FIELD), ldr_s(1, 19, limit), fdiv(15, 13, 1),
                0xbd041e60, 0x1e2021e0, ldr_s(0, 19, FIELD if other_fixed_rate else limit), 0xf9000bf9, fdiv(1, 13, 0)]
        struct.pack_into('<8I', img, self.LOOP, *loop)
        for j, field in enumerate((FIELD, FIELD, limit, limit)):
            at = self.ACCESSORS + j * 20
            load = ldr_s(0, 8, field)
            code = obj(at, GLOBAL, got=True) + [load if j % 2 == 0 else load & ~0x00400000, RET]
            if other_slot and j == 3:
                code[1] = LDRX(8, 8, ((GOT + 8) & 0xfff) // 8)
            struct.pack_into('<5I', img, at, *code)
        return img

    def test_re_engine_rate_and_global(self):
        with patch('nso_code.fde_ranges', return_value=[(self.LOOP, self.LOOP + 32)]):
            ptr, field, why = fps_target.find_float(bytes(self.make_image()), TEXT, DATA, END)
        self.assertEqual((ptr, field), (GLOBAL, FIELD + 4), why)

    def test_rejects_disagreement_between_the_accessors_or_timing_paths(self):
        with patch('nso_code.fde_ranges', return_value=[(self.LOOP, self.LOOP + 32)]):
            for img in (self.make_image(other_slot=True), self.make_image(other_fixed_rate=True)):
                self.assertIsNone(fps_target.find_re_engine(bytes(img), TEXT, DATA)[0])


class HedgehogEngineTest(unittest.TestCase):
    @staticmethod
    def reset(at, ptr=GLOBAL, field=FIELD):
        return obj(at, ptr, got=False)[:2] + [LDRX(19, 8), 0x39407008, 0x39004268, 0xb9401808,
                                              str_w(8, 19, field), str_w(8, 19, 0x144), RET]

    @staticmethod
    def budget(at, ptr=GLOBAL, field=FIELD, got=False):
        return obj(at, ptr, got) + [ldr_s(3, 8, field), 0x1e2e1002, fdiv(4, 2, 3), movz(8, 0x447a0000), fmov_s_w(5, 8),
                                    0x528aaac8, 0x72a830a8, 0x1e250884, 0x1e202068, RET]

    @staticmethod
    def reset_float(at):
        return obj(at, GLOBAL, got=False)[:2] + [LDRX(20, 8), 0x39407268, 0x39004288, ldr_s(0, 19, 0x18),
                                                str_w(0, 20, FIELD) | 0x04000000, 0xbd014680, RET]

    @staticmethod
    def budget_reordered(at, field=FIELD):
        return obj(at, GLOBAL, got=True) + [ldr_s(3, 8, field), movz(8, 0x447a0000), fmov_s_w(5, 8),
                                           0x528aaac8, 0x72a830a8, fdiv(4, 2, 3), 0x1e202068,
                                           fmov_s_w(3, 8), 0x1e250884, 0x1e23cc83, RET]

    def test_float_reset_and_reordered_budget_agree_on_the_field(self):
        img = image(self.reset_float, self.budget_reordered)
        result = fps_target.find_float(bytes(img), TEXT, DATA, END)
        self.assertEqual(result[:2], (GLOBAL, FIELD), result[2])
        img = image(self.reset_float, lambda a: self.budget_reordered(a, FIELD + 4))
        self.assertIsNone(fps_target.find_float(bytes(img), TEXT, DATA, END)[0])

    def test_resolves_the_clock_when_its_slot_is_in_bss(self):
        ptr = END + 0x100
        img = image(lambda a: self.reset(a, ptr), lambda a: self.budget(a, got=True))
        struct.pack_into('<q', img, RELA + 16, ptr)
        result = fps_target.find_float(bytes(img), TEXT, DATA, ptr + 8)
        self.assertEqual(result[:2], (ptr, FIELD), result[2])
        self.assertIsNone(fps_target.find_float(bytes(img), TEXT, DATA, ptr)[0])

    def test_rejects_a_budget_for_a_different_clock_or_field(self):
        for budget in (lambda a: self.budget(a, GLOBAL2), lambda a: self.budget(a, field=FIELD + 4)):
            img = image(self.reset, budget)
            self.assertIsNone(fps_target.find_float(bytes(img), TEXT, DATA, END)[0])

    def test_rejects_two_clocks(self):
        img = image(self.reset, self.budget, lambda a: self.reset(a, GLOBAL2), lambda a: self.budget(a, GLOBAL2))
        ptr, field, why = fps_target.find_float(bytes(img), TEXT, DATA, END)
        self.assertEqual((ptr, field), (None, None))
        self.assertTrue(why.startswith('[RED] '), why)


if __name__ == '__main__':
    unittest.main()
