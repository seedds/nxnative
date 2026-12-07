"""Unreal's FMallocBinned3 found without a build ID (dm/tools/ue_malloc.py) on synthetic images, no game files: the name, its getter, the vtable (in place or through
relative relocations), the constructor and its calls; a broken link changes nothing, with a [RED] reason once the name is there."""
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nso_asm import ADRP, ADDI, B, LDRX, MOVX, NOP, STRX
import ue_malloc

RET = 0xd65f03c0
TEXT, RO, DATA, END = 0x8000, 0x8000, 0xa000, 0xc000
NAME, VT, STUB = 0x8100, 0xa110, 0x1500   # the string, the vtable's address point, a trivial slot
GETTER, DTOR0, DTOR1, CTOR, CALLER = 0x1000, 0x1100, 0x1200, 0x1300, 0x2000


def bl(frm, to): return B(frm, to) | 0x80000000
def put(img, at, *words): struct.pack_into('<' + 'I' * len(words), img, at, *words)
def store_vt(at): return [ADRP(8, at, VT), ADDI(8, 8, VT & 0xfff), STRX(8, 0), RET]   # the vtable into [x0]


def image(slot=19, calls=1, relocated=False, name=True, encoding='utf-16-le'):
    img = bytearray(END)
    if name:
        literal = 'Binned3\0'.encode(encoding)
        img[NAME:NAME + len(literal)] = literal
    put(img, GETTER, ADRP(0, GETTER, NAME), ADDI(0, 0, NAME & 0xfff), RET)
    for f in (DTOR0, DTOR1, CTOR): put(img, f, *store_vt(f))
    put(img, STUB, RET)
    for k in range(calls): put(img, CALLER + 8 * k, NOP, bl(CALLER + 8 * k + 4, CTOR))
    slots = [DTOR0, DTOR1] + [STUB] * (slot - 2) + [GETTER] + [STUB] * 3
    if not relocated:
        for k, v in enumerate(slots): struct.pack_into('<Q', img, VT + 8 * k, v)
        return img
    # The vtable's words are 0 in place: R_AARCH64_RELATIVE relocations (RELA, in ro as the linker puts them) give them
    struct.pack_into('<I', img, 4, 0x20); img[0x20:0x24] = b'MOD0'; struct.pack_into('<i', img, 0x24, 0xb800 - 0x20)
    rela = 0x9000
    for k, v in enumerate(slots): struct.pack_into('<QQq', img, rela + 24 * k, VT + 8 * k, 1027, v)
    for k, (tag, v) in enumerate(((7, rela), (8, 24 * len(slots)), (0, 0))): struct.pack_into('<qQ', img, 0xb800 + 16 * k, tag, v)
    return img


def find(img):
    calls, vtable, slot, _, why = ue_malloc.find(bytes(img), TEXT, RO, DATA)
    return calls, vtable, slot, why


class FindTest(unittest.TestCase):
    def test_found_in_place(self):
        for getter in (17, 19):
            with self.subTest(getter=getter):
                call, vt, slot, why = find(image(slot=getter))
                self.assertEqual((call, vt, slot), ((CALLER + 4,), VT, getter), why)

    def test_found_through_relocations(self):
        call, vt, slot, why = find(image(slot=26, relocated=True))
        self.assertEqual((call, vt, slot), ((CALLER + 4,), VT, 26), why)

    def test_found_with_utf8_name_and_slot_23(self):
        img = image(slot=23, relocated=True, encoding='utf-8')
        img[NAME - 2:NAME] = b'.\0'  # only the preceding byte needs to be zero
        call, vt, slot, why = find(img)
        self.assertEqual((call, vt, slot), ((CALLER + 4,), VT, 23), why)

    def test_utf8_suffix_is_not_a_name(self):
        img = image(encoding='utf-8')
        img[NAME - 1] = ord('x')
        self.assertIsNone(find(img)[0])

    def test_names_in_both_encodings_are_ambiguous(self):
        img = image()
        img[NAME + 0x21:NAME + 0x29] = b'Binned3\0'
        call, _, _, why = find(img)
        self.assertIsNone(call)
        self.assertIn('[RED] 2 FMallocBinned3 names', why)

    def test_rtti_must_name_the_binned_allocator(self):
        img = image(slot=26, relocated=True)
        typeinfo, type_name = 0xa500, 0x8180
        struct.pack_into('<Q', img, VT - 8, typeinfo)
        struct.pack_into('<Q', img, typeinfo + 8, type_name)
        img[type_name:type_name + len(ue_malloc.TYPE_NAME)] = ue_malloc.TYPE_NAME
        call, vt, slot, why = find(img)
        self.assertEqual((call, vt, slot), ((CALLER + 4,), VT, 26), why)
        img[type_name] = ord('2')
        call, _, _, why = find(img)
        self.assertIsNone(call)
        self.assertIn('RTTI does not name FMallocBinned3', why)

    def test_no_name_is_not_red(self):
        call, _, _, why = find(image(name=False))
        self.assertIsNone(call)
        self.assertFalse(why.startswith('[RED] '), why)

    def test_unknown_layout_is_red(self):
        call, _, _, why = find(image(slot=20))
        self.assertIsNone(call)
        self.assertTrue(why.startswith('[RED] ') and 'slot 20' in why, why)

    def test_every_call_is_cut(self):   # DRAGON BALL Sparking! ZERO: one lazy construction inlined twice
        call, vt, slot, why = find(image(calls=2))
        self.assertEqual((call, vt, slot), ((CALLER + 4, CALLER + 12), VT, 19), why)

    def test_a_jump_to_the_constructor_is_red(self):   # a tail call: a nop there would fall through
        img = image(); put(img, CALLER + 16, B(CALLER + 16, CTOR))
        call, _, _, why = find(img)
        self.assertIsNone(call)
        self.assertTrue(why.startswith('[RED] ') and '1 calls and 1 jumps' in why, why)

    def test_publication_requires_the_same_global_and_a_relocated_pointer(self):
        img = image(slot=26, relocated=True)
        allocator, pointer, got = END + 0x20, END + 0x28, 0xa800
        rela_size = struct.unpack_from('<Q', img, 0xb818)[0]
        struct.pack_into('<QQq', img, 0x9000 + rela_size, got, 1027, pointer)
        struct.pack_into('<Q', img, 0xb818, rela_size + 24)
        put(img, CTOR + 12, MOVX(19, 0), ADRP(8, CTOR + 16, allocator), ADRP(9, CTOR + 20, got),
            STRX(19, 8, (allocator & 0xfff) // 8), ADRP(8, CTOR + 28, allocator), ADDI(8, 8, allocator & 0xfff),
            LDRX(9, 9, (got & 0xfff) // 8), STRX(8, 9), RET)
        call, vt, slot, publication, why = ue_malloc.find(bytes(img), TEXT, RO, DATA, END + 0x1000)
        self.assertEqual((call, vt, slot, publication), ((CALLER + 4,), VT, 26, (allocator, got)), why)
        self.assertIsNone(ue_malloc.find(bytes(img), TEXT, RO, DATA)[3])   # without the BSS the destination is out of bounds
        put(img, CTOR + 32, ADDI(8, 8, (allocator & 0xfff) + 8))
        self.assertIsNone(ue_malloc.find(bytes(img), TEXT, RO, DATA, END + 0x1000)[3])


if __name__ == '__main__':
    unittest.main()
