"""Structural locator and stub tests for engine-wide rewriter rules (dm/tools/patches/engine_*.py)."""
from pathlib import Path
import runpy
import sys
import types
import unittest

_tests_dir = str(Path(__file__).resolve().parent)
if _tests_dir not in sys.path:
    sys.path.insert(0, _tests_dir)
from patch_fixtures import (   # noqa: E402
    PatchFixtureMixin,
    REPO,
    _add_imm_enc,
    _adrp_enc,
    _branch_enc,
    _synth_module,
)


class EnginePatchTests(PatchFixtureMixin, unittest.TestCase):
    def test_gsys_model_cmd_pool_round_stub(self):
        import types
        import nso_asm
        m = runpy.run_path(str(REPO / 'dm/tools/engine_patches.py'))
        rules = [r for r in m['MATCH_STUBS']['main'] if r['stub'].__name__ == 'gsys_model_cmd_pool_round']
        self.assertEqual(len(rules), 1)
        stub = rules[0]['stub']

        def run_stub(others, got=0x1d6ea90):
            base, patch_base = 0xfafc1c, 0x1ea0000
            emitted, sites, puts = [], [], []
            ctx = types.SimpleNamespace(
                base=base, others=others,
                here=lambda: patch_base + 4 * len(emitted),
                emit=lambda w: emitted.append(w & 0xffffffff),
                site=lambda off, orig: sites.append((off, orig)),
                put=lambda off, words, why: puts.append((off, list(words), why)),
                address=lambda off, lo_off=None: got,
            )
            stub(ctx)
            return base, patch_base, emitted, sites, puts

        # Missing required companion functions leaves the code untouched
        self.assertEqual(run_stub({'GPUMemBlockBase::allocImpl': None, 'GPUMemMgr::alloc': 0xec0640})[4], [])
        self.assertEqual(run_stub({'GPUMemBlockBase::allocImpl': 0xebf740, 'GPUMemMgr::alloc': None})[4], [])

        base, patch_base, words, sites, puts = run_stub({'GPUMemBlockBase::allocImpl': 0xebf740, 'GPUMemMgr::alloc': 0xec0640})
        site = base + 0xc1c
        self.assertEqual(sites, [(site, '01f57e92')])
        self.assertEqual(len(puts), 1)
        self.assertEqual(puts[0][0], site)
        self.assertEqual(puts[0][1], [nso_asm.B(site, patch_base)])
        self.assertEqual(len(words), 15)
        self.assertEqual(words[-1], nso_asm.B(patch_base + 56, site + 4))

        # Execute the emitted ARM64 sequence across all control-flow paths
        got, s_inst_ptr, mgr_ptr = 0x1d6ea90, 0x2000000, 0x3000000

        def eval_stub(x8_in, mgr_valid=True, flags=2, min_pool=0x4000):
            regs = {i: 0 for i in range(32)}
            regs[8] = x8_in
            mem64 = {got: s_inst_ptr, s_inst_ptr: mgr_ptr if mgr_valid else 0, mgr_ptr + 0x78: min_pool}
            mem8 = {mgr_ptr + 0x80: flags}
            hi_flag = False
            pc = patch_base
            for _ in range(32):
                if pc == site + 4:
                    return regs[1]
                idx = (pc - patch_base) // 4
                w = words[idx]
                if w == 0x927ef501: regs[1] = regs[8] & ~3
                elif w == 0x913ffc28: regs[8] = (regs[1] + 0xfff) & ((1 << 64) - 1)
                elif w == 0x9274cd08: regs[8] &= ~0xfff
                elif (w & 0x9f000000) == 0x90000000:
                    rd = w & 31
                    imm = (((w >> 5) & 0x7ffff) << 2 | (w >> 29) & 3) << 12
                    if imm & (1 << 32): imm -= 1 << 33
                    regs[rd] = (pc & ~0xfff) + imm
                elif (w & 0xffc00000) == 0xf9400000:
                    rd, rn, imm = w & 31, (w >> 5) & 31, ((w >> 10) & 0xfff) * 8
                    regs[rd] = mem64[regs[rn] + imm]
                elif (w & 0xff000000) == 0xb4000000:
                    rt = w & 31
                    imm = ((w >> 5) & 0x7ffff) << 2
                    if regs[rt] == 0: pc += imm; continue
                elif (w & 0xffc00000) == 0x39400000:
                    rd, rn, imm = w & 31, (w >> 5) & 31, (w >> 10) & 0xfff
                    regs[rd] = mem8[regs[rn] + imm]
                elif (w & 0x7f000000) == 0x37000000:
                    rt, bit, imm = w & 31, ((w >> 19) & 0x1f), ((w >> 5) & 0x3fff) << 2
                    if (regs[rt] >> bit) & 1: pc += imm; continue
                elif w == 0x913ffd29: regs[9] = (regs[9] + 0xfff) & ((1 << 64) - 1)
                elif w == 0x9274cd29: regs[9] &= ~0xfff
                elif w == 0xeb09011f: hi_flag = regs[8] > regs[9]
                elif w == 0x9a898101: regs[1] = regs[8] if hi_flag else regs[9]
                elif (w & 0xfc000000) == 0x14000000:
                    imm = w & 0x3ffffff
                    if imm & (1 << 25): imm -= 1 << 26
                    pc += imm * 4; continue
                else:
                    self.fail(f'unexpected stub word {w:#010x} at {pc:#x}')
                pc += 4
            self.fail('stub did not return to site + 4')

        self.assertEqual(eval_stub(0x2478 + 0x203), 0x4000)           # BotW FldObj_RuinStatueKnight_A-03: rounded to min_pool_size
        self.assertEqual(eval_stub(0x5200 + 0x203), 0x6000)           # larger than min_pool_size: rounded to 4 KB multiple
        self.assertEqual(eval_stub(0x3e00 + 0x203), 0x4000)           # exact min_pool_size boundary
        self.assertEqual(eval_stub(0x2478 + 0x203, min_pool=0x1500), 0x3000)  # non-4K min_pool_size rounds to 0x2000 < align4K(0x2678)
        self.assertEqual(eval_stub(0x2478 + 0x203, mgr_valid=False), 0x2678)  # null sInstance keeps original req_size
        self.assertEqual(eval_stub(0x2478 + 0x203, flags=3), 0x2678)          # single-block pool mode keeps original req_size

    def test_gsys_model_cmd_pool_locator(self):
        import struct
        from nso_asm import ADRP, BL, LDRX, NOP
        from nso_match import locate_stubs
        m = runpy.run_path(str(REPO / 'dm/tools/engine_patches.py'))
        rule, = [r for r in m['MATCH_STUBS']['main'] if r['stub'].__name__ == 'gsys_model_cmd_pool_round']
        self.assertTrue(callable(rule.get('locate')))

        def make_img(*, r_tmp=8, r_size=19, flags_off=0x80, min_pool_off=0x78, via_wrapper=True,
                     clobber_scratch=False, omit_add200=False, omit_108=False, omit_ubfx=False):
            img = bytearray(0x4000)
            te = 0x2000
            struct.pack_into('<I', img, 4, 0x20); img[0x20:0x24] = b'MOD0'
            model_fn, alloc_wrap, alloc_impl, mgr_alloc = 0x200, 0x400, 0x500, 0x600
            target_alloc = alloc_wrap if via_wrapper else alloc_impl

            mws = [
                0x91080c00 | (r_size << 5) | r_tmp,                              # add xTmp, xSize, #0x203
                0x927ef401 | (r_tmp << 5),                                       # and x1, xTmp, #~3
                0x52800083,                                                      # mov w3, #4
                0x52800024,                                                      # mov w4, #1
                *([0xaa0903e2] if clobber_scratch else []),                      # optional mov x2, x9 (reads scratch x9!)
                BL(model_fn + 4 * (4 + int(clobber_scratch)), target_alloc),
                0x91080000 | (r_size << 5) | r_size if not omit_add200 else NOP, # add xSize, xSize, #0x200
                0xd65f03c0,
            ]
            wrap_ws = [BL(alloc_wrap, alloc_impl), 0x79005693, 0xd65f03c0]       # bl allocImpl; strh w19, [x20, #0x2a]; ret
            impl_ws = [
                0x3940a008,                                                      # ldrb w8, [x0, #0x28]
                0xf900181f,                                                      # str xzr, [x0, #0x30]
                0x7900541f,                                                      # strh wzr, [x0, #0x2a]
                ADRP(8, alloc_impl + 12, 0x2080),
                LDRX(8, 8, 0x80 // 8),
                0xf9400100,                                                      # ldr x0, [x8]
                BL(alloc_impl + 24, mgr_alloc),
                0xd65f03c0,
            ]
            mgr_ws = [
                0x913ffc68,                                                      # add x8, x3, #0xfff
                0x39400308 | (flags_off << 10),                                  # ldrb w8, [x24, #flags_off]
                0x36000088,                                                      # tbz w8, #0, +16
                0x52802108 if not omit_108 else NOP,                             # mov w8, #0x108
                0xd65f03c0,
                0xf9400308 | ((min_pool_off // 8) << 10),                        # ldr x8, [x24, #min_pool_off]
                0x913ffd08,                                                      # add x8, x8, #0xfff
                0x9274cd06,                                                      # and x6, x8, #~0xfff
                0x39400308 | (flags_off << 10),                                  # ldrb w8, [x24, #flags_off]
                0x53010508 if not omit_ubfx else NOP,                            # ubfx w8, w8, #1, #1
                0xd65f03c0,
            ]
            fns = {model_fn: mws, alloc_impl: impl_ws, mgr_alloc: mgr_ws}
            if via_wrapper:
                fns[alloc_wrap] = wrap_ws
            struct.pack_into('<ii', img, 0x30, 0x3000 - 0x20, 0x300c + len(fns) * 8 - 0x20)
            img[0x3000:0x3004] = bytes((1, 0x1b, 3, 0x3b))
            struct.pack_into('<iI', img, 0x3004, 0x3200 - 0x3004, len(fns))
            struct.pack_into('<II', img, 0x3200, 16, 0); img[0x3208:0x3211] = b'\x01zR\0\x04\x78\x1e\x01\x1b'
            for idx, (s, code) in enumerate(sorted(fns.items())):
                struct.pack_into('<' + 'I' * len(code), img, s, *code)
                fde = 0x3240 + idx * 24
                struct.pack_into('<ii', img, 0x300c + idx * 8, s - 0x3000, fde - 0x3000)
                struct.pack_into('<IIiI', img, fde, 16, fde + 4 - 0x3200, s - (fde + 8), 4 * len(code))
            return img, te, model_fn, alloc_impl, mgr_alloc

        # Matches BotW layout (via alloc wrapper) and shifted registers/offsets (direct allocImpl).
        for r_tmp, r_size, f_off, p_off, wrap in ((8, 19, 0x80, 0x78, True), (11, 21, 0x88, 0x80, False)):
            img, te, model_fn, alloc_impl, mgr_alloc = make_img(
                r_tmp=r_tmp, r_size=r_size, flags_off=f_off, min_pool_off=p_off, via_wrapper=wrap)
            got = locate_stubs(img, te, [rule], lambda _: None, red=False)
            self.assertEqual(len(got), 1)
            _, base, others, found = got[0]
            self.assertEqual(base, model_fn)
            self.assertEqual(others, {'GPUMemBlockBase::allocImpl': alloc_impl, 'GPUMemMgr::alloc': mgr_alloc})
            self.assertEqual(found, {'site_off': 4, 'src_reg': r_tmp, 'adrp_off': 12, 'ldr_off': 16, 'flags_off': f_off, 'min_pool_off': p_off})

        for label, img, te in (
            ('live scratch x9 before bl', *make_img(clobber_scratch=True)[:2]),
            ('missing add +0x200', *make_img(omit_add200=True)[:2]),
            ('missing single-block 0x108', *make_img(omit_108=True)[:2]),
            ('missing flags ubfx', *make_img(omit_ubfx=True)[:2]),
        ):
            self.assertEqual(locate_stubs(img, te, [rule], lambda _: None, red=False), [], label)

    def test_redengine_va_reserve_locator(self):
        import engine_patches as m
        import nso_asm
        from nso_match import MatchError, validate
        rules = [r for r in m.MATCH_CUTS['main'] if r['name'].startswith('REDengine 3 virtual address reservation')]
        self.assertEqual(len(rules), 1)
        rule = rules[0]
        validate(rule)
        self.assertTrue(rule.get('alias_only'))
        locate = rule['locate']

        plt_alloc, va1_fn, va2_fn, va2_fn2, helper1, helper2 = 0x100, 0x200, 0x400, 0x600, 0x800, 0x820
        g_va_base = 0x3008

        def b_imm26(op, pc, tgt):
            return op | (((tgt - pc) // 4) & 0x3ffffff)

        def build(
            *,
            sym='_ZN2nn2os21AllocateAddressRegionEPmm',
            use_movz=True,
            r8=9,
            r32=9,
            pad_va1=0,
            pad_va2=0,
            drop_page_size=False,
            drop_x0_addr=False,
            drop_flag3=False,
            swap_8_32=False,
            drop_mid_bl=False,
            duplicate_va2=False,
            wrong_48g=False,
        ):
            w48 = (0xd2c00181 if use_movz else 0xb25e07e1) if not wrong_48g else 0xd2c00101
            w8 = (0xd2c00040 | r8) if use_movz else (0xb25f03e0 | r8)
            w32 = (0xd2c00100 | r32) if use_movz else (0xb25d03e0 | r32)
            v1 = [0xd503201f] * pad_va1 + [0xa9bf7bf3, 0xaa0003f3]
            if not drop_x0_addr:
                v1.append(nso_asm.ADRP(0, va1_fn + len(v1) * 4, g_va_base))
                v1.append(0x91000000 | ((g_va_base & 0xfff) << 10))
            off48 = len(v1) * 4
            v1.append(w48)
            v1.append(b_imm26(0x94000000, va1_fn + len(v1) * 4, plt_alloc))
            if not drop_page_size:
                v1.append(0x321403e8)  # mov w8, #0x1000
                v1.append(0xb9000a68)  # str w8, [x19, #8]
            v1.extend([0xa8c17bf3, 0xd65f03c0])

            def make_va2(fn_addr):
                v2 = [0xd503201f] * pad_va2 + [0xd10143ff, 0xa9047bf3]
                if swap_8_32:
                    o32 = len(v2) * 4
                    v2.append(w32)
                    if not drop_mid_bl:
                        v2.append(b_imm26(0x94000000, fn_addr + len(v2) * 4, helper1))
                    o8 = len(v2) * 4
                    v2.append(w8)
                else:
                    o8 = len(v2) * 4
                    v2.append(w8)
                    if not drop_mid_bl:
                        v2.append(b_imm26(0x94000000, fn_addr + len(v2) * 4, helper1))
                    o32 = len(v2) * 4
                    v2.append(w32)
                if not drop_flag3:
                    v2.append(0x320007e8)  # mov w8, #3
                v2.append(b_imm26(0x94000000, fn_addr + len(v2) * 4, helper2))
                v2.extend([0xa9447bf3, 0x910143ff, 0xd65f03c0])
                return v2, o8, o32

            v2, o8, o32 = make_va2(va2_fn)
            cw = [
                (helper1, [0xd65f03c0]),
                (helper2, [0xd65f03c0]),
                (va1_fn, v1),
                (va2_fn, v2),
            ]
            funcs = {
                helper1: helper1 + 4,
                helper2: helper2 + 4,
                va1_fn: va1_fn + len(v1) * 4,
                va2_fn: va2_fn + len(v2) * 4,
            }
            if duplicate_va2:
                v2b, _, _ = make_va2(va2_fn2)
                cw.append((va2_fn2, v2b))
                funcs[va2_fn2] = va2_fn2 + len(v2b) * 4
            mod = _synth_module(funcs=funcs, code_writes=cw, imports=[(plt_alloc, sym)])
            return mod, (off48, w48), (o8, w8), (o32, w32)

        # Positive 1: 4.04b style (movz encodings, x9 for both 8 GiB and 32 GiB).
        mod404, (off48, _), (o8, _), (o32, _) = build(use_movz=True, r8=9, r32=9)
        hits404 = locate(mod404)
        self.assertEqual([h[0] for h in hits404], [va1_fn, va2_fn])
        self.assertEqual(hits404[0][1][0][:3], (off48, '8101c0d2', '0100b6d2'))
        self.assertEqual([c[:3] for c in hits404[1][1]], [(o8, '4900c0d2', '0900a3d2'), (o32, '0901c0d2', '0900b2d2')])

        # Positive 2: 3.7/3.2 style (orr bitmask encodings, x9 for 8 GiB, x8 for 32 GiB, shifted prologues).
        mod37, (off48b, _), (o8b, _), (o32b, _) = build(use_movz=False, r8=9, r32=8, pad_va1=2, pad_va2=4)
        hits37 = locate(mod37)
        self.assertEqual([h[0] for h in hits37], [va1_fn, va2_fn])
        self.assertEqual(hits37[0][1][0][:3], (off48b, 'e1075eb2', '0100b6d2'))
        self.assertEqual([c[:3] for c in hits37[1][1]], [(o8b, 'e9035fb2', '0900a3d2'), (o32b, 'e8035db2', '0800b2d2')])

        for label, bad_mod in (
            ('wrong_import', build(sym='_ZN2nn2os17FreeAddressRegionEm')[0]),
            ('wrong_48g', build(wrong_48g=True)[0]),
            ('missing_page_size', build(drop_page_size=True)[0]),
            ('missing_x0_addr', build(drop_x0_addr=True)[0]),
            ('missing_flag3', build(drop_flag3=True)[0]),
            ('swapped_8_32', build(swap_8_32=True)[0]),
            ('missing_mid_bl', build(drop_mid_bl=True)[0]),
            ('duplicate_va2', build(duplicate_va2=True)[0]),
        ):
            with self.subTest(label=label):
                with self.assertRaises(MatchError):
                    locate(bad_mod)

    def test_redengine_histogram_clear_barrier_3x_locator(self):
        import engine_patches as m
        import nso_asm
        from nso_match import MatchError, validate_stub
        rules = [r for r in m.MATCH_STUBS['main']
                 if r['name'] == 'REDengine 3 luminance histogram clear barrier'
                 and r['stub'] is m.redengine_histogram_clear_barrier_37]
        self.assertEqual(len(rules), 1)
        rule = rules[0]
        validate_stub(rule)
        locate = rule['locate']

        fn_addr, helper_addr = 0x1000, 0x800
        dev_va, bar_va = 0x86c8, 0x8508

        def b_imm26(op, pc, tgt):
            return op | (((tgt - pc) // 4) & 0x3ffffff)

        def build(
            *,
            idx_lo=0x3718,
            cmd_lo=0xf360,
            extra_pre=(),
            barrier_mask=0x21,
            stride=0x22f0,
            drop_vtable=False,
            drop_add40=False,
            small_fn=False,
        ):
            # Place fill dispatch around +0x80 inside a >=0x4000 function (unless small_fn).
            w = [0xd503201f] * 0x20
            if not drop_vtable:
                w.extend([0xf9400008, 0xf9403508])  # ldr x8, [x0]; ldr x8, [x8, #0x68]
            w.extend([0x2a1b03e1, 0x320003e2, 0x320003e3])  # mov w1, w27; mov w2, #1; mov w3, #1
            w.extend(extra_pre)
            fill_off = len(w) * 4
            w.append(0xd63f0100)  # blr x8
            w.extend([
                0x910e83e0,  # add x0, sp, #0x3a0
                0x2a1f03e1,  # mov w1, wzr
                0xb903a3ff,  # str wzr, [sp, #0x3a0]
                b_imm26(0x94000000, fn_addr + (len(w) + 3) * 4, helper_addr),
            ])
            dev_off = len(w) * 4
            w.append(nso_asm.ADRP(8, fn_addr + dev_off, dev_va))
            w.append(nso_asm.LDRX(8, 8, (dev_va & 0xfff) // 8))
            w.extend([0xd503201f] * 6)
            lookup_off = len(w) * 4
            lookup = (
                0x52800009 | ((idx_lo & 0xffff) << 5),
                0x72a00029,
                0x5280000a | ((stride & 0xffff) << 5),
                0xb8696909,
                0x51000529,
                0x9baa2128,
                0x52800009 | ((cmd_lo & 0xffff) << 5),
                0x72a00ec9,
                0xf8696908,
            )
            w.extend(lookup)
            w.append(0x91010100 if not drop_add40 else 0x91010500)  # add x0, x8, #0x40
            barrier_off = len(w) * 4
            w.append(nso_asm.ADRP(8, fn_addr + barrier_off, bar_va))
            w.append(nso_asm.LDRX(8, 8, (bar_va & 0xfff) // 8))
            w.append(0x52800001 | ((barrier_mask & 0xffff) << 5))  # mov w1, #0x21
            w.append(0xd63f0100)  # blr x8
            w.append(0xd65f03c0)
            fn_end = fn_addr + (len(w) * 4 if small_fn else 0x4200)
            mod = _synth_module(
                funcs={helper_addr: helper_addr + 4, fn_addr: fn_end},
                code_writes=[(helper_addr, [0xd65f03c0]), (fn_addr, w)],
                text_end=0x6000,
                img_size=0x10000,
            )
            return mod, {'fill_off': fill_off, 'dev_off': dev_off, 'lookup_off': lookup_off, 'barrier_off': barrier_off, 'lookup': lookup}

        # Positive 1: 3.7 layout and offsets.
        mod37, want37 = build()
        self.assertEqual(locate(mod37), (fn_addr, want37))

        # Positive 2: 3.2 layout (0x3698 / 0xf2e0 offsets, extra callee-saved instructions before blr x8).
        mod32, want32 = build(idx_lo=0x3698, cmd_lo=0xf2e0, extra_pre=(0x521f0179, 0xd503201f))
        self.assertEqual(locate(mod32), (fn_addr, want32))

        for label, bad_mod in (
            ('wrong_barrier_mask', build(barrier_mask=0x11)[0]),
            ('wrong_stride', build(stride=0x2200)[0]),
            ('missing_vtable', build(drop_vtable=True)[0]),
            ('missing_add40', build(drop_add40=True)[0]),
            ('too_small_fn', build(small_fn=True)[0]),
        ):
            with self.subTest(label=label):
                with self.assertRaises(MatchError):
                    locate(bad_mod)

    def test_redengine_histogram_clear_barrier_404_locator(self):
        import engine_patches as m
        import nso_asm
        from nso_match import MatchError, validate_stub
        rules = [r for r in m.MATCH_STUBS['main']
                 if r['name'] == 'REDengine 3 luminance histogram clear barrier'
                 and r['stub'] is m.redengine_histogram_clear_barrier_404]
        self.assertEqual(len(rules), 1)
        rule = rules[0]
        validate_stub(rule)
        locate = rule['locate']

        helper_addr = 0x800
        loader_addr = 0x1000
        bar_addr = 0x1200
        clear_addr = 0x1400
        eye_addr = 0x1800
        str_va = 0x6200
        bar_slot_va = 0x7660

        def b_imm26(op, pc, tgt):
            return op | (((tgt - pc) // 4) & 0x3ffffff)

        def build(
            *,
            got_indirect=True,
            include_string=True,
            barrier_mask=0x21,
            extra_bar_bl=False,
            drop_add40=False,
            drop_wg_calc=False,
            early_ret=False,
            drop_fill_dispatch=False,
        ):
            # Loader: adrp/add x1, "nvnCommandBufferBarrier"; blr x19; store x0 into GOT/global slot.
            lw = [
                nso_asm.ADRP(1, loader_addr, str_va),
                nso_asm.ADDI(1, 1, str_va & 0xfff),
                0xd63f0260,  # blr x19
                nso_asm.ADRP(8, loader_addr + 12, bar_slot_va),
            ]
            if got_indirect:
                lw.extend([
                    nso_asm.LDRX(8, 8, (bar_slot_va & 0xfff) // 8),
                    0xf9000100,  # str x0, [x8]
                ])
            else:
                lw.append(0xf9000100 | (((bar_slot_va & 0xfff) // 8) << 10))  # str x0, [x8, #off]
            lw.append(0xd65f03c0)

            # Barrier0x21: 0-arg 1-bl tail-call wrapper invoking nvnCommandBufferBarrier(cmd, 0x21).
            bw = [0xf81f0ffe]  # str x30, [sp, #-0x10]!
            if extra_bar_bl:
                bw.append(b_imm26(0x94000000, bar_addr + len(bw) * 4, helper_addr))
            bw.append(b_imm26(0x94000000, bar_addr + len(bw) * 4, helper_addr))
            bw.extend([
                0xf9412808,  # ldr x8, [x0, #0x250]
                0x52800001 | ((barrier_mask & 0xffff) << 5),
                0x91010100 if not drop_add40 else 0x91010500,  # add x0, x8, #0x40
                nso_asm.ADRP(8, bar_addr + (len(bw) + 3) * 4, bar_slot_va),
            ])
            if got_indirect:
                bw.extend([
                    nso_asm.LDRX(8, 8, (bar_slot_va & 0xfff) // 8),
                    0xf9400102,  # ldr x2, [x8]
                ])
            else:
                bw.append(nso_asm.LDRX(2, 8, (bar_slot_va & 0xfff) // 8))
            bw.extend([
                0xf84107fe,  # ldr x30, [sp], #0x10
                0xd61f0040,  # br x2
            ])

            # ClearBuffer: computes ((bytes >> 2) + 0x3f) >> 6, dispatches (w1, 1, 1) via vtable +0x68, ends with ret.
            cw = [0xd503201f] * 6
            if early_ret:
                cw.append(0xd65f03c0)
            cw.extend([
                0x52800022,  # mov w2, #1
                0x52800023,  # mov w3, #1
            ])
            if not drop_wg_calc:
                cw.extend([
                    0x53027d08,  # lsr w8, w8, #2
                    0x1100fd08,  # add w8, w8, #0x3f
                    0x53067d01,  # lsr w1, w8, #6
                ])
            cw.extend([
                0xf9400008,  # ldr x8, [x0]
                0xf9403508,  # ldr x8, [x8, #0x68]
                0xd63f0100,  # blr x8
            ])
            cw.extend([0xd503201f] * 6)
            ret_off = len(cw) * 4
            cw.append(0xd65f03c0)

            # Eye adaptation caller: bl ClearBuffer; ... fill dispatch ...; bl Barrier0x21; ret.
            ew = [
                0xd503201f,
                b_imm26(0x94000000, eye_addr + 4, clear_addr),
                0xd503201f,
            ]
            if not drop_fill_dispatch:
                ew.extend([
                    0x52800022,  # mov w2, #1
                    0x52800023,  # mov w3, #1
                    0xf9400008,  # ldr x8, [x0]
                    0xf9403508,  # ldr x8, [x8, #0x68]
                    0xd63f0100,  # blr x8
                ])
            ew.append(b_imm26(0x94000000, eye_addr + len(ew) * 4, bar_addr))
            ew.append(0xd65f03c0)

            ro_writes = [(str_va, b'nvnCommandBufferBarrier\x00')] if include_string else []
            mod = _synth_module(
                funcs={
                    helper_addr: helper_addr + 4,
                    loader_addr: loader_addr + len(lw) * 4,
                    bar_addr: bar_addr + len(bw) * 4,
                    clear_addr: clear_addr + len(cw) * 4,
                    eye_addr: eye_addr + len(ew) * 4,
                },
                code_writes=[
                    (helper_addr, [0xd65f03c0]),
                    (loader_addr, lw),
                    (bar_addr, bw),
                    (clear_addr, cw),
                    (eye_addr, ew),
                ],
                ro_writes=ro_writes,
                text_end=0x6000,
                img_size=0x10000,
            )
            return mod, ret_off

        for label, got_indirect in (('got_indirect', True), ('direct_global', False)):
            with self.subTest(label=label):
                mod, ret_off = build(got_indirect=got_indirect)
                self.assertEqual(locate(mod), (clear_addr, {'ret_off': ret_off}, {'barrier': bar_addr}))

        for label, bad_mod in (
            ('missing_string', build(include_string=False)[0]),
            ('wrong_barrier_mask', build(barrier_mask=0x12)[0]),
            ('extra_bar_bl', build(extra_bar_bl=True)[0]),
            ('missing_add40', build(drop_add40=True)[0]),
            ('missing_wg_calc', build(drop_wg_calc=True)[0]),
            ('early_ret', build(early_ret=True)[0]),
            ('missing_fill_dispatch', build(drop_fill_dispatch=True)[0]),
        ):
            with self.subTest(label=label):
                with self.assertRaises(MatchError):
                    locate(bad_mod)

    def test_unreal_movie_end_marker_locator(self):
        import engine_patches as m
        import nso_asm
        from nso_match import MatchError, validate_stub
        rules = [r for r in m.MATCH_STUBS['main']
                 if r['name'] == 'Unreal movie end marker timing']
        self.assertEqual(len(rules), 1)
        rule = rules[0]
        validate_stub(rule)
        locate = rule['locate']

        fn_addr = 0x1000
        alloc_addr = 0x800
        sym_va = 0x6100
        global_va = 0x7380

        def b_imm26(op, pc, tgt):
            return op | (((tgt - pc) // 4) & 0x3ffffff)

        def b_cond(cond, pc, tgt):
            return 0x54000000 | ((((tgt - pc) // 4) & 0x7ffff) << 5) | cond

        def build(
            *,
            include_sym=True,
            flip_branch=False,
            idx_sp=0x1c,
            ts_sp=0x10,
            flags_sp=0x0c,
            rem_sp=0x18,
            scratch=9,
            global_off=0x380,
            check_eos_in_video=False,
            drop_global_load=False,
            drop_sub=False,
            drop_dmb=False,
            drop_eos_cmp=False,
            drop_loop=False,
            live_scratch=False,
        ):
            g_va = (global_va & ~0xfff) + global_off
            w = [
                nso_asm.ADRP(23, fn_addr, g_va),
            ]
            loop_off = len(w)
            w.extend([
                0xf9400288,  # ldr x8, [x20]
                0xf9403108,  # ldr x8, [x8, #0x60]
                0x910003e1 | (idx_sp << 10),
                0x910003e2 | (ts_sp << 10),
                0x910003e3 | (flags_sp << 10),
                0x910003e4 | (rem_sp << 10),
                0xaa1403e0,  # mov x0, x20
                0xd63f0100,  # blr x8
            ])
            cbnz_i = len(w)
            w.append(0)  # placeholder cbnz w0, exit
            w.extend([
                0xf94026a8,  # ldr x8, [x21, #0x48]
                0xeb14011f,  # cmp x8, x20
            ])
            br_i = len(w)
            w.append(0)  # placeholder b.eq / b.ne

            site_word = 0x3954daa0 | scratch  # ldrb w<scratch>, [x21, #0x536]
            raw_ldr = 0xf94003f8 | ((ts_sp // 8) << 10)  # ldr x24, [sp, #ts_sp]

            if not flip_branch:
                raw_k = len(w)
                w.extend([raw_ldr, 0])  # b enqueue placeholder
                video_k = len(w)
                raw_b_i = raw_k + 1
            else:
                video_k = len(w)
                raw_k = raw_b_i = 0

            w.append(site_word)
            if check_eos_in_video:
                w.append(0xb94003e8 | ((flags_sp // 4) << 10))
            w.append(0xf94003e8 | ((ts_sp // 8) << 10))  # ldr x8, [sp, #ts_sp]
            if not drop_sub:
                w.append(0xcb090109)  # sub x9, x8, x9
            w.append(0xf90002e9 | ((global_off // 8) << 10))  # str x9, [x23, #global_off]
            if not drop_global_load:
                w.append(0xf94002e9 | ((global_off // 8) << 10))  # ldr x9, [x23, #global_off]
            w.extend([0xd503201f] * 12)

            if flip_branch:
                v_skip_b = len(w)
                w.append(0)  # b enqueue
                raw_k = len(w)
                w.extend([raw_ldr, 0])
                raw_b_i = raw_k + 1
            else:
                v_skip_b = -1

            enq_k = len(w)
            if live_scratch:
                w.append(0x0b000000 | (scratch << 16) | 8)  # add w8, w0, w<scratch>
            w.append(b_imm26(0x94000000, fn_addr + len(w) * 4, alloc_addr))
            if not drop_dmb:
                w.append(0xd5033bbf)  # dmb ish
            w.append(0xb94003e8 | ((flags_sp // 4) << 10))  # ldr w8, [sp, #flags_sp]
            w.append(0x7100111f if not drop_eos_cmp else 0x7100211f)  # cmp w8, #4
            w.append(0xb94003e8 | ((rem_sp // 4) << 10))  # ldr w8, [sp, #rem_sp]
            w.append(0x7100011f)  # cmp w8, #0
            if not drop_loop:
                w.append(b_cond(0xc, fn_addr + len(w) * 4, fn_addr + loop_off * 4))  # b.gt loop_top
            exit_k = len(w)
            w.extend([0xd503201f] * 4)
            w.append(0xd65f03c0)

            w[cbnz_i] = 0x35000000 | (((exit_k - cbnz_i) & 0x7ffff) << 5)
            if not flip_branch:
                w[br_i] = b_cond(0, fn_addr + br_i * 4, fn_addr + video_k * 4)
            else:
                w[br_i] = b_cond(1, fn_addr + br_i * 4, fn_addr + raw_k * 4)
                w[v_skip_b] = b_imm26(0x14000000, fn_addr + v_skip_b * 4, fn_addr + enq_k * 4)
            w[raw_b_i] = b_imm26(0x14000000, fn_addr + raw_b_i * 4, fn_addr + enq_k * 4)

            ro_writes = [(sym_va, b'_ZN5movie7DecoderC1Ev\x00')] if include_sym else []
            mod = _synth_module(
                funcs={alloc_addr: alloc_addr + 4, fn_addr: fn_addr + len(w) * 4},
                code_writes=[(alloc_addr, [0xd65f03c0]), (fn_addr, w)],
                ro_writes=ro_writes,
                text_end=0x6000,
                img_size=0x10000,
            )
            want = {
                'site_off': video_k * 4,
                'raw_off': raw_k * 4,
                'flags_sp': flags_sp,
                'scratch_reg': scratch,
                'site_word': site_word,
            }
            return mod, want

        for label, kw in (
            ('beq_tsa_layout', {}),
            ('bne_shifted_layout', {'flip_branch': True, 'flags_sp': 0x24, 'ts_sp': 0x28, 'rem_sp': 0x30, 'idx_sp': 0x34, 'scratch': 11, 'global_off': 0xd20}),
        ):
            with self.subTest(label=label):
                mod, want = build(**kw)
                self.assertEqual(locate(mod), (fn_addr, want))

        for label, bad_mod in (
            ('missing_movie_decoder_sym', build(include_sym=False)[0]),
            ('already_eos_guarded', build(check_eos_in_video=True)[0]),
            ('missing_global_load', build(drop_global_load=True)[0]),
            ('missing_sub', build(drop_sub=True)[0]),
            ('missing_dmb', build(drop_dmb=True)[0]),
            ('missing_eos_cmp', build(drop_eos_cmp=True)[0]),
            ('missing_loop_back', build(drop_loop=True)[0]),
            ('live_scratch_at_enqueue', build(live_scratch=True)[0]),
        ):
            with self.subTest(label=label):
                with self.assertRaises(MatchError):
                    locate(bad_mod)

    def test_monolith_region_lock_locator(self):
        import struct
        from nso_asm import ADDI, ADRP, B, BL, NOP
        from nso_match import resolve
        m = runpy.run_path(str(REPO / 'dm/tools/engine_patches.py'))
        rules = [r for r in m['MATCH_CUTS']['main'] if 'ml::Memory::Region' in r['name']]
        self.assertEqual(len(rules), 2)

        def build(
            *,
            strings=(b'CloudTop', b'CloudData', b'CloudWork'),
            different_callee=False,
            wrap_and_w3=0x12000063,      # and w3, w3, #1
            wrap_w4=0x320003e4,          # mov w4, #1
            wrap_w5=0x321c03e5,          # mov w5, #0x10
            clobber_w3_after_and=False,
            branch_in_wrap=False,
            dup_clouddata=False,
        ):
            img = bytearray(0x4000)
            text_end = 0x2000
            struct.pack_into('<I', img, 4, 0x20)
            img[0x20:0x24] = b'MOD0'
            ro = 0x2200
            vas = {}
            for s in strings:
                img[ro:ro + len(s) + 1] = s + b'\0'
                vas[s] = ro
                ro += len(s) + 1
            if dup_clouddata:
                img[ro:ro + 10] = b'CloudData\0'

            impl = 0x1000
            wrap = 0x1100
            wrap2 = 0x1200
            init = 0x0400

            wrap_words = [
                0xd10083ff,             # sub sp, sp, #0x20
                wrap_and_w3,
                wrap_w4,
                wrap_w5,
            ]
            if clobber_w3_after_and:
                wrap_words.append(0x2a1f03e3)  # mov w3, wzr
            if branch_in_wrap:
                wrap_words.append(B(wrap + 4 * len(wrap_words), wrap + 4 * len(wrap_words) + 4))
            wrap_words.extend([
                BL(wrap + 4 * len(wrap_words), impl),
                0x910083ff,             # add sp, sp, #0x20
                0xd65f03c0,             # ret
                NOP,
            ])
            and_pc = wrap + 4
            impl_words = [NOP, 0xd65f03c0]

            top_va = vas.get(b'CloudTop', 0x2300)
            data_va = vas.get(b'CloudData', 0x2320)
            work_va = vas.get(b'CloudWork', 0x2340)

            code = []
            def emit(w): code.append(w)
            def pc(): return init + 4 * len(code)

            for va, callee in ((top_va, wrap), (data_va, wrap2 if different_callee else wrap), (work_va, wrap)):
                emit(ADRP(2, pc(), va))
                emit(ADDI(2, 2, va & 0xfff))
                emit(0x2a1f03e3)
                emit(BL(pc(), callee))
            emit(0xd65f03c0)

            funcs = {init: code, impl: impl_words, wrap: wrap_words}
            if different_callee:
                funcs[wrap2] = [0xd10083ff, wrap_and_w3, wrap_w4, wrap_w5, BL(wrap2 + 0x10, impl), 0x910083ff, 0xd65f03c0, NOP]

            # Build minimal eh_frame_hdr + eh_frame FDEs
            struct.pack_into('<ii', img, 0x30, 0x3000 - 0x20, 0x300c + len(funcs) * 8 - 0x20)
            img[0x3000:0x3004] = bytes((1, 0x1b, 3, 0x3b))
            struct.pack_into('<iI', img, 0x3004, 0x3200 - 0x3004, len(funcs))
            struct.pack_into('<II', img, 0x3200, 16, 0)
            img[0x3208:0x3211] = b'\x01zR\0\x04\x78\x1e\x01\x1b'
            for idx, (s, ws) in enumerate(sorted(funcs.items())):
                struct.pack_into('<' + 'I' * len(ws), img, s, *ws)
                fde = 0x3240 + idx * 24
                struct.pack_into('<ii', img, 0x300c + idx * 8, s - 0x3000, fde - 0x3000)
                struct.pack_into('<IIiI', img, fde, 16, fde + 4 - 0x3200, s - (fde + 8), 4 * len(ws))
            return img, text_end, and_pc

        # Matches Region::create wrapper with both orr and movz encodings for w4/w5.
        for w4, w5 in ((0x320003e4, 0x321c03e5), (0x52800024, 0x52800205)):
            img, te, and_pc = build(wrap_w4=w4, wrap_w5=w5)
            got = resolve(img, te, rules, lambda _: None, red=False)
            self.assertEqual([c[:3] for c in got], [(and_pc, '63000012', '23008052')])

        # Fails closed on every invalid variant.
        for label, (img, te, _) in (
            ('missing CloudData', build(strings=(b'CloudTop', b'CloudWork'))),
            ('duplicate CloudData string', build(dup_clouddata=True)),
            ('different callee', build(different_callee=True)),
            ('missing and w3', build(wrap_and_w3=NOP)),
            ('missing w4=#1', build(wrap_w4=NOP)),
            ('missing w5=#0x10', build(wrap_w5=NOP)),
            ('clobbered w3', build(clobber_w3_after_and=True)),
            ('branch in wrapper', build(branch_in_wrap=True)),
        ):
            self.assertEqual(resolve(img, te, rules, lambda _: None, red=False), [], f'should fail closed for {label}')

    def test_monolith_region_lock_s2_locator(self):
        import struct
        from nso_asm import ADDI, ADRP, BL, NOP
        from nso_match import resolve
        m = runpy.run_path(str(REPO / 'dm/tools/engine_patches.py'))
        rules = [r for r in m['MATCH_CUTS']['main'] if 'ml::Memory::Region' in r['name']]

        def adr(rd, pc, target):
            imm = target - pc
            immlo = imm & 3
            immhi = (imm >> 2) & 0x7ffff
            return 0x10000000 | (immlo << 29) | (immhi << 5) | rd

        def build(
            *,
            include_shd=True,
            use_adr=False,
            include_s1_names=False,
            extra_holder_caller=False,
            wrap_calls=3,
            small_wrap=False,
            wrap_w4_3=0x52800064,        # mov w4, #3
            wrap_w4_1=0x52800024,        # mov w4, #1
            wrap_w5=0x52800205,          # mov w5, #0x10
            include_reg_and=True,
            same_slot_alloc=True,
            r_false=9,
            r_true=10,
            r_out=None,
            r_bits=8,
            r_slot=0,
            csel_eq=False,
            flag_clobber=False,
            clobber_false_before_csel=False,
            clobber_out_before_orr=False,
            bad_and_mask=False,
            bad_str_off=False,
            use_false_after_csel=False,
        ):
            if r_out is None:
                r_out = r_false
            img = bytearray(0x4000)
            text_end = 0x2000
            struct.pack_into('<I', img, 4, 0x20)
            img[0x20:0x24] = b'MOD0'
            ro = 0x2200
            shd = b'/monolib/shader/cloud/shd_cloud.wishp'
            shd_va = ro
            if include_shd:
                img[ro:ro + len(shd) + 1] = shd + b'\0'
                ro += len(shd) + 1
            s1_vas = {}
            if include_s1_names:
                for s in (b'CloudTop', b'CloudData', b'CloudWork'):
                    img[ro:ro + len(s) + 1] = s + b'\0'
                    s1_vas[s] = ro
                    ro += len(s) + 1

            slot_alloc = 0x0300
            slot_alloc2 = 0x0320
            holder = 0x0400
            cloud = 0x0500
            extra_caller = 0x0600
            wrap = 0x0700
            impl = 0x0900
            reg = 0x0b00

            holder_words = ([adr(8, holder, shd_va), 0xd65f03c0] if use_adr else
                            [ADRP(8, holder, shd_va), ADDI(8, 8, shd_va & 0xfff), 0xd65f03c0])

            cloud_words = []
            def cpc(): return cloud + 4 * len(cloud_words)
            if include_s1_names:
                for s in (b'CloudTop', b'CloudData', b'CloudWork')[:wrap_calls]:
                    va = s1_vas[s]
                    cloud_words.extend([ADRP(2, cpc(), va), ADDI(2, 2, va & 0xfff), BL(cpc() + 8, wrap)])
            else:
                for _ in range(wrap_calls):
                    cloud_words.append(BL(cpc(), wrap))
            cloud_words.extend([BL(cpc(), holder), 0xd65f03c0])

            wrap_pad = 0 if small_wrap else 28
            wrap_words = [
                0x120002a3,              # and w3, w21, #1
                wrap_w4_3,
                wrap_w4_1,
                wrap_w5,
                *([NOP] * wrap_pad),
                BL(wrap + 4 * (4 + wrap_pad), impl),
                0xd65f03c0,
            ]

            def flag_block(base, alloc_target, *, mutate=False):
                ws = [BL(base, alloc_target)]
                ws.append(0x720002ff)                             # tst w23, #1
                pc_38 = base + 4 * len(ws)
                ws.append(0x52800700 | r_false)                   # mov wF, #0x38
                ws.append(0x52800740 | r_true)                    # mov wT, #0x3a
                if mutate and flag_clobber:
                    ws.append(0x7100011f)                         # cmp w8, #0
                if mutate and clobber_false_before_csel:
                    ws.append(0x52800000 | r_false)               # mov wF, #0
                cond = 0 if csel_eq else 1
                rn, rm = (r_false, r_true) if csel_eq else (r_true, r_false)
                ws.append(0x1a800000 | (rm << 16) | (cond << 12) | (rn << 5) | r_out)
                if mutate and clobber_out_before_orr:
                    ws.append(0x52800000 | r_out)                 # mov wOut, #0
                ws.append(0xb940c800 | (r_slot << 5) | r_bits)    # ldr wB, [xS, #0xc8]
                if mutate and bad_and_mask:
                    ws.append(0x12000000 | (r_bits << 5) | r_bits)
                else:
                    ws.append(0x121e7800 | (r_bits << 5) | r_bits)  # and wB, wB, #0xfffffffd
                ws.append(0x2a000000 | (r_out << 16) | (r_bits << 5) | r_bits)  # orr wB, wB, wOut
                str_op = 0xb900cc00 if (mutate and bad_str_off) else 0xb900c800
                ws.append(str_op | (r_slot << 5) | r_bits)        # str wB, [xS, #0xc8]
                if r_out != r_false:
                    if mutate and use_false_after_csel:
                        ws.append(0x2a0003e0 | (r_false << 16))   # mov w0, wF (reads wF!)
                    ws.append(0x52800000 | r_false)               # mov wF, #0 (kills wF)
                ws.append(0xd65f03c0)
                return ws, pc_38

            impl_prefix = [0x120002e3 if include_reg_and else NOP, BL(impl + 4, reg)]
            impl_tail, impl_pc = flag_block(impl + 8, slot_alloc, mutate=True)
            impl_words = impl_prefix + impl_tail
            reg_words, reg_pc = flag_block(reg, slot_alloc if same_slot_alloc else slot_alloc2, mutate=False)

            funcs = {
                slot_alloc: [NOP, 0xd65f03c0],
                slot_alloc2: [NOP, 0xd65f03c0],
                holder: holder_words,
                cloud: cloud_words,
                wrap: wrap_words,
                impl: impl_words,
                reg: reg_words,
            }
            if extra_holder_caller:
                funcs[extra_caller] = [BL(extra_caller, holder), 0xd65f03c0]

            struct.pack_into('<ii', img, 0x30, 0x3000 - 0x20, 0x300c + len(funcs) * 8 - 0x20)
            img[0x3000:0x3004] = bytes((1, 0x1b, 3, 0x3b))
            struct.pack_into('<iI', img, 0x3004, 0x3200 - 0x3004, len(funcs))
            struct.pack_into('<II', img, 0x3200, 16, 0)
            img[0x3208:0x3211] = b'\x01zR\0\x04\x78\x1e\x01\x1b'
            for idx, (s, ws) in enumerate(sorted(funcs.items())):
                struct.pack_into('<' + 'I' * len(ws), img, s, *ws)
                fde = 0x3240 + idx * 24
                struct.pack_into('<ii', img, 0x300c + idx * 8, s - 0x3000, fde - 0x3000)
                struct.pack_into('<IIiI', img, fde, 16, fde + 4 - 0x3200, s - (fde + 8), 4 * len(ws))
            return img, text_end, impl_pc, reg_pc

        # Standard Switch 2 stripped layout and alternate registers / adr / csel eq / non-stripped names all match impl 2 only.
        for label, built, rd in (
            ('default stripped S2', build(), 9),
            ('alt regs + adr + csel eq + S1 names kept', build(
                use_adr=True, include_s1_names=True, r_false=11, r_true=12, r_out=13, r_bits=14, r_slot=19,
                csel_eq=True, wrap_w4_3=0x320007e4, wrap_w4_1=0x320003e4, wrap_w5=0x321c03e5,
            ), 11),
        ):
            with self.subTest(case=label):
                img, te, impl_pc, reg_pc = built
                old_hex = struct.pack('<I', 0x52800700 | rd).hex()
                new_hex = struct.pack('<I', 0x52800740 | rd).hex()
                got = resolve(img, te, rules, lambda _: None, red=False)
                self.assertEqual([c[:3] for c in got], [(impl_pc, old_hex, new_hex), (reg_pc, old_hex, new_hex)])

        # Fails closed on every broken invariant.
        for label, built in (
            ('missing shd_cloud.wishp', build(include_shd=False)),
            ('two CloudShaderHolder callers', build(extra_holder_caller=True)),
            ('only two Region::create calls', build(wrap_calls=2)),
            ('Switch 1 wrapper size', build(small_wrap=True)),
            ('missing w4=#3', build(wrap_w4_3=NOP)),
            ('missing w4=#1', build(wrap_w4_1=NOP)),
            ('missing w5=#0x10', build(wrap_w5=NOP)),
            ('missing and w3 delegation', build(include_reg_and=False)),
            ('mismatched slot allocators', build(same_slot_alloc=False)),
            ('flag clobber before csel', build(flag_clobber=True)),
            ('w_false clobber before csel', build(clobber_false_before_csel=True)),
            ('w_out clobber before orr', build(clobber_out_before_orr=True)),
            ('wrong and mask', build(bad_and_mask=True)),
            ('wrong store offset', build(bad_str_off=True)),
            ('live r_false read after csel', build(r_out=13, use_false_after_csel=True)),
        ):
            with self.subTest(bad=label):
                img, te, _, _ = built
                self.assertEqual(resolve(img, te, rules, lambda _: None, red=False), [], f'should fail closed for {label}')

    def test_atelier_boot_banner_wait(self):
        import engine_patches
        from nso_asm import NOP
        from nso_match import resolve

        rule, = [r for r in engine_patches.MATCH_CUTS['main'] if r.get('locate') is engine_patches._locate_boot_sysload_hold]

        def cuts(fns):
            return resolve(self._make_fde_image(fns), 0x2000, [rule], lambda _: None, red=False)

        # Synthetic scene: x20 owns the timer, dialog and state. w9 holds the loaded flag.
        scene = [0x710f9c1f, 0x54000181, 0xbd403680, 0x1e2e1001, 0x1e212000, 0x540000a5,
                 0x90000009, 0xf9400129, 0x39400129, 0x35000089, 0xf9402280, 0x5280006a, 0xb900328a, 0xd65f03c0]
        cut, = cuts({0x200: scene})
        self.assertEqual(cut[:3], (0x224, '89000035', '1f2003d5'))
        self.assertEqual(cuts({0x200: scene, 0x300: scene}), [])
        self.assertEqual(cuts({0x200: scene[:12], 0x230: scene[12:]}), [])
        for i, word in ((3, NOP), (9, 0x35000088), (10, 0xf9402260), (12, 0xb900328b)):
            with self.subTest(index=i):
                changed = scene.copy()
                changed[i] = word
                self.assertEqual(cuts({0x200: changed}), [])

    def test_unity_2018_threaded_stream_buffer_locator(self):
        import engine_patches
        from nso_asm import NOP
        from nso_match import resolve

        rule, = [r for r in engine_patches.MATCH_CUTS['main'] if 'ThreadedStreamBuffer' in r['name']]
        self.assertTrue(callable(rule.get('locate')))

        def make_img(*, drop_spin=False, drop_tail=False, dup_sleep=False, drop_ws=False):
            fn1 = [NOP, 0x710f9eff if not drop_spin else NOP, NOP, 0x91046268, 0x889ffd19, 0x91020268, 0xb9400108, 0xd65f03c0]
            fn2 = [
                NOP,
                0x91010269, 0x889ffd28, 0x91036268, 0xb9400108, NOP,
                0x91010269, 0x889ffd28, 0x91036268, 0xb9400108, NOP,
                0x91010269, 0x889ffd28, 0x7100069f, 0x54000080, 0xf9400fe8, NOP if drop_tail else 0xb9400108, 0x34000048,
                0xd65f03c0,
            ]
            fn3 = [
                NOP,
                0x91020269, 0x889ffd28, 0x91046268, 0xb9400108, NOP,
                0x91020269, 0x889ffd28, 0x91046268, 0xb9400108, NOP,
                0x91020269, 0x889ffd28, 0x7100069f, 0x54000080, 0xf9400be8, 0xb9400108, 0x34000048,
                0xd65f03c0,
            ]
            fn4 = [NOP, 0x710f9edf, NOP, 0x91036289, 0x889ffd39, 0x91010289, 0xb9400129, 0xd65f03c0]
            fns = {0x200: fn1, 0x300: fn2, 0x500: fn3}
            if not drop_ws:
                fns[0x700] = fn4
            if dup_sleep:
                fns[0x800] = list(fn1)
            return self._make_fde_image(fns)

        cuts = resolve(make_img(), 0x2000, [rule], lambda _: None, red=False)
        self.assertEqual([(c[0], c[1], c[2]) for c in cuts], [
            (0x218, '080140b9', '08fddf88'),
            (0x310, '080140b9', '08fddf88'),
            (0x324, '080140b9', '08fddf88'),
            (0x340, '080140b9', '08fddf88'),
            (0x510, '080140b9', '08fddf88'),
            (0x524, '080140b9', '08fddf88'),
            (0x540, '080140b9', '08fddf88'),
            (0x718, '290140b9', '29fddf88'),
        ])
        for bad_kw in ({'drop_spin': True}, {'drop_tail': True}, {'dup_sleep': True}, {'drop_ws': True}):
            self.assertEqual(resolve(make_img(**bad_kw), 0x2000, [rule], lambda _: None, red=False), [])

        # Unity 2018.1.2f1 (Katamari Damacy REROLL 1.2): other registers, the two stack slots swapped, a spin limit of 1,000 checked further from the store.
        def img_2018_1(**changed):
            fns = {
                0x200: [NOP, 0x710fa33f] + [NOP] * 22 + [0x91046288, 0x889ffd17, 0x91020288, 0xb9400108, 0xd65f03c0],
                0x300: [
                    NOP,
                    0x91010269, 0x889ffd28, 0x91036268, 0xb9400108, NOP,
                    0x91010269, 0x889ffd28, 0x91036268, 0xb9400108, NOP,
                    0x91010269, 0x889ffd28, 0x7100069f, 0x54000080, 0xf9400be8, 0xb9400108, 0x34000048,
                    0xd65f03c0,
                ],
                0x500: [
                    NOP,
                    0x91020269, 0x889ffd28, 0x91046268, 0xb9400108, NOP,
                    0x91020269, 0x889ffd28, 0x91046268, 0xb9400108, NOP,
                    0x91020269, 0x889ffd28, 0x7100069f, 0x54000080, 0xf9400fe8, 0xb9400108, 0x34000048,
                    0xd65f03c0,
                ],
                0x700: [NOP, 0x710fa13f] + [NOP] * 22 + [0x91036269, 0x889ffd37, 0x91010269, 0xb9400129, 0xd65f03c0],
            }
            for at, word in changed.items():
                start = int(at[1:4], 16)
                fns[start][int(at[5:])] = word
            return self._make_fde_image(fns)

        cuts = resolve(img_2018_1(), 0x2000, [rule], lambda _: None, red=False)
        self.assertEqual([(c[0], c[1], c[2]) for c in cuts], [
            (0x26c, '080140b9', '08fddf88'),
            (0x310, '080140b9', '08fddf88'),
            (0x324, '080140b9', '08fddf88'),
            (0x340, '080140b9', '08fddf88'),
            (0x510, '080140b9', '08fddf88'),
            (0x524, '080140b9', '08fddf88'),
            (0x540, '080140b9', '08fddf88'),
            (0x76c, '290140b9', '29fddf88'),
        ])
        for name, bad in (
            ('the store goes to another address', {'f200_25': 0x889ffd37}),
            ('the second address is off another register', {'f200_26': 0x91020268}),
            ('the load reads another address', {'f700_27': 0xb9400109}),
            ('no spin limit', {'f700_1': NOP}),
            ('the tail tests another register', {'f300_17': 0x34000049}),
        ):
            with self.subTest(name=name):
                self.assertEqual(resolve(img_2018_1(**bad), 0x2000, [rule], lambda _: None, red=False), [])

    def test_saber_visibility_barrier_locator(self):
        from nso_match import MatchError
        m = runpy.run_path(str(REPO / 'dm/tools/engine_patches.py'))
        locate = m['_locate_saber_visibility_barrier']
        vis, direct, indirect, bar1, bar2 = 0x200, 0x900, 0x980, 0xa00, 0xc00

        def build(extra_bar_got=False):
            clear = vis + 0x200
            cw = [
                (clear - 12, [0x321f07e0, 0x2a1803e1, 0x320003e2, _branch_enc(0x94000000, clear, direct)]),
                (clear + 0x40, [0x2a1f03e0, 0x2a1803e1, 0x2a1503e2]),
                (clear + 0x98, [0xf9455a81, 0x321f03e0, _branch_enc(0x94000000, clear + 0xa0, indirect),
                                0x320007e0, 0x2a1803e1, 0x320003e2, 0xd503201f, 0xf9400320 | ((0xa10 // 8) << 10)]),
                (bar1 + 0x50, [0xf954f268, _adrp_enc(9, bar1 + 0x54, 0x3000), 0x321d03e1,
                               0xf9400129 | ((0x40 // 8) << 10), 0x91028100, 0xd63f0120]),
            ]
            if extra_bar_got:
                cw.append((bar2 + 0x10, [0xf954f268, _adrp_enc(9, bar2 + 0x14, 0x3000), 0x321d03e1,
                                         0xf9400129 | ((0x80 // 8) << 10), 0x91028100, 0xd63f0120]))
            funcs = {vis: vis + 0x320, direct: direct + 0x40, indirect: indirect + 0x40,
                     bar1: bar1 + 0x80, bar2: bar2 + 0x40}
            return _synth_module(funcs=funcs, code_writes=cw)

        start, fnd, oth = locate(build())
        self.assertEqual((start, fnd), (vis, {'clear_off': 0x200, 'pass0_off': 0x240, 'test_off': 0x2a0,
                                              'renderer_off': 0xa10, 'barrier_off': 0x50}))
        self.assertEqual(oth, {'direct': direct, 'indirect': indirect, 'barrier': bar1})
        with self.assertRaises(MatchError):
            locate(build(extra_bar_got=True))

    def test_unity_renderer_cleanup_locator(self):
        import engine_patches
        import nso_asm
        from nso_match import MatchError
        locate = engine_patches._locate_unity_renderer_cleanup
        stub = engine_patches.unity_wait_before_renderer_release

        str_va = 0x2800
        base_fn, rc_fn, mgr_fn, rel_fn = 0x300, 0x400, 0x500, 0x540
        caller_fn, cleanup_fn, fcr_fn, destroy_fn = 0x600, 0x700, 0x900, 0xa00
        wait_fn, sync_fn, clear_fn, extra_caller = 0xb00, 0xc00, 0xc20, 0xc80

        def mov_x(rd, rm):
            return 0xaa0003e0 | (rm << 16) | rd

        def ldr_x(rt, rn, off=0):
            return 0xf9400000 | ((off // 8) << 10) | (rn << 5) | rt

        def movz_w(rd, imm16):
            return 0x52800000 | (imm16 << 5) | rd

        def movk_w16(rd, imm16):
            return 0x72a00000 | (imm16 << 5) | rd

        def add_x_reg(rd, rn, rm):
            return 0x8b000000 | (rm << 16) | (rn << 5) | rd

        def add_x_imm12(rd, rn, imm12, lsl12=False):
            return 0x91000000 | ((1 << 22) if lsl12 else 0) | (imm12 << 10) | (rn << 5) | rd

        def build(
            *,
            arr_off=0x10138,
            pad_base=0,
            use_add_imm=False,
            ctx_reg=19,
            arr_reg=20,
            cnt_reg=22,
            saved_x1=20,
            drop_str=False,
            multi_rc_callers=False,
            clobber_x0=False,
            drop_cnt_load=False,
            drop_null_guard=False,
            bad_wait_pairs=False,
            drop_sync_w1_zero=False,
        ):
            cnt_off = arr_off + 0x10
            # render_cameras: references 'Recursive rendering is not supported in SRP'
            rc_words = [
                _adrp_enc(9, rc_fn, str_va),
                _add_imm_enc(9, 9, str_va & 0xfff),
                0xd65f03c0,
            ]
            # base wrapper: save x1, bl render_cameras, bl get_manager, load [xSavedX1, #0x10], mov x2, xzr, bl release_renderers
            b_words = [0xa9be7bfd] + [0xd503201f] * pad_base
            b_words.append(mov_x(0, 2) if clobber_x0 else mov_x(saved_x1, 1))
            render_call_off = len(b_words) * 4
            b_words.append(_branch_enc(0x94000000, base_fn + render_call_off, rc_fn))
            b_words.append(_branch_enc(0x94000000, base_fn + len(b_words) * 4, mgr_fn))
            b_words.extend([
                ldr_x(8, saved_x1, 0x10),
                0xaa1f03e2,  # mov x2, xzr
                _branch_enc(0x94000000, base_fn + (len(b_words) + 2) * 4, rel_fn),
                0xd65f03c0,
            ])
            # Pad base_fn to >= 0x20 bytes.
            b_words += [0xd503201f] * max(0, 8 - len(b_words))

            # Caller of base that subsequently calls cleanup_frame
            c_words = [
                _branch_enc(0x94000000, caller_fn, base_fn),
                _branch_enc(0x94000000, caller_fn + 4, cleanup_fn),
                0xd65f03c0,
            ]

            # cleanup_frame: save x0 -> xCtx, bl get_manager, compute arr_reg = xCtx + arr_off & cnt_reg = xCtx + cnt_off,
            # read [cnt_reg], bl release_renderers, ldr x8, [arr_reg]; ldr x0, [x8, x24]; bl free_cull_results, then clobber cnt_reg with adrp.
            cl_words = [mov_x(ctx_reg, 0)]
            cl_words.append(_branch_enc(0x94000000, cleanup_fn + len(cl_words) * 4, mgr_fn))
            if use_add_imm:
                cl_words.append(add_x_imm12(arr_reg, ctx_reg, arr_off >> 12, lsl12=True))
                cl_words.append(add_x_imm12(arr_reg, arr_reg, arr_off & 0xfff))
                cl_words.append(add_x_imm12(cnt_reg, ctx_reg, cnt_off >> 12, lsl12=True))
                cl_words.append(add_x_imm12(cnt_reg, cnt_reg, cnt_off & 0xfff))
            else:
                cl_words.extend([
                    movz_w(8, arr_off & 0xffff),
                    movk_w16(8, arr_off >> 16),
                    add_x_reg(arr_reg, ctx_reg, 8),
                    movz_w(8, cnt_off & 0xffff),
                    movk_w16(8, cnt_off >> 16),
                    add_x_reg(cnt_reg, ctx_reg, 8),
                ])
            if not drop_cnt_load:
                cl_words.append(ldr_x(8, cnt_reg, 0))
            cl_words.append(_branch_enc(0x94000000, cleanup_fn + len(cl_words) * 4, rel_fn))
            cl_words.append(ldr_x(8, arr_reg, 0))
            cl_words.append(0xf8786900)  # ldr x0, [x8, x24]
            cl_words.append(_branch_enc(0x94000000, cleanup_fn + len(cl_words) * 4, fcr_fn))
            # Later reuse of cnt_reg via adrp+add must not corrupt earlier cnt_off tracking.
            cl_words.extend([_adrp_enc(cnt_reg, cleanup_fn + len(cl_words) * 4, str_va), _add_imm_enc(cnt_reg, cnt_reg, 0x10), 0xd65f03c0])

            # free_cull_results: cbz x0, ret; save x0 -> x19; mov x0, x19; bl destroy_cull_state; ret
            f_words = [
                0xd503201f if drop_null_guard else (0xb4000000 | (7 << 5)),
                mov_x(19, 0),
                mov_x(0, 19),
                _branch_enc(0x94000000, fcr_fn + 12, destroy_fn),
                0xd503201f, 0xd503201f, 0xd503201f, 0xd65f03c0,
            ]

            # destroy_cull_state: mov x19, x0; bl wait_for_culling; ret
            d_words = [mov_x(19, 0), _branch_enc(0x94000000, destroy_fn + 4, wait_fn), 0xd65f03c0]

            # wait_for_culling: 4 alternating pairs of (mov w1, wzr; bl sync_fn; bl clear_fn)
            w_words = []
            for p in range(4):
                if not drop_sync_w1_zero:
                    w_words.append(0x2a1f03e1)  # mov w1, wzr
                w_words.append(_branch_enc(0x94000000, wait_fn + len(w_words) * 4, sync_fn))
                second = sync_fn if (bad_wait_pairs and p == 2) else clear_fn
                w_words.append(_branch_enc(0x94000000, wait_fn + len(w_words) * 4, second))
            w_words.append(0xd65f03c0)

            cw = [
                (base_fn, b_words),
                (rc_fn, rc_words),
                (mgr_fn, [0xd65f03c0]),
                (rel_fn, [0xd65f03c0]),
                (caller_fn, c_words),
                (cleanup_fn, cl_words),
                (fcr_fn, f_words),
                (destroy_fn, d_words),
                (wait_fn, w_words),
                (sync_fn, [0xd65f03c0]),
                (clear_fn, [0xd65f03c0]),
            ]
            funcs = {
                base_fn: base_fn + len(b_words) * 4,
                rc_fn: rc_fn + len(rc_words) * 4,
                mgr_fn: mgr_fn + 4,
                rel_fn: rel_fn + 4,
                caller_fn: caller_fn + len(c_words) * 4,
                cleanup_fn: cleanup_fn + len(cl_words) * 4,
                fcr_fn: fcr_fn + len(f_words) * 4,
                destroy_fn: destroy_fn + len(d_words) * 4,
                wait_fn: wait_fn + len(w_words) * 4,
                sync_fn: sync_fn + 4,
                clear_fn: clear_fn + 4,
            }
            if multi_rc_callers:
                cw.append((extra_caller, [_branch_enc(0x94000000, extra_caller, rc_fn), 0xd65f03c0]))
                funcs[extra_caller] = extra_caller + 8
            ro = [] if drop_str else [(str_va, engine_patches._unity_srp_recursive_str + b'\0')]
            return _synth_module(funcs=funcs, code_writes=cw, ro_writes=ro), render_call_off

        # Positive 1: Unity 2019.3 baseline offsets (0x10138 / 0x10148).
        mod1, rco1 = build()
        base1, found1, oth1 = locate(mod1)
        self.assertEqual(base1, base_fn)
        self.assertEqual(found1, {'render_call_off': rco1, 'arr_off': 0x10138, 'cnt_off': 0x10148})
        self.assertEqual(oth1, {
            'render cameras': rc_fn, 'release renderers': rel_fn, 'cleanup frame': cleanup_fn,
            'free cull results': fcr_fn, 'destroy cull state': destroy_fn, 'wait for culling': wait_fn,
        })
        emitted1, puts1 = [], []
        patch_base = 0x10000
        ctx1 = types.SimpleNamespace(
            base=base1, others=oth1, found=found1,
            here=lambda: patch_base + 4 * len(emitted1),
            emit=lambda w: emitted1.append(w & 0xffffffff),
            site=lambda off, orig: None,
            put=lambda off, words, why: puts1.append((off, list(words), why)),
        )
        stub(ctx1)
        self.assertEqual(emitted1[2], nso_asm.ADDI(21, 0, 0x10, sh=1))
        self.assertEqual(emitted1[4], nso_asm.LDRX(22, 21, 0x138 // 8))
        self.assertEqual(emitted1[5], nso_asm.LDRX(23, 21, 0x148 // 8))
        self.assertEqual(puts1[0][:2], (base_fn + rco1, [nso_asm.BL(base_fn + rco1, patch_base)]))

        # Positive 2: shifted offsets (0x20240 / 0x20250 via add #imm12 lsl #12), shifted render_call_off, reallocated regs.
        mod2, rco2 = build(arr_off=0x20240, pad_base=3, use_add_imm=True, ctx_reg=23, arr_reg=24, cnt_reg=25, saved_x1=21)
        base2, found2, oth2 = locate(mod2)
        self.assertEqual((base2, found2), (base_fn, {'render_call_off': rco2, 'arr_off': 0x20240, 'cnt_off': 0x20250}))
        emitted2 = []
        ctx2 = types.SimpleNamespace(
            base=base2, others=oth2, found=found2,
            here=lambda: patch_base + 4 * len(emitted2),
            emit=lambda w: emitted2.append(w & 0xffffffff),
            site=lambda off, orig: None,
            put=lambda off, words, why: None,
        )
        stub(ctx2)
        self.assertEqual(emitted2[2], nso_asm.ADDI(21, 0, 0x20, sh=1))
        self.assertEqual(emitted2[4], nso_asm.LDRX(22, 21, 0x240 // 8))
        self.assertEqual(emitted2[5], nso_asm.LDRX(23, 21, 0x250 // 8))

        # Fail-closed rejections on every broken invariant.
        bad_cases = [
            ('drop_str', build(drop_str=True)[0]),
            ('multi_rc_callers', build(multi_rc_callers=True)[0]),
            ('clobber_x0', build(clobber_x0=True)[0]),
            ('drop_cnt_load', build(drop_cnt_load=True)[0]),
            ('drop_null_guard', build(drop_null_guard=True)[0]),
            ('bad_wait_pairs', build(bad_wait_pairs=True)[0]),
            ('drop_sync_w1_zero', build(drop_sync_w1_zero=True)[0]),
        ]
        for label, bad_mod in bad_cases:
            with self.subTest(label=label):
                with self.assertRaises(MatchError):
                    locate(bad_mod)

    def test_snowdrop_unused_slot_pool_locator(self):
        import struct
        import engine_patches as m
        import nso_asm
        from nso_match import MatchError, validate
        rule = [r for r in m.MATCH_CUTS['main'] if 'Snowdrop unused 272-byte' in r['name']][0]
        validate(rule)
        self.assertTrue(rule.get('alias_only'))
        locate = rule['locate']

        plt_acq, plt_rel, plt_mem = 0x100, 0x110, 0x120
        pools_fn, reserve_fn, init_fn, init_fn2, pool_ctor = 0x200, 0x300, 0x400, 0x600, 0x800
        got_pool = 0x3100

        def b_imm26(op, pc, tgt):
            return op | (((tgt - pc) // 4) & 0x3ffffff)

        def build(
            *,
            include_snowdrop_pools=True,
            use_orr=False,
            r_pool=19,
            use_bss_add=False,
            use_cbz=False,
            swap_umull=False,
            pad_init=0,
            off1=0x48,
            off2=0x60,
            slot_size=0x110,
            drop_umull=False,
            drop_post_check=False,
            drop_guard_rel=False,
            drop_got_load=False,
            branch_into_setup=False,
            duplicate=False,
        ):
            # Minimal synthetic Snowdrop three-pool allocator accepted by snowdrop_pools.find().
            # f = 0x98 -> f/8 = 19, (f+0x10)/8 = 21, (f+0x18)/8 = 22, (f+0x28)/8 = 24
            p_words = [
                0xaa0003f3,                          # mov x19, x0
                0xd2c00028,                          # movz x8, #1, lsl #32 (4 GiB)
                0xa9000000 | (19 << 15) | (8 << 10) | (19 << 5) | 8,   # stp x8, x8, [x19, #0x98]
                0xf9000000 | (21 << 10) | (19 << 5) | 8,               # str x8, [x19, #0xa8]
                b_imm26(0x94000000, pools_fn + 16, reserve_fn + 4),    # bl meta_sz
                b_imm26(0x94000000, pools_fn + 20, reserve_fn),        # bl reserve
                0xa9000000 | (24 << 15) | (1 << 10) | (19 << 5) | 0,   # stp x0, x1, [x19, #0xc0]
                0xd2c00076,                          # movz x22, #3, lsl #32 (12 GiB)
                0xd2c00060,                          # movz x0, #3, lsl #32 (12 GiB)
                b_imm26(0x94000000, pools_fn + 36, reserve_fn),        # bl reserve
                0x8b160001,                          # add x1, x0, x22
                0xa9000000 | (22 << 15) | (1 << 10) | (19 << 5) | 0,   # stp x0, x1, [x19, #0xb0]
                0x52a00025,                          # movz w5, #0x10000
                b_imm26(0x94000000, pools_fn + 52, reserve_fn + 8),    # bl large_init
                0xd65f03c0,                          # ret
            ]

            def make_init(fn_addr):
                w = [0xd503201f] * pad_init
                w.append(b_imm26(0x94000000, fn_addr + len(w) * 4, plt_acq))
                w.append(b_imm26(0x94000000, fn_addr + len(w) * 4, plt_mem))
                if not drop_got_load:
                    w.append(nso_asm.ADRP(r_pool, fn_addr + len(w) * 4, got_pool))
                    if use_bss_add:
                        w.append(0x91000000 | ((got_pool & 0xfff) << 10) | (r_pool << 5) | r_pool)
                    else:
                        w.append(nso_asm.LDRX(r_pool, r_pool, (got_pool & 0xfff) // 8))
                if branch_into_setup:
                    # Branch forward into the middle of the argument setup (right onto mov w1).
                    w.append(b_imm26(0x14000000, fn_addr + len(w) * 4, fn_addr + (len(w) + 2) * 4))
                w.append(0x52800002 | ((slot_size & 0xffff) << 5))  # mov w2, #slot_size
                w1_off = len(w) * 4
                w_cnt = 0x320a03e1 if use_orr else 0x52a00801       # mov w1, #0x400000
                w.append(w_cnt)
                w.append(0x2a1f03e3)                                # mov w3, wzr
                w.append(0xaa0003e0 | (r_pool << 16))               # mov x0, xP
                w.append(0x52800004 if use_orr else 0x2a1f03e4)     # mov w4, #0 / wzr
                w.append(b_imm26(0x94000000, fn_addr + len(w) * 4, pool_ctor))
                if not drop_post_check:
                    w.append(0x34000060 if use_cbz else 0x36000060)  # cbz/tbz w0, +12
                else:
                    w.append(0xd503201f)
                w.append(0xf9400000 | ((off1 // 8) << 10) | (r_pool << 5) | 8)  # ldr x8, [xP, #off1]
                w.append(0xf9000000 | ((off2 // 8) << 10) | (r_pool << 5) | 8)  # str x8, [xP, #off2]
                if not drop_guard_rel:
                    w.append(b_imm26(0x94000000, fn_addr + len(w) * 4, plt_rel))
                w.append(0xd65f03c0)
                return w, w1_off, w_cnt

            ctor_words = [
                0xd503201f if drop_umull else (0x9ba27c23 if swap_umull else 0x9ba17c43),
                0xaa1f03e1,
                0xaa1f03e2,
                0xd65f03c0,
            ]
            i1_words, w1_off, w_cnt = make_init(init_fn)
            cw = [
                (reserve_fn, [0xd65f03c0, 0xd65f03c0, 0xd65f03c0]),
                (pool_ctor, ctor_words),
                (init_fn, i1_words),
            ]
            funcs = {
                reserve_fn: reserve_fn + 12,
                pool_ctor: pool_ctor + len(ctor_words) * 4,
                init_fn: init_fn + len(i1_words) * 4,
            }
            if include_snowdrop_pools:
                cw.append((pools_fn, p_words))
                funcs[pools_fn] = pools_fn + len(p_words) * 4
            if duplicate:
                i2_words, _, _ = make_init(init_fn2)
                cw.append((init_fn2, i2_words))
                funcs[init_fn2] = init_fn2 + len(i2_words) * 4
            imports = [(plt_acq, '__cxa_guard_acquire'), (plt_rel, '__cxa_guard_release'), (plt_mem, 'memset')]
            mod = _synth_module(funcs=funcs, code_writes=cw, imports=imports)
            return mod, w1_off, w_cnt

        # Positive 1: canonical Sparks of Hope encoding.
        mod1, off1_s, cnt1 = build()
        hits1 = locate(mod1)
        self.assertEqual(len(hits1), 1)
        self.assertEqual(hits1[0][0], init_fn)
        self.assertEqual(len(hits1[0][1]), 1)
        self.assertEqual(hits1[0][1][0][:3], (off1_s, struct.pack('<I', cnt1).hex(), '2100a052'))

        # Positive 2: orr bitmask encoding, shifted prologue, reallocated register x20, BSS adrp+add, cbz, swapped umull.
        mod2, off2_s, cnt2 = build(
            use_orr=True, r_pool=20, use_bss_add=True, use_cbz=True, swap_umull=True, pad_init=6, off1=0x50, off2=0x70,
        )
        hits2 = locate(mod2)
        self.assertEqual(len(hits2), 1)
        self.assertEqual(hits2[0][0], init_fn)
        self.assertEqual(hits2[0][1][0][:3], (off2_s, 'e1030a32', '2100a052'))

        # Fail-closed rejections on every broken invariant.
        bad_cases = [
            ('no_snowdrop_pools', build(include_snowdrop_pools=False)[0]),
            ('wrong_slot_size', build(slot_size=0x100)[0]),
            ('missing_umull', build(drop_umull=True)[0]),
            ('missing_post_check', build(drop_post_check=True)[0]),
            ('same_post_offsets', build(off1=0x48, off2=0x48)[0]),
            ('missing_guard_rel', build(drop_guard_rel=True)[0]),
            ('missing_got_load', build(drop_got_load=True)[0]),
            ('branch_into_setup', build(branch_into_setup=True)[0]),
            ('duplicate_init', build(duplicate=True)[0]),
        ]
        for label, bad_mod in bad_cases:
            with self.subTest(label=label):
                with self.assertRaises(MatchError):
                    locate(bad_mod)

    def test_anvil_indirect_count_barrier_locator(self):
        import types
        import engine_patches as m
        import nso_asm
        from nso_match import MatchError, validate_stub
        rule, = [r for r in m.MATCH_STUBS['main'] if r['name'] == 'Anvil indirect culling count barrier']
        validate_stub(rule)
        locate = rule['locate']
        stub = rule['stub']

        init_fn, ctor_fn, clear_fn, cull_fn, caller_fn, caller2_fn = 0x100, 0x200, 0x300, 0x400, 0x500, 0x600
        str_layout, str_bar, str_disp = 0x2100, 0x2140, 0x2180
        g_bar, g_disp = 0x3108, 0x3110

        def b_imm26(op, pc, tgt):
            return op | (((tgt - pc) // 4) & 0x3ffffff)

        def build(*, ctx_reg=19, binder_ctx=19, wrap_reg=21, cmd_off=0x258, cbuf_off=0x18,
                  drop_layout=False, add_mid_barrier=False, bad_cull_off=False, duplicate=False):
            # NVN proc-pointer initializer loading bar_str -> g_bar and disp_str -> g_disp.
            init_w = [
                nso_asm.ADRP(1, init_fn, str_bar),
                0x91000021 | ((str_bar & 0xfff) << 10),
                0xd63f0100,  # blr x8 (GetProcAddress)
                nso_asm.ADRP(8, init_fn + 12, g_bar),
                0xf9000100 | (((g_bar & 0xfff) // 8) << 10),  # str x0, [x8, #g_bar_lo]
                nso_asm.ADRP(1, init_fn + 20, str_disp),
                0x91000021 | ((str_disp & 0xfff) << 10),
                0xd63f0100,  # blr x8
                nso_asm.ADRP(8, init_fn + 32, g_disp),
                0xf9000100 | (((g_disp & 0xfff) // 8) << 10),  # str x0, [x8, #g_disp_lo]
                0xd65f03c0,
            ]
            # FillBatchInstanceBufferLayout constructor.
            ctor_w = [
                nso_asm.ADRP(1, ctor_fn, str_layout),
                0x91000021 | ((str_layout & 0xfff) << 10),
                0xd65f03c0,
            ]

            def make_binder(fn_addr, *, calls_ctor, b_cmd_off):
                w = [
                    0xaa0103e0 | binder_ctx,  # mov x<binder_ctx>, x1
                    0xd503201f,
                    0xd503201f,
                    0xd503201f,
                    0xd503201f,
                    0xd503201f,
                ]
                if calls_ctor:
                    w.append(b_imm26(0x94000000, fn_addr + len(w) * 4, ctor_fn))
                w.extend([
                    0xf9400008 | ((b_cmd_off // 8) << 10) | (binder_ctx << 5),   # ldr x8, [x<binder_ctx>, #cmd_off]
                    0xf9400100 | wrap_reg,                                       # ldr x<wrap>, [x8]
                    0x3900451f,                                                  # strb wzr, [x8, #0x11]
                    0x29442408 | (wrap_reg << 5),                                # ldp w8, w9, [x<wrap>, #0x20]
                    0x2a090101,                                                  # orr w1, w8, w9
                ])
                cbnz_i = len(w)
                w.append(0)  # patched below to cbnz w1, bar_i
                w.extend([
                    0xf900101f | (wrap_reg << 5),                                # str xzr, [x<wrap>, #0x20]
                    nso_asm.ADRP(8, fn_addr + (cbnz_i + 2) * 4, g_disp),
                    0xf9400000 | ((cbuf_off // 8) << 10) | (wrap_reg << 5),      # ldr x0, [x<wrap>, #cbuf_off]
                    nso_asm.LDRX(8, 8, (g_disp & 0xfff) // 8),
                    0x320003e2,                                                  # mov w2, #1
                    0x320003e3,                                                  # mov w3, #1
                    0xd63f0100,                                                  # blr x8
                    0xd65f03c0,
                ])
                bar_i = len(w)
                w[cbnz_i] = 0x35000001 | (((bar_i - cbnz_i) & 0x7ffff) << 5)
                w.extend([
                    nso_asm.ADRP(8, fn_addr + bar_i * 4, g_bar),
                    0xf9400000 | ((cbuf_off // 8) << 10) | (wrap_reg << 5),
                    nso_asm.LDRX(8, 8, (g_bar & 0xfff) // 8),
                    0xd63f0100,
                    b_imm26(0x14000000, fn_addr + (bar_i + 4) * 4, fn_addr + (cbnz_i + 1) * 4),
                ])
                return w

            def make_caller(fn_addr):
                w = [
                    0xaa0003e1 | (ctx_reg << 16),  # mov x1, x<ctx_reg>
                    0xaa1f03e5,                    # mov x5, xzr
                    0xaa1f03e6,                    # mov x6, xzr
                ]
                clear_off = len(w) * 4
                w.append(b_imm26(0x94000000, fn_addr + clear_off, clear_fn))
                w.append(0xf9400281)               # ldr x1, [x20] (clobbers x1, doesn't read x0/x8)
                if add_mid_barrier:
                    w.append(nso_asm.ADRP(8, fn_addr + len(w) * 4, g_bar))
                    w.append(nso_asm.LDRX(8, 8, (g_bar & 0xfff) // 8))
                w.append(0xaa0003e2 | (ctx_reg << 16))  # mov x2, x<ctx_reg>
                cull_off = len(w) * 4
                w.append(b_imm26(0x94000000, fn_addr + cull_off, cull_fn))
                w.append(0xd65f03c0)
                return w, clear_off, cull_off

            clear_w = make_binder(clear_fn, calls_ctor=True, b_cmd_off=cmd_off)
            cull_w = make_binder(cull_fn, calls_ctor=False, b_cmd_off=(cmd_off + 8) if bad_cull_off else cmd_off)
            c1_w, clear_off, cull_off = make_caller(caller_fn)
            cw = [(init_fn, init_w), (ctor_fn, ctor_w), (clear_fn, clear_w), (cull_fn, cull_w), (caller_fn, c1_w)]
            funcs = {addr: addr + len(ws) * 4 for addr, ws in cw}
            if duplicate:
                c2_w, _, _ = make_caller(caller2_fn)
                cw.append((caller2_fn, c2_w))
                funcs[caller2_fn] = caller2_fn + len(c2_w) * 4
            ro = [(str_bar, b'nvnCommandBufferBarrier\x00'), (str_disp, b'nvnCommandBufferDispatchCompute\x00')]
            if not drop_layout:
                ro.append((str_layout, b'FillBatchInstanceBufferLayout\x00'))
            return _synth_module(funcs=funcs, code_writes=cw, ro_writes=ro), clear_off, cull_off

        # Positive 1: canonical offsets/registers.
        mod1, c1_off, u1_off = build()
        start1, found1, others1 = locate(mod1)
        self.assertEqual((start1, others1), (caller_fn, {'clear': clear_fn, 'cull': cull_fn}))
        self.assertEqual(found1, {'clear_call': c1_off, 'cull_call': u1_off, 'ctx_reg': 19,
                                  'cmd_off': 0x258, 'cbuf_off': 0x18, 'barrier': g_bar - caller_fn})

        # Positive 2: reallocated registers and shifted struct offsets + stub emission check.
        mod2, c2_off, u2_off = build(ctx_reg=22, binder_ctx=23, wrap_reg=24, cmd_off=0x260, cbuf_off=0x20)
        start2, found2, others2 = locate(mod2)
        self.assertEqual(found2['ctx_reg'], 22)
        self.assertEqual((found2['cmd_off'], found2['cbuf_off']), (0x260, 0x20))
        emitted, puts = [], []
        area = [0x10000]
        def emit(w):
            emitted.append(w)
            area[0] += 4
        ctx = types.SimpleNamespace(
            here=lambda: area[0], emit=emit, base=start2, others=others2, found=found2,
            site=lambda a, orig: None, put=lambda a, ws, why: puts.append((a, ws)),
        )
        stub(ctx)
        self.assertEqual(len(puts), 1)
        self.assertEqual(puts[0][0], start2 + c2_off)
        self.assertEqual(emitted[2], nso_asm.LDRX(8, 22, 0x260 // 8))
        self.assertEqual(emitted[4], nso_asm.LDRX(0, 8, 0x20 // 8))

        # Fail-closed cases.
        for label, bad_mod in (
            ('missing_layout_str', build(drop_layout=True)[0]),
            ('existing_mid_barrier', build(add_mid_barrier=True)[0]),
            ('mismatched_cull_cmd_off', build(bad_cull_off=True)[0]),
            ('duplicate_pass', build(duplicate=True)[0]),
        ):
            with self.subTest(label=label):
                with self.assertRaises(MatchError):
                    locate(bad_mod)

    def test_snowdrop_histogram_clear_barrier_locator(self):
        import types
        import engine_patches as m
        import nso_asm
        from nso_match import MatchError, validate_stub
        rule, = [r for r in m.MATCH_STUBS['main'] if r['name'] == 'Snowdrop luminance histogram clear barrier']
        validate_stub(rule)
        locate = rule['locate']
        stub = rule['stub']

        nvn_init_fn, disp_fn, shared_init_fn, comp_fn = 0x100, 0x200, 0x300, 0x500
        str_clr, str_fil, str_buf, str_stg, str_bar, str_disp = 0x2100, 0x2180, 0x2200, 0x2240, 0x2280, 0x22c0
        g_bar, g_disp = 0x3108, 0x3110

        def build(*, ctx_reg=20, disp_reg=8, cbuf_off=0x2828, clear_sh_off=0x18, fill_sh_off=0x20, buf_off=0x28,
                  disp_vt_off=0x250, drop_clear_str=False, clear_has_barrier=False, add_mid_barrier=False,
                  bad_fill_vt=False):
            nvn_init_w = [
                nso_asm.ADRP(1, nvn_init_fn, str_bar),
                0x91000021 | ((str_bar & 0xfff) << 10),
                0xd63f0260,  # blr x19
                nso_asm.ADRP(8, nvn_init_fn + 12, g_bar),
                nso_asm.LDRX(8, 8, (g_bar & 0xfff) // 8),
                0xf9000100,  # str x0, [x8]
                nso_asm.ADRP(1, nvn_init_fn + 24, str_disp),
                0x91000021 | ((str_disp & 0xfff) << 10),
                0xd63f0260,  # blr x19
                nso_asm.ADRP(8, nvn_init_fn + 36, g_disp),
                nso_asm.LDRX(8, 8, (g_disp & 0xfff) // 8),
                0xf9000100,  # str x0, [x8]
                0xd65f03c0,
            ]
            disp_w = [
                0x52800008 | (cbuf_off << 5),   # movz w8, #cbuf_off
                nso_asm.ADDR(19, 0, 8),         # add x19, x0, x8
                nso_asm.ADRP(8, disp_fn + 8, g_disp),
                nso_asm.LDRX(8, 8, (g_disp & 0xfff) // 8),
                nso_asm.LDRX(8, 8),
                0xd63f0100,                     # blr x8
                0xd65f03c0,
            ]
            shared_init_w = [
                nso_asm.ADRP(0, shared_init_fn, str_clr),
                0x91000000 | ((str_clr & 0xfff) << 10),
                0xf9000260 | ((clear_sh_off // 8) << 10),   # str x0, [x19, #clear_sh_off]
                nso_asm.ADRP(0, shared_init_fn + 12, str_fil),
                0x91000000 | ((str_fil & 0xfff) << 10),
                0xf9000260 | ((fill_sh_off // 8) << 10),    # str x0, [x19, #fill_sh_off]
                nso_asm.ADRP(2, shared_init_fn + 24, str_buf),
                0x91000042 | ((str_buf & 0xfff) << 10),
                0xf9000260 | ((buf_off // 8) << 10),        # str x0, [x19, #buf_off]
                0xd65f03c0,
            ]
            comp_w = [
                0xf9400101 | ((clear_sh_off // 8) << 10),   # ldr x1, [x8, #clear_sh_off]
                0xd63f0100,                                 # blr x8 (SetComputeShader)
                0xaa0003e0 | (ctx_reg << 16),               # mov x0, x<ctx_reg>
                0x52800021,                                 # mov w1, #1
                0x52800022,                                 # mov w2, #1
                0x52800023,                                 # mov w3, #1
                nso_asm.LDRX(disp_reg, 8, disp_vt_off // 8),
                0x52800024 if clear_has_barrier else 0x2a1f03e4,  # mov w4, #1 / wzr
            ]
            clear_off = len(comp_w) * 4
            comp_w.append(nso_asm.BLR(disp_reg))
            comp_w.append(0xf9402e68)                       # ldr x8, [x19, #0x58] (overwrites x8)
            if add_mid_barrier:
                comp_w.append(nso_asm.ADRP(8, comp_fn + len(comp_w) * 4, g_bar))
                comp_w.append(nso_asm.LDRX(8, 8, (g_bar & 0xfff) // 8))
            comp_w.extend([
                0xf9400102 | ((buf_off // 8) << 10),        # ldr x2, [x8, #buf_off]
                0xf9400101 | ((fill_sh_off // 8) << 10),    # ldr x1, [x8, #fill_sh_off]
                0xd63f0100,                                 # blr x8 (SetComputeShader)
                0xaa0003e0 | (ctx_reg << 16),               # mov x0, x<ctx_reg>
                nso_asm.LDRX(disp_reg, 8, ((disp_vt_off + 8) if bad_fill_vt else disp_vt_off) // 8),
            ])
            fill_off = len(comp_w) * 4
            comp_w.extend([
                nso_asm.BLR(disp_reg),
                nso_asm.ADRP(2, comp_fn + (len(comp_w) + 1) * 4, str_stg),
                0x91000042 | ((str_stg & 0xfff) << 10),
                0xd65f03c0,
            ])
            cw = [(nvn_init_fn, nvn_init_w), (disp_fn, disp_w), (shared_init_fn, shared_init_w), (comp_fn, comp_w)]
            funcs = {addr: addr + len(ws) * 4 for addr, ws in cw}
            ro = [
                (str_fil, b'shaders/modules/graphics/postfx/hdr/histogram_compute.mshader\x00'),
                (str_buf, b'Gfx_Histogram/ComputeBuffer\x00'),
                (str_stg, b'Gfx_Histogram/Staging\x00'),
                (str_bar, b'nvnCommandBufferBarrier\x00'),
                (str_disp, b'nvnCommandBufferDispatchCompute\x00'),
            ]
            if not drop_clear_str:
                ro.append((str_clr, b'shaders/modules/graphics/postfx/hdr/histogram_compute_clear.mshader\x00'))
            return _synth_module(funcs=funcs, code_writes=cw, ro_writes=ro), clear_off, fill_off

        # Positive 1: canonical offsets/registers.
        mod1, c1_off, f1_off = build()
        start1, found1 = locate(mod1)
        self.assertEqual(start1, comp_fn)
        self.assertEqual(found1, {
            'clear_call': c1_off, 'fill_call': f1_off, 'ctx_reg': 20, 'disp_reg': 8, 'fill_disp_reg': 8,
            'cbuf_off': 0x2828, 'bar_got': g_bar - comp_fn,
        })

        # Positive 2: shifted offsets/registers + stub emission check.
        mod2, c2_off, f2_off = build(ctx_reg=22, disp_reg=9, cbuf_off=0x2830, clear_sh_off=0x28, fill_sh_off=0x30, buf_off=0x38, disp_vt_off=0x260)
        start2, found2 = locate(mod2)
        self.assertEqual((found2['ctx_reg'], found2['disp_reg'], found2['cbuf_off']), (22, 9, 0x2830))
        emitted, puts = [], []
        area = [0x10000]
        def emit(w):
            emitted.append(w)
            area[0] += 4
        ctx = types.SimpleNamespace(
            here=lambda: area[0], emit=emit, base=start2, others={}, found=found2,
            site=lambda a, orig: None, put=lambda a, ws, why: puts.append((a, ws)),
        )
        stub(ctx)
        self.assertEqual(len(puts), 1)
        self.assertEqual(puts[0][0], start2 + c2_off)
        self.assertEqual(emitted[1], nso_asm.BLR(9))
        self.assertEqual(emitted[2], 0x52800008 | (0x2830 << 5))
        self.assertEqual(emitted[3], nso_asm.ADDR(0, 22, 8))
        self.assertEqual(emitted[4], 0x52800621)

        # Fail-closed cases.
        for label, bad_mod in (
            ('missing_clear_str', build(drop_clear_str=True)[0]),
            ('clear_already_has_barrier', build(clear_has_barrier=True)[0]),
            ('existing_mid_barrier', build(add_mid_barrier=True)[0]),
            ('mismatched_fill_vt', build(bad_fill_vt=True)[0]),
        ):
            with self.subTest(label=label):
                with self.assertRaises(MatchError):
                    locate(bad_mod)

    def test_idtech_offline_blas_locator(self):
        import struct
        from capstone import CS_ARCH_ARM64, CS_MODE_ARM, Cs
        import engine_patches
        import nso_asm
        from nso_match import MatchError

        rule, = [
            r for r in engine_patches.MATCH_CUTS['main']
            if r.get('locate') is engine_patches._locate_idtech_offline_blas
        ]
        locate = rule['locate']
        str_va = 0x3040
        cvar_va = 0x4020
        prev_cvar_va = 0x4080
        init_callee = 0x100
        init_fn = 0x200
        reader_fn = 0x400
        second_fn = 0x500

        def ldr64(rt, rn, off):
            return 0xf9400000 | ((off // 8) << 10) | (rn << 5) | rt

        def ldr32(rt, rn, off):
            return 0xb9400000 | ((off // 4) << 10) | (rn << 5) | rt

        def cbz_w(rt, disp_words):
            return 0x34000000 | ((disp_words & 0x7ffff) << 5) | rt

        def cbz_x(rt, disp_words):
            return 0xb4000000 | ((disp_words & 0x7ffff) << 5) | rt

        def mov_x(rd, rm):
            return 0xaa0003e0 | (rm << 16) | rd

        def mov_w(rd, rm):
            return 0x2a0003e0 | (rm << 16) | rd

        def build(init_words, reader_words, *, extra_fns=()):
            cw = [
                (init_callee, [0xd65f03c0]),
                (init_fn, init_words),
                (reader_fn, reader_words),
                *extra_fns,
            ]
            funcs = {addr: addr + len(ws) * 4 for addr, ws in cw}
            mod = _synth_module(
                funcs=funcs,
                code_writes=cw,
                ro_writes=[(str_va, b'r_accelerationStructureEnableOfflineKiwi\x00')],
                text_end=0x2000,
                img_size=0x6000,
            )
            mod.md = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
            mod.md.detail = True
            return mod

        def canonical_init():
            return [
                _adrp_enc(0, init_fn, cvar_va),
                _add_imm_enc(0, 0, cvar_va & 0xfff),
                _adrp_enc(1, init_fn + 8, str_va),
                _add_imm_enc(1, 1, str_va & 0xfff),
                nso_asm.BL(init_fn + 16, init_callee),
                0xd65f03c0,
            ]

        def canonical_reader(reg=2, base=reader_fn, gap1=(), gap2=()):
            ws = [_adrp_enc(reg, base, cvar_va), *gap1]
            ws.append(ldr64(reg, reg, cvar_va & 0xfff))
            ws.extend(gap2)
            val_off = len(ws) * 4
            ws.extend([ldr32(reg, reg, 8), cbz_w(reg, 1), 0xd65f03c0])
            return ws, val_off

        # Positive 1: canonical x0-before-x1, x1-before-x0, interleaved adrp/add, and adjacent previous CVar init across bl.
        inits_ok = {
            'x0_before_x1': canonical_init(),
            'x1_before_x0': [
                _adrp_enc(8, init_fn, str_va),
                _add_imm_enc(1, 8, str_va & 0xfff),
                _adrp_enc(8, init_fn + 8, cvar_va),
                _add_imm_enc(0, 8, cvar_va & 0xfff),
                nso_asm.BL(init_fn + 16, init_callee),
                0xd65f03c0,
            ],
            'interleaved': [
                _adrp_enc(8, init_fn, cvar_va),
                _adrp_enc(1, init_fn + 4, str_va),
                _add_imm_enc(1, 1, str_va & 0xfff),
                _add_imm_enc(0, 8, cvar_va & 0xfff),
                nso_asm.BL(init_fn + 16, init_callee),
                0xd65f03c0,
            ],
            'adjacent_prev_cvar_across_bl': [
                _adrp_enc(0, init_fn, prev_cvar_va),
                _add_imm_enc(0, 0, prev_cvar_va & 0xfff),
                nso_asm.BL(init_fn + 8, init_callee),
                _adrp_enc(1, init_fn + 12, str_va),
                _add_imm_enc(1, 1, str_va & 0xfff),
                _adrp_enc(0, init_fn + 20, cvar_va),
                _add_imm_enc(0, 0, cvar_va & 0xfff),
                nso_asm.BL(init_fn + 28, init_callee),
                0xd65f03c0,
            ],
        }
        r_ok, val_off = canonical_reader(
            reg=2,
            gap1=[mov_x(9, 10)],
            gap2=[mov_x(11, 12), cbz_x(2, 3)],
        )
        for label, init_ws in inits_ok.items():
            with self.subTest(pos=label):
                mod = build(init_ws, r_ok)
                cuts = mod.match_patch(rule)
                self.assertEqual(len(cuts), 1)
                self.assertEqual(cuts[0][0], reader_fn + val_off)
                self.assertEqual(cuts[0][1], struct.pack('<I', ldr32(2, 2, 8)).hex())
                self.assertEqual(cuts[0][2], struct.pack('<I', 0x52800002).hex())

        # Positive 2: a valid reader and a clobbered unrelated load in the same binary -> only the valid reader is patched.
        bad_reader, _ = canonical_reader(reg=2, base=second_fn, gap2=[mov_x(2, 3)])
        mod_mixed = build(canonical_init(), r_ok, extra_fns=[(second_fn, bad_reader)])
        cuts_mixed = mod_mixed.match_patch(rule)
        self.assertEqual([c[0] for c in cuts_mixed], [reader_fn + val_off])

        # Fail-closed Search 2 cases: broken register provenance, control flow, interior branch targets, or xzr/sp.
        reader_bad_cases = {
            'mov_x2_x3_before_ldr32': canonical_reader(reg=2, gap2=[mov_x(2, 3)])[0],
            'mov_w2_w3_before_ldr32': canonical_reader(reg=2, gap2=[mov_w(2, 3)])[0],
            'mov_x2_x3_before_ldr64': canonical_reader(reg=2, gap1=[mov_x(2, 3)])[0],
            'post_index_writeback_before_ldr32': canonical_reader(reg=2, gap2=[0xf8408443])[0],  # ldr x3, [x2], #8
            'bl_before_ldr64_callee_saved': canonical_reader(reg=19, gap1=[nso_asm.BL(reader_fn + 4, init_callee)])[0],
            'bl_before_ldr32_callee_saved': canonical_reader(reg=19, gap2=[nso_asm.BL(reader_fn + 8, init_callee)])[0],
            'uncond_b_before_ldr32': canonical_reader(reg=2, gap2=[_branch_enc(0x14000000, reader_fn + 8, reader_fn + 24)])[0],
            'ret_before_ldr32': canonical_reader(reg=2, gap2=[0xd65f03c0])[0],
            'xzr_sp_reg31': canonical_reader(reg=31)[0],
            'branch_target_at_ldr64': [
                cbz_w(0, 2),  # jumps to ldr64 at +8
                _adrp_enc(2, reader_fn + 4, cvar_va),
                ldr64(2, 2, cvar_va & 0xfff),
                ldr32(2, 2, 8),
                cbz_w(2, 1),
                0xd65f03c0,
            ],
            'branch_target_at_ldr32': [
                cbz_w(0, 3),  # jumps to ldr32 at +12
                _adrp_enc(2, reader_fn + 4, cvar_va),
                ldr64(2, 2, cvar_va & 0xfff),
                ldr32(2, 2, 8),
                cbz_w(2, 1),
                0xd65f03c0,
            ],
        }
        for label, bad_reader_ws in reader_bad_cases.items():
            with self.subTest(bad_reader=label):
                with self.assertRaises(MatchError):
                    locate(build(canonical_init(), bad_reader_ws))

        # Fail-closed Search 1 cases: broken provenance, cross-call bleed, clobbered x0/x1, interior target, or xzr/sp.
        init_bad_cases = {
            'mov_clobbers_r0_before_add_x0': [
                _adrp_enc(8, init_fn, cvar_va),
                mov_x(8, 3),
                _add_imm_enc(0, 8, cvar_va & 0xfff),
                _adrp_enc(1, init_fn + 12, str_va),
                _add_imm_enc(1, 1, str_va & 0xfff),
                nso_asm.BL(init_fn + 20, init_callee),
                0xd65f03c0,
            ],
            'bl_between_x0_and_x1': [
                _adrp_enc(0, init_fn, prev_cvar_va),
                _add_imm_enc(0, 0, prev_cvar_va & 0xfff),
                nso_asm.BL(init_fn + 8, init_callee),
                _adrp_enc(1, init_fn + 12, str_va),
                _add_imm_enc(1, 1, str_va & 0xfff),
                nso_asm.BL(init_fn + 20, init_callee),
                0xd65f03c0,
            ],
            'x0_clobbered_by_str_adrp': [
                _adrp_enc(0, init_fn, cvar_va),
                _add_imm_enc(0, 0, cvar_va & 0xfff),
                _adrp_enc(0, init_fn + 8, str_va),
                _add_imm_enc(1, 0, str_va & 0xfff),
                nso_asm.BL(init_fn + 16, init_callee),
                0xd65f03c0,
            ],
            'r0_xzr_sp': [
                _adrp_enc(31, init_fn, cvar_va),
                _add_imm_enc(0, 31, cvar_va & 0xfff),
                _adrp_enc(1, init_fn + 8, str_va),
                _add_imm_enc(1, 1, str_va & 0xfff),
                nso_asm.BL(init_fn + 16, init_callee),
                0xd65f03c0,
            ],
            'r_str_xzr_sp': [
                _adrp_enc(0, init_fn, cvar_va),
                _add_imm_enc(0, 0, cvar_va & 0xfff),
                _adrp_enc(31, init_fn + 8, str_va),
                _add_imm_enc(1, 31, str_va & 0xfff),
                nso_asm.BL(init_fn + 16, init_callee),
                0xd65f03c0,
            ],
            'branch_target_at_add_x0': [
                cbz_w(9, 2),  # jumps to add x0 at +8
                _adrp_enc(0, init_fn + 4, cvar_va),
                _add_imm_enc(0, 0, cvar_va & 0xfff),
                _adrp_enc(1, init_fn + 12, str_va),
                _add_imm_enc(1, 1, str_va & 0xfff),
                nso_asm.BL(init_fn + 20, init_callee),
                0xd65f03c0,
            ],
        }
        for label, bad_init_ws in init_bad_cases.items():
            with self.subTest(bad_init=label):
                with self.assertRaises(MatchError):
                    locate(build(bad_init_ws, r_ok))

    def test_unity_fmod_output_stream_double_start_locator(self):
        import engine_patches
        import nso_asm
        from nso_match import MatchError

        rules = [
            r for r in engine_patches.MATCH_CUTS['main']
            if r.get('locate') is engine_patches._locate_unity_fmod_output_stream_double_start
        ]
        self.assertEqual(len(rules), 1)
        rule = rules[0]
        locate = rule['locate']

        open_sym = '_ZN2nn5audio16OpenOutputStreamEPNS0_16OutputStreamTypeEPvmRKNS0_15AudioDeviceNameERKNS0_12StreamFormatEi'
        state_sym = '_ZN2nn5audio20GetOutputStreamStateEPKNS0_16OutputStreamTypeE'
        start_sym = '_ZN2nn5audio17StartOutputStreamEPNS0_16OutputStreamTypeE'

        open_plt, state_plt, start_plt = 0x100, 0x120, 0x140
        poll_fn, other_fn = 0x300, 0x340
        cb_fn, init_fn, init2_fn = 0x400, 0x500, 0x600
        mov_w0_wzr = 0x2a1f03e0
        cmp_w0_1 = 0x7100041f
        bne_12 = 0x54000061
        ret = 0xd65f03c0

        def build(*, init_ws=None, cb_ws=None, extra_init_ws=None, drop_import=None,
                  init_poll=poll_fn, cb_poll=poll_fn, cb_tail=True, reg_setup_stream=None,
                  reg_setup_poll=None, init_ret_zero=True, ext_branch_to_interior=False):
            if reg_setup_stream is None:
                reg_setup_stream = nso_asm.MOVX(0, 21)
            if reg_setup_poll is None:
                reg_setup_poll = nso_asm.MOVX(0, 19)
            if init_ws is None:
                # 0x00: optional external branch into interior (+0x18) or nop
                # 0x04: bl OpenOutputStream
                # 0x08: bl GetOutputStreamState  (cut start, +0x08)
                # 0x0c: cmp w0, #1
                # 0x10: b.ne +0xc
                # 0x14: mov x0, x21
                # 0x18: bl StartOutputStream
                # 0x1c: mov x0, x19
                # 0x20: bl poll_fn
                # 0x24: mov w0, wzr
                # 0x28: ret
                head = nso_asm.BEQ(init_fn, init_fn + 0x18) if ext_branch_to_interior else nso_asm.NOP
                init_ws = [
                    head,
                    nso_asm.BL(init_fn + 0x04, open_plt),
                    nso_asm.BL(init_fn + 0x08, state_plt),
                    cmp_w0_1,
                    bne_12,
                    reg_setup_stream,
                    nso_asm.BL(init_fn + 0x18, start_plt),
                    reg_setup_poll,
                    nso_asm.BL(init_fn + 0x20, init_poll),
                    mov_w0_wzr if init_ret_zero else nso_asm.NOP,
                    ret,
                ]
            if cb_ws is None:
                cb_branch = (nso_asm.B if cb_tail else nso_asm.BL)(cb_fn + 0x20, cb_poll)
                cb_ws = [
                    nso_asm.BL(cb_fn + 0x00, state_plt),
                    cmp_w0_1,
                    bne_12,
                    nso_asm.MOVX(0, 20),
                    nso_asm.BL(cb_fn + 0x10, start_plt),
                    nso_asm.MOVX(0, 19),
                    nso_asm.NOP,
                    nso_asm.NOP,
                    cb_branch,
                    ret,
                ]
            funcs = {
                poll_fn: poll_fn + 8,
                other_fn: other_fn + 8,
                cb_fn: cb_fn + 4 * len(cb_ws),
                init_fn: init_fn + 4 * len(init_ws),
            }
            code_writes = [
                (poll_fn, [nso_asm.NOP, ret]),
                (other_fn, [nso_asm.NOP, ret]),
                (cb_fn, cb_ws),
                (init_fn, init_ws),
            ]
            if extra_init_ws is not None:
                funcs[init2_fn] = init2_fn + 4 * len(extra_init_ws)
                code_writes.append((init2_fn, extra_init_ws))
            imps = [(open_plt, open_sym), (state_plt, state_sym), (start_plt, start_sym)]
            if drop_import is not None:
                imps = [p for p in imps if p[1] != drop_import]
            return _synth_module(funcs=funcs, code_writes=code_writes, imports=imps)

        # Canonical Unity 6000.0 layout matches and cuts the 7 premature start instructions (5 + 2).
        mod = build()
        start, cuts = locate(mod)
        self.assertEqual(start, init_fn)
        self.assertEqual(len(cuts), 2)
        self.assertEqual((cuts[0][0], len(bytes.fromhex(cuts[0][1])), cuts[0][2]), (0x08, 20, '1f2003d5' * 5))
        self.assertEqual((cuts[1][0], len(bytes.fromhex(cuts[1][1])), cuts[1][2]), (0x1c, 8, '1f2003d5' * 2))
        matched = mod.match(rule)
        self.assertEqual([(o, n) for o, _, n, _ in matched], [
            (init_fn + 0x08, '1f2003d5' * 5),
            (init_fn + 0x1c, '1f2003d5' * 2),
        ])

        # Register / addressing variation (`add x0, x19, #0x38`, non-tail `bl` in startCallback).
        mod_var = build(
            reg_setup_stream=_add_imm_enc(0, 22, 0x3b8),
            reg_setup_poll=nso_asm.MOVX(0, 20),
            cb_tail=False,
        )
        start_v, cuts_v = locate(mod_var)
        self.assertEqual(start_v, init_fn)
        self.assertEqual([(c[0], c[2]) for c in cuts_v], [(0x08, '1f2003d5' * 5), (0x1c, '1f2003d5' * 2)])

        # Fail-closed cases: Unity 6000.3 fixed build (no StartOutputStream in init), mismatched target,
        # missing mov w0, wzr, external branch into cut interior, missing import, or duplicate init match.
        fixed_init = [nso_asm.NOP, nso_asm.BL(init_fn + 0x04, open_plt), mov_w0_wzr, ret]
        dup_init = [
            nso_asm.NOP,
            nso_asm.BL(init2_fn + 0x04, open_plt),
            nso_asm.BL(init2_fn + 0x08, state_plt),
            cmp_w0_1,
            bne_12,
            nso_asm.MOVX(0, 21),
            nso_asm.BL(init2_fn + 0x18, start_plt),
            nso_asm.MOVX(0, 19),
            nso_asm.BL(init2_fn + 0x20, poll_fn),
            mov_w0_wzr,
            ret,
        ]
        bad_cases = {
            'unity_6000_3_fixed': build(init_ws=fixed_init),
            'different_poll_target': build(cb_poll=other_fn),
            'missing_mov_w0_wzr': build(init_ret_zero=False),
            'external_branch_into_interior': build(ext_branch_to_interior=True),
            'missing_open_import': build(drop_import=open_sym),
            'duplicate_init_match': build(extra_init_ws=dup_init),
        }
        for label, bad_mod in bad_cases.items():
            with self.subTest(bad=label):
                with self.assertRaises(MatchError):
                    locate(bad_mod)


if __name__ == '__main__':
    unittest.main()
