"""Exercise the emitted id Tech present-interval guard without game files."""

import struct
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import nso_asm
from engine_patches import (
    find_idtech_immediate_tick_scale,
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


class IdTechImmediateTickScaleMatcher(unittest.TestCase):
    def _build_fn(self, *, literal_off=0x2e3c, literal_bits=0x3f75c290, text_end=0x2000, load_word=None):
        img = bytearray(0x4000)
        start = 0x1000
        page = literal_off & ~0xfff
        lo = literal_off & 0xfff
        if load_word is None:
            load_word = 0xbd400101 | ((lo // 4) << 10)  # ldr s1, [x8, #lo]
        struct.pack_into('<II', img, start + 0x74, nso_asm.ADRP(8, start + 0x74, page), load_word)
        struct.pack_into('<I', img, literal_off, literal_bits)
        module = SimpleNamespace(image=img, text_end=text_end)
        return SimpleNamespace(module=module, start=start), load_word

    def test_matches_096_literal_at_any_data_offset(self):
        for off in (0x2e3c, 0x3004):
            fn, load_word = self._build_fn(literal_off=off)
            self.assertEqual(find_idtech_immediate_tick_scale(fn), load_word.to_bytes(4, 'little').hex())

    def test_rejects_wrong_literal_segment_or_instruction(self):
        fn_wrong_val, _ = self._build_fn(literal_bits=0x3f800000)  # 1.0f instead of 0.96f
        with self.assertRaises(MatchError):
            find_idtech_immediate_tick_scale(fn_wrong_val)

        fn_in_text, _ = self._build_fn(literal_off=0x1800, text_end=0x2000)
        with self.assertRaises(MatchError):
            find_idtech_immediate_tick_scale(fn_in_text)

        fn_wrong_reg, _ = self._build_fn(load_word=0xbd400102)  # ldr s2, [x8, #0]
        with self.assertRaises(MatchError):
            find_idtech_immediate_tick_scale(fn_wrong_reg)
