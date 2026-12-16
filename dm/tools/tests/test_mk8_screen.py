"""Mario Kart's function-matched screen patch. All addresses and data here are synthetic."""
import importlib.util
from pathlib import Path
import struct
import sys
import types
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nso_asm import ADRP, BL, LDRX
from nso_match import MatchError

try:
    import unicorn as uc  # pyright: ignore[reportMissingImports] -- optional
    from unicorn import arm64_const as arm  # pyright: ignore[reportMissingImports]
except ImportError:
    uc = arm = None

spec = importlib.util.spec_from_file_location(
    'mk8_patches', Path(__file__).resolve().parents[2] / 'games/0100152000022000/patches.py')
assert spec is not None and spec.loader is not None
game = importlib.util.module_from_spec(spec)
spec.loader.exec_module(game)


class ScreenMatch(unittest.TestCase):
    def setUp(self):
        import capstone
        md = capstone.Cs(capstone.CS_ARCH_ARM64, capstone.CS_MODE_ARM)
        md.detail = True
        self.img = bytearray(0x6000)
        self.targets = {0xc: 0x400, 0x398: 0x800, 0x184: 0xc00, 0x550: 0x1000}
        module = types.SimpleNamespace(image=self.img, text_end=0x2000, md=md, locate=self.locate)
        self.fn = types.SimpleNamespace(module=module, start=0x1000, words=[0] * 153)
        self.fn.words[0xf0 // 4] = BL(0x10f0, 0x400)
        struct.pack_into('<II', self.img, 0x3000, 1280, 720)

    def locate(self, size, fingerprints):
        if size not in self.targets:
            raise MatchError('no unique match')
        return self.targets[size]

    def relocate(self, slot):
        struct.pack_into('<II', self.img, 0x10f4, ADRP(8, 0x10f4, slot), LDRX(8, 8, (slot & 4095) // 8))
        if slot < len(self.img):
            struct.pack_into('<Q', self.img, slot, 0x3000)

    def test_follow_relocated_load(self):
        for slot in (0x40a0, 0x5ff8):
            self.relocate(slot)
            self.assertEqual(game.find_screen(self.fn), (slot, {
                'output': 0x400, 'pane': 0x800, 'canvas': 0x1000, 'project': 0xc00,
            }))

    def test_reject_incomplete_match(self):
        for slot in (0x1800, 0x6000):
            self.relocate(slot)
            self.assertRaises(MatchError, game.find_screen, self.fn)
        self.relocate(0x4120)
        struct.pack_into('<I', self.img, 0x3000, 960)
        self.assertRaises(MatchError, game.find_screen, self.fn)
        struct.pack_into('<I', self.img, 0x3000, 1280)
        self.fn.words[0xf0 // 4] = BL(0x10f0, 0x500)
        self.assertRaises(MatchError, game.find_screen, self.fn)
        self.fn.words[0xf0 // 4] = BL(0x10f0, 0x400)
        for size in (0x398, 0x550, 0x184):
            target = self.targets.pop(size)
            self.assertRaises(MatchError, game.find_screen, self.fn)
            self.targets[size] = target


@unittest.skipIf(uc is None, 'optional ARM64 execution dependency: unicorn')
class ScreenSize(unittest.TestCase):
    state, data, slot, resource = 0x15000, 0x16000, 0x17fd8, 0x18400

    def setUp(self):
        assert uc is not None and arm is not None
        self.u = uc.Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)
        self.u.mem_map(0x10000, 0x10000)
        self.cursor = 0x13f80  # cross a page boundary inside the stub
        self.sites = []
        ctx = types.SimpleNamespace(
            base=0x10000, others={'output': 0x11000, 'pane': 0x12000, 'canvas': 0x17000, 'project': 0x13000},
            found=self.slot,
            here=lambda: self.cursor, emit=self.emit, state=self.state, capabilities=set(),
            site=lambda off, orig: self.sites.append(off), put=self.put)
        game.screen_shape(ctx)
        self.assertEqual(ctx.capabilities, {'SCREEN_WIDE'})
        self.assertEqual(len(self.sites), 5)
        self.u.reg_write(arm.UC_ARM64_REG_SP, 0x1f000)
        self.u.reg_write(arm.UC_ARM64_REG_X30, 0x13000)

    def emit(self, word):
        self.u.mem_write(self.cursor, struct.pack('<I', word))
        self.cursor += 4

    def put(self, off, words, why):
        self.u.mem_write(off, struct.pack('<I', *words))

    def test_sizes_and_native_fallback(self):
        assert arm is not None
        for width in (0, 1560, 1680, 1800):
            with self.subTest(width=width):
                output = width * 3 // 2
                self.u.mem_write(self.state + 0xa0, struct.pack('<III', output, width, 720))
                self.u.mem_write(self.data, struct.pack('<II', 1280, 720))
                self.u.mem_write(self.slot, struct.pack('<Q', self.data))
                self.u.reg_write(arm.UC_ARM64_REG_X0, 1920 | (1080 << 32))
                self.u.emu_start(0x11008, 0x13000, count=20)
                self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_X0), (output or 1920) | (1080 << 32))
                self.u.mem_write(0x1f020, struct.pack('<II', 1280, 720))
                self.u.reg_write(arm.UC_ARM64_REG_X16, 0x1234)
                self.u.reg_write(arm.UC_ARM64_REG_X17, 0x5678)
                self.u.emu_start(0x10124, 0x10128, count=25)
                self.assertEqual(self.u.mem_read(0x1f020, 8), struct.pack('<II', width or 1280, 720))
                self.assertEqual(struct.unpack('<Q', self.u.mem_read(self.slot, 8))[0],
                                 self.state + 0xa4 if width else self.data)
                self.assertEqual(self.u.mem_read(self.data, 8), struct.pack('<II', 1280, 720))
                pool = (88 << 20) * (width or 1280) // 1280
                self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_X8), (pool + 65535) & ~65535)
                self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_X16), 0x1234)
                self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_X17), 0x5678)
                self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_SP), 0x1f000)

    def test_framebuffer_capture_canvas(self):
        assert arm is not None
        # The lyt1 dimensions are the divisor for capture pixels and UVs.
        # Full-screen blur should read exactly one screen. Smaller layouts
        # and a disabled override must keep both dimensions as authored.
        for width in (0, 1560, 1568, 1680, 1800):
            self.u.mem_write(self.state + 0xa4, struct.pack('<I', width))
            for w, h in ((1280, 720), (1280, 360), (640, 720), (356, 52)):
                with self.subTest(width=width, canvas=(w, h)):
                    record = struct.pack('<4s8xff', b'lyt1', w, h)
                    self.u.mem_write(self.resource, record)
                    self.u.reg_write(arm.UC_ARM64_REG_X24, self.resource)
                    self.u.emu_start(0x1730c, 0x17310, count=20)
                    self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_PC), 0x17310)
                    self.assertEqual(self.u.mem_read(self.resource, len(record)), record)
                    bits = self.u.reg_read(arm.UC_ARM64_REG_W8)
                    canvas, = struct.unpack('<f', struct.pack('<I', bits))
                    if (w, h) == (1280, 720):
                        pane = width or 1280
                        output = pane * 3 // 2
                        self.assertEqual(pane * output / canvas, output)
                        self.assertEqual(pane / canvas, 1)
                    else:
                        self.assertEqual(canvas, w)

    def test_menu_and_cursor_share_one_projection(self):
        assert arm is not None
        self.u.reg_write(arm.UC_ARM64_REG_X19, self.data)
        self.u.reg_write(arm.UC_ARM64_REG_X1, 0x1f040)
        self.u.mem_write(self.data + 0x60, struct.pack('<Q', self.resource))
        for width in (0, 1560, 1568, 1680, 1800):
            self.u.mem_write(self.state + 0xa4, struct.pack('<I', width))
            # The menu starts at 16:9. The highlight is rendered independently
            # from the same button bounds and already has the target aspect.
            for x, y, adjust in ((1.35799515, 2.41421342, True), (0.75, 1, False),
                                 (720 / (width or 1280), 1, False)):
                with self.subTest(width=width, x=x):
                    view = struct.pack('<16f', x, 0, 0, 0, 0, y, 0, 0, 0, 0, -1, -1, 5, 6, 7, 8)
                    self.u.mem_write(0x1f040, view)
                    self.u.reg_write(arm.UC_ARM64_REG_X0, 0)
                    self.u.emu_start(0x1310c, 0x13110, count=40)
                    self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_X0), self.resource)
                    self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_X1), 0x1f040)
                    result = self.u.mem_read(0x1f040, 64)
                    if width and adjust:
                        self.assertEqual(result[4:], view[4:])
                        focal, = struct.unpack('<f', result[:4])
                        self.assertAlmostEqual(focal / y, 720 / width, places=6)
                    else:
                        self.assertEqual(result, view)

    def test_fade_capture(self):
        # The static capture before a white or black fade must span the same
        # width as the image displaying it. The live blur has its own sizing.
        def capture(width, *, size=(1280, 720), offset=(0, 0), key=b'CaptureOn\0', count=1, name_at=12):
            assert arm is not None
            self.u.mem_write(self.state + 0xa4, struct.pack('<I', width))
            self.u.mem_write(self.resource, struct.pack('<4s40xff', b'pan1', *offset))
            self.u.mem_write(self.data + 0x48, struct.pack('<4f', 1, 1, *size))
            # Put the last byte against the end of mapped memory so that an
            # overread of an absent or truncated name fails the test.
            block = struct.pack('<4sIHHI8x', b'usd1', 24 + len(key), count, 0, name_at) + key
            address = 0x20000 - len(block)
            self.u.mem_write(address, block)
            self.u.mem_write(self.data + 0xa8, struct.pack('<Q', address))
            self.u.reg_write(arm.UC_ARM64_REG_X19, self.data)
            self.u.reg_write(arm.UC_ARM64_REG_X21, self.resource)
            self.u.emu_start(0x122f4, 0x122f8, count=100)
            self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_PC), 0x122f8)
            self.assertEqual(self.u.mem_read(address, len(block)), block)
            return struct.unpack('<4f', self.u.mem_read(self.data + 0x48, 16))

        for width in (0, 1560, 1568, 1680, 1800):
            with self.subTest(width=width):
                self.assertEqual(capture(width), (1, 1, width or 1280, 720))
        for size in ((512, 608), (1280, 100), (640, 720)):
            self.assertEqual(capture(1568, size=size), (1, 1, *size))
        for offset in ((1, 0), (0, 1)):
            self.assertEqual(capture(1568, offset=offset), (1, 1, 1280, 720))
        for key in (b'DynamicCaptureOn\0', b'CaptureOnly\0', b'CaptureOn', b''):
            self.assertEqual(capture(1568, key=key), (1, 1, 1280, 720))
        self.assertEqual(capture(1568, count=0), (1, 1, 1280, 720))
        self.assertEqual(capture(1568, name_at=0xffffffff), (1, 1, 1280, 720))

    def test_layout(self):
        assert arm is not None
        for width in (0, 1560, 1680):
            self.u.mem_write(self.state + 0xa4, struct.pack('<I', width))
            f, w = (width or 1280) / 1280, width or 1280
            for name, kind, x, size, expected in (
                ('RootPane', 'pan1', 0, (1280, 720), (1, 1, 1280)),
                ('RootPane', 'pan1', 0, (1280, 360), (1, 1, 1280)),
                ('N_Monogram_00', 'pan1', 0, (30, 40), (f, f, 30)),
                ('P_TiteleBG_00', 'pic1', 0, (1280, 720), (1, 1, 1280)),
                ('P_FadeBG_00', 'pic1', 0, (1280, 720), (1, 1, w)),
                ('P_Blur_00', 'pic1', 0, (1280, 720), (1, 1, w)),
                ('P_Blur_00', 'pic1', 0, (914, 720), (1, 1, 914)),
                ('W_Blur_00', 'wnd1', 0, (980, 450), (1, 1, 980)),
                ('P_Black_00', 'pic1', 0, (1280, 720), (1, 1, w)),
                ('P_LoopBG_01', 'pic1', 0, (1280, 720), (1, 1, w)),
                ('P_DiskLoop_00', 'pic1', 0, (1380, 1380), (1, 1, 1380)),
                ('N_Window_00', 'pan1', 0, (144, 144), (1, 1, 144)),
                ('P_LoadBGPtn_01', 'pic1', -0.0, (1280, 266), (1, 1, w)),
                ('P_LoadChara_00', 'pic1', 0, (102, 68), (1, 1, 102)),
                ('P_Border_B', 'pic1', 0, (1280, 120), (f, 1, 1280)),
                ('P_Art', 'pic1', -100, (1280, 670), (1, 1, 1280)),
                ('T_Label', 'txt1', 0, (1280, 720), (1, 1, 1280)),
            ):
                with self.subTest(width=width, pane=name, size=size):
                    buf = bytearray(84)
                    struct.pack_into('<4s8x24s8xf', buf, 0, kind.encode(), name.encode(), x)
                    self.u.mem_write(self.resource, bytes(buf))
                    self.u.mem_write(self.data + 0x48, struct.pack('<4f', 1, 1, *size))
                    self.u.reg_write(arm.UC_ARM64_REG_X0, self.data)
                    self.u.reg_write(arm.UC_ARM64_REG_X19, self.data)
                    self.u.reg_write(arm.UC_ARM64_REG_X21, self.resource)
                    self.u.emu_start(0x122f4, 0x122f8, count=100)
                    self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_PC), 0x122f8)
                    self.assertEqual(self.u.reg_read(arm.UC_ARM64_REG_X0), self.data)
                    got = struct.unpack('<4f', self.u.mem_read(self.data + 0x48, 16))
                    for a, b in zip(got, (*expected, size[1])):
                        self.assertAlmostEqual(a, b)


if __name__ == '__main__':
    unittest.main()
