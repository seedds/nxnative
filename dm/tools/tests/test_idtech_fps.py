"""Exercise the emitted id Tech present-interval guard without game files."""

import struct
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from engine_patches import idtech_adaptive_present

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
