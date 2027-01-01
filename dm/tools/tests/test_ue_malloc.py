"""Unreal's FMallocBinned3 found without a build ID (dm/tools/ue_malloc.py) on synthetic images, no game files: the name, its getter, the vtable (in place or through
relative relocations), the constructor and its calls; a broken link changes nothing, with a [RED] reason once the name is there."""
import struct
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nso_asm import ADRP, ADDI, B, BR, LDRX, MOVX, NOP, STRX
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

    def test_constructor_with_scheduled_init_before_vtable_store(self):
        # Stellar Blade Complete Edition (UE 4.26): LLVM schedules 11 instructions (+48 bytes) between add x8, x8, #lo and str x8, [x0]
        img = image(slot=19)
        put(img, CTOR, ADRP(8, CTOR, VT), ADDI(8, 8, VT & 0xfff), *([NOP] * 12), STRX(8, 0), RET)
        call, vt, slot, why = find(img)
        self.assertEqual((call, vt, slot), ((CALLER + 4,), VT, 19), why)

    def test_vtable_store_scan_stops_at_ret(self):
        # An add of the vtable in one function must not match an unrelated str x8 in the next function past ret
        img = image(slot=19)
        put(img, CTOR + 0x40, ADRP(8, CTOR + 0x40, VT), ADDI(8, 8, VT & 0xfff), RET, STRX(8, 0), RET)
        call, vt, slot, why = find(img)
        self.assertEqual((call, vt, slot), ((CALLER + 4,), VT, 19), why)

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

    def test_publication_before_retab(self):   # BRIGANDINE ABYSS (UE 5.5 / 5.6, pointer authentication): the constructor ends with retab, not ret
        img = image(slot=26, relocated=True)
        allocator, pointer, got = END + 0x20, END + 0x28, 0xa800
        rela_size = struct.unpack_from('<Q', img, 0xb818)[0]
        struct.pack_into('<QQq', img, 0x9000 + rela_size, got, 1027, pointer)
        struct.pack_into('<Q', img, 0xb818, rela_size + 24)
        put(img, CTOR + 12, MOVX(19, 0), ADRP(8, CTOR + 16, allocator), ADRP(9, CTOR + 20, got),
            STRX(19, 8, (allocator & 0xfff) // 8), ADRP(8, CTOR + 28, allocator), ADDI(8, 8, allocator & 0xfff),
            LDRX(9, 9, (got & 0xfff) // 8), STRX(8, 9), 0xd65f0fff)
        self.assertEqual(ue_malloc.find(bytes(img), TEXT, RO, DATA, END + 0x1000)[3], (allocator, got))

    def test_retab_marks_function_boundary_for_vtable_store(self):
        # A vtable store in an uncalled function past a retab boundary must fail closed rather than attach to the preceding function
        img = image(slot=26, relocated=True)
        put(img, CTOR + 12, 0xd65f0fff)
        put(img, CTOR + 0x40, *store_vt(CTOR + 0x40))
        call, _, _, why = find(img)
        self.assertIsNone(call)
        self.assertTrue(why.startswith('[RED] ') and 'no function start' in why, why)

    def test_devirtualized_tls_callbacks_are_detected(self):
        img = image(slot=26, relocated=True)
        obj, got_tls = 0xb100, 0xb200
        plt_tls, cb_alloc, cb_free = 0x3000, 0x2200, 0x2240
        malloc_ext, free_ext = 0x4000, 0x4100
        # Populate MOD0 DT_SYMTAB / DT_STRTAB / DT_JMPREL / DT_PLTRELSZ for SetMemoryAllocatorForThreadLocal
        strtab, symtab, jmprel = 0x8400, 0x8600, 0x8800
        name = ue_malloc.TLS_SET_ALLOC.encode('ascii') + b'\0'
        img[strtab + 1:strtab + 1 + len(name)] = name
        struct.pack_into('<I', img, symtab + 24, 1)   # sym 1 -> st_name = 1
        struct.pack_into('<QQq', img, jmprel, got_tls, (1 << 32) | 1026, 0)
        dyn = 0xb800
        # Append tags after existing DT_RELA (0, 1) before terminator
        for k, (tag, v) in enumerate(((5, strtab), (6, symtab), (23, jmprel), (2, 24), (0, 0)), start=2):
            struct.pack_into('<qQ', img, dyn + 16 * k, tag, v)
        # PLT stub at plt_tls: adrp x16, got_tls; ldr x17, [x16, #lo]; add x16, x16, #lo; br x17
        put(img, plt_tls, ADRP(16, plt_tls, got_tls), LDRX(17, 16, (got_tls & 0xfff) // 8),
            ADDI(16, 16, got_tls & 0xfff), BR(17))
        # Caller: load static obj into x0, bl CTOR, load cb_alloc/cb_free with adr, b plt_tls
        def adr(rd, pc, to):
            imm = to - pc
            return 0x10000000 | ((imm & 3) << 29) | (((imm >> 2) & 0x7ffff) << 5) | rd
        put(img, CALLER - 8, ADRP(0, CALLER - 8, obj), ADDI(0, 0, obj & 0xfff),
            NOP, bl(CALLER + 4, CTOR),
            adr(0, CALLER + 8, cb_alloc), adr(1, CALLER + 12, cb_free), B(CALLER + 16, plt_tls))
        # Devirtualized callbacks tail-calling malloc_ext / free_ext on obj
        put(img, cb_alloc, ADRP(0, cb_alloc, obj), ADDI(0, 0, obj & 0xfff), B(cb_alloc + 8, malloc_ext))
        put(img, cb_free, ADRP(0, cb_free, obj), ADDI(0, 0, obj & 0xfff), B(cb_free + 8, free_ext))
        tls = ue_malloc.tls_virtual_calls(bytes(img), TEXT, (CALLER + 4,), 26)
        self.assertEqual(tls, ((cb_alloc + 8, 6), (cb_free + 8, 10)))
        # Virtual dispatch (br x8) needs no rewrite
        put(img, cb_alloc + 8, BR(8))
        tls2 = ue_malloc.tls_virtual_calls(bytes(img), TEXT, (CALLER + 4,), 26)
        self.assertEqual(tls2, ((cb_free + 8, 10),))


class FindUe3Test(unittest.TestCase):
    def make_image(self, *, guard_obj=0xc200, rel_guard=None, vt=0xa200, obj=0xc400, nslots=25, duplicate=False):
        img = bytearray(0xd000)
        text_end, ro_off, data_off, bss_end = 0x8000, 0x8000, 0xa000, 0xd000
        strtab, symtab, jmprel = 0x8200, 0x8400, 0x8600
        got_acq, got_rel = 0xb000, 0xb008
        plt_acq, plt_rel = 0x3000, 0x3020
        names = b'\0__cxa_guard_acquire\0__cxa_guard_release\0'
        img[strtab:strtab + len(names)] = names
        struct.pack_into('<I', img, symtab + 24, 1)
        struct.pack_into('<I', img, symtab + 48, 1 + len('__cxa_guard_acquire\0'))
        struct.pack_into('<QQq', img, jmprel, got_acq, (1 << 32) | 1026, 0)
        struct.pack_into('<QQq', img, jmprel + 24, got_rel, (2 << 32) | 1026, 0)
        struct.pack_into('<I', img, 4, 0x20)
        img[0x20:0x24] = b'MOD0'
        struct.pack_into('<i', img, 0x24, 0xb800 - 0x20)
        rela = 0x8800
        stub_slot = 0x1500
        put(img, stub_slot, RET)
        for k in range(nslots):
            struct.pack_into('<QQq', img, rela + 24 * k, vt + 8 * k, 1027, stub_slot)
        dyn = [(5, strtab), (6, symtab), (20, 7), (23, jmprel), (2, 48), (7, rela), (8, 24 * nslots), (0, 0)]
        for k, (tag, v) in enumerate(dyn):
            struct.pack_into('<qQ', img, 0xb800 + 16 * k, tag, v)
        put(img, plt_acq, ADRP(16, plt_acq, got_acq), LDRX(17, 16, (got_acq & 0xfff) // 8),
            ADDI(16, 16, got_acq & 0xfff), BR(17))
        put(img, plt_rel, ADRP(16, plt_rel, got_rel), LDRX(17, 16, (got_rel & 0xfff) // 8),
            ADDI(16, 16, got_rel & 0xfff), BR(17))

        def emit_setup(fn_pc):
            put(img, fn_pc, *([NOP] * 32))
            g_rel = guard_obj if rel_guard is None else rel_guard
            acq_pc = fn_pc + 0x10
            site = fn_pc + 0x20
            rel_pc = fn_pc + 0x58
            put(img, acq_pc - 8, ADRP(0, acq_pc - 8, guard_obj), ADDI(0, 0, guard_obj & 0xfff), bl(acq_pc, plt_acq))
            put(img, acq_pc + 4, ADRP(19, acq_pc + 4, obj), ADDI(19, 19, obj & 0xfff),
                0x34000000)  # cbz w0, +0
            put(img, site, ADRP(8, site, vt), ADDI(8, 8, vt & 0xfff), NOP, STRX(8, 19),
                0xd2a80001, 0xf2c00121)  # mov x1, #0x40000000; movk x1, #0x9, lsl #32
            put(img, rel_pc - 8, ADRP(0, rel_pc - 8, g_rel), ADDI(0, 0, g_rel & 0xfff), bl(rel_pc, plt_rel), RET)
            return site, rel_pc - 8

        site, rel_setup = emit_setup(0x1000)
        if duplicate:
            emit_setup(0x1800)
        return img, text_end, ro_off, data_off, bss_end, site, rel_setup

    def test_finds_ue3_at_shifted_offsets(self):
        img, te, ro, da, be, site, rel_setup = self.make_image(vt=0xa440, obj=0xc680)
        with patch('nso_match.fde_ranges', return_value=[(0x1000, 0x1080)]):
            got, why = ue_malloc.find_ue3(bytes(img), te, ro, da, be)
        self.assertEqual(got, (0xc680, 0xa440, site, B(site, rel_setup) & 0xffffffff), why)

    def test_fails_closed_on_missing_mismatch_or_short_vtable(self):
        img, te, ro, da, be, _, _ = self.make_image(rel_guard=0xc240)
        with patch('nso_match.fde_ranges', return_value=[(0x1000, 0x1080)]):
            got, why = ue_malloc.find_ue3(bytes(img), te, ro, da, be)
        self.assertIsNone(got)
        self.assertTrue(why.startswith('[RED] '), why)

        img, te, ro, da, be, _, _ = self.make_image(nslots=24)
        with patch('nso_match.fde_ranges', return_value=[(0x1000, 0x1080)]):
            got, why = ue_malloc.find_ue3(bytes(img), te, ro, da, be)
        self.assertIsNone(got)
        self.assertIn('25 text slots', why)

        img, te, ro, da, be, _, _ = self.make_image(duplicate=True)
        with patch('nso_match.fde_ranges', return_value=[(0x1000, 0x1080), (0x1800, 0x1880)]):
            got, why = ue_malloc.find_ue3(bytes(img), te, ro, da, be)
        self.assertIsNone(got)
        self.assertTrue(why.startswith('[RED] '), why)


if __name__ == '__main__':
    unittest.main()
