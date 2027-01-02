"""A target frame rate the game steps by, found by its readers and stores (dm/tools/fps_target.py), on synthetic code, no game files: readers through the global itself (adrp + add) and
through its GOT slot (a relative relocation), the conversion into another register, too few readers, no store of 30, a dividend other than 60.0, and two fields that qualify."""
import struct
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nso_asm import ADRP, ADDI, B, BL, LDRX, MOVX, NOP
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

    def make_image(self, *, other_slot=False, other_fixed_rate=False, rise_schedule=False, switch2=False, base_mismatch=False):
        img = image()
        names = b'via.Application\0get_MaxFps\0set_MaxFps\0'
        img[RO:RO + len(names)] = names
        limit = FIELD + 4
        if switch2:
            base_reg = 14
            fixed_base = 13 if base_mismatch else base_reg
            loop = [ldr_s(base_reg, 19, FIELD), 0xd503201f, ldr_s(1, 19, limit), 0xaa0003f4,
                    fdiv(13, base_reg, 1), 0x1e600900, 0x1e2021a0, 0xbd041e60,
                    ldr_s(0, 19, FIELD if other_fixed_rate else limit), 0xaa1503f6,
                    fdiv(1, fixed_base, 0), 0xbd041e60]
        elif rise_schedule:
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
        stride = 32 if switch2 else 20
        for j, field in enumerate((FIELD, FIELD, limit, limit)):
            at = self.ACCESSORS + j * stride
            load = ldr_s(0, 8, field)
            code = obj(at, GLOBAL, got=not switch2) + [load if j % 2 == 0 else load & ~0x00400000, RET]
            if other_slot and j == 3:
                code[1] = ADDI(8, 8, (GLOBAL2 & 0xfff)) if switch2 else LDRX(8, 8, ((GOT + 8) & 0xfff) // 8)
            struct.pack_into('<5I', img, at, *code)
        return img

    def test_re_engine_rate_and_global(self):
        for kw in ({}, {'rise_schedule': True}, {'switch2': True}):
            with patch('nso_code.fde_ranges', return_value=[(self.LOOP, self.LOOP + 64)]):
                ptr, field, why = fps_target.find_float(bytes(self.make_image(**kw)), TEXT, DATA, END)
            self.assertEqual((ptr, field), (GLOBAL, FIELD + 4), why)

    def test_rejects_disagreement_between_the_accessors_or_timing_paths(self):
        with patch('nso_code.fde_ranges', return_value=[(self.LOOP, self.LOOP + 64)]):
            for kw in ({'other_slot': True}, {'other_fixed_rate': True}, {'base_mismatch': True},
                       {'rise_schedule': True, 'other_fixed_rate': True},
                       {'rise_schedule': True, 'base_mismatch': True},
                       {'switch2': True, 'other_slot': True},
                       {'switch2': True, 'other_fixed_rate': True},
                       {'switch2': True, 'base_mismatch': True}):
                self.assertIsNone(fps_target.find_re_engine(bytes(self.make_image(**kw)), TEXT, DATA, END)[0])


class MTFrameworkTest(unittest.TestCase):
    def clock(self, *, slot=GLOBAL, base=0x48, cap=0x4c, poll_base=None, step=0x78, branch=0x54ffff8c, copies=1):
        store_step = 0xbd000268 | (step << 8)
        code = [ldr_s(0, 19, base), ldr_s(1, 19, cap), ADRP(8, 0x1008, RO),
                fdiv(10, 0, 1), ldr_s(1, 8, 0), fdiv(0, 1, 0), 0x1e201001,
                0x1e283942, 0x1e220800, 0x1e212000, store_step, 0x1e2a2100,
                ldr_s(1, 19, base if poll_base is None else poll_base),
                0x1e282140, 0xf9002e69, store_step, branch, RET]
        img = image(lambda _: code * copies)
        syms = {'_ZN5sMain10mpInstanceE': (slot, 8), '_ZN5sMain4moveEv': (0x1000, 4 * len(code) * copies)}
        names = b''.join(k.encode() + b'\0' for k in syms)
        img[RO:RO + len(names)] = names
        with patch('nso_syms.defined', return_value=syms):
            return fps_target.find_float(bytes(img), TEXT, DATA, END)

    def test_targets_only_the_denominator(self):
        self.assertEqual(self.clock()[:2], (GLOBAL, 0x4c))
        self.assertEqual(self.clock(slot=GLOBAL2, base=0x50, cap=0x54, step=0x80)[:2], (GLOBAL2, 0x54))

    def test_rejects_invalid_slot_or_unverified_wait(self):
        for kw in ({'slot': END}, {'slot': RO}, {'slot': GLOBAL + 4},
                   {'base': 0x4c}, {'poll_base': 0x4c}, {'step': 0x4c},
                   {'branch': 0x54ffffac}, {'branch': RET}):  # skips the base reload or never loops
            self.assertIsNone(self.clock(**kw)[0], kw)
        ptr, _, why = self.clock(copies=2)
        self.assertIsNone(ptr)
        self.assertIn('[RED]', why)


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


class NlgLimiterTest(unittest.TestCase):
    FN = 0x1200
    TARGET = RO + 0x180
    TARGET2 = RO + 0x184

    def make_image(self, *, val=1000.0 / 30.0, with_cmp=True, extra_read=False, second_fn=False):
        img = image()
        strs = b'\0_ZN2nn2os11SleepThreadENS_8TimeSpanE\0_ZN2nn2os13GetSystemTickEv\0_ZN2nn2os11GetTlsValueENS0_7TlsSlotE\0'
        img[RO:RO + len(strs)] = strs
        struct.pack_into('<f', img, self.TARGET, val)
        struct.pack_into('<f', img, self.TARGET2, val)

        def emit_limiter(at, tgt):
            code = [0x7101043f if with_cmp else NOP]
            code += [
                BL(at + 4, 0x500), BL(at + 8, 0x520), BL(at + 12, 0x540),
                ADRP(8, at + 16, tgt),
                0xbd400101 | (((tgt & 0xfff) // 4) << 10),  # ldr s1, [x8, #lo]
                RET,
            ]
            struct.pack_into(f'<{len(code)}I', img, at, *code)

        emit_limiter(self.FN, self.TARGET)
        if extra_read:
            at = self.FN + 0x80
            struct.pack_into('<3I', img, at, ADRP(8, at, self.TARGET),
                             0xbd400101 | (((self.TARGET & 0xfff) // 4) << 10), RET)
        if second_fn:
            emit_limiter(self.FN + 0xc0, self.TARGET2)
        return img

    def _callers(self, img, second=False):
        fns = {self.FN: self.FN + 0x40}
        if second:
            fns[self.FN + 0xc0] = self.FN + 0x100
        return fns

    def test_finds_nlg_limiter_at_shifted_offset(self):
        img = self.make_image()
        callers = {self.FN: [4]}
        with patch('nso_match.Image') as MockImg:
            inst = MockImg.return_value
            inst.functions = self._callers(img)
            inst.callers.side_effect = lambda s: callers
            got, why = fps_target.find_nlg_limiter(bytes(img), TEXT, RO, DATA)
        self.assertEqual(got, self.TARGET, why)

    def test_rejects_missing_cmp_bad_float_external_read_and_ambiguity(self):
        cases = (
            (self.make_image(with_cmp=False), False, False, 'with_cmp=False'),
            (self.make_image(val=16.666666), False, False, 'val=16.666666'),
            (self.make_image(extra_read=True), False, True, 'extra_read=True'),
            (self.make_image(second_fn=True), True, True, 'second_fn=True'),
        )
        for img, second, expect_red, label in cases:
            callers = {self.FN: [4]}
            if second:
                callers[self.FN + 0xc0] = [4]
            with patch('nso_match.Image') as MockImg:
                inst = MockImg.return_value
                inst.functions = self._callers(img, second)
                inst.callers.side_effect = lambda _s, callers=callers: callers
                got, why = fps_target.find_nlg_limiter(bytes(img), TEXT, RO, DATA)
            self.assertIsNone(got, label)
            self.assertEqual(why.startswith('[RED] '), expect_red, f'{label}: {why}')


class CriterionTimingTest(unittest.TestCase):
    SPIN = 0x1000
    TICK = 0x1400
    MAIN = 0x1800
    SETUP = 0x1c00
    GETTER = 0x800
    PLT_TICK = 0x500

    def make_image(self, *, timer_off=0x123400, step_ptr=0xa200, mode_off=0xec, include_step=True):
        img = bytearray(0xe000)
        strs = b'\0_ZN2nn2os13GetSystemTickEv\0'
        img[RO:RO + len(strs)] = strs
        env_base = step_ptr + 0x6e0

        # mode_getter
        struct.pack_into('<3I', img, self.GETTER, 0xf9400408, 0xf9400100 | ((0x200 // 8) << 10), RET)

        # spin_fn: calls GetSystemTick twice with a loop back to the second call, ldr [x19,#0x20], ldpsw [x19,#0x28]
        spin_code = [
            0xaa0003f3,  # mov x19, x0
            BL(self.SPIN + 4, self.PLT_TICK),
            0xf9401268,  # ldr x8, [x19, #0x20]
            BL(self.SPIN + 12, self.PLT_TICK),
            0x54ffffcc,  # b.gt self.SPIN + 12 (imm = -2 -> -8? wait -1 is 0x7ffff -> imm=-1*4=-4: b.gt at +16 -> +12)
            0x69452668,  # ldpsw x8, x9, [x19, #0x28]
            RET,
        ]
        # imm7=-1 for +12 from +16: (-1 & 0x7ffff) << 5 | 0xc = 0x54ffffec
        spin_code[4] = 0x54ffffec
        struct.pack_into(f'<{len(spin_code)}I', img, self.SPIN, *spin_code)

        # tick_fn: mov x19, x0; bl getter; ldr w10,[x0,#mode_off]; cmp w10,#1; movz+movk / add x0,x19,x8; bl spin; ldp s0,s1,[x19,#0x50]; ret
        tick_code = [
            0xaa0003f3,  # mov x19, x0
            BL(self.TICK + 4, self.GETTER),
            0xb940000a | ((mode_off // 4) << 10),  # ldr w10, [x0, #mode_off]
            0x7100055f,  # cmp w10, #1
            0x52800008 | ((timer_off & 0xffff) << 5),
            0x72a00008 | (((timer_off >> 16) & 0xffff) << 5),
            0x8b080260,  # add x0, x19, x8
            BL(self.TICK + 28, self.SPIN),
            0x2d4a0660 if include_step else NOP,  # ldp s0, s1, [x19, #0x50]
            RET,
        ]
        struct.pack_into(f'<{len(tick_code)}I', img, self.TICK, *tick_code)

        # fn_main: env_base init x2, adrp x21 setup_ptr page, bl SETUP, ldr x0, [x21, #(step_ptr+8)&0xfff], bl TICK, ret
        main_code = [
            ADRP(19, self.MAIN, env_base), ADDI(19, 19, env_base & 0xfff),
            MOVX(0, 19), BL(self.MAIN + 12, self.GETTER),
            MOVX(0, 19), BL(self.MAIN + 20, self.GETTER),
            ADRP(21, self.MAIN + 24, step_ptr + 8),
            BL(self.MAIN + 28, self.SETUP),
            LDRX(0, 21, ((step_ptr + 8) & 0xfff) // 8),
            BL(self.MAIN + 36, self.TICK),
            RET,
        ]
        struct.pack_into(f'<{len(main_code)}I', img, self.MAIN, *main_code)

        # setup_fn: adrp/add step_ptr into x21; add x19, x21, #0x6e0; str x0, [x21]; str x20, [x21, #8]; ret
        setup_code = [
            ADRP(21, self.SETUP, step_ptr), ADDI(21, 21, step_ptr & 0xfff),
            0x91000000 | (0x6e0 << 10) | (21 << 5) | 19,  # add x19, x21, #0x6e0
            0xf90002a0,  # str x0, [x21]
            0xf90006b4,  # str x20, [x21, #8]
            RET,
        ]
        struct.pack_into(f'<{len(setup_code)}I', img, self.SETUP, *setup_code)
        return img

    def test_finds_criterion_timing(self):
        img = self.make_image(timer_off=0x123400, step_ptr=0xa200, mode_off=0xec)
        fns = {self.GETTER: self.GETTER + 12, self.SPIN: self.SPIN + 32,
               self.TICK: self.TICK + 44, self.MAIN: self.MAIN + 48, self.SETUP: self.SETUP + 28}
        with patch('nso_match.Image') as MockImg:
            inst = MockImg.return_value
            inst.functions = fns
            inst.callers.return_value = {self.SPIN: [4, 12]}
            got, why = fps_target.find_criterion_timing(bytes(img), TEXT, DATA, 0xe000)
        self.assertEqual(got, (0xa200 + 0x6e0 + 0xec, 0xa200, 0x123400 + 0x18), why)

    def test_rejects_missing_step_read_with_red(self):
        img = self.make_image(include_step=False)
        fns = {self.GETTER: self.GETTER + 12, self.SPIN: self.SPIN + 32,
               self.TICK: self.TICK + 44, self.MAIN: self.MAIN + 48, self.SETUP: self.SETUP + 28}
        with patch('nso_match.Image') as MockImg:
            inst = MockImg.return_value
            inst.functions = fns
            inst.callers.return_value = {self.SPIN: [4, 12]}
            got, why = fps_target.find_criterion_timing(bytes(img), TEXT, DATA, 0xe000)
        self.assertIsNone(got)
        self.assertTrue(why.startswith('[RED] '), why)


class AnvilLimiterTest(unittest.TestCase):
    def make_image(self, *, ptr=0xa200, field=0x98, low_flag=0xa119, with_strings=True, with_getter=True,
                   with_backup=True, duplicate=False, setter_reg=8, flag_reg=9, ptr_reg=10):
        img = image()
        if with_strings:
            s = b'FrameRateTarget\0UseFrameRateLimiterInCutscene\0'
            img[RO:RO + len(s)] = s

        def emit_setter(at, p, f, lf, kreg, preg, qreg):
            words = [
                0x52a84400 | kreg,                                               # movz wK, #0x4220, lsl #16 (40.0f)
                ADRP(preg, at + 4, lf),                                          # adrp xP, lf_page
                0x1e270001 | (kreg << 5),                                        # fmov s1, wK
                0x1e212000,                                                      # fcmp s0, s1
                0x2f00e401,                                                      # movi d1, #0
                0x1e214404,                                                      # fccmp s0, s1, #4, mi
                0x1a9fd7e0 | kreg,                                               # cset wK, gt
                0x39000000 | ((lf & 0xfff) << 10) | (preg << 5) | kreg,          # strb wK, [xP, #lf_lo]
                ADRP(qreg, at + 32, p),                                          # adrp xQ, p_page
                LDRX(qreg, qreg, (p & 0xfff) // 8),                              # ldr xQ, [xQ, #p_lo]
                0xbd000000 | ((f // 4) << 10) | (qreg << 5),                     # str s0, [xQ, #field]
                RET,
            ]
            struct.pack_into(f'<{len(words)}I', img, at, *words)

        def emit_getter(at, p, f, qreg):
            words = [
                ADRP(qreg, at, p),
                LDRX(qreg, qreg, (p & 0xfff) // 8),
                0xbd400000 | ((f // 4) << 10) | (qreg << 5),
                RET,
            ]
            struct.pack_into(f'<{len(words)}I', img, at, *words)

        def emit_backup(at, f, lf, kreg, preg, qreg):
            words = [
                0x52a84400 | kreg,
                ADRP(preg, at + 4, lf),
                0xbd400000 | (((f + 4) // 4) << 10) | (qreg << 5),               # ldr s0, [xQ, #field+4]
                0xbd000000 | ((f // 4) << 10) | (qreg << 5),                     # str s0, [xQ, #field]
                0x39000000 | ((lf & 0xfff) << 10) | (preg << 5) | kreg,          # strb wK, [xP, #lf_lo]
                RET,
            ]
            struct.pack_into(f'<{len(words)}I', img, at, *words)

        emit_setter(0x1000, ptr, field, low_flag, setter_reg, flag_reg, ptr_reg)
        if with_getter:
            emit_getter(0x1400, ptr, field, ptr_reg)
        if with_backup:
            emit_backup(0x1800, field, low_flag, setter_reg, flag_reg, ptr_reg)
        if duplicate:
            emit_setter(0x2000, ptr + 8, field + 8, low_flag + 1, setter_reg, flag_reg, ptr_reg)
            emit_getter(0x2400, ptr + 8, field + 8, ptr_reg)
        return bytes(img)

    def test_finds_anvil_limiter_and_backup_copy(self):
        img = self.make_image(ptr=0xa200, field=0x98, low_flag=0xa119, setter_reg=11, flag_reg=12, ptr_reg=13)
        got, why = fps_target.find_anvil_limiter(img, TEXT, RO, DATA, END)
        self.assertEqual(got, (0xa200, 0x98, 0xa119, 2), why)

    def test_single_copy_without_backup_restore(self):
        img = self.make_image(with_backup=False)
        got, why = fps_target.find_anvil_limiter(img, TEXT, RO, DATA, END)
        self.assertEqual(got, (0xa200, 0x98, 0xa119, 1), why)

    def test_requires_strings_and_getter(self):
        self.assertEqual(fps_target.find_anvil_limiter(self.make_image(with_strings=False), TEXT, RO, DATA, END), (None, ''))
        self.assertEqual(fps_target.find_anvil_limiter(self.make_image(with_getter=False), TEXT, RO, DATA, END), (None, ''))

    def test_multiple_candidates_fail_closed(self):
        got, why = fps_target.find_anvil_limiter(self.make_image(duplicate=True), TEXT, RO, DATA, END)
        self.assertIsNone(got)
        self.assertTrue(why.startswith('[RED] '), why)


class KatanaFpsModeTest(unittest.TestCase):
    def make_image(self, mode_addr=0xaeb8, table_stride=4, split_store=False,
                   with_reader=True, duplicate=False):
        img = bytearray(END)

        def write_table(at, stride):
            if stride == 4:
                struct.pack_into('<3I', img, at, 30, 60, 120)
            else:
                for i, fps in enumerate((30, 60, 120)):
                    struct.pack_into('<III', img, at + i * 12, 0, 0, fps)

        def emit_setter(at, addr, split=False):
            words = [
                0x7100781f,                           # cmp w0, #0x1e
                0x540000e0,                           # b.eq ...
                0x7101e01f,                           # cmp w0, #0x78
                0x540000e0,                           # b.eq ...
                0x7100f01f,                           # cmp w0, #0x3c
                0x54000101,                           # b.ne ret
                0x52800028,                           # mov w8, #1
                0x14000004,                           # b store
                0x2a1f03e8,                           # mov w8, wzr
                0x14000002,                           # b store
                0x52800048,                           # mov w8, #2
            ]
            store_pc = at + len(words) * 4
            if split:
                words.append(ADRP(9, store_pc, addr))
                words.append(0x91000000 | ((addr & 0xfff) << 10) | (9 << 5) | 9)   # add x9, x9, #lo
                words.append(0x39000000 | (9 << 5) | 8)                            # strb w8, [x9]
            else:
                words.append(ADRP(9, store_pc, addr))
                words.append(0x39000000 | ((addr & 0xfff) << 10) | (9 << 5) | 8)   # strb w8, [x9, #lo]
            words.append(RET)
            struct.pack_into(f'<{len(words)}I', img, at, *words)

        def emit_reader(at, addr, tab):
            words = [
                ADRP(8, at, addr),
                0x39400000 | ((addr & 0xfff) << 10) | (8 << 5) | 8,               # ldrb w8, [x8, #lo]
                ADRP(10, at + 8, tab),
                0x91000000 | ((tab & 0xfff) << 10) | (10 << 5) | 10,              # add x10, x10, #tab_lo
                RET,
            ]
            struct.pack_into(f'<{len(words)}I', img, at, *words)

        tab = RO + 0x100
        write_table(tab, table_stride)
        emit_setter(0x1000, mode_addr, split=split_store)
        if with_reader:
            emit_reader(0x1400, mode_addr, tab)
        if duplicate:
            emit_setter(0x2000, mode_addr + 1, split=False)
            emit_reader(0x2400, mode_addr + 1, tab)
        return bytes(img)

    def test_finds_stride4_and_stride12_tables(self):
        got, why = fps_target.find_katana_fps_mode(self.make_image(table_stride=4), TEXT, RO, DATA, END)
        self.assertEqual(got, 0xaeb8, why)
        got, why = fps_target.find_katana_fps_mode(self.make_image(table_stride=12), TEXT, RO, DATA, END)
        self.assertEqual(got, 0xaeb8, why)

    def test_finds_split_add_store(self):
        got, why = fps_target.find_katana_fps_mode(self.make_image(split_store=True), TEXT, RO, DATA, END)
        self.assertEqual(got, 0xaeb8, why)

    def test_requires_table_reader(self):
        self.assertEqual(
            fps_target.find_katana_fps_mode(self.make_image(with_reader=False), TEXT, RO, DATA, END),
            (None, ''),
        )

    def test_multiple_candidates_fail_closed(self):
        got, why = fps_target.find_katana_fps_mode(self.make_image(duplicate=True), TEXT, RO, DATA, END)
        self.assertIsNone(got)
        self.assertTrue(why.startswith('[RED] '), why)


class KatanaFpsTableModeTest(unittest.TestCase):
    def make_image(self, mode_addr=0xa600, got_slot=0xa080, use_got=False,
                   readers=4, with_writer=True, duplicate=False, use_smull=False,
                   unrelated_idx=False, unrelated_tab=False, unrelated_stride=False,
                   use_smsubl=False, neighbor_global=None):
        img = bytearray(END)
        struct.pack_into('<I', img, 4, MOD0)
        img[MOD0:MOD0 + 4] = b'MOD0'
        struct.pack_into('<i', img, MOD0 + 4, DYN - MOD0)
        struct.pack_into('<qQqQqQ', img, DYN, 7, RELA, 8, 24, 0, 0)
        struct.pack_into('<QQq', img, RELA, got_slot, 1027, mode_addr)

        tab = RO + 0x200
        rows = (
            (60, 1.0 / 60.0, 1, 1, 1.0 / 15.0),
            (30, 1.0 / 30.0, 2, 2, 1.0 / 15.0),
            (60, 1.0 / 60.0, 1, 1, 1.0 / 15.0),
            (120, 1.0 / 120.0, 1, 1, 1.0 / 15.0),
        )
        for i, r in enumerate(rows):
            struct.pack_into('<IfIIf', img, tab + i * 20, *r)

        def emit_reader(at, addr, via_got=False):
            words = []
            if neighbor_global is not None:
                words.append(ADRP(12, at, neighbor_global))
                words.append(0xb980018c | (((neighbor_global & 0xfff) // 4) << 10))  # ldrsw x12, [x12, #lo]
            p_load = at + len(words) * 4
            if via_got:
                words.append(ADRP(8, p_load, got_slot))
                words.append(LDRX(8, 8, (got_slot & 0xfff) // 8))
                words.append(0xb9800108)                                          # ldrsw x8, [x8]
            else:
                words.append(ADRP(8, p_load, addr))
                words.append(0xb9800108 | (((addr & 0xfff) // 4) << 10))          # ldrsw x8, [x8, #lo]
            idx = 2 if unrelated_idx else 8
            sreg = 3 if unrelated_stride else 9
            if use_smull:
                words.append(0x52800289)                                          # mov w9, #0x14
                words.append(0x9b207c08 | (sreg << 16) | (idx << 5))              # smull x8, wIdx, wS
                p_tab = at + len(words) * 4
                words.extend([
                    ADRP(10, p_tab, tab),
                    0x9100014a | ((tab & 0xfff) << 10),                           # add x10, x10, #tab_lo
                    0xb8686948 if not unrelated_tab else 0xb8686888,              # ldr w8, [x10/x4, x8]
                    RET,
                ])
            else:
                p_tab = at + len(words) * 4
                ra = 4 if unrelated_tab else 10
                op = 0x9b208008 if use_smsubl else 0x9b200008
                words.extend([
                    ADRP(10, p_tab, tab),
                    0x9100014a | ((tab & 0xfff) << 10),                           # add x10, x10, #tab_lo
                    0x52800289,                                                    # mov w9, #0x14
                    op | (sreg << 16) | (ra << 10) | (idx << 5),                  # smaddl/smsubl x8, wIdx, wS, xA
                    RET,
                ])
            struct.pack_into(f'<{len(words)}I', img, at, *words)

        def emit_writer(at, addr):
            idx = 2 if unrelated_idx else 1
            sreg = 3 if unrelated_stride else 8
            ra = 4 if unrelated_tab else 9
            op = 0x9b208008 if use_smsubl else 0x9b200008
            words = [
                ADRP(8, at, addr),
                ADRP(9, at + 4, tab),
                0x91000129 | ((tab & 0xfff) << 10),                               # add x9, x9, #tab_lo
                0xb9000101 | (((addr & 0xfff) // 4) << 10),                       # str w1, [x8, #lo]
                0x52800288,                                                        # mov w8, #0x14
                op | (sreg << 16) | (ra << 10) | (idx << 5),                      # smaddl/smsubl x8, wIdx, wS, xA
            ]
            if neighbor_global is not None:
                p_nb = at + len(words) * 4
                words.extend([
                    ADRP(12, p_nb, neighbor_global),
                    0xb9000180 | (((neighbor_global & 0xfff) // 4) << 10),        # str w0, [x12, #lo]
                ])
            words.append(RET)
            struct.pack_into(f'<{len(words)}I', img, at, *words)

        for i in range(readers):
            emit_reader(0x1000 + i * 0x40, mode_addr, via_got=(use_got and i % 2 == 1))
        if with_writer:
            emit_writer(0x1800, mode_addr)
        if duplicate:
            for i in range(4):
                emit_reader(0x2000 + i * 0x40, mode_addr + 8, via_got=False)
            emit_writer(0x2800, mode_addr + 8)
        return bytes(img)

    def test_finds_direct_got_and_smull_readers(self):
        got, why = fps_target.find_katana_fps_table_mode(self.make_image(use_got=False), TEXT, RO, DATA, END)
        self.assertEqual(got, 0xa600, why)
        got2, why2 = fps_target.find_katana_fps_table_mode(self.make_image(use_got=True), TEXT, RO, DATA, END)
        self.assertEqual(got2, 0xa600, why2)
        got3, why3 = fps_target.find_katana_fps_table_mode(self.make_image(use_smull=True), TEXT, RO, DATA, END)
        self.assertEqual(got3, 0xa600, why3)

    def test_unrelated_index_table_stride_or_smsubl_rejected(self):
        for kw in (
            {'unrelated_idx': True},
            {'unrelated_idx': True, 'use_smull': True},
            {'unrelated_tab': True},
            {'unrelated_tab': True, 'use_smull': True},
            {'unrelated_stride': True},
            {'use_smsubl': True},
        ):
            with self.subTest(**kw):
                self.assertEqual(
                    fps_target.find_katana_fps_table_mode(self.make_image(**kw), TEXT, RO, DATA, END),
                    (None, ''),
                )

    def test_unrelated_neighbor_global_ignored(self):
        got, why = fps_target.find_katana_fps_table_mode(
            self.make_image(neighbor_global=0xa620), TEXT, RO, DATA, END
        )
        self.assertEqual(got, 0xa600, why)

    def test_requires_enough_readers_and_writer(self):
        self.assertEqual(
            fps_target.find_katana_fps_table_mode(self.make_image(readers=2), TEXT, RO, DATA, END),
            (None, ''),
        )
        self.assertEqual(
            fps_target.find_katana_fps_table_mode(self.make_image(with_writer=False), TEXT, RO, DATA, END),
            (None, ''),
        )

    def test_multiple_candidates_fail_closed(self):
        got, why = fps_target.find_katana_fps_table_mode(self.make_image(duplicate=True), TEXT, RO, DATA, END)
        self.assertIsNone(got)
        self.assertTrue(why.startswith('[RED] '), why)


class CryEngineFpsTest(unittest.TestCase):
    SLEEP = 0x7000
    UNLOCK = 0x7040

    def make_image(self, *, maxfps_va=0xa200, period_va=0xa408, with_string=True,
                   with_period=True, rodata_scale=False, dup_maxfps=False, dup_period=False):
        img = bytearray(END)
        str_va = RO + 0x100
        scale_va = RO + 0x140
        if with_string:
            img[str_va:str_va + 11] = b'sys_MaxFPS\0'
        struct.pack_into('<I', img, scale_va, 0x49742400)  # 1e6f
        img[RO + 0x200:RO + 0x226] = b'_ZN2nn2os11SleepThreadENS_8TimeSpanE\0'

        def emit_reg(at, var_va, name_reg=1):
            words = [
                0xf9400008,                                                        # ldr x8, [x0]
                ADRP(name_reg, at + 4, str_va),
                0x91000001 | ((str_va & 0xfff) << 10) | (name_reg << 5),          # add x1, xR, #lo
                ADRP(2, at + 12, var_va),
                0x91000002 | ((var_va & 0xfff) << 10) | (2 << 5),                 # add x2, x2, #lo
                0xf9402108,                                                        # ldr x8, [x8, #0x40]
                0x12800003,                                                        # mov w3, #-1
                0xd63f0100,                                                        # blr x8
                RET,
            ]
            struct.pack_into(f'<{len(words)}I', img, at, *words)

        def emit_sleep(at, per_va, use_rodata=False):
            words = [
                ADRP(20, at, per_va),
                0x91000014 | ((per_va & 0xfff) << 10) | (20 << 5),                # add x20, x20, #lo
                BL(at + 8, self.UNLOCK),
                0xbd400280,                                                        # ldr s0, [x20]
                0x1e282000,                                                        # fcmp s0, s8
            ]
            # b.le jumps past bl SleepThread
            body_len = 8 if use_rodata else 9
            words.append(0x5400000d | (((body_len + 1) & 0x7ffff) << 5))          # b.le after_sleep
            if use_rodata:
                p_adrp = at + len(words) * 4
                words.extend([
                    ADRP(8, p_adrp, scale_va),
                    0xbd400101 | (((scale_va & 0xfff) // 4) << 10),               # ldr s1, [x8, #lo]
                    0x1e283800,                                                    # fsub s0, s0, s8
                ])
            else:
                words.extend([
                    0x52848008,                                                    # movz w8, #0x2400
                    0x72a92e88,                                                    # movk w8, #0x4974, lsl #16
                    0x1e283800,                                                    # fsub s0, s0, s8
                    0x1e270101,                                                    # fmov s1, w8
                ])
            p_bl = at + (len(words) + 4) * 4
            words.extend([
                0x1e210800,                                                        # fmul s0, s0, s1
                0x52807d09,                                                        # movz w9, #0x3e8
                0x9e380008,                                                        # fcvtzs x8, s0
                0x9b097d00,                                                        # mul x0, x8, x9
                BL(p_bl, self.SLEEP),
                RET,
            ])
            struct.pack_into(f'<{len(words)}I', img, at, *words)

        emit_reg(0x1000, maxfps_va)
        if dup_maxfps:
            emit_reg(0x1100, maxfps_va + 4, name_reg=9)
        if with_period:
            emit_sleep(0x2000, period_va, use_rodata=rodata_scale)
        if dup_period:
            emit_sleep(0x2200, period_va + 4, use_rodata=False)
        return bytes(img)

    def _run(self, img):
        with patch('nso_match.Image') as MockImg:
            MockImg.return_value._plt_import.side_effect = (
                lambda t: '_ZN2nn2os11SleepThreadENS_8TimeSpanE' if t == self.SLEEP else None
            )
            return fps_target.find_cryengine_fps(img, TEXT, RO, DATA, END)

    def test_finds_maxfps_and_render_period(self):
        got, why = self._run(self.make_image())
        self.assertEqual(got, (0xa200, 0xa408), why)
        got2, why2 = self._run(self.make_image(rodata_scale=True))
        self.assertEqual(got2, (0xa200, 0xa408), why2)

    def test_finds_maxfps_without_render_period(self):
        got, why = self._run(self.make_image(with_period=False))
        self.assertEqual(got, (0xa200, None), why)

    def test_missing_string_returns_none(self):
        self.assertEqual(self._run(self.make_image(with_string=False)), (None, ''))

    def test_multiple_candidates_fail_closed(self):
        got, why = self._run(self.make_image(dup_maxfps=True))
        self.assertIsNone(got)
        self.assertTrue(why.startswith('[RED] '), why)
        got2, why2 = self._run(self.make_image(dup_period=True))
        self.assertIsNone(got2)
        self.assertTrue(why2.startswith('[RED] '), why2)


class DragonEngineFpsTest(unittest.TestCase):
    def make_image(self, *, mode_va=0xa680, init_val=4, mode_reg=8, idx_reg=19,
                   with_t4=True, with_t5=True, with_all_imms=True, with_udiv=True,
                   use_add=False, duplicate=False):
        img = bytearray(END)
        t4_va = RO + 0x110
        t5_va = RO + 0x220
        if with_t4:
            struct.pack_into('<4I', img, t4_va, 8333333, 11111111, 16666666, 33333333)
        if with_t5:
            struct.pack_into('<5I', img, t5_va, 8333333, 8333333, 11111111, 16666666, 33333333)
        struct.pack_into('<I', img, mode_va, init_val)
        if duplicate:
            struct.pack_into('<I', img, mode_va + 8, init_val)

        def emit_fn(at, va, mr, ir):
            words = []
            p = lambda: at + len(words) * 4
            if use_add:
                words.extend([
                    ADRP(mr, p(), va),
                    0x91000000 | (mr << 5) | mr | ((va & 0xfff) << 10),   # add xM, xM, #lo
                    0xb9400000 | (mr << 5) | mr,                           # ldr wM, [xM]
                ])
            else:
                words.extend([
                    ADRP(mr, p(), va),
                    0xb9400000 | (mr << 5) | mr | (((va & 0xfff) // 4) << 10),  # ldr wM, [xM, #lo]
                ])
            # Scene-cap clamps (csel + csinc) preserving mr
            words.extend([
                0x1a8b0000 | (mr << 5) | mr,                               # csel wM, wM, w11, eq
                0x1a9f8400 | (mr << 5) | mr,                               # csinc wM, wM, wzr, hi
                0x51000400 | (mr << 5) | ir,                               # sub wIdx, wM, #1
                0x52800f0a,                                                # mov w10, #120
                0x52800b4a,                                                # mov w10, #90
                0x5280078a,                                                # mov w10, #60
            ])
            if with_all_imms:
                words.append(0x528003ca)                                   # mov w10, #30
            # T4 lookup: adrp x12, t4; add x12, x12, #lo; ldr w12, [x12, wIdx, sxtw #2]
            words.extend([
                ADRP(12, p(), t4_va),
                0x9100018c | ((t4_va & 0xfff) << 10),
                0xb860d98c | (ir << 16),
            ])
            # T5 lookup: adrp x9, t5; add x9, x9, #lo; ldr w23, [x9, wM, sxtw #2]
            words.extend([
                ADRP(9, p(), t5_va),
                0x91000129 | ((t5_va & 0xfff) << 10),
                0xb860d937 | (mr << 16),
            ])
            if with_udiv:
                words.extend([
                    0x52800788,                                            # mov w8, #60
                    0x1aca0914,                                            # udiv w20, w8, w10
                ])
            words.append(RET)
            struct.pack_into(f'<{len(words)}I', img, at, *words)

        emit_fn(0x1000, mode_va, mode_reg, idx_reg)
        if duplicate:
            emit_fn(0x2000, mode_va + 8, 9, 20)
        return bytes(img)

    def test_finds_direct_add_and_shifted_registers(self):
        got, why = fps_target.find_dragon_fps_mode(self.make_image(), TEXT, RO, DATA, END)
        self.assertEqual(got, 0xa680, why)
        got2, why2 = fps_target.find_dragon_fps_mode(
            self.make_image(use_add=True, mode_reg=11, idx_reg=22, mode_va=0xa704), TEXT, RO, DATA, END
        )
        self.assertEqual(got2, 0xa704, why2)

    def test_rejects_missing_invariants_or_bad_initial_value(self):
        cases = (
            ('no_t4', self.make_image(with_t4=False)),
            ('no_t5', self.make_image(with_t5=False)),
            ('missing_imm', self.make_image(with_all_imms=False)),
            ('no_udiv', self.make_image(with_udiv=False)),
            ('init_0', self.make_image(init_val=0)),
            ('init_5', self.make_image(init_val=5)),
        )
        for name, img in cases:
            with self.subTest(case=name):
                self.assertEqual(
                    fps_target.find_dragon_fps_mode(img, TEXT, RO, DATA, END),
                    (None, ''),
                )

    def test_multiple_candidates_fail_closed(self):
        got, why = fps_target.find_dragon_fps_mode(self.make_image(duplicate=True), TEXT, RO, DATA, END)
        self.assertIsNone(got)
        self.assertTrue(why.startswith('[RED] '), why)


if __name__ == '__main__':
    unittest.main()
