"""Structural locator and stub tests for shared multi-SKU game rules (dm/tools/patches/game_*.py)."""
from pathlib import Path
import runpy
import sys
import types
import unittest
from unittest import mock

_tests_dir = str(Path(__file__).resolve().parent)
if _tests_dir not in sys.path:
    sys.path.insert(0, _tests_dir)
from patch_fixtures import (   # noqa: E402
    MODS,
    PatchFixtureMixin,
    REPO,
    _add_imm_enc,
    _branch_enc,
    _synth_module,
)


class SharedGamePatchTests(PatchFixtureMixin, unittest.TestCase):
    def test_sora_allocator_multiplier_finder(self):
        # sora_allocator_reservation anchors on the sole AllocateAddressRegion caller, survives register
        # reallocation and offset shifts (as between 1st Chapter SDK 19 and 2nd Chapter SDK 21), and fails
        # closed if any part of the multiplier computation or post-call tail-range usage changes.
        import struct
        from nso_asm import ADDI, ADRP, BL, NOP
        from nso_match import resolve
        m = runpy.run_path(str(REPO / 'dm/tools/engine_patches.py'))
        rule = m['sora_allocator_reservation']

        def sora_words(start, plt, *, cap_reg=20, size_reg=24, mul_fp=0, fmov_word=None,
                       align_word=None, tail_sub_word=None, ok_ldr_word=None, extra_post=(),
                       keep_bl_after_sub=True, clobber_cap_on_ok=False, cbz_word=None, pad_before=0):
            if fmov_word is None: fmov_word = 0x1e649000 | mul_fp          # fmov d<mul_fp>, #10.0
            if align_word is None: align_word = 0x926ba900 | size_reg      # and x<size_reg>, x8, #~0x1fffff
            if tail_sub_word is None: tail_sub_word = 0xcb000002 | (cap_reg << 16) | (size_reg << 5)  # sub x2, x<size>, x<cap>
            if ok_ldr_word is None: ok_ldr_word = 0xf94007f5               # ldr x21, [sp, #8]
            pre = [NOP] * pad_before + [
                0x9270be00 | (cap_reg << 5) | cap_reg,                     # and x<cap>, x<cap>, #~0xffff
                fmov_word,                                                 # fmov d<mul_fp>, #10.0
                0x12bffc09,                                                # mov w9, #0x1fffff
                0x9e630008 | (cap_reg << 5),                               # ucvtf d8, x<cap>
                0x910023e0,                                                # add x0, sp, #8
                0x1e600900 | (mul_fp << 16) | mul_fp,                      # fmul d<mul_fp>, d8, d<mul_fp>
                0x9e790008 | (mul_fp << 5),                                # fcvtzu x8, d<mul_fp>
                0x8b090108,                                                # add x8, x8, x9
                align_word,                                                # and x<size>, x8, #~0x1fffff
                0xaa0003e1 | (size_reg << 16),                             # mov x1, x<size>
            ]
            call_pc = start + 4 * len(pre)
            err = [
                0x2a1f03e0 | cap_reg,                                      # mov w<cap>, wzr (error path clobber is allowed)
                0xf94023e0 | size_reg,                                     # ldr x<size>, [sp, #0x40] (epilogue restore)
                0xd65f03c0,                                                # ret
            ]
            ok_off = 4 * (len(pre) + 2 + len(err))
            cbz = cbz_word if cbz_word is not None else (0x34000000 | (((ok_off - 4 * (len(pre) + 1)) // 4) << 5))
            ok = [
                ok_ldr_word,
                *([0xd2800000 | cap_reg] if clobber_cap_on_ok else []),    # optional bad clobber of x<cap>
                tail_sub_word,
                *extra_post,
                BL(start + ok_off + 4 * (2 + int(clobber_cap_on_ok) + len(extra_post)), start + 0x400) if keep_bl_after_sub else NOP,
                0xd65f03c0,
            ]
            return pre + [BL(call_pc, plt), cbz] + err + ok

        def make_image(functions, sym='_ZN2nn2os21AllocateAddressRegionEPmm', plt=0x1800, slot=0x2500):
            img = bytearray(0x4000)
            struct.pack_into('<I', img, 4, 0x20)
            img[0x20:0x24] = b'MOD0'
            struct.pack_into('<i', img, 0x24, 0x2100 - 0x20)
            struct.pack_into('<ii', img, 0x30, 0x3000 - 0x20, 0x300c + len(functions) * 8 - 0x20)
            img[0x3000:0x3004] = bytes((1, 0x1b, 3, 0x3b))
            struct.pack_into('<iI', img, 0x3004, 0x3200 - 0x3004, len(functions))
            struct.pack_into('<II', img, 0x3200, 16, 0)
            img[0x3208:0x3211] = b'\x01zR\0\x04\x78\x1e\x01\x1b'
            for i, (start, words) in enumerate(sorted(functions.items())):
                struct.pack_into('<' + 'I' * len(words), img, start, *words)
                fde = 0x3240 + i * 24
                struct.pack_into('<ii', img, 0x300c + i * 8, start - 0x3000, fde - 0x3000)
                struct.pack_into('<IIiI', img, fde, 16, fde + 4 - 0x3200, start - (fde + 8), len(words) * 4)
            for i, (tag, val) in enumerate(((20, 7), (23, 0x2200), (2, 24), (6, 0x2300), (5, 0x2400), (0, 0))):
                struct.pack_into('<qQ', img, 0x2100 + i * 16, tag, val)
            struct.pack_into('<QQq', img, 0x2200, slot, (1 << 32) | 1026, 0)
            struct.pack_into('<I', img, 0x2318, 1)
            raw = b'\0' + sym.encode() + b'\0'
            img[0x2400:0x2400 + len(raw)] = raw
            lo = slot & 0xfff
            struct.pack_into('<4I', img, plt, ADRP(16, plt, slot), 0xf9400211 | (lo // 8) << 10, ADDI(16, 16, lo), 0xd61f0220)
            return img

        # Both 1st-Chapter (x24/d0) and 2nd-Chapter-style (x25/d1, shifted offset) layouts match with alias_only.
        for words, want_off, want_old, want_new in (
            (sora_words(0x100, 0x1800, cap_reg=20, size_reg=24, mul_fp=0, pad_before=0), 0x104, '0090641e', '00d0601e'),
            (sora_words(0x100, 0x1800, cap_reg=22, size_reg=25, mul_fp=1, pad_before=3), 0x110, '0190641e', '01d0601e'),
        ):
            img = make_image({0x100: words, 0x500: [0xd65f03c0]})
            alias, msgs = set(), []
            cuts = resolve(img, 0x2000, [rule], msgs.append, alias_only=alias)
            self.assertEqual(len(cuts), 1, msgs)
            self.assertEqual(cuts[0][:3], (want_off, want_old, want_new))
            self.assertEqual(alias, {want_off})

        # Fail closed on mutated multiplier, alignment, post-call usage, capacity clobber, missing call, or two callers.
        bad_cases = [
            ('fmov #8.0', sora_words(0x100, 0x1800, fmov_word=0x1e641000)),
            ('64 KiB align', sora_words(0x100, 0x1800, align_word=0x9270be18)),
            ('extra xSize read', sora_words(0x100, 0x1800, extra_post=(0xaa1803e3,))),
            ('cap clobber on ok', sora_words(0x100, 0x1800, clobber_cap_on_ok=True)),
            ('wrong out_slot', sora_words(0x100, 0x1800, ok_ldr_word=0xf9400bf5)),
            ('no bl after sub', sora_words(0x100, 0x1800, keep_bl_after_sub=False)),
            ('missing cbz w0', sora_words(0x100, 0x1800, cbz_word=NOP)),
        ]
        for label, words in bad_cases:
            with self.subTest(bad=label):
                img = make_image({0x100: words, 0x500: [0xd65f03c0]})
                alias, msgs = set(), []
                self.assertEqual(resolve(img, 0x2000, [rule], msgs.append, alias_only=alias), [])
                self.assertEqual(alias, set())
                self.assertTrue(msgs[0].startswith('[RED]'), msgs)

        two = make_image({0x100: sora_words(0x100, 0x1800), 0x600: sora_words(0x600, 0x1800), 0x500: [0xd65f03c0]})
        self.assertEqual(resolve(two, 0x2000, [rule], lambda _: None), [])

    def test_sword_shield_path_lifetime(self):
        import struct
        from engine_patches import sword_shield_path_lifetime
        from nso_asm import ADDI, ADRP, B, BEQ, BL, BLR, BR, CBNZW, CMPR, LDRX, MOVX, NOP, STP, STRX, SUBI
        from nso_match import locate_stubs

        rule = sword_shield_path_lifetime
        lookup, ctor, retain, release, destroy, erase, find = 0x100, 0x400, 0x500, 0x600, 0x700, 0x900, 0xc00
        table, slot = 0x2200, 0x2140
        ret = 0xd65f03c0

        def build(*, base=0x48, bias=8, output=20, node=1, pad=0, duplicate=False, broken=''):
            count = base + bias
            # Both the lookup and the destructor's erase operate under the manager lock.
            def lock(offset):
                return [MOVX(19, 0), ADDI(26, 19, offset), 0xc85fff48, 0xb5000068, 0xc8087f56, CBNZW(8, 12, 0)]

            unlock = [0xc85f7f5f, 0xc808ff5f, CBNZW(8, 8, 0), ret]

            def vcall(method):
                return [0xf8400c08 | base << 12, LDRX(8, 8, method), BLR(8)]

            def lookup_body(start):
                words = [MOVX(output, 8), MOVX(21, 1), *lock(0x60), 0xd284c8a8, 0xf2b08448, 0xf2d39c88, 0xf2f97e48] + [NOP] * pad
                words += [ADDI(22, 19, 0x68), ADDI(1, 31, 8), MOVX(0, 22), STRX(8, 31, 1)]
                words += [BL(start + len(words) * 4, find), LDRX(0, 0), STRX(0, output), 0xb40000a0 + (pad << 5)]
                hit = start + 4 * len(words)
                words += [*vcall(2), NOP] + [NOP] * pad
                words += [MOVX(0, 10 if broken == 'scratch' else 19), MOVX(8, 21), MOVX(23, 0), MOVX(0, 23), MOVX(1, 21)]
                words += [BL(start + len(words) * 4, ctor)]
                words += [MOVX(0, 23), *vcall(2), LDRX(0, output), 0xb40000a0, *vcall(3), STRX(31, output)]
                if broken == 'release branch':
                    words[-5] = NOP
                if broken in ('output', 'table register', 'lock register'):
                    words.append(MOVX({'output': output, 'table register': 22, 'lock register': 26}[broken], 19))
                if broken == 'hit interior':
                    words.append(BEQ(start + len(words) * 4, hit + 4))
                words += [NOP] * pad + [ADDI(1, 31, 8), MOVX(0, 19 if broken == 'other table' else 22), STRX(23, output)]
                words += [BL(start + len(words) * 4, find), STRX(23, 0)]
                words[(hit - start) // 4 + 3] = B(hit + 12, start + len(words) * 4)
                if broken == 'miss':
                    words[(hit - start) // 4 - 1] = 0xb4000040  # jumps into the retain call
                return words + unlock

            removal = [MOVX(20, 1), *lock(0x68 if broken == 'lock' else 0x60)]
            first = len(removal) * 4 + 4
            gap = 0 if broken == 'adjacent absent' else pad + 1
            second = first + 16 + gap * 4
            done = second + 16
            for position in (first, second):
                removal += [MOVX(node, 31), LDRX(9, node, 3), CMPR(9, 20), BEQ(position + 8, done) | 1]
                if position == first:
                    removal += [NOP] * gap
            removal += [B(second + 12, first + 12), *unlock]
            methods = {
                lookup: lookup_body(lookup), find: [ADDI(0, 20, 24), ret], erase: removal,
                ctor: [MOVX(19, 0), ADRP(9, ctor + 4, slot), LDRX(9, 9, (slot & 0xfff) // 8),
                       ADDI(10, 9, 16), 0xb900027f | count << 8, STP(10, 8, 19, 0), ADDI(8, 9, 72), STRX(8, 19, base // 8), ret],
                retain: [ADDI(8, 0, bias), 0x885ffd09, 0x11000529, 0x880afd09, CBNZW(10, 12, 0), ret],
                release: [MOVX(8, 0), SUBI(0, 0, base), ADDI(8, 8, bias), 0x885ffd09, 0x71000529, 0x880afd09,
                          CBNZW(10, 12, 0), 0x54000081, LDRX(8, 0), LDRX(1, 8, 2), BR(1), ret],
                destroy: [MOVX(19, 0), MOVX(1, 19), BL(destroy + 8, erase), ret],
            }
            if duplicate:
                methods[0xe00] = lookup_body(0xe00)
            if broken == 'count':
                methods[release][2] = ADDI(8, 8, bias + 4)
            if broken == 'node':
                methods[find][0] = ADDI(0, 20, 32)
            if broken == 'init':
                methods[ctor][4] = NOP
            if broken == 'clobber':
                methods[ctor].insert(6, MOVX(9, 21))
            if broken == 'unlink':
                methods[destroy][2] = BL(destroy + 8, find)
            if broken == 'wrong owner':
                methods[destroy][1:3] = [MOVX(19, 8), MOVX(1, 19), BL(destroy + 12, erase)]
            if broken == 'rejoin':
                removal[second // 4 + 3] = B(second + 12, first + 8)
            image = self._make_fde_image(methods)
            struct.pack_into('<q', image, table + 56, -base)
            struct.pack_into('<i', image, 0x24, 0x2400 - 0x20)
            relocs = [(slot, table), (table + 32, destroy), (table + 88, retain), (table + 96, release)]
            struct.pack_into('<6Q', image, 0x2400, 7, 0x2600, 8, len(relocs) * 24, 0, 0)
            for index, (address, target) in enumerate(relocs):
                if broken == ('table', 'destroy', 'retain', 'release')[index]:
                    target = 0
                struct.pack_into('<QQQ', image, 0x2600 + index * 24, address, 1027, target)
            return image

        def locate(image):
            return locate_stubs(image, 0x2000, [rule], report=lambda *_: None)

        for base, bias, output, node, pad in ((0x48, 8, 20, 1, 0), (0x60, 12, 25, 3, 5)):
            image = build(base=base, bias=bias, output=output, node=node, pad=pad)
            (_, start, others, found), = locate(image)
            self.assertEqual((start, others), (lookup, {'erase': erase}))
            emitted, _, changes = self._run_stub_ctx(rule, start, others, found, image)
            hit = lookup + found['hit']
            self.assertEqual(emitted[0], ADDI(8, 0, base + bias))
            self.assertEqual(emitted[-2], STRX(31, output))
            self.assertEqual(emitted[-1], B(0x1800 + 36, hit + 16 + 4 * pad))
            self.assertEqual(len(changes), 3)
            self.assertEqual(changes[1][1][0] & 31, node)
        self.assertEqual(locate(build(duplicate=True)), [])
        for broken in ('table', 'retain', 'release', 'destroy', 'count', 'init', 'clobber', 'unlink', 'lock',
                       'rejoin', 'miss', 'node', 'release branch', 'output', 'table register', 'lock register',
                       'other table', 'scratch', 'wrong owner', 'hit interior', 'adjacent absent'):
            with self.subTest(broken=broken):
                self.assertEqual(locate(build(broken=broken)), [])

    def test_sword_shield_path_lifetime_stub(self):
        import struct
        import capstone
        from engine_patches import sword_shield_path_lifetime
        from nso_asm import B

        # Relocate the two functions independently. A lookup must never claim a
        # zero count. The outgoing owner may outlive even the replacement.
        lookup, erase, stub = 0x100, 0x900, 0x1800
        image = bytearray(0x2000)
        struct.pack_into('<I', image, lookup + 0xc8, 0xf8448c08)
        struct.pack_into('<II', image, erase + 0x120, 0xf9400c29, 0xeb14013f)
        struct.pack_into('<I', image, erase + 0x160, 0xaa1f03e1)
        rule = sword_shield_path_lifetime
        emitted, _, changes = self._run_stub_ctx(rule, lookup, {'erase': erase}, rule['reviewed'][0], image, patch_base=stub)
        patches = {site: words for site, words, _ in changes}
        self.assertEqual(patches[lookup + 0xc8], [B(lookup + 0xc8, stub)])
        decoder = capstone.Cs(capstone.CS_ARCH_ARM64, capstone.CS_MODE_ARM)

        def decode(words, address):
            code = struct.pack(f'<{len(words)}I', *words)
            return [(op.mnemonic, op.op_str) for op in decoder.disasm(code, address)]

        self.assertEqual(decode(emitted, stub), [
            ('add', 'x8, x0, #0x50'), ('ldaxr', 'w9, [x8]'), ('cbz', f'w9, #{stub + 28:#x}'),
            ('add', 'w9, w9, #1'), ('stlxr', 'w10, w9, [x8]'), ('cbnz', f'w10, #{stub + 4:#x}'),
            ('b', f'#{lookup + 0xd4:#x}'), ('clrex', ''), ('str', 'xzr, [x20]'), ('b', f'#{lookup + 0xd8:#x}'),
        ])
        self.assertEqual(decode(patches[erase + 0x120], erase + 0x120), [
            ('cbz', f'x1, #{erase + 0x26c:#x}'), ('b', f'#{erase + 0x164:#x}'),
        ])
        self.assertEqual(patches[erase + 0x160], [B(erase + 0x160, erase + 0x26c)])

    def test_sword_shield_scheduler_structural_locator(self):
        # Sword and Shield share one structural fps_60 rule covering the scheduler constructor, both app period setters, the .bseq clock (+0x7a0 in 1.0.0 / +0x7a4 in 1.3.2)
        # and the material float-track evaluator (whole-frame fmov s0, s9 at 60 fps). Every site must fail closed if its anchor or verification check breaks.
        import struct
        from engine_patches import sword_shield_battle_timing, sword_shield_path_lifetime, sword_shield_scheduler, sword_shield_ui_and_curves
        from nso_asm import ADRP, LDRX
        from nso_match import resolve

        for gid in ('0100ABF008968000', '01008DB008C2C000'):
            mod = MODS[REPO / f'dm/games/{gid}/patches.py']
            self.assertEqual(mod.MATCH_CUTS['main'], [sword_shield_scheduler, sword_shield_ui_and_curves])
            self.assertEqual(mod.MATCH_STUBS['main'], [sword_shield_battle_timing, sword_shield_path_lifetime])
        self.assertTrue(sword_shield_scheduler['fps_60'])
        self.assertTrue(callable(sword_shield_scheduler.get('locate')))
        self.assertTrue(sword_shield_ui_and_curves['fps_60'])
        self.assertTrue(callable(sword_shield_ui_and_curves.get('locate')))
        self.assertTrue(callable(sword_shield_battle_timing.get('locate')))

        def make_img(*, cnt_off=0x7a4, bad_periods=False, bad_clock_step=False, bad_eval_save=False, split_vtable=False):
            img = bytearray(0x6000)
            te = 0x3000
            struct.pack_into('<I', img, 4, 0x20); img[0x20:0x24] = b'MOD0'
            # Relocated data in [0x3000..0x6000): GOT slots, scheduler vtable, period table, app vtable, ELF dynamic + RELA
            vtable_va = 0x3200
            table_va = 0x3280
            app_vtable_va = 0x3300
            got_vtable = 0x3100
            got_table = 0x3108
            setter_va = 0x200
            store_va = 0x240
            pres_va = 0x280
            upd_va = 0x2a0
            ctor_va = 0x300
            clock_va = 0x600
            eval_va = 0x700

            # Period table
            p0, p1 = (16_666_667, 33_333_334) if not bad_periods else (16_666_667, 16_666_667)
            struct.pack_into('<QQ', img, table_va, p0, p1)

            # Scheduler setter & store
            setter_ws = [ADRP(8, setter_va, got_table), LDRX(8, 8, (got_table & 0xfff) // 8)]
            img[setter_va:setter_va + 8] = struct.pack('<2I', *setter_ws)
            img[setter_va + 8:setter_va + 24] = bytes.fromhex('02d962f8 080040f9 030940f9 60001fd6')
            img[store_va:store_va + 12] = bytes.fromhex('08d0218b 020900f9 c0035fd6')

            # Presentation and update setters (0x18 bytes each)
            img[pres_va:pres_va + 0x18] = struct.pack('<6I', 0xf940a000, 0xf9400008, 0xf9400503, 0x320003e2, 0x2a1f03e1, 0xd61f0060)
            img[upd_va:upd_va + 0x18] = struct.pack('<6I', 0xf940a000, 0xf9400008, 0xf9400503, 0x320003e1, 0x320003e2, 0xd61f0060)

            # Scheduler constructor (0x200 bytes)
            ctor_ws = [0xd503201f] * (0x200 // 4)
            ctor_ws[0x40] = 0x52940ac9   # movz w9, #0xa056
            ctor_ws[0x41] = 0x72a03f89   # movk w9, #0x1fc, lsl #16
            ctor_ws[0x44] = 0xa912267f   # stp xzr, x9, [x19, #0x120]
            ctor_ws[0x45] = 0xa913267f   # stp xzr, x9, [x19, #0x130]
            ctor_ws[0x46] = 0x91046269   # add x9, x19, #0x118
            ctor_ws[0x47] = 0xf900a269   # str x9, [x19, #0x140]
            ctor_ws[0x48] = ADRP(9, ctor_va + 0x48 * 4, got_vtable)
            ctor_ws[0x49] = LDRX(9, 9, (got_vtable & 0xfff) // 8)
            ctor_ws[0x4a] = 0x91004129   # add x9, x9, #0x10
            ctor_ws[-1] = 0xd65f03c0
            img[ctor_va:ctor_va + 0x200] = struct.pack(f'<{len(ctor_ws)}I', *ctor_ws)

            # .bseq sequence clock (0x68 bytes)
            cnt_imm = cnt_off // 4
            clock_ws = [
                0xf943d409, 0xd284c8a8, 0xf2b08448, 0xf2d39c88, 0xf2f97e48, 0xeb08013f, 0x54000221,
                0xf943d809, 0xeb08013f, 0x540001c1,
                0xf943dc09, 0xeb08013f, 0x54000161,
                0xf943e009, 0xeb08013f, 0x54000101,
                0xf943e409, 0xeb08013f, 0x540000a1,
                0xb9400008 | (cnt_imm << 10),
                0x37f80088,                                              # tbnz w8, #31, +0x10 (reset)
                0x11000408 if bad_clock_step else 0x11000908,            # add w8, w8, #2 (or #1)
                0xb9000008 | (cnt_imm << 10),
                0xd65f03c0,
                0xb900001f | (cnt_imm << 10),
                0xd65f03c0,
            ]
            img[clock_va:clock_va + 0x68] = struct.pack(f'<{len(clock_ws)}I', *clock_ws)

            # Material evaluator (0x1e4 bytes)
            eval_ws = [0xd503201f] * (0x1e4 // 4)
            eval_ws[0] = 0xd503201f if bad_eval_save else 0x6dbc23e9       # stp d9, d8, [sp, #-0x40]!
            eval_ws[0x31] = 0x1e25c109                                   # frintz s9, s8
            eval_ws[0x37] = 0x39414288                                   # ldrb w8, [x20, #0x50]
            eval_ws[0x39] = 0x7100011f                                   # cmp w8, #0
            eval_ws[0x3b] = 0x1e290d00                                   # fcsel s0, s8, s9, eq
            eval_ws[0x4e] = 0xd63f0100                                   # blr x8
            eval_ws[0x4f] = 0xbd005680                                   # str s0, [x20, #0x54]
            eval_ws[0x58] = 0x39414288
            eval_ws[0x5a] = 0x7100011f
            eval_ws[0x5c] = 0x1e290d00
            eval_ws[0x6f] = 0xd63f0100
            eval_ws[0x70] = 0x3d801a80                                   # str q0, [x20, #0x60]
            eval_ws[-1] = 0xd65f03c0
            img[eval_va:eval_va + 0x1e4] = struct.pack(f'<{len(eval_ws)}I', *eval_ws)

            # R_AARCH64_RELATIVE (1027) entries for GOT and vtables
            relas = [
                (got_vtable, vtable_va),
                (got_table, table_va),
                (vtable_va + 0x18, setter_va),
                (vtable_va + 0x20, store_va),
                (app_vtable_va, upd_va),
                (app_vtable_va + (0x18 if split_vtable else 8), pres_va),
            ]
            rela_va = 0x3500
            for i, (off, addend) in enumerate(relas):
                struct.pack_into('<QQq', img, rela_va + i * 24, off, 1027, addend)
            dyn_va = 0x3400
            dyn_entries = [(7, rela_va), (8, len(relas) * 24), (9, 24), (0, 0)]
            for i, (tag, val) in enumerate(dyn_entries):
                struct.pack_into('<QQ', img, dyn_va + i * 16, tag, val)

            # Minimal .eh_frame_hdr + CIE + FDEs for all 5 functions + setter/store
            fns = [(setter_va, 0x20), (store_va, 0x10), (pres_va, 0x18), (upd_va, 0x18),
                   (ctor_va, 0x200), (clock_va, 0x68), (eval_va, 0x1e4)]
            eh_hdr, cie_va = 0x3800, 0x3900
            img[eh_hdr:eh_hdr + 4] = bytes((1, 0x1b, 3, 0x3b))
            struct.pack_into('<iI', img, eh_hdr + 4, cie_va - (eh_hdr + 4), len(fns))
            struct.pack_into('<II', img, cie_va, 16, 0)
            img[cie_va + 8:cie_va + 17] = b'\x01zR\0\x04\x78\x1e\x01\x1b'
            for i, (start, size) in enumerate(fns):
                fde = cie_va + 0x40 + i * 0x20
                struct.pack_into('<IIiI', img, fde, 16, (fde + 4) - cie_va, start - (fde + 8), size)
                struct.pack_into('<ii', img, eh_hdr + 12 + i * 8, start - eh_hdr, fde - eh_hdr)
            struct.pack_into('<iiiii', img, 0x24, dyn_va - 0x20, 0, 0, eh_hdr - 0x20, eh_hdr + 12 + len(fns) * 8 - 0x20)
            return img, te

        for cnt_off in (0x7a0, 0x7a4):
            img, te = make_img(cnt_off=cnt_off)
            fps_offs = set()
            # Without the battle/UI functions, the shared scheduler rule must still apply all 5 sites.
            cuts = resolve(img, te, [sword_shield_scheduler, sword_shield_ui_and_curves], report=lambda *_: None, fps_60=fps_offs)
            self.assertEqual(len(cuts), 5)
            self.assertEqual(len(fps_offs), 5)
            by_off = {off: (ob, nb) for off, ob, nb, _ in cuts}
            self.assertEqual(by_off[0x400], ('c90a9452893fa072', '69058a52c91fa072'))
            self.assertEqual(by_off[0x28c], ('e2030032', '02008052'))
            self.assertEqual(by_off[0x2b0], ('e2030032', '02008052'))
            self.assertEqual(by_off[0x654], ('08090011', '08050011'))
            self.assertEqual(by_off[0x700 + 0x3b * 4], ('000d291e', '2041201e'))

        for kwargs in ({'bad_periods': True}, {'bad_clock_step': True}, {'bad_eval_save': True}, {'split_vtable': True}):
            img, te = make_img(**kwargs)
            self.assertEqual(resolve(img, te, [sword_shield_scheduler], report=lambda *_: None), [])

    def test_sword_shield_battle_ui_and_task_structural_locators(self):
        # Verify the structural locators and emitted instructions for SetTextSpeed, SetAutoWait, menu_repeat,
        # all Task curve evaluators (clamped half-tick), battle .bseq reader, all 3 battle UpdateTaskList dispatches,
        # Task::Task padding zeroing, and all 5 w1-ignoring frame-counted battle tasks.
        import struct
        from engine_patches import sword_shield_battle_timing, sword_shield_ui_and_curves
        from nso_asm import ADDI, ADRP, B, BL, CBNZW, LDRX
        from nso_match import locate_stubs, resolve

        def make_img(*, bad_table=False, bad_autowait=False, bad_reader=False, drop_counted=False, drop_utl=False):
            img = bytearray(0x14000)
            te = 0xc000
            struct.pack_into('<I', img, 4, 0x20); img[0x20:0x24] = b'MOD0'
            fns = []
            relas = []
            cur = 0x200

            def add_fn(words):
                nonlocal cur
                start = cur
                img[start:start + len(words) * 4] = struct.pack(f'<{len(words)}I', *words)
                fns.append((start, len(words) * 4))
                cur += (len(words) * 4 + 0xf) & ~0xf
                return start

            # 1. SetSpeed (0x14) + SetAutoWait (0x18) + SetTextSpeed (0xb0) with 6 rodata speed tables
            set_speed = add_fn([0x39027401, 0x39029401, 0x39029002, 0x39029802, 0xd65f03c0])
            autowait = add_fn([
                0x71000c3f, 0x5400008c, 0xb9009001,
                0x39028801 if bad_autowait else 0x39028802,
                0x39028c1f, 0xd65f03c0,
            ])
            tables = [
                (2, 1, 0, 0), (1, 0, 0, 0),
                (2, 2, 2, 255), (1, 1, 1, 255),
                (2, 2, 4, 255), (1, 1, 3, 99 if bad_table else 255),
            ]
            tab_base = 0xc200
            for i, vals in enumerate(tables):
                struct.pack_into('<4I', img, tab_base + i * 0x20, *vals)
            sts_va = cur
            sts_ws = [0xd503201f] * (0xb0 // 4)
            sts_ws[4] = 0x12000048   # and w8, w2, #1
            sts_ws[5] = 0x2a0203f4   # mov w20, w2
            sts_ws[8] = 0x79033808   # strh w8, [x0, #0x19c]
            for i in range(6):
                pc = sts_va + (10 + i * 2) * 4
                tgt = tab_base + i * 0x20
                sts_ws[10 + i * 2] = ADRP(9, pc, tgt)
                sts_ws[11 + i * 2] = ADDI(9, 9, tgt & 0xfff)
            sts_ws[-1] = B(sts_va + 0xac, set_speed)
            sts = add_fn(sts_ws)

            # 2. menu_repeat (0x24)
            mr = add_fn([0xd503201f, 0xd503201f, 0xd2800149, 0xf2c00069, 0xd503201f, 0xa9002408, 0x52800148, 0xb9001008, 0xd65f03c0])

            # 3. tick (0x20) + battle .bseq reader (0xdc) + UpdateTaskList (0x20) + battle_update (0x200)
            tick = add_fn([0x39462008, 0x34000048, 0xd65f03c0, 0xd65f03c0])
            other_fn = add_fn([0xd65f03c0])
            reader_va = cur
            reader_ws = [0xd503201f] * (0xdc // 4)
            reader_ws[0x2e] = BL(reader_va + 0xb8, other_fn if bad_reader else tick)
            reader_ws[0x2f] = 0xf9400e60
            reader_ws[0x30] = 0xa9417bfd
            reader_ws[0x31] = 0xf84207f3
            reader_ws[0x32] = B(reader_va + 0xc8, tick)
            reader_ws[-1] = 0xd65f03c0
            reader = add_fn(reader_ws)

            utl = add_fn([0xd65f03c0])
            upd_va = cur
            upd_ws = [0xd503201f] * (0x200 // 4)
            upd_ws[5] = 0xaa0003f3                                # mov x19, x0 (+0x14)
            upd_ws[6] = BL(upd_va + 0x18, other_fn)
            upd_ws[0x17] = BL(upd_va + 0x5c, reader)
            list_slots = (0x1f, 0x35) if drop_utl else (0x1f, 0x35, 0x75)
            for s in list_slots:
                upd_ws[s] = 0x320003e1                            # mov w1, #1
                upd_ws[s + 1] = 0xaa1403e0                        # mov x0, x20
                upd_ws[s + 2] = BL(upd_va + (s + 2) * 4, utl)
            upd_ws[-1] = 0xd65f03c0
            upd = add_fn(upd_ws)

            # 4. Task::Task (0x48), KillTask (0xc), 20 curve tasks, 1 w1-aware non-curve task, 1 polling task, 5 counted tasks
            tctor = add_fn([0xd503201f] * 5 + [0xf9003e7f, 0xd503201f, 0xd503201f, 0xf806d27f, 0xa9067e7f] + [0xd503201f] * 7 + [0xd65f03c0])
            kill_fn = add_fn([0x52800028, 0x3901d008, 0xd65f03c0])

            got_cur = 0xc400
            vt_cur = 0xc800

            def add_subclass(upd_target):
                nonlocal got_cur, vt_cur
                got_va, vt_va = got_cur, vt_cur
                got_cur += 8; vt_cur += 0x60
                relas.append((got_va, vt_va))
                relas.append((vt_va + 0x48, upd_target))
                c_va = cur
                add_fn([
                    BL(c_va, tctor),
                    ADRP(8, c_va + 4, got_va),
                    LDRX(8, 8, (got_va & 0xfff) // 8),
                    0xd65f03c0,
                ])

            curve_fns = []
            for _ in range(20):
                c_va = cur
                c_fn = add_fn([
                    0x0b010129,          # add w9, w9, w1
                    0x6b09011f,          # cmp w8, w9
                    0xaa0003f3,          # mov x19, x0
                    0x1a89b109,          # csel w9, w8, w9, lt
                    0xb9012809,          # str w9, [x0, #0x128]
                    0x34000088,          # cbz w8, +16
                    0x1e220120,          # scvtf s0, w9 (+0x18)
                    0x1e220101,          # scvtf s1, w8
                    BL(c_va + 0x20, kill_fn),
                    0xd65f03c0,
                ])
                curve_fns.append(c_fn)
                add_subclass(c_fn)

            # w1-aware non-curve task (must NOT be selected as counted)
            w1_aware = add_fn([0x0b010108, B(cur + 4, kill_fn)])
            add_subclass(w1_aware)
            # animation-polling task without add #1 (must NOT be selected as counted)
            poller = add_fn([0xa9be4ff4, B(cur + 4, kill_fn)])
            add_subclass(poller)

            # 5 w1-ignoring frame-counted battle tasks
            counted_w0s = (0xd100c3ff, 0xd10183ff, 0xb9408008, 0x6db82beb, 0x6db82beb)
            counted_fns = []
            for w0 in (counted_w0s[:4] if drop_counted else counted_w0s):
                cf = add_fn([w0, 0x11000508, B(cur + 8, kill_fn)])
                counted_fns.append(cf)
                add_subclass(cf)

            # ELF dynamic + RELA + .eh_frame_hdr
            rela_va = 0xd800
            for i, (off, addend) in enumerate(relas):
                struct.pack_into('<QQq', img, rela_va + i * 24, off, 1027, addend)
            dyn_va = 0xd700
            for i, (tag, val) in enumerate([(7, rela_va), (8, len(relas) * 24), (9, 24), (0, 0)]):
                struct.pack_into('<QQ', img, dyn_va + i * 16, tag, val)

            eh_hdr, cie_va = 0x10000, 0x10400
            img[eh_hdr:eh_hdr + 4] = bytes((1, 0x1b, 3, 0x3b))
            struct.pack_into('<iI', img, eh_hdr + 4, cie_va - (eh_hdr + 4), len(fns))
            struct.pack_into('<II', img, cie_va, 16, 0)
            img[cie_va + 8:cie_va + 17] = b'\x01zR\0\x04\x78\x1e\x01\x1b'
            for i, (start, size) in enumerate(fns):
                fde = cie_va + 0x40 + i * 0x20
                struct.pack_into('<IIiI', img, fde, 16, (fde + 4) - cie_va, start - (fde + 8), size)
                struct.pack_into('<ii', img, eh_hdr + 12 + i * 8, start - eh_hdr, fde - eh_hdr)
            struct.pack_into('<iiiii', img, 0x24, dyn_va - 0x20, 0, 0, eh_hdr - 0x20, eh_hdr + 12 + len(fns) * 8 - 0x20)
            return img, te, {'sts': sts, 'autowait': autowait, 'mr': mr, 'curves': curve_fns,
                             'upd': upd, 'reader': reader, 'tick': tick, 'tctor': tctor, 'counted': counted_fns}

        img, te, info = make_img()
        fps_offs = set()
        cuts = resolve(img, te, [sword_shield_ui_and_curves], report=lambda *_: None, fps_60=fps_offs)
        self.assertEqual(len(cuts), 24)  # SetTextSpeed + SetAutoWait + 2x menu_repeat + 20 curves
        self.assertEqual(len(fps_offs), 24)
        by_off = {off: (ob, nb) for off, ob, nb, _ in cuts}
        self.assertEqual(by_off[info['sts'] + 0x10], ('48000012f403022a', '2800805234008052'))
        self.assertEqual(by_off[info['autowait'] + 0xc][0], '02880239')
        self.assertEqual(struct.unpack('<6I', bytes.fromhex(by_off[info['autowait'] + 0xc][1])),
                         (0x12001c49, 0x0b090129, 0x7103f93f, 0x52801fca, 0x1a898149, 0x39028809))
        self.assertEqual(by_off[info['mr'] + 0x8], ('490180d26900c0f2', '890280d2c900c0f2'))
        self.assertEqual(by_off[info['mr'] + 0x18], ('48018052', '88028052'))
        for cf in info['curves']:
            self.assertEqual(by_off[cf + 0x18][0], '2001221e')
            self.assertEqual(struct.unpack('<5I', bytes.fromhex(by_off[cf + 0x18][1])),
                             (0x6b08013f, 0x7a40b820, 0x0b090129, 0x1a891529, 0x1e02fd20))

        stubs = locate_stubs(img, te, [sword_shield_battle_timing], report=lambda *_: None)
        self.assertEqual(len(stubs), 1)
        rule, base, others, found = stubs[0]
        self.assertEqual(base, info['upd'])
        self.assertEqual(others['reader'], info['reader'])
        self.assertEqual(others['tick'], info['tick'])
        self.assertEqual(others['task_ctor'], info['tctor'])
        self.assertEqual([others[f'counted_{i}'] for i in range(5)], info['counted'])

        # With fps_mode=0 (scheduler rule did not apply), stub emits nothing.
        no_words = []
        ctx0 = types.SimpleNamespace(base=base, others=others, found=found, scratch=0x9000100, fps_mode=0,
                                     here=lambda: 0x800000 + 4 * len(no_words), emit=no_words.append,
                                     site=mock.Mock(), put=mock.Mock())
        rule['stub'](ctx0)
        self.assertEqual(no_words, [])
        ctx0.put.assert_not_called()

        # With fps_mode set, stub emits all 11 sites cleanly.
        words, puts = [], []
        entry = 0x800000
        ctx = types.SimpleNamespace(base=base, others=others, found=found, scratch=0x9000100, fps_mode=0x9000000,
                                    here=lambda: entry + 4 * len(words), emit=words.append,
                                    site=mock.Mock(), put=lambda off, ws, why: puts.append((off, ws, why)))
        rule['stub'](ctx)
        self.assertEqual(len(puts), 11)
        self.assertEqual(puts[0][:2], (info['tctor'] + 0x20, [0xf9003a7f]))
        self.assertEqual(puts[1][0], info['reader'] + 0xb8)
        self.assertEqual(puts[2][0], info['upd'] + 0x14)
        self.assertEqual([p[0] for p in puts[3:6]], [info['upd'] + 0x7c, info['upd'] + 0xd4, info['upd'] + 0x1d4])
        self.assertEqual([p[0] for p in puts[6:]], info['counted'])
        # Reader stub checks TIMING_PAGE (fps_mode) and tail-calls tick at 30 fps or returns at 60 fps.
        self.assertEqual(words[0:5], [
            ADRP(16, entry, 0x9000000), 0x39400210, CBNZW(16, entry + 8, entry + 16),
            B(entry + 12, info['tick']), 0xd65f03c0,
        ])

        # Fail closed when any required invariant breaks.
        for kwargs in ({'bad_table': True}, {'bad_autowait': True}, {'drop_counted': True}):
            bad_img, bad_te, _ = make_img(**kwargs)
            self.assertEqual(resolve(bad_img, bad_te, [sword_shield_ui_and_curves], report=lambda *_: None), [])
        for kwargs in ({'bad_reader': True}, {'drop_utl': True}, {'drop_counted': True}):
            bad_img, bad_te, _ = make_img(**kwargs)
            self.assertEqual(locate_stubs(bad_img, bad_te, [sword_shield_battle_timing], report=lambda *_: None), [])

    def test_bf2_camera_step_locator(self):
        import struct
        import engine_patches
        from nso_asm import ADRP, BL, LDRX, NOP
        from nso_match import locate_stubs

        rule = engine_patches.bf2_camera_step
        self.assertTrue(callable(rule.get('locate')))

        def make_img(*, two_callers=False, wrong_got=False, drop_orbit=False, interleaved=False, prev_first=False):
            orb, c1, c2, setter = 0x200, 0x300, 0x400, 0x500
            interval_addr, got0, got1 = 0x2400, 0x2500, 0x2508
            orb_ws = [
                NOP, 0x528a5c09, 0xbc696900, NOP, NOP, NOP,
                0x1e200929 if not drop_orbit else NOP, 0xbd40ba60, 0x1e202900, 0xbd00be60, 0x1e212000, 0xd65f03c0,
            ]
            cur_ldr = 0xf9400108 | ((got0 & 0xfff) // 8 << 10)
            prev_ldr = 0xf9400129 | ((got1 & 0xfff) // 8 << 10)
            if not interleaved and not prev_first:
                setup = [ADRP(8, setter, got0), cur_ldr, ADRP(9, setter + 8, got1), prev_ldr]
            elif interleaved and not prev_first:
                setup = [ADRP(8, setter, got0), ADRP(9, setter + 4, got1), cur_ldr, prev_ldr]
            elif not interleaved and prev_first:
                setup = [ADRP(9, setter, got1), prev_ldr, ADRP(8, setter + 8, got0), cur_ldr]
            else:
                setup = [ADRP(9, setter, got1), ADRP(8, setter + 4, got0), prev_ldr, cur_ldr]
            set_ws = setup + [0xb940010a, 0xb9000100, 0xb900012a, 0xd65f03c0]
            fns = {orb: orb_ws, c1: [BL(c1, orb), 0xd65f03c0], setter: set_ws}
            if two_callers:
                fns[c2] = [BL(c2, orb), 0xd65f03c0]
            out = self._make_fde_image(fns)
            struct.pack_into('<i', out, 0x24, 0x3500 - 0x20)
            struct.pack_into('<qQqQqQ', out, 0x3500, 7, 0x3600, 8, 48, 0, 0)
            struct.pack_into('<QQq', out, 0x3600, got0, 1027, interval_addr + (0x10 if wrong_got else 0))
            struct.pack_into('<QQq', out, 0x3618, got1, 1027, interval_addr + 4)
            return out

        for interleaved, prev_first, want_offs in (
            (False, False, (0, 4)),
            (True, False, (0, 8)),
            (False, True, (8, 12)),
            (True, True, (4, 12)),
        ):
            with self.subTest(interleaved=interleaved, prev_first=prev_first):
                img = make_img(interleaved=interleaved, prev_first=prev_first)
                matched = locate_stubs(img, 0x2000, [{k: v for k, v in rule.items() if k != 'fps_required'}], lambda _: None)
                self.assertEqual(len(matched), 1)
                _, base, others, found = matched[0]
                self.assertEqual((base, others), (0x200, {'Monolith interval setter': 0x500}))
                self.assertEqual((found['interval_adrp'], found['interval_ldr']), want_offs)
                emitted, sites, puts = self._run_stub_ctx(rule, base, others, found, img)
                self.assertEqual(sites, [(0x218, '2909201e')])
                self.assertEqual(emitted[1:3], [ADRP(9, 0x1804, 0x2500), LDRX(9, 9, 0x500 // 8)])
                self.assertEqual(len(puts), 1)
        for bad_kw in ({'two_callers': True}, {'wrong_got': True}, {'drop_orbit': True}):
            bad_logs = []
            self.assertEqual(locate_stubs(make_img(**bad_kw), 0x2000, [{k: v for k, v in rule.items() if k != 'fps_required'}], bad_logs.append), [])
            self.assertTrue(bad_logs and bad_logs[0].startswith('[RED]'), bad_logs)

    def test_bf2_simulation_step_locator(self):
        import struct
        import engine_patches
        from nso_asm import ADRP, BL, NOP
        from nso_match import locate_stubs

        rule = engine_patches.bf2_simulation_step
        self.assertTrue(callable(rule.get('locate')))

        def make_img(*, drop_pre=False, drop_sv_set=False, drop_sv_mul=False,
                     drop_em_flag=False, drop_wait_got=False, drop_tora=False):
            pre, sv_set, sv_mul, setter, em_bind, em_fn, wait_fn, tora_fn = (
                0x200, 0x400, 0x500, 0x600, 0x700, 0x800, 0x900, 0xb00
            )
            interval_addr, em_addr = 0x2400, 0x2420
            got0, got1, got_em, tbl_slot = 0x2500, 0x2508, 0x2510, 0x2520
            se_str, tora_str = 0x2600, 0x2620

            pre_ws = [NOP] * (0x150 // 4)
            pre_ws[0:5] = [0x39400028, 0x34000548, 0xbd401400, 0x1e2e1001, 0x1e201820]
            pre_ws[0xac // 4:0xec // 4] = [
                0xbd408c01, 0xbd408000, 0x1e203822,
                ADRP(8, pre + 0xb8, 0x2000), 0xbd403103,
                0x1e20c042, 0x1e232040,
                NOP if drop_pre else 0x5400010d,
                0xbd401400, 0x1e2e1002, 0x1e201840, 0x1e200822,
                0xbd007800, 0x4ea11c20, 0x2d0f8402, 0xaa1f03e8,
            ]
            pre_ws[-1] = 0xd65f03c0

            sv_set_ws = [NOP if drop_sv_set else 0xf9400808, 0xbd1c8500, 0xd65f03c0]
            sv_mul_ws = [NOP if drop_sv_mul else 0xbd5c8660, 0xbd5c8a61, 0x1e210800, 0xd65f03c0]
            set_ws = [
                ADRP(8, setter, got0), 0xf9400108 | ((got0 & 0xfff) // 8 << 10),
                ADRP(9, setter + 8, got1), 0xf9400129 | ((got1 & 0xfff) // 8 << 10),
                0xb940010a, 0xb9000100, 0xb900012a, 0xd65f03c0,
            ]
            em_bind_ws = [
                NOP, NOP, NOP,
                ADRP(8, em_bind + 0xc, got_em), 0xf9400108 | ((got_em & 0xfff) // 8 << 10),
                NOP, 0xf9400100, BL(em_bind + 0x1c, em_fn), 0xd65f03c0,
            ]
            em_fn_ws = [
                NOP, NOP, NOP, NOP,
                NOP if drop_em_flag else 0xb9401e68,
                0x37080088, 0xd65f03c0,
            ]
            wait_ws = [NOP] * (0x90 // 4)
            if not drop_wait_got:
                wait_ws[0] = ADRP(19, wait_fn, got0)
                wait_ws[1] = 0xf9400273 | ((got0 & 0xfff) // 8 << 10)
            wait_ws[20:29] = [
                0xd63f0100, 0x340000b6, 0xbd400261, 0x5e21d821,
                0x1e210800, 0x14000002, 0x1e202800, 0x1e2a0800, 0x1e282000,
            ]
            wait_ws[-1] = 0xd65f03c0

            tora_ws = [
                0xa9bb67fc, NOP, 0xf9407a60, NOP,
                NOP if drop_tora else 0xb9464d08, 0x7100291f, 0xd65f03c0,
            ]

            fns = {
                pre: pre_ws, sv_set: sv_set_ws, sv_mul: sv_mul_ws,
                setter: set_ws, em_bind: em_bind_ws, em_fn: em_fn_ws,
                wait_fn: wait_ws, tora_fn: tora_ws,
            }
            out = self._make_fde_image(fns)
            out[se_str:se_str + 14] = b'setupSceneEnd\x00'
            out[tora_str:tora_str + 18] = b'minigame/tora.bin\x00'
            relas = [
                (got0, 1027, interval_addr),
                (got1, 1027, interval_addr + 4),
                (got_em, 1027, em_addr),
                (tbl_slot, 1027, se_str),
                (tbl_slot + 8, 1027, em_bind),
            ]
            struct.pack_into('<i', out, 0x24, 0x3500 - 0x20)
            struct.pack_into('<qQqQqQ', out, 0x3500, 7, 0x3600, 8, len(relas) * 24, 0, 0)
            for idx, r in enumerate(relas):
                struct.pack_into('<QQq', out, 0x3600 + idx * 24, *r)
            return out

        img = make_img()
        matched = locate_stubs(img, 0x2000, [{k: v for k, v in rule.items() if k != 'fps_required'}], lambda _: None)
        self.assertEqual(len(matched), 1)
        _, base, others, found = matched[0]
        self.assertEqual(base, 0x200)
        self.assertEqual(others, {
            'Monolith interval setter': 0x600,
            'BF2 EventManager binding': 0x700,
            'BF2 SceneView setTimeScale': 0x400,
            'Monolith frame wait': 0x900,
            'BF2 Tiger! Tiger! update': 0xb00,
        })
        _, sites, puts = self._run_stub_ctx(rule, base, others, found, img)
        self.assertEqual(sites, [(0x200, '28004039'), (0x2c8, '0d010054'), (0x400, '080840f9'), (0x954, 'b6000034'), (0xb00, 'fc67bba9')])
        self.assertEqual(len(puts), 5)
        for bad_kw in (
            {'drop_pre': True}, {'drop_sv_set': True}, {'drop_sv_mul': True},
            {'drop_em_flag': True}, {'drop_wait_got': True}, {'drop_tora': True},
        ):
            bad_logs = []
            self.assertEqual(
                locate_stubs(make_img(**bad_kw), 0x2000, [{k: v for k, v in rule.items() if k != 'fps_required'}], bad_logs.append),
                [],
            )
            self.assertTrue(bad_logs and bad_logs[0].startswith('[RED]'), bad_logs)

    def test_peace_walker_render_thread_sync_locator(self):
        from nso_match import MatchError
        m = runpy.run_path(str(REPO / 'dm/tools/engine_patches.py'))
        locate = m['_locate_peace_walker_render_thread_sync']
        sig_plt, wait_plt, clr_plt = 0x100, 0x120, 0x140
        sig_thk, wait_thk, clr_thk = 0x160, 0x164, 0x168
        sig_w, clr_w, wait_w = 0x200, 0x210, 0x220
        kick_fn, wait_fn, render_fn = 0x400, 0x600, 0x700
        do_r, kick_o, done_o, slot_b = 0x460, 0x480, 0x490, 0x190

        def build(bad_done=False):
            d_o = done_o + 4 if bad_done else done_o
            cw = [
                (sig_thk, [_branch_enc(0x14000000, sig_thk, sig_plt)]),
                (wait_thk, [_branch_enc(0x14000000, wait_thk, wait_plt)]),
                (clr_thk, [_branch_enc(0x14000000, clr_thk, clr_plt)]),
                (sig_w, [0xf9400000, _branch_enc(0x14000000, sig_w + 4, sig_thk)]),
                (clr_w, [0xf9400000, _branch_enc(0x14000000, clr_w + 4, clr_thk)]),
                (wait_w, [0xf9400000, _branch_enc(0x94000000, wait_w + 4, wait_thk), 0x52800020, 0xd65f03c0]),
                (wait_fn, [0xa9be7bfd, 0xa9014ff4, 0x910003fd, 0x52800909, 0x9ba90114]),
                (wait_fn + 0x48, [_add_imm_enc(19, 19, d_o), 0x2a1f03e1, 0xaa1303e0,
                                  _branch_enc(0x94000000, wait_fn + 0x54, wait_w),
                                  0xaa1303e0, 0xa9414ff4, 0xa8c27bfd, _branch_enc(0x14000000, wait_fn + 0x64, clr_w)]),
                (render_fn + 0x10, [_add_imm_enc(20, 0, kick_o),
                                    _branch_enc(0x94000000, render_fn + 0x14, wait_w),
                                    _branch_enc(0x94000000, render_fn + 0x18, clr_w),
                                    _add_imm_enc(21, 19, d_o),
                                    _branch_enc(0x94000000, render_fn + 0x20, sig_w),
                                    0x39400268 | (do_r << 10), 0x7100011f]),
                (kick_fn, [0xa9bc7bfd, 0xa9015ff8, 0xa90257f6, 0xa9034ff4, 0x910003fd, 0xaa0003f3,
                           0x39000001 | (do_r << 10), _add_imm_enc(0, 0, kick_o),
                           _branch_enc(0x94000000, kick_fn + 0x20, sig_w),
                           0xb9400268 | ((do_r - 8) << 10), 0xaa1303e0, 0x92400114,
                           _add_imm_enc(23, 19, slot_b)]),
                (kick_fn + 0x180, [0xa9434ff4, 0xa94257f6, 0xa9415ff8, 0xa8c47bfd, 0x14000001]),
            ]
            funcs = {sig_thk: sig_thk + 4, wait_thk: wait_thk + 4, clr_thk: clr_thk + 4,
                     sig_w: sig_w + 8, clr_w: clr_w + 8, wait_w: wait_w + 0x10,
                     wait_fn: wait_fn + 0x68, render_fn: render_fn + 0xa0, kick_fn: kick_fn + 0x194}
            imps = [(sig_plt, '_ZN2nn2os11SignalEventEPNS0_9EventTypeE'),
                    (wait_plt, '_ZN2nn2os9WaitEventEPNS0_9EventTypeE'),
                    (clr_plt, '_ZN2nn2os10ClearEventEPNS0_9EventTypeE')]
            return _synth_module(funcs=funcs, code_writes=cw, imports=imps)

        base, fnd, oth = locate(build())
        self.assertEqual((base, fnd), (kick_fn, {'do_render_off': do_r, 'done_off': done_o, 'x23_kick_off': 0x2f0,
                                                 'end_off': 0x180, 'wait_epilogue_off': 0x58}))
        self.assertEqual(oth['wait_render'], wait_fn)
        with self.assertRaises(MatchError):
            locate(build(bad_done=True))

    def test_peace_walker_60_fps_locator(self):
        import struct
        import engine_patches
        from nso_match import MatchError
        locate = engine_patches._locate_peace_walker_60_fps

        helper_fn, setter_fn, sel_fn = 0x200, 0x300, 0x500

        def b19(op, pc, tgt):
            return op | ((((tgt - pc) // 4) & 0x7ffff) << 5)

        def tb14(op, pc, tgt, reg):
            return op | ((((tgt - pc) // 4) & 0x3fff) << 5) | reg

        def mov_w(rd, rm):
            return 0x2a0003e0 | (rm << 16) | rd

        def build(
            *,
            out_reg=19,
            src_reg=8,
            mask_reg=23,
            ptr_reg=23,
            add_reg=8,
            pad_words=0,
            use_tbnz=False,
            bad_bound=False,
            drop_old_load=False,
            single_call=False,
            clobber_flags=False,
            drop_src_load=False,
            branch_to_csinc=False,
            wrong_call_reg=False,
            dup_csinc=False,
        ):
            # VBlank mode setter: cmp w0, #3; ldr w22, [xP]; b.hi skip; add wR, w0, #1; str wR, [xP]; skip: bl helper; ret
            s_words = [
                0x7100101f if bad_bound else 0x71000c1f,              # cmp w0, #4 / #3
                0xd503201f if drop_old_load else (0xb9400000 | (ptr_reg << 5) | 22),  # ldr w22, [xP]
                b19(0x54000008, setter_fn + 8, setter_fn + 20),       # b.hi skip
                0x11000400 | add_reg,                                 # add wR, w0, #1
                0xb9000000 | (ptr_reg << 5) | add_reg,                # str wR, [xP]
                _branch_enc(0x94000000, setter_fn + 20, helper_fn),   # bl helper
                0xd65f03c0,
            ]
            # Pad to at least 0x40 bytes (real setter is 0x90).
            s_words += [0xd503201f] * (16 - len(s_words))

            # Timing selector: optional pad + tst wMask, #1 + ldr wSrc, [x9] + csinc wOut, wSrc, wzr, ne + tbz/tbnz + calls.
            words = [0xd503201f] * pad_words
            if branch_to_csinc:
                # Branch straight to the csinc word (3 instructions ahead after tst+ldr).
                words.append(_branch_enc(0x14000000, sel_fn + len(words) * 4, sel_fn + (len(words) + 3) * 4))
            words.append(0x7200001f | (mask_reg << 5))                # tst wMask, #1
            if clobber_flags:
                words.append(0x7100041f | (mask_reg << 5))            # cmp wMask, #1 clobbers NZCV
            words.append(0xd503201f if drop_src_load else (0xb9400120 | src_reg))  # ldr wSrc, [x9]
            csinc_idx = len(words)
            csinc_word = 0x1a9f1400 | (src_reg << 5) | out_reg
            words.append(csinc_word)
            tb_op = 0x37000000 if use_tbnz else 0x36000000
            words.append(tb14(tb_op, sel_fn + len(words) * 4, sel_fn + (len(words) + 4) * 4, 20))
            words.extend([0xd503201f, 0xd503201f, 0xd503201f])
            if dup_csinc:
                words.append(0x7200001f | (mask_reg << 5))
                words.append(0xb9400120 | src_reg)
                words.append(csinc_word)
                words.append(tb14(tb_op, sel_fn + len(words) * 4, sel_fn + (len(words) + 2) * 4, 20))
                words.append(0xd503201f)
            arg_reg = (out_reg ^ 1) if wrong_call_reg else out_reg
            words.append(mov_w(0, arg_reg))
            words.append(_branch_enc(0x94000000, sel_fn + len(words) * 4, setter_fn))
            if not single_call:
                words.append(mov_w(0, out_reg))
                words.append(_branch_enc(0x94000000, sel_fn + len(words) * 4, setter_fn))
            words.append(0xd65f03c0)

            cw = [
                (helper_fn, [0xd65f03c0]),
                (setter_fn, s_words),
                (sel_fn, words),
            ]
            funcs = {
                helper_fn: helper_fn + 4,
                setter_fn: setter_fn + len(s_words) * 4,
                sel_fn: sel_fn + len(words) * 4,
            }
            return _synth_module(funcs=funcs, code_writes=cw), csinc_idx * 4, csinc_word

        # Positive 1: baseline registers (w19, w8) produce exact csinc -> csel bytes.
        mod1, delta1, _ = build()
        start1, cuts1 = locate(mod1)
        self.assertEqual(start1, sel_fn)
        self.assertEqual(cuts1, [(delta1, '13159f1a', '13119f1a', 'select one VBlank for ordinary game frames')])

        # Positive 2: reallocated registers, shifted offset, tbnz instead of tbz.
        mod2, delta2, w2 = build(out_reg=22, src_reg=10, mask_reg=24, ptr_reg=25, add_reg=11, pad_words=7, use_tbnz=True)
        start2, cuts2 = locate(mod2)
        self.assertEqual(start2, sel_fn)
        self.assertEqual(cuts2, [(delta2, struct.pack('<I', w2).hex(), struct.pack('<I', w2 & ~0x400).hex(),
                                  'select one VBlank for ordinary game frames')])

        # Fail-closed rejections on every broken invariant.
        bad_cases = [
            ('bad_bound', build(bad_bound=True)[0]),
            ('drop_old_load', build(drop_old_load=True)[0]),
            ('single_call', build(single_call=True)[0]),
            ('clobber_flags', build(clobber_flags=True)[0]),
            ('drop_src_load', build(drop_src_load=True)[0]),
            ('branch_to_csinc', build(branch_to_csinc=True)[0]),
            ('wrong_call_reg', build(wrong_call_reg=True)[0]),
            ('dup_csinc', build(dup_csinc=True)[0]),
        ]
        for label, bad_mod in bad_cases:
            with self.subTest(label=label):
                with self.assertRaises(MatchError):
                    locate(bad_mod)

    def test_smo_opening_init_order_locator(self):
        import importlib.util
        import types
        import engine_patches
        import nso_asm
        from nso_match import MatchError, validate_stub

        rule = engine_patches.smo_opening_init_order
        validate_stub(rule)
        for gid in ('0100000000010000', '0400000000010000'):
            spec = importlib.util.spec_from_file_location(
                f'smo_{gid}_patches',
                str(REPO / f'dm/games/{gid}/patches.py'),
            )
            assert spec is not None and spec.loader is not None
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
            self.assertEqual(m.MATCH_STUBS['main'], [rule])
            self.assertEqual(m.BINDING, engine_patches.smo_opening_init_order_binding)
        locate, stub = rule['locate'], rule['stub']

        def adrp_add(rd, pc, target):
            return [nso_asm.ADRP(rd, pc, target), nso_asm.ADDI(rd, rd, target & 0xfff)]

        def build(
            *,
            this_reg=19,
            seq_off=0x18,
            init_thr_off=0x68,
            done_off=0x1f8,
            thr_done_off=0x18,
            shrink_wrapped_init=True,
            align_is_done_16=False,
            interleave_seq_adrp=False,
            orr_3c_with_mov_x0=False,
            drop_init_str=False,
            drop_done_store=False,
            done_store_base=19,
            done_store_reg=8,
            done_store_val_zero=False,
            done_skip_save_this=False,
            done_bl_before_store=False,
            bad_is_done=False,
            drop_start_after_create=False,
            drop_scene_store=False,
            scene_store_reg=20,
            scene_store_val_zero=False,
            clear_scene_after=False,
        ):
            scene_off = seq_off + 8
            is_first_fn = 0x800
            create_scene_fn = 0x810
            ge_step_fn = 0x820
            demo_ctor_fn = 0x900
            seq_init_fn = 0xa00
            init_sys_fn = 0xb00
            start_fn = 0xc00
            is_done_fn = 0xc30 if align_is_done_16 else 0xc24
            exe_start_fn = 0xd00

            str_demo = 0x5100
            str_init = 0x5120
            str_seq = 0x5140
            got_slot = 0x7080

            demo_w = adrp_add(1, demo_ctor_fn, str_demo) + [0xd65f03c0]
            seq_init_w = (
                adrp_add(10, seq_init_fn, str_init)
                + [
                    nso_asm.ADRP(9, seq_init_fn + 8, got_slot),
                    nso_asm.LDRX(9, 9, (got_slot & 0xfff) // 8),
                    nso_asm.BL(seq_init_fn + 16, demo_ctor_fn),
                    0xd65f03c0,
                ]
            )
            done_val_insn = 0x52800008 if done_store_val_zero else 0x52800028  # mov w8, #0 / #1
            done_store_insn = (
                0xd503201f
                if drop_done_store
                else (0x39000000 | (done_off << 10) | (done_store_base << 5) | done_store_reg)
            )
            if shrink_wrapped_init:
                init_sys_w = [
                    0x39400008 | (done_off << 10),        # ldrb w8, [x0, #done_off]
                    0x34000048,                           # cbz w8, +8 (init_sys_fn + 12)
                    0xd65f03c0,                           # ret
                ]
                if not done_skip_save_this:
                    init_sys_w.append(nso_asm.MOVX(19, 0))
                if done_bl_before_store:
                    init_sys_w.append(nso_asm.BL(init_sys_fn + len(init_sys_w) * 4, is_first_fn))
                init_sys_w.extend([
                    done_val_insn,
                    done_store_insn,
                    0xd65f03c0,
                ])
            else:
                init_sys_w = [
                    0xd503201f,                           # prologue nop
                    nso_asm.MOVX(19, 0),                  # mov x19, x0
                    0x39400268 | (done_off << 10),        # ldrb w8, [x19, #done_off]
                    0x35000068,                           # cbnz w8, +12 (epilogue at +24)
                    done_val_insn,
                    done_store_insn,
                    0xd503201f,                           # epilogue nop
                    0xd65f03c0,                           # ret
                ]
            start_w = [
                0xd503201f, 0xd503201f, 0xd503201f, 0xd503201f,
                0xd63f0100,                           # blr x8
                0x3900027f | (thr_done_off << 10),    # strb wzr, [x19, #thr_done_off]
                0xd503201f, 0xd503201f,
                0xd65f03c0,
            ]
            is_done_w = [
                0x39400000 | (((thr_done_off + 1) if bad_is_done else thr_done_off) << 10),
                0xd65f03c0,
            ]

            exe_w = [
                nso_asm.MOVX(this_reg, 0),
                nso_asm.BL(exe_start_fn + 4, is_first_fn),
                0,  # +8: tbz w0, #0, check_60f
                (0xd2800000 | scene_store_reg) if scene_store_val_zero else 0xd503201f,  # +12: body
                (0xd503201f if drop_scene_store else nso_asm.STRX(scene_store_reg, this_reg, scene_off // 8)),
                *(
                    [nso_asm.STRX(31, this_reg, scene_off // 8)]
                    if clear_scene_after
                    else []
                ),
                0xa9400408 | (((seq_off // 8) & 0x7f) << 15) | (this_reg << 5),  # ldp x8, x1, [xThis, #seq_off]
            ]
            if interleave_seq_adrp:
                adrp_pc = exe_start_fn + len(exe_w) * 4
                exe_w.extend([
                    nso_asm.ADRP(5, adrp_pc, str_seq),
                    0x9a8903e0,  # csel x0, xzr, x9, eq (interleaved)
                    nso_asm.ADDI(5, 5, str_seq & 0xfff),
                ])
            else:
                exe_w.extend(adrp_add(5, exe_start_fn + len(exe_w) * 4, str_seq))
            create_i = len(exe_w)
            exe_w.append(nso_asm.BL(exe_start_fn + create_i * 4, create_scene_fn))
            exe_w.append(nso_asm.LDRX(0, this_reg, init_thr_off // 8))
            start_call_i = len(exe_w)
            exe_w.append(0xd503201f if drop_start_after_create else nso_asm.BL(exe_start_fn + start_call_i * 4, start_fn))
            exe_w.append(0xd503201f)
            check_60f_i = len(exe_w)
            if orr_3c_with_mov_x0:
                exe_w.extend([
                    0x321e0fe1,                            # orr w1, wzr, #0x3c
                    0xaa0003e0 | (this_reg << 16),         # mov x0, xThis
                    nso_asm.BL(exe_start_fn + (check_60f_i + 2) * 4, ge_step_fn),
                    0,                                     # tbz w0, #0, epilogue
                    0xd503201f,
                ])
                tbz_ep_i = check_60f_i + 3
            else:
                exe_w.extend([
                    0x52800781,                            # movz w1, #0x3c
                    nso_asm.BL(exe_start_fn + (check_60f_i + 1) * 4, ge_step_fn),
                    0,                                     # tbz w0, #0, epilogue
                    0xd503201f,
                ])
                tbz_ep_i = check_60f_i + 2
            epilogue_i = len(exe_w)
            exe_w.extend([0xd503201f, 0xd65f0fff])  # retab

            exe_w[2] = 0x36000000 | (((check_60f_i - 2) & 0x3fff) << 5)
            exe_w[tbz_ep_i] = 0x36000000 | (((epilogue_i - tbz_ep_i) & 0x3fff) << 5)

            cw = [
                (is_first_fn, [0xd65f03c0]),
                (create_scene_fn, [0xd65f03c0]),
                (ge_step_fn, [0xd65f03c0]),
                (demo_ctor_fn, demo_w),
                (seq_init_fn, seq_init_w),
                (init_sys_fn, init_sys_w),
                (start_fn, start_w),
                (is_done_fn, is_done_w),
                (exe_start_fn, exe_w),
            ]
            funcs = {addr: addr + len(ws) * 4 for addr, ws in cw}
            ro = [
                (str_demo, b'StartOpeningDemo\x00'),
                (str_seq, b'Sequence=ProductSequence\x00'),
            ]
            if not drop_init_str:
                ro.append((str_init, b'InitSystem\x00'))
            mod = _synth_module(
                funcs=funcs, code_writes=cw, ro_writes=ro,
                relas=[(got_slot, init_sys_fn)], text_end=0x2000, img_size=0x8000,
            )
            return mod, exe_start_fn, init_sys_fn, start_fn, is_done_fn, start_call_i * 4

        # Positive 1: canonical Switch 2 1.4.1 shape.
        mod1, exe1, init1, start1, is_done1, sc1 = build()
        got_fn, found1, others1 = locate(mod1)
        self.assertEqual(got_fn, exe1)
        self.assertEqual(others1, {
            'InitSystem functor': init1,
            'AsyncFunctorThread::start': start1,
            'AsyncFunctorThread::isDone': is_done1,
        })
        self.assertEqual(
            (found1['this_reg'], found1['seq_off'], found1['scene_off'], found1['init_thr_off'], found1['done_off'], found1['thr_done_off']),
            (19, 0x18, 0x20, 0x68, 0x1f8, 0x18),
        )

        # Positive 2: Switch 1 1.0.0/1.4.1 compiler variants (non-shrink-wrapped initSystem, 16-byte aligned isDone,
        # interleaved adrp+add, orr #0x3c + mov x0, xThis) + shifted register/offsets + stub emission check.
        mod2, exe2, _, start2, is_done2, sc2 = build(
            this_reg=22, seq_off=0x28, init_thr_off=0x78, done_off=0x1e8, thr_done_off=0x20,
            shrink_wrapped_init=False, align_is_done_16=True, interleave_seq_adrp=True, orr_3c_with_mov_x0=True,
        )
        got_fn2, found2, others2 = locate(mod2)
        self.assertEqual(got_fn2, exe2)
        self.assertEqual(
            (found2['this_reg'], found2['seq_off'], found2['scene_off'], found2['init_thr_off'], found2['done_off'], found2['thr_done_off']),
            (22, 0x28, 0x30, 0x78, 0x1e8, 0x20),
        )
        emitted, puts = [], []
        area = [0x10000]
        def emit(w):
            emitted.append(w)
            area[0] += 4
        ctx = types.SimpleNamespace(
            here=lambda: area[0], emit=emit, base=got_fn2, others=others2, found=found2,
            site=lambda a, orig: None, put=lambda a, ws, why: puts.append((a, ws)),
        )
        stub(ctx)
        self.assertEqual(len(puts), 2)
        self.assertEqual(puts[0][0], got_fn2 + found2['tbz_delta'])
        self.assertEqual(puts[1], (got_fn2 + sc2, [nso_asm.NOP]))
        self.assertEqual(len(emitted), 17)
        self.assertEqual(emitted[1], nso_asm.LDRX(8, 22, 0x28 // 8))
        self.assertEqual(emitted[2], 0x39400000 | (0x1e8 << 10) | (8 << 5) | 8)
        self.assertEqual(emitted[6], nso_asm.BL(0x10018, start2))
        self.assertEqual(emitted[12], nso_asm.BL(0x10030, is_done2))
        self.assertEqual(emitted[15], 0xd5033bbf)  # dmb ish

        # Positive 3: shrink-wrapped leaf body storing done byte directly through x0 before any call.
        mod3, exe3, _, _, _, _ = build(done_skip_save_this=True, done_store_base=0)
        self.assertEqual(locate(mod3)[0], exe3)

        # Fail-closed cases.
        for label, bad_mod in (
            ('missing_init_str', build(drop_init_str=True)[0]),
            ('missing_done_store', build(drop_done_store=True)[0]),
            ('missing_done_store_non_shrink', build(shrink_wrapped_init=False, drop_done_store=True)[0]),
            ('done_store_wrong_object', build(done_store_base=20)[0]),
            ('done_store_wrong_object_non_shrink', build(shrink_wrapped_init=False, done_store_base=20)[0]),
            ('done_store_cleared_wzr', build(done_store_reg=31)[0]),
            ('done_store_cleared_wzr_wrong_object', build(done_store_base=20, done_store_reg=31)[0]),
            ('done_store_cleared_wzr_non_shrink', build(shrink_wrapped_init=False, done_store_base=20, done_store_reg=31)[0]),
            ('done_store_cleared_mov_zero', build(done_store_val_zero=True)[0]),
            ('done_store_x0_after_call', build(done_skip_save_this=True, done_bl_before_store=True, done_store_base=0)[0]),
            ('mismatched_is_done', build(bad_is_done=True)[0]),
            ('missing_start_call', build(drop_start_after_create=True)[0]),
            ('missing_scene_store', build(drop_scene_store=True)[0]),
            ('null_scene_store_xzr', build(scene_store_reg=31)[0]),
            ('null_scene_store_mov_zero', build(scene_store_val_zero=True)[0]),
            ('scene_store_cleared_after', build(clear_scene_after=True)[0]),
        ):
            with self.subTest(label=label):
                with self.assertRaises(MatchError):
                    locate(bad_mod)


class LunarControlBufferTest(unittest.TestCase):
    def _build_image(self, *, cur1_off=0x100, cur2_off=0x280, same_cur=False, extra_ref=False, bad_alloc=False):
        import struct
        from types import SimpleNamespace
        m = runpy.run_path(str(REPO / 'dm/tools/engine_patches.py'))
        locate = m['_locate_lunar_control_buffer']
        img = bytearray(0x4000)
        page = 0x3000
        rec_fn, init_fn, alloc_fn, malloc_fn = 0x200, 0x600, 0x700, 0x900
        text_end = 0x1000

        def adrp_x8(pc, tgt):
            imm = ((tgt & ~0xfff) - (pc & ~0xfff)) >> 12
            return 0x90000008 | ((imm & 3) << 29) | (((imm >> 2) & 0x7ffff) << 5)

        def ldr_x(rt, rn, off):
            return 0xf9400000 | ((off // 8) << 10) | (rn << 5) | rt

        def bl(pc, tgt):
            return 0x94000000 | (((tgt - pc) // 4) & 0x3ffffff)

        if same_cur:
            cur2_off = cur1_off

        # Recording function (>= 0x180 bytes): two sequential control-memory reservations
        rec = [0xd503201f] * 0x60
        b1 = 8
        rec[b1:b1 + 17] = [
            0x52a00203,  # mov w3, #0x100000
            *[0xd503201f] * 6,
            adrp_x8(rec_fn + (b1 + 7) * 4, page),
            0xcb0003ea,  # neg x10, x0
            ldr_x(8, 8, cur1_off),
            0x52808002,  # mov w2, #0x400
            0xf9400109,  # ldr x9, [x8]
            0x8b090009,  # add x9, x0, x9
            0xaa1403e0,  # mov x0, x20
            0xd1000529,  # sub x9, x9, #1
            0x8a0a0121,  # and x1, x9, x10
            0xf9000101,  # str x1, [x8]
        ]
        b2 = 30
        rec[b2:b2 + 12] = [
            0x52a00203,
            *[0xd503201f] * 6,
            adrp_x8(rec_fn + (b2 + 7) * 4, page),
            0xcb0003ea,
            ldr_x(8, 8, cur2_off),
            0x52808002,
            0xd503201f,
        ]
        struct.pack_into(f'<{len(rec)}I', img, rec_fn, *rec)

        # Initializer: loads cur2 and writes NULL
        init = [adrp_x8(init_fn, page), ldr_x(8, 8, cur2_off), 0xf900011f, 0xd65f03c0]  # str xzr, [x8]; ret
        struct.pack_into(f'<{len(init)}I', img, init_fn, *init)

        # 1 MiB allocator: allocates 0x100000 bytes (or bad size), stores x0 into cur2
        alloc = [
            0x52a00400 if bad_alloc else 0x52a00200,  # mov w0, #0x100000 (or #0x200000)
            bl(alloc_fn + 4, malloc_fn),
            adrp_x8(alloc_fn + 8, page),
            ldr_x(8, 8, cur2_off),
            0xf9000100,  # str x0, [x8]
            0xd65f03c0,
        ]
        struct.pack_into(f'<{len(alloc)}I', img, alloc_fn, *alloc)

        funcs = {rec_fn: rec_fn + len(rec) * 4, init_fn: init_fn + 0x20, alloc_fn: alloc_fn + 0x20}
        if extra_ref:
            ext_fn = 0x800
            struct.pack_into('<3I', img, ext_fn, adrp_x8(ext_fn, page), ldr_x(8, 8, cur2_off), 0xd65f03c0)
            funcs[ext_fn] = ext_fn + 0x10

        mod = SimpleNamespace(image=bytes(img), text_end=text_end, functions=funcs)
        return locate, mod, rec_fn, rec_fn + (b1 + 9) * 4, rec_fn + (b1 + 16) * 4

    def test_finds_shifted_lunar_cursor_and_fails_closed(self):
        locate, mod, rec_fn, ldr_off, str_off = self._build_image(cur1_off=0x120, cur2_off=0x300)
        start, cuts = locate(mod)
        self.assertEqual(start, rec_fn)
        self.assertEqual(len(cuts), 2)
        self.assertEqual(cuts[0][0], ldr_off - rec_fn)
        self.assertEqual(cuts[1][0], str_off - rec_fn)
        self.assertEqual(cuts[1][2], '21001091')

        from nso_match import MatchError
        for kw in ({'same_cur': True}, {'extra_ref': True}, {'bad_alloc': True}):
            locate_bad, mod_bad, _, _, _ = self._build_image(**kw)
            with self.assertRaises(MatchError):
                locate_bad(mod_bad)


if __name__ == '__main__':
    unittest.main()
