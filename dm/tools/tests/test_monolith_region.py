"""Monolith's 60 GB allocator wrapper found without a build ID (dm/tools/monolith_region.py) on synthetic images, no game files:
single- and dual-container call-site counts through b thunks and direct bl, clean non-match without the import or wrapper, and
fail-closed [RED] diagnostics when the wrapper shape does not reach AllocateAddressRegion or matches twice."""
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import monolith_region as mr

RET, NOP = 0xD65F03C0, 0xD503201F
TEXT = 0x4000
PLT = 0x3000
GOT_SLOT = 0x5000
MOD0 = 0x4000
DYN = 0x4100
STRTAB = 0x4200
SYMTAB = 0x4300
JMPREL = 0x4400
IMG_SIZE = 0x6000

WRAP = 0x1000
CALLEE = 0x1100
INIT = 0x1200
RESERVE = 0x1300
THUNK = 0x1400
CALLER1 = 0x1500
CALLER2 = 0x1600


def b(frm, to): return 0x14000000 | ((to - frm) // 4 & 0x3FFFFFF)
def bl(frm, to): return 0x94000000 | ((to - frm) // 4 & 0x3FFFFFF)


def adrp(rd, pc, target):
    delta = ((target & ~0xFFF) - (pc & ~0xFFF)) >> 12
    immlo = delta & 3
    immhi = (delta >> 2) & 0x7FFFF
    return 0x90000000 | (immlo << 29) | (immhi << 5) | rd


def plt_entry(pc, slot):
    lo = slot & 0xFFF
    return [
        adrp(16, pc, slot),
        0xF9400211 | ((lo // 8) << 10),   # ldr x17, [x16, #lo]
        0x91000210 | (lo << 10),          # add x16, x16, #lo
        0xD61F0220,                       # br x17
    ]


def build_image(*, with_import=True, with_wrapper=True, reaches_alloc=True, callers='thunk1', second_wrapper=False):
    img = bytearray(IMG_SIZE)
    if with_import:
        struct.pack_into('<I', img, 4, MOD0)
        img[MOD0:MOD0 + 4] = b'MOD0'
        struct.pack_into('<i', img, MOD0 + 4, DYN - MOD0)
        name = mr.ALLOCATE.encode()
        img[STRTAB + 1:STRTAB + 1 + len(name) + 1] = name + b'\0'
        struct.pack_into('<I', img, SYMTAB + 24, 1)            # sym 1 -> st_name = 1
        struct.pack_into('<QQq', img, JMPREL, GOT_SLOT, (1 << 32) | 1026, 0)
        dyn_entries = [(5, STRTAB), (6, SYMTAB), (20, 7), (23, JMPREL), (2, 24), (0, 0)]
        for i, (t, v) in enumerate(dyn_entries):
            struct.pack_into('<qQ', img, DYN + i * 16, t, v)
        struct.pack_into('<4I', img, PLT, *plt_entry(PLT, GOT_SLOT))

    if with_wrapper:
        struct.pack_into('<4I', img, WRAP, mr.MOV_X0_60G, mr.MOV_W1_1, mr.MOV_W2_WZR, b(WRAP + 12, CALLEE))
        struct.pack_into('<2I', img, CALLEE, NOP, b(CALLEE + 4, INIT))
        struct.pack_into('<2I', img, INIT, bl(INIT, RESERVE), RET)
        reserve_target = PLT if reaches_alloc else 0x2000
        struct.pack_into('<2I', img, RESERVE, bl(RESERVE, reserve_target), RET)
        if callers == 'thunk1':
            struct.pack_into('<I', img, THUNK, b(THUNK, WRAP))
            struct.pack_into('<2I', img, CALLER1, bl(CALLER1, THUNK), RET)
        elif callers == 'thunk2':
            struct.pack_into('<I', img, THUNK, b(THUNK, WRAP))
            struct.pack_into('<2I', img, CALLER1, bl(CALLER1, THUNK), RET)
            struct.pack_into('<2I', img, CALLER2, bl(CALLER2, THUNK), RET)
        elif callers == 'direct':
            struct.pack_into('<2I', img, CALLER1, bl(CALLER1, WRAP), RET)

    if second_wrapper:
        wrap2 = 0x1800
        struct.pack_into('<4I', img, wrap2, mr.MOV_X0_60G, mr.MOV_W1_1, mr.MOV_W2_WZR, b(wrap2 + 12, CALLEE))
    return bytes(img)


class MonolithRegionTest(unittest.TestCase):
    def test_single_container_through_thunk(self):
        off, count, why = mr.find(build_image(callers='thunk1'), TEXT)
        self.assertEqual((off, count), (WRAP, 1), why)
        self.assertIn('1 call site', why)

    def test_dual_container_through_thunk(self):
        off, count, why = mr.find(build_image(callers='thunk2'), TEXT)
        self.assertEqual((off, count), (WRAP, 2), why)
        self.assertIn('2 call sites', why)

    def test_direct_bl_caller(self):
        off, count, why = mr.find(build_image(callers='direct'), TEXT)
        self.assertEqual((off, count), (WRAP, 1), why)

    def test_no_import_is_not_red(self):
        off, count, why = mr.find(build_image(with_import=False), TEXT)
        self.assertEqual((off, count), (None, 0))
        self.assertFalse(why.startswith('[RED] '), why)

    def test_no_wrapper_is_not_red(self):
        off, count, why = mr.find(build_image(with_wrapper=False), TEXT)
        self.assertEqual((off, count), (None, 0))
        self.assertFalse(why.startswith('[RED] '), why)

    def test_wrapper_not_reaching_allocate_is_red(self):
        off, count, why = mr.find(build_image(reaches_alloc=False), TEXT)
        self.assertEqual((off, count), (None, 0))
        self.assertTrue(why.startswith('[RED] '), why)

    def test_two_wrappers_is_red(self):
        off, count, why = mr.find(build_image(second_wrapper=True), TEXT)
        self.assertEqual((off, count), (None, 0))
        self.assertTrue(why.startswith('[RED] 2 '), why)


if __name__ == '__main__':
    unittest.main()
