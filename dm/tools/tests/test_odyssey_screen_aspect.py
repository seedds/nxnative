"""Run Odyssey's screen geometry hooks in ARM64, without a game dump."""
import importlib.util
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    unicorn = importlib.import_module('unicorn')
except ImportError:
    unicorn = None

spec = importlib.util.spec_from_file_location('odyssey_patches', Path(__file__).resolve().parents[2] / 'games/0100000000010000/patches.py')
assert spec is not None and spec.loader is not None
patch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patch)


@unittest.skipIf(unicorn is None, 'optional ARM64 execution dependency: unicorn')
class OdysseyScreenAspect(unittest.TestCase):
    area, state, data = 0xa40000, 0xb00000, 0xb01000

    def setUp(self):
        assert unicorn is not None
        self.arm = importlib.import_module('unicorn.arm64_const')
        self.uc = unicorn.Uc(unicorn.UC_ARCH_ARM64, unicorn.UC_MODE_ARM)
        self.uc.mem_map(0x400000, 0x700000)
        self.uc.mem_map(self.state, 0x3000)
        self.cursor = self.area
        patch.screen_wide(SimpleNamespace(here=lambda: self.cursor, emit=self.emit, site=lambda *_: None,
                                          put=self.put, state=self.state, capabilities=set()))

    def emit(self, word):
        self.put(self.cursor, [word], '')
        self.cursor += 4

    def put(self, off, words, _why):
        self.uc.mem_write(off, struct.pack(f'<{len(words)}I', *words))

    def run_site(self, site, result, *, wide, regs=()):
        arm = self.arm
        self.uc.mem_write(self.state + 0xa0, struct.pack('<I', 2520 if wide else 0))
        self.uc.mem_write(self.state + 0xac, struct.pack('<f', 1680))
        flags, sp, x16, x17 = 0xa0000000, self.data + 0x800, 0xabcd01234567, 0x12341234feef
        kept = ((arm.UC_ARM64_REG_NZCV, flags), (arm.UC_ARM64_REG_SP, sp),
                (arm.UC_ARM64_REG_X16, x16), (arm.UC_ARM64_REG_X17, x17))
        for reg, value in (*kept, *regs):
            self.uc.reg_write(reg, value)
        self.uc.emu_start(site, site + 4, count=100)
        self.assertEqual(self.uc.reg_read(arm.UC_ARM64_REG_PC), site + 4)
        for reg, value in kept:
            self.assertEqual(self.uc.reg_read(reg), value)
        return self.uc.reg_read(result)

    def test_docked_and_portable_keep_correct_width_at_each_consumer(self):
        arm = self.arm
        for site, reg, stock, wide in (
                (0x4bf2a4, arm.UC_ARM64_REG_X9, 1600, 2100), (0x4bf34c, arm.UC_ARM64_REG_X4, 1600, 2100),
                (0x4bf354, arm.UC_ARM64_REG_X6, 1280, 1680), (0x4e27bc, arm.UC_ARM64_REG_X3, 1600, 2100),
                (0x4e27d8, arm.UC_ARM64_REG_X3, 1280, 1680), (0x74f1f0, arm.UC_ARM64_REG_X0, 1280, 1680),
                (0x74f198, arm.UC_ARM64_REG_X0, 1280, 1680)):
            with self.subTest(site=hex(site)):
                self.assertEqual(self.run_site(site, reg, wide=False), stock)
                self.assertEqual(self.run_site(site, reg, wide=True), wide)

    def test_dynamic_limit_and_tiled_allocation(self):
        arm = self.arm
        for stock, scaled in ((1280, 1680), (1600, 2100), (832, 1092)):
            self.uc.mem_write(self.data, struct.pack('<I', stock))
            for wide, expected in ((True, scaled), (False, stock)):
                self.assertEqual(self.run_site(0x5efc24, arm.UC_ARM64_REG_X9, wide=wide,
                                               regs=((arm.UC_ARM64_REG_X0, self.data),)), expected)
        for site, dst, src in ((0x789d74, arm.UC_ARM64_REG_X26, arm.UC_ARM64_REG_X8),
                               (0x78a6c8, arm.UC_ARM64_REG_X9, arm.UC_ARM64_REG_X9)):
            for wide, expected in ((True, 2104), (False, 1600)):
                self.assertEqual(self.run_site(site, dst, wide=wide, regs=((src, 200),)), expected)

    def test_widens_backdrop_but_not_joy_con_art_or_pane_with_similar_name(self):
        arm = self.arm
        for wide, name, width, expected in (
                (False, b'PicFade', 1280, 1280), (True, b'PicFade', 1280, 1680),
                (True, b'PicCaptureUse', 1280, 1680), (True, b'PicCapture', 1280, 1280),
                (True, b'PicFade2', 1280, 1280), (True, b'PicJoyCon', 1280, 1280),
                (True, b'PicFade', 400, 400)):
            with self.subTest(wide=wide, pane=name, width=width):
                self.uc.mem_write(self.data, struct.pack('<f', width))
                self.uc.mem_write(self.data + 0x100 + 0xb8, name.ljust(24, b'\0'))
                got = self.run_site(0x908bcc, arm.UC_ARM64_REG_W8, wide=wide,
                                    regs=((arm.UC_ARM64_REG_X19, self.data + 0x100), (arm.UC_ARM64_REG_X25, self.data)))
                self.assertEqual(struct.unpack('<f', struct.pack('<I', got))[0], expected)


if __name__ == '__main__':
    unittest.main()
