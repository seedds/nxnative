"""Snowdrop's three-pool allocator found without a build ID (dm/tools/snowdrop_pools.py) on synthetic images, no game files: both builds' encodings and field offsets,
gate parameter packing, and fail closed: a part that differs gates nothing, with a [RED] reason once the shape is there."""
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import snowdrop_pools as sp

RET, NOP = 0xd65f03c0, 0xd503201f
TEXT = 0x4000
CTOR, RESERVE, META, LARGE = 0x1000, 0x2000, 0x2100, 0x2200
W1, X2 = 0x2A1F03E1, 0xAA1F03E2
MOVZ4 = lambda rd: 0xD2C00020 | rd      # mov xD, #4 GB
MOVZ12 = lambda rd: 0xD2C00060 | rd     # mov xD, #12 GB
ORR4 = lambda rd: 0xB26003E0 | rd       # the same, as orr xD, xzr, #bitmask
ORR12 = lambda rd: 0xB26007E0 | rd


def bl(frm, to): return 0x94000000 | ((to - frm) // 4 & 0x3FFFFFF)
def mov(rd, rn): return 0xAA0003E0 | rn << 16 | rd
def str_x(rt, rn, off): return 0xF9000000 | (off // 8) << 10 | rn << 5 | rt
def stp(rt, rt2, rn, off): return 0xA9000000 | (off // 8 & 0x7F) << 15 | rt2 << 10 | rn << 5 | rt
def add_reg(rd, rn, rm): return 0x8B000000 | rm << 16 | rn << 5 | rd
def add_imm_hi(rd, rn, imm12): return 0x91400000 | imm12 << 10 | rn << 5 | rd


def body(f=0x98, load4=MOVZ4, load12=MOVZ12, w5=0x52A00025, reserve2=RESERVE, x2_second=X2, total_reg=0, end_used=True, xb=22):
    """The constructor's instructions at CTOR, in Sparks of Hope's order"""
    w = [str_x(8, 0, f), mov(19, 0), stp(8, 8, 0, f + 8)]   # the sizes go to the object, before and after its register is saved
    w = [load4(8), mov(20, 1)] + w
    w += [None, add_imm_hi(22, 0, 0x30), mov(21, 0), mov(0, 22), W1, X2, None, add_reg(8, 22, 0)]
    w += [load12(xb), W1, stp(0, 8, 19, f + 0x28), load12(total_reg), x2_second, None]
    w += [mov(1, 0), stp(0, 8, 19, f + 0x18), add_reg(8, 0, xb) if end_used else NOP, w5, None]
    out, pc = [], CTOR
    targets = iter((META, RESERVE, reserve2, LARGE))
    for x in w:
        out.append(bl(pc, next(targets)) if x is None else x)
        pc += 4
    return out


def image(words=None, extra=None):
    img = bytearray(TEXT)
    words = body() if words is None else words
    struct.pack_into(f'<{len(words)}I', img, CTOR, *words)
    wrapper = [0xD10083FF, mov(1, 0), 0x910023E0, bl(RESERVE + 12, 0x3000), RET]
    struct.pack_into(f'<{len(wrapper)}I', img, RESERVE, *wrapper)
    if extra: struct.pack_into(f'<{len(extra)}I', img, 0x3800, *extra)
    return img


def find(img): return sp.find(bytes(img), TEXT)


class FindTest(unittest.TestCase):
    def test_found_both_encodings(self):
        for load4, load12, w5, f in ((MOVZ4, MOVZ12, 0x52A00025, 0x98), (ORR4, ORR12, 0x321003E5, 0x90)):
            s, why = find(image(body(f=f, load4=load4, load12=load12, w5=w5)))
            assert s is not None, why
            self.assertEqual((s['sizes'], s['field'], s['xs'], s['xb']), (CTOR, f, 19, 22), why)
            self.assertLess(s['end'], s['total'])
            self.assertLess(s['total'], s['pages'])
            # Gate parameter fits in positive 32-bit int and decodes back to (xs, xb, field).
            param = s['xs'] | s['xb'] << 5 | (s['field'] >> 3) << 10
            arg = 27 | param << 8
            self.assertTrue(0 < arg < (1 << 31))
            decoded = arg >> 8
            self.assertEqual((decoded & 31, (decoded >> 5) & 31, (decoded >> 10) << 3), (19, 22, f))

    def test_runtime_gate_does_not_require_unused_x2_slot(self):
        # Runtime observation gates replace mov x0,#12 GB and mov w5,#0x10000 directly without borrowing mov x2,xzr.
        s, why = find(image(body(x2_second=NOP)))
        assert s is not None, why
        self.assertEqual((s['xs'], s['xb'], s['field']), (19, 22, 0x98))

    def test_nothing_there_is_not_red(self):
        s, why = find(bytearray(TEXT))
        self.assertIsNone(s)
        self.assertFalse(why.startswith('[RED] '), why)

    def test_a_part_that_differs_is_red(self):
        for what, words in (('different calls', body(reserve2=0x2300)), ('12 GB not from x0', body(total_reg=3)),
                            ('the end unused', body(end_used=False)), ('end not saved reg', body(xb=9))):
            s, why = find(image(words))
            self.assertIsNone(s, what)
            self.assertTrue(why.startswith('[RED] '), f'{what}: {why}')

    def test_two_are_red(self):
        words = body()
        img = image(words)
        at = 0x3000 + 0x100
        moved = [bl(at + i * 4, sp.bl_target(w, CTOR + i * 4)) if sp.is_bl(w) else w for i, w in enumerate(words)]   # the same calls, from the copy's place
        struct.pack_into(f'<{len(moved)}I', img, at, *moved)
        s, why = find(img)
        self.assertIsNone(s)
        self.assertTrue(why.startswith('[RED] 2 '), why)


if __name__ == '__main__':
    unittest.main()
