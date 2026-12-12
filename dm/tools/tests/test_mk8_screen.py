"""Execute Mario Kart's screen-size stubs without game files (optional Unicorn)."""
import importlib.util
from pathlib import Path
import struct
import sys
import types
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    import unicorn as uc  # pyright: ignore[reportMissingImports] -- optional execution dependency
    from unicorn.unicorn import Uc  # pyright: ignore[reportMissingImports] -- optional execution dependency
    from unicorn import arm64_const as arm  # pyright: ignore[reportMissingImports] -- optional execution dependency
except ImportError:
    uc = arm = Uc = None

spec = importlib.util.spec_from_file_location(
    'mk8_patches', Path(__file__).resolve().parents[2] / 'games/0100152000022000/patches.py')
assert spec is not None and spec.loader is not None
patch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patch)


@unittest.skipIf(uc is None, 'optional ARM64 execution dependency: unicorn')
class ScreenSize(unittest.TestCase):
    base, area, state, data = 0x4000000, 0x5000000, 0x5100000, 0x5200000

    def setUp(self):
        assert uc is not None and Uc is not None
        self.u = Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)
        for addr, size in ((self.base, 0xb00000), (self.area, 0x1000),
                           (self.state, 0x1000), (self.data, 0x1000),
                           (self.base + 0x1306000, 0x1000)):
            self.u.mem_map(addr, size)
        self.cursor = self.area - self.base
        patch.screen_shape(types.SimpleNamespace(
            here=lambda: self.cursor, emit=self.emit, site=lambda off, orig: None,
            put=self.put, state=self.state - self.base, capabilities=set()))
        self.u.mem_write(self.data, struct.pack('<II', 1280, 720))
        self.u.mem_write(self.base + 0x1306d40, struct.pack('<Q', self.data))

    def emit(self, word):
        self.u.mem_write(self.base + self.cursor, struct.pack('<I', word))
        self.cursor += 4

    def put(self, off, words, why):
        self.u.mem_write(self.base + off, struct.pack('<' + 'I' * len(words), *words))

    def test_dimensions_and_registers(self):
        assert arm is not None
        for output, layout in ((0, 0), (2520, 1680), (2628, 1752)):
            with self.subTest(output=output):
                self.u.mem_write(self.state + 0xa0, struct.pack('<II', output, layout))
                self.u.reg_write(arm.UC_ARM64_REG_X0, 1920 | (1080 << 32))
                self.u.reg_write(arm.UC_ARM64_REG_X30, self.base)
                self.u.reg_write(arm.UC_ARM64_REG_NZCV, 0xa0000000)
                self.u.emu_start(self.base + 0x87de08, self.base, count=20)
                self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_X0),
                                 (output or 1920) | (1080 << 32))
                self.u.reg_write(arm.UC_ARM64_REG_X8, self.data)
                self.u.emu_start(self.base + 0x3c733c, self.base + 0x3c7340, count=20)
                self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_W9), layout or 1280)
                self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_W8), 720)
                self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_NZCV), 0xa0000000)

    def test_shared_size_consumers(self):
        assert arm is not None
        for width in (0, 1680, 1752):
            self.u.mem_write(self.state + 0xa4, struct.pack('<II', width, 720))
            for site, reg in ((0x3c9c34, 21), (0x3e3c08, 8), (0x3e461c, 23),
                              (0x3e4b58, 9), (0x3f0e34, 10), (0x4e50dc, 9),
                              (0x522f04, 8), (0x5275c0, 8), (0x7e3728, 8)):
                with self.subTest(width=width, site=hex(site)):
                    rn = getattr(arm, f'UC_ARM64_REG_X{reg}')
                    self.u.reg_write(rn, self.base + 0x1306000)
                    self.u.reg_write(arm.UC_ARM64_REG_SP, self.data + 0x800)
                    self.u.reg_write(arm.UC_ARM64_REG_X16, 0x12345678)
                    self.u.reg_write(arm.UC_ARM64_REG_X17, 0xabcdef)
                    self.u.reg_write(arm.UC_ARM64_REG_NZCV, 0xa0000000)
                    self.u.emu_start(self.base + site, self.base + site + 4, count=20)
                    ptr = self.u.reg_read(rn)
                    self.assertEqual(struct.unpack('<II', self.u.mem_read(ptr, 8)),
                                     (width or 1280, 720))
                    self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_X16), 0x12345678)
                    self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_X17), 0xabcdef)
                    self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_SP), self.data + 0x800)
                    self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_NZCV), 0xa0000000)

    def test_render_pool_capacity(self):
        assert arm is not None
        for width in (0, 1280, 1560, 1680, 1752, 1800):
            self.u.mem_write(self.state + 0xa4, struct.pack('<I', width))
            self.u.reg_write(arm.UC_ARM64_REG_SP, self.data + 0x800)
            self.u.reg_write(arm.UC_ARM64_REG_X16, 0x12345678)
            self.u.reg_write(arm.UC_ARM64_REG_X17, 0xabcdef)
            self.u.reg_write(arm.UC_ARM64_REG_NZCV, 0xa0000000)
            self.u.emu_start(self.base + 0x3c735c, self.base + 0x3c7360, count=30)
            expected = ((88 * 1024 * 1024 * (width or 1280) // 1280 + 65535)
                        // 65536 * 65536)
            self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_X8), expected)
            self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_X16), 0x12345678)
            self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_X17), 0xabcdef)
            self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_SP), self.data + 0x800)
            self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_NZCV), 0xa0000000)

    def test_ui_camera_bounds(self):
        assert arm is not None
        for width in (0, 1680, 1752):
            for site, reg, divisor, sign in ((0x3cebf4, 8, 2, -1),
                                             (0x3cebfc, 12, 4, -1),
                                             (0x3cec28, 9, 2, 1),
                                             (0x3cec38, 13, 4, 1)):
                with self.subTest(width=width, site=hex(site)):
                    self.u.mem_write(self.state + 0xa4, struct.pack('<I', width))
                    self.u.reg_write(arm.UC_ARM64_REG_SP, self.data + 0x800)
                    self.u.reg_write(arm.UC_ARM64_REG_X16, 0x12345678)
                    self.u.reg_write(arm.UC_ARM64_REG_X17, 0xabcdef)
                    self.u.reg_write(arm.UC_ARM64_REG_Q16, 0x123456789abcdef)
                    self.u.reg_write(arm.UC_ARM64_REG_NZCV, 0xa0000000)
                    self.u.emu_start(self.base + site, self.base + site + 4, count=30)
                    expected = sign * (width or 1280) / divisor
                    self.assertEqual(self.u.reg_read(getattr(arm, f'UC_ARM64_REG_W{reg}')),
                                     struct.unpack('<I', struct.pack('<f', expected))[0])
                    self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_X16), 0x12345678)
                    self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_X17), 0xabcdef)
                    self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_Q16), 0x123456789abcdef)
                    self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_SP), self.data + 0x800)
                    self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_NZCV), 0xa0000000)

    def test_decorative_background_cover(self):
        assert arm is not None
        resource = self.data + 0x200
        buf = bytearray(320)
        for off, tag, size in ((0, b'pan1', 84), (84, b'pas1', 8),
                               (92, b'pan1', 84), (176, b'pas1', 8),
                               (184, b'pan1', 84), (268, b'pas1', 8),
                               (276, b'pic1', 136)):
            struct.pack_into('<4sI', buf, off, tag, size)
        for off, name in ((104, b'N_All_00'), (196, b'N_Monogram_00'), (288, b'P_BlueBG_00')):
            buf[off:off + len(name)] = name
        for width in (0, 1560, 1680, 1800):
            for matched in (False, True):
                with self.subTest(width=width, matched=matched):
                    buf[288] = ord('P') if matched else ord('X')
                    self.u.mem_write(resource, bytes(buf))
                    self.u.mem_write(self.state + 0xa4, struct.pack('<I', width))
                    self.u.mem_write(self.data + 0xb8, b'RootPane'.ljust(24, b'\0'))
                    self.u.mem_write(self.data + 0x48, struct.pack('<ffff', 1, 1, 1280, 720))
                    self.u.reg_write(arm.UC_ARM64_REG_X19, self.data)
                    self.u.reg_write(arm.UC_ARM64_REG_X21, resource)
                    self.u.reg_write(arm.UC_ARM64_REG_SP, self.data + 0x800)
                    self.u.emu_start(self.base + 0x591f4c, self.base + 0x591f50, count=800)
                    sx, sy = struct.unpack('<ff', self.u.mem_read(self.data + 0x48, 8))
                    self.assertAlmostEqual(sx, width / 1280 if width and matched else 1)
                    self.assertEqual(sx, sy)

    def test_full_screen_backings(self):
        assert arm is not None
        names = ('P_BlueBG_00', 'P_TiteleBGBack_00', 'P_BG_00',
                 'P_FadeBG_00', 'P_BlackOutBG_00', 'P_TiteleBG_00',
                 'P_TiteleBG_01', 'RootPane', 'P_Single_Mario', 'P_BG_01')
        for wide in (0, 1680, 1752):
            for height in (720, 360):
                for index, name in enumerate(names):
                    with self.subTest(wide=wide, height=height, name=name):
                        self.u.mem_write(self.state + 0xa4, struct.pack('<I', wide))
                        self.u.mem_write(self.data + 0x50, struct.pack('<ff', 1280, height))
                        self.u.mem_write(self.data + 0xb8, name.encode().ljust(24, b'\0'))
                        self.u.reg_write(arm.UC_ARM64_REG_X19, self.data)
                        self.u.reg_write(arm.UC_ARM64_REG_X0, 0xabcdef)
                        self.u.reg_write(arm.UC_ARM64_REG_X1, 0x12345678)
                        self.u.reg_write(arm.UC_ARM64_REG_SP, self.data + 0x800)
                        self.u.emu_start(self.base + 0x591f4c, self.base + 0x591f50, count=400)
                        expected = wide if wide and height == 720 and index < 5 else 1280
                        self.assertEqual(struct.unpack('<ff', self.u.mem_read(self.data + 0x50, 8)),
                                         (expected, height))
                        self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_X0), 0xabcdef)
                        self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_X1), 0x12345678)
                        self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_SP), self.data + 0x800)


if __name__ == '__main__':
    unittest.main()
