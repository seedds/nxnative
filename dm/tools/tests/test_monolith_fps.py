"""Synthetic unwind functions, relocations and vtables for Monolith timing.

The test constructs small AArch64 functions covering every structural engine
variant (interleaved/sequential setter, reallocated registers, literal/immediate
1/60 period, fadd/fcsel duration getter, optional 0.997 wait margin) and verifies
all fail-closed rejections. No function bodies or other bytes from games are
included.
"""
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nso_asm import ADRP, LDRX
import monolith_fps as fps

TEXT, RO, DATA, END = 0x1000, 0x1000, 0x2000, 0x4000
WAIT, DURATION, SETTER, PERIOD = 0x100, 0x200, 0x300, 0x400
DYN, RELA, GOT, GLOBAL, CONTEXT, VTABLE = 0x1100, 0x1200, 0x2100, 0x2300, 0x2400, 0x2500
LITERAL, MARGIN = 0x1800, 0x1810
RET = 0xd65f03c0


def ldr_w(d, n): return 0xb9400000 | n << 5 | d
def str_w(d, n): return 0xb9000000 | n << 5 | d
def ldr_s(d, n, off): return 0xbd400000 | (off // 4) << 10 | n << 5 | d
def movz(d, value): return 0x52800000 | value << 5 | d
def movk_hi(d, value): return 0x72a00000 | value << 5 | d


def address(at, reg, slot):
    return [ADRP(reg, at, slot), LDRX(reg, reg, (slot & 0xfff) // 8)]


def reader(at, slots, extra=False, fcsel_two=False, margin=False, divider=False):
    out = address(at, 19, slots[0]) + [ldr_w(8, 19)]
    out += address(at + 12, 20, slots[2]) + [LDRX(0, 20), LDRX(9, 0), LDRX(9, 9, 0x140 // 8), 0xd63f0120]
    out += [0x1e220101, 0x1e210800]  # scvtf s1,w8; fmul s0,s0,s1
    if extra:
        if fcsel_two:
            out += [0x1e201002, 0x1e210c41]  # fmov s2,#2.0; fcsel s1,s2,s1,eq
        else:
            out += [0x1e202800]  # fadd s0,s0,s0
    if divider:
        out += [0x1e211800]  # fdiv s0,s0,s1 (disqualifies as duration getter)
    if margin:
        out += [ADRP(10, at + 4 * len(out), MARGIN), ldr_s(2, 10, MARGIN & 0xfff)]
    return out + [RET]


def setter(at, slots, interleaved=False, regs=(8, 9, 10)):
    r0, r1, rt = regs
    a, b = address(at, r0, slots[0]), address(at + 8, r1, slots[1])
    if interleaved: out = a + b
    else:
        # Both forms occur in the engine, with equivalent data flow.
        out = [ADRP(r0, at, slots[0]), ADRP(r1, at + 4, slots[1]), a[1], b[1]]
    return out + [ldr_w(rt, r0), str_w(0, r0), str_w(rt, r1), RET]


def image(
    shift=0,
    interval=GLOBAL,
    previous=None,
    interleaved=False,
    setter_regs=(8, 9, 10),
    literal=False,
    margin=False,
    fcsel_two=False,
    duplicate_wait=False,
    duplicate_setter=False,
    drop_setter=False,
    bad_duration=False,
):
    """Build complete unwind tables and RELA records for synthetic engine code."""
    previous = interval + 4 if previous is None else previous
    waits = [WAIT + shift] + ([WAIT + shift + 0x500] if duplicate_wait else [])
    starts = [waits[0], DURATION + shift, SETTER + shift, PERIOD + shift]
    slots = [GOT + 8 * i for i in range(3)]
    period = [ADRP(8, starts[3], LITERAL), ldr_s(0, 8, LITERAL & 0xfff), RET] if literal else [
        movz(8, 0x8889), movk_hi(8, 0x3c88), 0x1e270100, RET]
    functions = {
        starts[0]: reader(starts[0], slots, margin=margin),
        starts[1]: reader(starts[1], slots, extra=True, fcsel_two=fcsel_two, divider=bad_duration),
        starts[3]: period,
    }
    if not drop_setter:
        functions[starts[2]] = setter(starts[2], slots, interleaved, regs=setter_regs)
    if duplicate_wait:
        functions[waits[1]] = reader(waits[1], slots, margin=margin)
    if duplicate_setter:
        functions[SETTER + shift + 0x600] = setter(SETTER + shift + 0x600, slots, interleaved, regs=setter_regs)
    out = bytearray(END)
    struct.pack_into('<I', out, 4, 0x20); out[0x20:0x24] = b'MOD0'
    struct.pack_into('<i', out, 0x24, DYN - 0x20)
    struct.pack_into('<ii', out, 0x30, 0x3000 - 0x20, 0x300c + len(functions) * 8 - 0x20)
    out[0x3000:0x3004] = bytes((1, 0x1b, 3, 0x3b))
    struct.pack_into('<iI', out, 0x3004, 0x3200 - 0x3004, len(functions))
    struct.pack_into('<II', out, 0x3200, 16, 0)
    out[0x3208:0x3211] = b'\x01zR\0\x04\x78\x1e\x01\x1b'
    for i, (start, words) in enumerate(sorted(functions.items())):
        struct.pack_into('<' + 'I' * len(words), out, start, *words)
        fde = 0x3240 + i * 24
        struct.pack_into('<ii', out, 0x300c + i * 8, start - 0x3000, fde - 0x3000)
        struct.pack_into('<IIiI', out, fde, 16, fde + 4 - 0x3200, start - (fde + 8), len(words) * 4)
    relocations = [*zip(slots, (interval, previous, CONTEXT)), (VTABLE, starts[3]), (VTABLE + 24, starts[0])]
    if duplicate_wait:
        relocations += [(VTABLE + 0x40, starts[3]), (VTABLE + 0x40 + 24, waits[1])]
    struct.pack_into('<qQqQqQ', out, DYN, 7, RELA, 8, len(relocations) * 24, 0, 0)
    for i, (slot, value) in enumerate(relocations): struct.pack_into('<QQq', out, RELA + 24 * i, slot, 1027, value)
    struct.pack_into('<ii', out, interval, -1, -1)
    struct.pack_into('<II', out, LITERAL, fps.PERIOD, 0)
    struct.pack_into('<I', out, MARGIN, fps.MARGIN)
    return out, starts


class Discovery(unittest.TestCase):
    def setUp(self):
        self.original, self.starts = image()

    def find(self, img):
        return fps.find(bytes(img), TEXT, RO, DATA)

    def rejected(self, img, text):
        off, why = self.find(img)
        self.assertIsNone(off, why)
        self.assertTrue(why.startswith('[RED] '), why)
        self.assertIn(text, why)

    def test_relocated_complete_functions_and_globals(self):
        moved, _ = image(shift=0x80, interval=GLOBAL + 0x40)
        self.assertEqual(self.find(moved)[0], GLOBAL + 0x40)

    def test_interleaved_setter_and_reallocated_registers(self):
        img, _ = image(interleaved=True, setter_regs=(11, 12, 13), fcsel_two=True)
        self.assertEqual(self.find(img)[0], GLOBAL)

    def test_literal_period(self):
        img, _ = image(literal=True)
        self.assertEqual(self.find(img)[0], GLOBAL)
        struct.pack_into('<I', img, LITERAL, 0x3d088889)  # 1/30: must be rejected
        self.rejected(img, '1/60 period')

    def test_literal_margin_is_checked_beyond_code_identity(self):
        img, _ = image(margin=True)
        self.assertEqual(self.find(img)[0], GLOBAL)
        struct.pack_into('<I', img, MARGIN, 0x3f800000)
        self.rejected(img, 'margin literal')

    def test_ambiguous_waits(self):
        self.rejected(image(duplicate_wait=True)[0], '2 matching waits')

    def test_ambiguous_setters(self):
        self.rejected(image(duplicate_setter=True)[0], '2 interval setters')

    def test_changed_duration_is_an_incomplete_implementation(self):
        self.rejected(image(bad_duration=True)[0], '0 duration getters')

    def test_wait_and_duration_must_read_the_same_current_global(self):
        changed = bytearray(self.original)
        alternate = GOT + 0x40
        struct.pack_into('<I', changed, WAIT + 4, LDRX(19, 19, (alternate & 0xfff) // 8))
        struct.pack_into('<QQq', changed, RELA + 5 * 24, alternate, 1027, GLOBAL + 0x80)
        struct.pack_into('<Q', changed, DYN + 24, 6 * 24)
        self.rejected(changed, 'do not share')

    def test_previous_value_must_be_adjacent(self):
        self.rejected(image(previous=GLOBAL + 8)[0], 'not beside')

    def test_only_writable_data_can_hold_the_interval(self):
        self.rejected(image(interval=LITERAL)[0], 'outside writable')

    def test_missing_got_relocation(self):
        changed = bytearray(self.original)
        struct.pack_into('<Q', changed, RELA + 8, 0)
        self.rejected(changed, 'no relative relocation')

    def test_unexpected_initial_value(self):
        changed = bytearray(self.original); struct.pack_into('<i', changed, GLOBAL, 60)
        self.rejected(changed, 'unexpected initial')

    def test_wrong_or_missing_period_vtable(self):
        changed = bytearray(self.original)
        struct.pack_into('<q', changed, RELA + 3 * 24 + 16, SETTER)
        self.rejected(changed, '1/60 period')

    def test_no_unwind_information_is_not_a_match(self):
        off, why = self.find(bytes(END))
        self.assertIsNone(off)
        self.assertFalse(why.startswith('[RED] '), why)

    def test_non_monolith_image_skips_without_red(self):
        img, _ = image(drop_setter=True)
        off, why = self.find(img)
        self.assertIsNone(off)
        self.assertFalse(why.startswith('[RED] '), why)


if __name__ == '__main__': unittest.main()
