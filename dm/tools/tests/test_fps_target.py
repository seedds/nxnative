"""A target frame rate the game steps by, found by its readers and stores (dm/tools/fps_target.py), on synthetic code, no game files: readers through the global itself (adrp + add) and
through its GOT slot (a relative relocation), the conversion into another register, too few readers, no store of 30, a dividend other than 60.0, and two fields that qualify."""
import struct
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nso_asm import ADRP, ADDI, B, BL, LDRX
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


class Level5Test(unittest.TestCase):
    def test_live_interval_moves_and_requires_the_same_startup_and_present_slot(self):
        for start, interval in ((0x1000, GLOBAL), (0x2450, END + 0x37b)):
            with self.subTest(start=start, interval=interval):
                img = image()

                def put(at, *words, img=img):
                    struct.pack_into(f'<{len(words)}I', img, at, *words)

                first = start + 0x48
                present = start + 0x268
                live = start + 0x330
                wait = live + 0x3c
                sleep = wait + 0x64
                put(first, ADRP(8, first, interval), 0x39400108 | ((interval & 0xfff) << 10), 0xb9008fe8)
                put(start + 0x70, ADRP(8, start + 0x70, RO), ldr_s(0, 8, 0x40))
                put(start + 0x7c, 0xbd006be0)
                put(start + 0x80, ADRP(8, start + 0x80, RO), ldr_s(9, 8, 0x44))
                put(start + 0x124, 0xbd006fe9)
                put(RO + 0x40, 0x3c75c290, 0x3c888889)
                put(present - 0x38, 0xb9408fe8, 0xf94796d5, 0x12001d13, BL(present - 0x2c, 0x700),
                    0xf9402ea8, 0xcb080008, 0xf90032a0, 0x9e630100, 0xfd478f01, 0x1e600820,
                    0xfd0036a0, 0xf94796c0, 0xf9400008, 0xfd003800)
                put(present, 0xf9404508, 0x2a1303e1, 0xd63f0100)
                put(live, ADRP(8, live, interval), ADDI(8, 8, interval & 0xfff),
                    0x1e624009, 0xfd000920, 0xaa0803e9, 0x39400508, 0x39400129, 0x4eac1d8a,
                    0x90000013, 0x90000015, 0x910002b5, 0x12800017, 0x90000018, 0x9000001b, 0x9100037b)
                put(wait, 0xb9008fe9, 0x34000448, 0x4eac1d8a, 0x34000409, 0x51000528, 0x1e230100,
                    0x2d4d07e2, 0x1e210801, 0x1e2b3920, 0x1e222821, 0x1e212000, 0x4eac1d8a, 0x540002e5,
                    0x1e203820, 0x1e22c00a, 0xfd4013e0, 0x1e600940, 0x1e790008, 0x340000c8,
                    0x2a0803e8, 0x52884809, 0x72a001e9, 0x9b097d00, 0x14000002, 0xaa1603e0)
                put(sleep, BL(sleep, 0x500), BL(sleep + 4, 0x700))
                imports = {0x500: '_ZN2nn2os11SleepThreadENS_8TimeSpanE', 0x700: '_ZN2nn2os13GetSystemTickEv'}
                with patch('nso_syms.defined', return_value={'nnMain': (start, 0x410)}), \
                     patch('nso_code.fde_ranges', return_value=[]), patch('nso_match.Image._plt_import', side_effect=imports.get):
                    def find_interval(end=END + 0x400, img=img):
                        return fps_target.level5_live_interval(img, TEXT, RO, DATA, end)

                    self.assertEqual(find_interval(), interval)
                    self.assertIsNone(find_interval(interval + 1))  # full pair of interval and enable bytes must fit
                    put(first + 4, 0x39400108 | (((interval + 1) & 0xfff) << 10))
                    self.assertIsNone(find_interval())
                    put(first + 4, 0x39400108 | ((interval & 0xfff) << 10))
                    put(sleep, BL(sleep, 0x700))
                    self.assertIsNone(find_interval())
                    put(sleep, BL(sleep, 0x500))
                    put(present - 0x38, 0xb9408be8)
                    self.assertIsNone(find_interval())

    def test_startup_interval_checks_the_wait_and_present_use_the_cached_setting(self):
        for start, interval, slot, budget, present_reg in (
                (0x1000, GLOBAL, 0x34, 11, 23), (0x2800, END + 0x29a, 0x3c, 12, 22)):
            with self.subTest(start=start, interval=interval):
                img = image()

                def put(at, *words, img=img):
                    struct.pack_into(f'<{len(words)}I', img, at, *words)

                first, calc, cache = start + 0x4c, start + 0x6c, start + 0x134
                loop, present, wait = start + 0x19c, start + 0x300, start + 0x420
                sleep, back = wait + 0x3c, wait + 0x84
                tick_import, sleep_import = 0x700, 0x500
                ldrb = 0x39400114 | ((interval & 0xfff) << 10)
                reload = 0xb94003e0 | (slot // 4 << 10) | present_reg
                put(first - 12, BL(first - 12, tick_import))
                put(first, ADRP(8, first, interval), ldrb, ADRP(8, first + 8, GLOBAL),
                    LDRX(0, 8, (GLOBAL & 0xfff) // 8), 0xf9400008, 0xf9402508, 0xd63f0100)
                put(calc, 0x51000688, 0x1e230100, 0, ADRP(9, calc + 12, RO),
                    0x340000b4, 0x1e230281, ldr_s(2, 9, 0), 0x1e211841,
                    0x14000002, ldr_s(1, 9, 0))
                put(calc + 48, ADRP(8, calc + 48, RO), 0, 0, ADRP(9, calc + 60, RO),
                    ldr_s(8, 8, 4), 0, 0x1e280800, 0, ldr_s(1, 9, 8), 0x1e212800 | budget)
                put(RO, fps_target.SIXTY, 0x3c888889, 0x3c75c290)
                put(cache, str_w(20, 31, slot), B(cache + 4, loop))
                put(loop, reload)
                put(present - 36, BL(present - 36, tick_import))
                put(present, 0xf9400008, 0xfd003800, 0xf9404508,
                    0x2a0003e1 | (present_reg << 16), 0xd63f0100)
                put(wait - 20, 0x340003c0 | present_reg, ADRP(8, wait - 16, interval + 1),
                    0x39400108 | (((interval + 1) & 0xfff) << 10))
                put(wait, 0x1e2d3900, 0x1e202000 | (budget << 16))
                put(wait + 16, 0x1e203800 | (budget << 5))
                put(sleep - 20, 0x52884809, 0x72a001e9, 0x9ba97d00)
                put(sleep, BL(sleep, sleep_import), BL(sleep + 4, tick_import))
                put(back, 0x37000000 | ((((loop - back) // 4) & 0x3fff) << 5))
                imports = {tick_import: '_ZN2nn2os13GetSystemTickEv',
                           sleep_import: '_ZN2nn2os11SleepThreadENS_8TimeSpanE'}
                with patch('nso_syms.defined', return_value={'nnMain': (start, 0x500)}), \
                     patch('nso_code.fde_ranges', return_value=[]), \
                     patch('nso_match.Image._plt_import', side_effect=imports.get):
                    def locate(img=img):
                        return fps_target.level5_startup_interval(img, TEXT, RO, DATA, END + 0x400)

                    self.assertEqual(locate(), (first, interval))
                    put(loop, reload ^ (1 << 10))
                    self.assertIsNone(locate())
                    put(loop, reload, str_w(9, 31, slot))
                    self.assertIsNone(locate())
                    put(loop + 4, 0)
                    put(sleep, BL(sleep, tick_import))
                    self.assertIsNone(locate())
                    put(sleep, BL(sleep, sleep_import))
                    put(RO + 8, 0x3c888889)
                    self.assertIsNone(locate())


class REEngineTest(unittest.TestCase):
    LOOP = 0x1000
    ACCESSORS = 0x2000

    def make_image(self, *, other_slot=False, other_fixed_rate=False, rise_schedule=False, base_mismatch=False):
        img = image()
        names = b'via.Application\0get_MaxFps\0set_MaxFps\0'
        img[RO:RO + len(names)] = names
        limit = FIELD + 4
        if rise_schedule:
            base_reg = 14
            fixed_base = 13 if base_mismatch else base_reg
            loop = [ldr_s(base_reg, 19, FIELD), ldr_s(1, 19, limit), fdiv(11, base_reg, 1),
                    0x1e202160, 0xbd041e60,
                    ldr_s(0, 19, FIELD if other_fixed_rate else limit), fdiv(0, fixed_base, 0),
                    0xaa1803fa, 0xbd041e60]
        else:
            loop = [ldr_s(13, 19, FIELD), ldr_s(1, 19, limit), fdiv(15, 13, 1),
                    0xbd041e60, 0x1e2021e0,
                    ldr_s(0, 19, FIELD if other_fixed_rate else limit), 0xf9000bf9,
                    fdiv(1, 12 if base_mismatch else 13, 0)]
        struct.pack_into(f'<{len(loop)}I', img, self.LOOP, *loop)
        for j, field in enumerate((FIELD, FIELD, limit, limit)):
            at = self.ACCESSORS + j * 20
            load = ldr_s(0, 8, field)
            code = obj(at, GLOBAL, got=True) + [load if j % 2 == 0 else load & ~0x00400000, RET]
            if other_slot and j == 3:
                code[1] = LDRX(8, 8, ((GOT + 8) & 0xfff) // 8)
            struct.pack_into('<5I', img, at, *code)
        return img

    def test_re_engine_rate_and_global(self):
        for kw in ({}, {'rise_schedule': True}):
            with patch('nso_code.fde_ranges', return_value=[(self.LOOP, self.LOOP + 40)]):
                ptr, field, why = fps_target.find_float(bytes(self.make_image(**kw)), TEXT, DATA, END)
            self.assertEqual((ptr, field), (GLOBAL, FIELD + 4), why)

    def test_rejects_disagreement_between_the_accessors_or_timing_paths(self):
        with patch('nso_code.fde_ranges', return_value=[(self.LOOP, self.LOOP + 40)]):
            for kw in ({'other_slot': True}, {'other_fixed_rate': True}, {'base_mismatch': True},
                       {'rise_schedule': True, 'other_fixed_rate': True},
                       {'rise_schedule': True, 'base_mismatch': True}):
                self.assertIsNone(fps_target.find_re_engine(bytes(self.make_image(**kw)), TEXT, DATA)[0])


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


class FromSoftwareCSFlipperTest(unittest.TestCase):
    FN = 0x1000
    TICK = 0x500
    DT_TBL = RO + 0x200
    ITV_TBL = RO + 0x1d8
    DT_TBL2 = RO + 0x280

    def make_image(self, *, missing_str=False, bad_slot8=False, missing_tick=False,
                   extra_reader=False, two_tables=False, bad_itv=False):
        img = image()
        if not missing_str:
            strs = b'CSFlipper\0' + 'Game.FlipMode\0Game.IsVFRMode\0'.encode('utf-16le')
            img[RO:RO + len(strs)] = strs
        dts = [0x3d088889, 0x3c888889, 0x3ccccccd, 0x3ccccccd, 0x3ccccccd,
               0x3ccccccd, 0x3ccccccd, 0x3ccccccd, 0x3ccccccd if bad_slot8 else 0x3c088889, 0x3ccccccd]
        itvs = [1, 1, 1, 1, 1, 1, 1, 1, 1 if bad_itv else 0, 1]
        struct.pack_into('<10I', img, self.DT_TBL, *dts)
        struct.pack_into('<10I', img, self.ITV_TBL, *itvs)
        if two_tables:
            struct.pack_into('<10I', img, self.DT_TBL2, *dts)

        def emit_reader(at, tbl):
            code = [
                ADRP(10, at, tbl), ADDI(10, 10, tbl & 0xfff),
                ADRP(8, at + 8, self.ITV_TBL), ADDI(8, 8, self.ITV_TBL & 0xfff),
                0xbc695940,  # ldr s0, [x10, w9, uxtw #2]
                0xb8695908,  # ldr w8, [x8, w9, uxtw #2]
                0xbd001e60,  # str s0, [x19, #0x1c]
                0xd503201f if missing_tick else BL(at + 28, self.TICK),
                RET,
            ]
            struct.pack_into(f'<{len(code)}I', img, at, *code)

        emit_reader(self.FN, self.DT_TBL)
        if two_tables:
            emit_reader(self.FN + 0x40, self.DT_TBL2)
        if extra_reader:
            # Stray non-flipper reference to DT_TBL
            at = self.FN + 0x80
            struct.pack_into('<3I', img, at, ADRP(10, at, self.DT_TBL), ADDI(10, 10, self.DT_TBL & 0xfff), RET)
        return img

    def test_finds_verified_csflipper_table(self):
        img = self.make_image()
        with patch('nso_code.fde_ranges', return_value=[(self.FN, self.FN + 0x40)]), \
             patch('nso_match.Image._plt_import', side_effect=lambda a: '_ZN2nn2os13GetSystemTickEv' if a == self.TICK else None):
            tbl, cnt, why = fps_target.fromsoft_flipper_table(bytes(img), TEXT, RO, DATA)
        self.assertEqual((tbl, cnt), (self.DT_TBL, 10), why)

    def test_rejects_missing_guards_or_unverified_sites(self):
        for kw in ({'missing_str': True}, {'bad_slot8': True}, {'missing_tick': True},
                   {'extra_reader': True}, {'bad_itv': True}):
            img = self.make_image(**kw)
            with patch('nso_code.fde_ranges', return_value=[(self.FN, self.FN + 0x40)]), \
                 patch('nso_match.Image._plt_import', side_effect=lambda a: '_ZN2nn2os13GetSystemTickEv' if a == self.TICK else None):
                tbl, cnt, _ = fps_target.fromsoft_flipper_table(bytes(img), TEXT, RO, DATA)
            self.assertIsNone(tbl, f'should reject {kw}')
            self.assertEqual(cnt, 0)

    def test_two_tables_fail_closed_with_red(self):
        img = self.make_image(two_tables=True)
        with patch('nso_code.fde_ranges', return_value=[(self.FN, self.FN + 0x40), (self.FN + 0x40, self.FN + 0x80)]), \
             patch('nso_match.Image._plt_import', side_effect=lambda a: '_ZN2nn2os13GetSystemTickEv' if a == self.TICK else None):
            tbl, cnt, why = fps_target.fromsoft_flipper_table(bytes(img), TEXT, RO, DATA)
        self.assertIsNone(tbl)
        self.assertEqual(cnt, 0)
        self.assertTrue(why.startswith('[RED] '), why)


if __name__ == '__main__':
    unittest.main()
