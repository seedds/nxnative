"""Exercise the emitted id Tech present-interval guard without game files."""

import struct
import sys
from typing import Any
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import nso_asm
from engine_patches import (
    _locate_idtech_adaptive_present,
    _locate_idtech_immediate_tick_scale,
    idtech_adaptive_present,
    idtech_immediate_tick_scale,
)
from nso_match import MatchError

try:
    import unicorn as uc  # pyright: ignore[reportMissingImports]
    from unicorn import arm64_const as arm  # pyright: ignore[reportMissingImports]
except ImportError:
    uc = arm = None


@unittest.skipIf(uc is None, 'optional ARM64 execution dependency: unicorn')
class IdTechPresent(unittest.TestCase):
    def test_only_adaptive_live_play_uses_one_refresh(self):
        assert uc is not None and arm is not None
        emulator = uc.Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)
        base, code, clock, getter = 0x10000, 0x12000, 0x13000, 0x14000
        emulator.mem_map(base, 0x9000)
        got = {0x11c: 0x15018, 0x130: 0x15028, 0x140: 0x15038, 0x160: 0x15048}
        fixed_tick, adaptive, session, timing, vtable = 0x16000, 0x16100, 0x16200, 0x16300, 0x16400
        session_ptr, timing_ptr = 0x16500, 0x16508
        for slot, value in zip(got.values(), (fixed_tick, adaptive, session_ptr, timing_ptr), strict=True):
            emulator.mem_write(slot, struct.pack('<Q', value))
        emulator.mem_write(timing_ptr, struct.pack('<Q', timing))
        emulator.mem_write(session, struct.pack('<Q', vtable))

        body = []
        ctx = SimpleNamespace(
            base=base, others={'clock': clock, 'session getter': getter}, found=20,
            address=lambda pc: got[pc - clock], here=lambda: code + 4 * len(body),
            site=lambda off, orig: None, emit=body.append,
            put=lambda off, words, why: emulator.mem_write(off, struct.pack('<I', *words)),
        )
        idtech_adaptive_present(ctx)
        emulator.mem_write(code, struct.pack(f'<{len(body)}I', *body))

        # The matched body sets flags with TST, then consumes the floor at CSEL.
        entry = base + 0xf0
        ret = entry + 0x14
        emulator.mem_write(entry, struct.pack('<I', 0x7200029f))
        emulator.mem_write(entry + 8, struct.pack('<3I', 0x1a9f1108, 0x6b09011f, 0x1a89c115))
        for label, request, floor, tick, adapt, phase, active, method, expected in (
            ('adaptive gameplay', 1, 1, 1, 1, 20, 1, getter, 1),
            ('fixed-rate cinematic', 1, 1, 1, 1, 20, 0, getter, 2),
            ('menu', 1, 1, 1, 1, 19, 1, getter, 2),
            ('no session', 1, 1, 1, 1, None, 1, getter, 2),
            ('unknown session implementation', 1, 1, 1, 1, 20, 1, getter + 4, 2),
            ('adaptive ticks disabled', 1, 1, 1, 0, 20, 1, getter, 2),
            ('multiple game ticks per frame', 1, 1, 0, 1, 20, 1, getter, 2),
            ('stock swap interval', 2, 1, 1, 1, 20, 1, getter, 2),
            ('longer requested interval', 3, 1, 1, 1, 20, 1, getter, 3),
            ('engine has no floor', 1, 0, 1, 1, 19, 0, getter, 1),
        ):
            with self.subTest(label=label):
                emulator.mem_write(fixed_tick + 0x30, struct.pack('<I', tick))
                emulator.mem_write(adaptive + 0x30, struct.pack('<I', adapt))
                emulator.mem_write(timing + 0x24, bytes([active]))
                emulator.mem_write(session_ptr, struct.pack('<Q', 0 if phase is None else session))
                emulator.mem_write(session + 0xf0, struct.pack('<I', phase or 0))
                emulator.mem_write(vtable + 0x60, struct.pack('<Q', method))
                emulator.reg_write(arm.UC_ARM64_REG_W9, request)
                emulator.reg_write(arm.UC_ARM64_REG_W20, floor)
                emulator.emu_start(entry, ret, count=50)
                self.assertEqual(emulator.reg_read(arm.UC_ARM64_REG_PC), ret)
                self.assertEqual(emulator.reg_read(arm.UC_ARM64_REG_W21), expected)

    def test_immediate_tick_scale_executes_at_unit_scale(self):
        assert uc is not None and arm is not None
        emulator = uc.Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)
        base, data = 0x10000, 0x12000
        emulator.mem_map(base, 0x4000)
        # Write 0.96f at data + 0xe3c so the unpatched load would scale dt_us by 0.96.
        emulator.mem_write(data + 0xe3c, struct.pack('<I', 0x3f75c290))
        load_word = 0xbd400101 | ((0xe3c // 4) << 10)  # ldr s1, [x8, #0xe3c]
        seq = [
            0x9e230100,                          # ucvtf s0, x8
            nso_asm.ADRP(8, base + 0x74, data),  # adrp  x8, data
            load_word,                           # ldr   s1, [x8, #0xe3c] (replaced at +0x78)
            0xf94052a8,                          # ldr   x8, [x21, #0xa0]
            0x9e230102,                          # ucvtf s2, x8
            0x1f010800,                          # fmadd s0, s0, s1, s2
            0x9e390018,                          # fcvtzu x24, s0
        ]
        emulator.mem_write(base + 0x70, struct.pack(f'<{len(seq)}I', *seq))

        seen_site = []
        ctx = SimpleNamespace(
            base=base,
            found=load_word.to_bytes(4, 'little').hex(),
            site=lambda off, orig: seen_site.append((off, orig)),
            put=lambda off, words, why: emulator.mem_write(off, struct.pack(f'<{len(words)}I', *words)),
        )
        idtech_immediate_tick_scale(ctx)
        self.assertEqual(seen_site, [(base + 0x78, load_word.to_bytes(4, 'little').hex())])

        state = data + 0x100
        emulator.mem_write(state + 0xa0, struct.pack('<Q', 250))  # residual_us = 250
        emulator.reg_write(arm.UC_ARM64_REG_X8, 16667)            # dt_us = 16667
        emulator.reg_write(arm.UC_ARM64_REG_X21, state)
        emulator.emu_start(base + 0x70, base + 0x70 + 4 * len(seq), count=20)
        self.assertEqual(emulator.reg_read(arm.UC_ARM64_REG_X24), 16667 + 250)


def _make_synthetic_image(img, text_end, functions):
    from capstone import CS_ARCH_ARM64, CS_MODE_ARM, Cs
    md = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
    md.detail = True
    data = bytes(img)
    return SimpleNamespace(
        image=data,
        text_end=text_end,
        functions=functions,
        md=md,
        text=memoryview(data[:text_end // 4 * 4]).cast('I'),
    )


def _emit_adrp_add(img, at, reg, target):
    struct.pack_into('<II', img, at, nso_asm.ADRP(reg, at, target), nso_asm.ADDI(reg, reg, target & 0xfff))


def _emit_adrp_ldr64(img, at, reg, target):
    struct.pack_into('<II', img, at, nso_asm.ADRP(reg, at, target), nso_asm.LDRX(reg, reg, (target & 0xfff) // 8))


class IdTechStructuralLocators(unittest.TestCase):
    def _build_idtech_module(
        self,
        *,
        r_floor=8,
        r_req=9,
        r_flag=20,
        r_out=21,
        cvar_val_off=0x30,
        timing_flag_off=0x24,
        vtable_off=0x60,
        state_off=0xf0,
        table_len=21,
        live_play_idx=20,
        s_reg=1,
        high_first_us=False,
        pad_pres=0,
        pad_tick=0,
        keep_x10_live=False,
        direct_bss_cvar=False,
        missing_getstate_str=False,
        dup_live_state=False,
        diverge_second_clock=False,
        missing_second_blr=False,
        no_scratch_dead=False,
        dup_presenter=False,
        wrong_096_bits=None,
        literal_in_text=False,
        drop_udiv=False,
        drop_fmadd=False,
        branch_to_ldr=False,
        dup_ticker=False,
    ):
        text_end = 0x5000
        img = bytearray(0x9000)
        # Data layout: strings at 0x5100+, state table at 0x6200, 0.96f literal at 0x6400 (or in text if requested).
        str_pos = 0x5100
        str_vas = {}
        for name in (
            b'r_swapInterval',
            b'com_fixedTic',
            b'com_adaptiveTick',
            b'com_adaptiveTickMaxHz',
            b'com_adaptiveTickImmediateMode',
            b'GetState: Unknown state in idSessionLocal',
        ):
            if name.startswith(b'GetState') and missing_getstate_str:
                continue
            img[str_pos] = 0
            str_vas[name] = str_pos + 1
            img[str_pos + 1:str_pos + 1 + len(name)] = name
            str_pos += len(name) + 2

        table_va = 0x6200
        states = [0] * table_len
        states[live_play_idx] = 6
        if dup_live_state:
            states[0] = 6
        struct.pack_into(f'<{table_len}I', img, table_va, *states)

        lit_va = 0x4f00 if literal_in_text else 0x6400
        struct.pack_into('<I', img, lit_va, 0x3f75c290 if wrong_096_bits is None else wrong_096_bits)

        got = {
            b'r_swapInterval': 0x7008,
            b'com_fixedTic': 0x7010,
            b'com_adaptiveTick': 0x7018,
            b'com_adaptiveTickMaxHz': 0x7020,
            b'com_adaptiveTickImmediateMode': 0x7028,
            b'session': 0x7030,
            b'timing': 0x7038,
            b'timing_alt': 0x7040,
        }
        functions = {}

        # 1. CVar static constructors function at 0x0400.
        ctor_start = 0x0400
        pc = ctor_start
        for cname in (
            b'r_swapInterval',
            b'com_fixedTic',
            b'com_adaptiveTick',
            b'com_adaptiveTickMaxHz',
            b'com_adaptiveTickImmediateMode',
        ):
            if direct_bss_cvar:
                _emit_adrp_add(img, pc, 22, got[cname])
            else:
                _emit_adrp_ldr64(img, pc, 22, got[cname])
            pc += 8
            _emit_adrp_add(img, pc, 1, str_vas[cname])
            pc += 8
            struct.pack_into('<II', img, pc, 0xaa1603e0, nso_asm.BL(pc + 4, 0x100))  # mov x0, x22; bl idCVar
            pc += 8
        struct.pack_into('<I', img, pc, 0xd65f03c0)
        functions[ctor_start] = pc + 4

        # 2. idSessionLocal::GetState at 0x0800.
        getter_start = 0x0800
        pc = getter_start
        r_idx, r_tbl = 8, 9
        struct.pack_into(
            '<III', img, pc,
            0xb9800000 | ((state_off // 4) << 10) | r_idx,  # ldrsw x8, [x0, #state_off]
            0x7100001f | (table_len << 10) | (r_idx << 5),  # cmp w8, #table_len
            0x540000a2,                                     # b.hs +20 (pc + 0x1c)
        )
        pc += 12
        _emit_adrp_add(img, pc, r_tbl, table_va)
        pc += 8
        struct.pack_into('<II', img, pc, 0xb8607800 | (r_idx << 16) | (r_tbl << 5), 0xd65f03c0)  # ldr w0, [x9, x8, lsl #2]; ret
        pc += 8
        if b'GetState: Unknown state in idSessionLocal' in str_vas:
            _emit_adrp_add(img, pc, 0, str_vas[b'GetState: Unknown state in idSessionLocal'])
        pc += 8
        struct.pack_into('<I', img, pc, 0xd65f03c0)
        functions[getter_start] = pc + 4

        # 3. Clock function(s) at 0x1000 (and optional second at 0x1400).
        def emit_clock(start, timing_got):
            p = start
            _emit_adrp_ldr64(img, p, 8, got[b'com_fixedTic'])
            p += 8
            struct.pack_into('<II', img, p, 0xb9400000 | ((cvar_val_off // 4) << 10) | (8 << 5) | 8, 0x34000208)
            p += 8
            _emit_adrp_ldr64(img, p, 22, got[b'com_adaptiveTick'])
            p += 8
            struct.pack_into('<II', img, p, 0xb9400000 | ((cvar_val_off // 4) << 10) | (22 << 5) | 8, 0x34000208)
            p += 8
            _emit_adrp_ldr64(img, p, 8, got[b'session'])
            p += 8
            struct.pack_into(
                '<IIIIII', img, p,
                0xf9400000 | (8 << 5),                                  # ldr x0, [x8]
                0xf9400008,                                             # ldr x8, [x0]
                0xf9400008 | ((vtable_off // 8) << 10) | (8 << 5),      # ldr x8, [x8, #vtable_off]
                0xd63f0100,                                             # blr x8
                0x7100181f,                                             # cmp w0, #6
                0x54000181,                                             # b.ne
            )
            p += 24
            _emit_adrp_ldr64(img, p, 24, timing_got)
            p += 8
            struct.pack_into(
                '<III', img, p,
                0xf9400000 | (24 << 5),                                 # ldr x0, [x24]
                0x39400008 | (timing_flag_off << 10),                   # ldrb w8, [x0, #timing_flag_off]
                0x34000108,                                             # cbz w8
            )
            p += 12
            _emit_adrp_ldr64(img, p, 8, got[b'com_adaptiveTickImmediateMode'])
            p += 8
            struct.pack_into('<I', img, p, 0xd65f03c0)
            functions[start] = p + 4

        emit_clock(0x1000, got[b'timing'])
        if diverge_second_clock:
            emit_clock(0x1400, got[b'timing_alt'])

        # 4. Presenter function(s) at 0x2000 (and optional duplicate at 0x2400).
        def emit_presenter(start):
            p = start
            for _ in range(pad_pres):
                struct.pack_into('<I', img, p, 0xd503201f)
                p += 4
            _emit_adrp_ldr64(img, p, r_req, got[b'r_swapInterval'])
            p += 8
            struct.pack_into('<I', img, p, 0xb9400000 | ((cvar_val_off // 4) << 10) | (r_req << 5) | r_req)
            p += 4
            struct.pack_into('<I', img, p, 0x7200001f | (r_flag << 5))  # tst wFlag, #1
            p += 4
            site_off = p - start
            struct.pack_into('<I', img, p, 0x321f03e0 | r_floor)        # mov wFloor, #2
            p += 4
            struct.pack_into('<I', img, p, 0x1a9f1000 | (r_floor << 5) | r_floor)  # csel wFloor, wFloor, wzr, ne
            p += 4
            struct.pack_into('<I', img, p, 0x6b00001f | (r_req << 16) | (r_floor << 5))  # cmp wFloor, wReq
            p += 4
            struct.pack_into('<I', img, p, 0x1a80c000 | (r_req << 16) | (r_floor << 5) | r_out)  # csel wOut, wFloor, wReq, gt
            p += 4
            if keep_x10_live:
                struct.pack_into('<I', img, p, 0xaa0a03e0)              # mov x0, x10 (reads x10 before blr!)
                p += 4
            if no_scratch_dead:
                for r in (10, 11, 12, 13, 14, 15, 16, 17, 8, 9):
                    if r not in (r_floor, r_req, r_flag):
                        struct.pack_into('<I', img, p, 0xaa0003e0 | (r << 16))
                        p += 4
            struct.pack_into(
                '<IIIIII', img, p,
                0xd63f0100,                                             # blr x8 (GetPresentInterval)
                0x6b00001f | (r_out << 16),                             # cmp w0, wOut
                0x54000080,                                             # b.eq +16
                0x2a0003e1 | (r_out << 16),                             # mov w1, wOut
                0xd503201f if missing_second_blr else 0xd63f0100,       # blr x8 (SetPresentInterval)
                0xd65f03c0,                                             # ret
            )
            functions[start] = p + 24
            return site_off

        pres_site_off = emit_presenter(0x2000)
        if dup_presenter:
            emit_presenter(0x2400)

        # 5. Immediate ticker function(s) at 0x3000 (and optional duplicate at 0x3400).
        def emit_ticker(start):
            p = start
            for _ in range(pad_tick):
                struct.pack_into('<I', img, p, 0xd503201f)
                p += 4
            _emit_adrp_ldr64(img, p, 22, got[b'com_adaptiveTickMaxHz'])
            p += 8
            if high_first_us:
                struct.pack_into('<II', img, p, 0x52a001e0 | 23, 0x72884800 | 23)  # mov w23, #0xf0000; movk w23, #0x4240
            else:
                struct.pack_into('<II', img, p, 0x52884800 | 23, 0x72a001e0 | 23)  # mov w23, #0x4240; movk w23, #0xf, lsl #16
            p += 8
            struct.pack_into('<I', img, p, 0xd503201f if drop_udiv else (0x9ac90809 | (23 << 5)))  # udiv x9, x23, x9
            p += 4
            if branch_to_ldr:
                struct.pack_into('<I', img, p, 0x14000003)              # b +12 -> lands directly on ldr sScale!
                p += 4
            struct.pack_into('<I', img, p, 0x9e230100)                  # ucvtf s0, x8
            p += 4
            page_reg = 9 if s_reg == 2 else 8
            struct.pack_into('<I', img, p, nso_asm.ADRP(page_reg, p, lit_va))
            p += 4
            tick_site_off = p - start
            ldr_word = 0xbd400000 | (((lit_va & 0xfff) // 4) << 10) | (page_reg << 5) | s_reg
            struct.pack_into('<I', img, p, ldr_word)                    # ldr sScale, [xPage, #lo]
            p += 4
            s_add = 1 if s_reg == 2 else 2
            struct.pack_into(
                '<III', img, p,
                0xd503201f if drop_fmadd else (0x1f000000 | (s_reg << 16) | (s_add << 10) | (0 << 5) | 0),  # fmadd s0, s0, sScale, sAdd
                0x9e390018,                                             # fcvtzu x24, s0
                0xd65f03c0,                                             # ret
            )
            functions[start] = p + 12
            return tick_site_off, ldr_word

        tick_site_off, tick_ldr = emit_ticker(0x3000)
        if dup_ticker:
            emit_ticker(0x3400)

        return _make_synthetic_image(img, text_end, functions), pres_site_off, tick_site_off, tick_ldr, got

    def test_present_locator_matches_canonical_and_reallocated_variants(self):
        for label, kw, want_scratch in (
            ('canonical', {}, (10, 11, 12)),
            ('shifted_reallocated_x10_live', {
                'r_floor': 14, 'r_req': 15, 'r_flag': 19, 'r_out': 22,
                'cvar_val_off': 0x38, 'timing_flag_off': 0x28, 'vtable_off': 0x50, 'state_off': 0x110,
                'live_play_idx': 17, 'pad_pres': 4, 'keep_x10_live': True,
            }, (11, 12, 13)),
        ):
            with self.subTest(variant=label):
                mod, pres_site_off, _, _, got = self._build_idtech_module(**kw)
                start, found, others = _locate_idtech_adaptive_present(mod)
                self.assertEqual(start, 0x2000)
                self.assertEqual(others, {'clock': 0x1000, 'session getter': 0x0800})
                self.assertEqual(found['site_off'], pres_site_off)
                self.assertEqual(found['scratch'], want_scratch)
                self.assertEqual(found['live_play'], kw.get('live_play_idx', 20))
                self.assertEqual(found['fixed_tic'], got[b'com_fixedTic'])
                self.assertEqual(found['adaptive_tick'], got[b'com_adaptiveTick'])
                self.assertEqual(found['session'], got[b'session'])
                self.assertEqual(found['timing'], got[b'timing'])

    def test_present_locator_fails_closed_on_broken_invariants(self):
        for label, kw in (
            ('missing_getstate_str', {'missing_getstate_str': True}),
            ('dup_live_state', {'dup_live_state': True}),
            ('direct_bss_cvar_eternal', {'direct_bss_cvar': True}),
            ('diverge_second_clock', {'diverge_second_clock': True}),
            ('missing_second_blr', {'missing_second_blr': True}),
            ('no_scratch_dead', {'no_scratch_dead': True}),
            ('dup_presenter', {'dup_presenter': True}),
        ):
            with self.subTest(broken=label):
                mod, _, _, _, _ = self._build_idtech_module(**kw)
                with self.assertRaises(MatchError):
                    _locate_idtech_adaptive_present(mod)

    def test_immediate_tick_locator_matches_canonical_and_reallocated_variants(self):
        for label, kw in (
            ('canonical_141', {}),
            ('reallocated_10_s2_high_first', {'s_reg': 2, 'high_first_us': True, 'pad_tick': 5}),
        ):
            with self.subTest(variant=label):
                mod, _, tick_site_off, tick_ldr, _ = self._build_idtech_module(**kw)
                start, found = _locate_idtech_immediate_tick_scale(mod)
                self.assertEqual(start, 0x3000)
                self.assertEqual(found['site_off'], tick_site_off)
                self.assertEqual(found['orig_word'], struct.pack('<I', tick_ldr).hex())
                self.assertEqual(found['s_reg'], kw.get('s_reg', 1))
                # Verify stub emits fmov s<s_reg>, #1.0 at the discovered site.
                emitted = {}
                ctx = SimpleNamespace(
                    base=start, found=found,
                    site=lambda off, orig, s=start, t_off=tick_site_off, f=found: self.assertEqual((off, orig), (s + t_off, f['orig_word'])),
                    put=lambda off, words, why, e=emitted: e.__setitem__(off, list(words)),
                )
                idtech_immediate_tick_scale(ctx)
                self.assertEqual(emitted[start + tick_site_off], [0x1e2e1000 | found['s_reg']])

    def test_immediate_tick_locator_fails_closed_on_broken_invariants(self):
        cases: tuple[tuple[str, dict[str, Any]], ...] = (
            ('wrong_literal_1_0', {'wrong_096_bits': 0x3f800000}),
            ('literal_in_text', {'literal_in_text': True}),
            ('direct_bss_cvar_eternal', {'direct_bss_cvar': True}),
            ('drop_udiv', {'drop_udiv': True}),
            ('drop_fmadd', {'drop_fmadd': True}),
            ('branch_to_ldr', {'branch_to_ldr': True}),
            ('dup_ticker', {'dup_ticker': True}),
        )
        for label, kw in cases:
            with self.subTest(broken=label):
                mod, _, _, _, _ = self._build_idtech_module(**kw)
                with self.assertRaises(MatchError):
                    _locate_idtech_immediate_tick_scale(mod)
