"""Execute TotK's native-wide guest hooks without retail game files."""
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from runpy import run_path
import struct
import sys
from types import SimpleNamespace
import unittest

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
screen_wide = run_path(str(TOOLS.parent / 'games/0100F2C0115B6000/patches.py'))['screen_wide']


@unittest.skipUnless(find_spec('unicorn'), 'optional ARM64 execution dependency: unicorn')
class ScreenWide(unittest.TestCase):
    state, obj, stack, area = 0x4000000, 0x4001000, 0x4003000, 0x4004000
    dynamic_name, graphics_name = 0x4005000, 0x4005020

    @classmethod
    def setUpClass(cls):
        cls.uc = import_module('unicorn')
        cls.arm = import_module('unicorn.arm64_const')

    def setUp(self):
        self.u = self.uc.Uc(self.uc.UC_ARCH_ARM64, self.uc.UC_MODE_ARM)
        self.u.mem_map(self.state, 0x6000)
        self.u.mem_write(self.dynamic_name, b'DynamicTextureAllocatorMem\0')
        self.u.mem_write(self.graphics_name, b'Graphics\0')
        self.ends = {}
        pos = self.area

        def emit(word):
            nonlocal pos
            self.write(pos, 'I', word)
            pos += 4

        def site(at, original):
            data = bytes.fromhex(original)
            self.u.mem_map(at & ~0xfff, 0x1000)
            self.u.mem_write(at, data)
            self.ends[at] = at + len(data)

        def put(at, words, _why):
            self.write(at, f'{len(words)}I', *words)

        addresses = {0xd46e30: self.dynamic_name, 0x2b3f6b8: self.graphics_name}
        screen_wide(SimpleNamespace(state=self.state, here=lambda: pos, emit=emit, put=put, site=site,
                                    address=addresses.__getitem__, capabilities=set()))
        self.reg('SP', self.stack)
        self.reg('X16', 0xabcd)
        self.reg('X17', 0x1234)

    def write(self, at, fmt, *v):
        self.u.mem_write(at, struct.pack('<' + fmt, *v))

    def read(self, at, fmt):
        return struct.unpack('<' + fmt, self.u.mem_read(at, struct.calcsize(fmt)))

    def reg(self, name, val=None):
        reg = getattr(self.arm, 'UC_ARM64_REG_' + name)
        if val is None:
            return self.u.reg_read(reg)
        self.u.reg_write(reg, val)

    def put_float(self, name, value):
        self.reg(name, struct.unpack('<I', struct.pack('<f', value))[0])

    def get_float(self, name):
        return struct.unpack('<f', struct.pack('<I', self.reg(name)))[0]

    def wide(self, on):
        self.write(self.state + 0xa0, '3I3f', 2520 if on else 0, 3360, 1680, 1680, 2520, 21 / 16)
        self.write(self.state + 0x58, 'f', 21 / 9)

    def run_hook(self, at):
        end = self.ends[at]
        self.u.emu_start(at, end, count=120)
        self.assertEqual(self.reg('PC'), end)
        self.assertEqual(self.reg('SP'), self.stack)
        self.assertEqual((self.reg('X16'), self.reg('X17')), (0xabcd, 0x1234))

    def test_swapchain_and_active_canvas_keep_their_heights(self):
        self.reg('X19', self.obj)
        for wide in (False, True):
            self.wide(wide)
            self.run_hook(0xbdb578)
            self.assertEqual(self.reg('X8'), 2520 if wide else 1920)
            for w, h, widened in ((1920, 1080, 2520), (1280, 720, 1680)):
                self.write(self.obj + 0x10, 'II', w, h)
                self.reg('X3', (h << 32) | w)
                self.run_hook(0x3dcb28)
                self.assertEqual(self.read(self.obj + 0x10, 'II'), (widened if wide else w, h))
                self.assertEqual(self.read(self.obj + 0x508, 'II'), (widened if wide else w, h))
                self.assertEqual(self.reg('X4'), h)

    def test_camera_and_scene_widen_only_horizontally(self):
        for wide in (False, True):
            self.wide(wide)
            self.reg('W10', 900)
            self.reg('Q17', (1 << 127) + 42)
            self.run_hook(0x585e54)
            self.assertAlmostEqual(self.get_float('S0') * (21 / 16 if wide else 1), 900, places=4)
            self.assertEqual(self.reg('Q17'), (1 << 127) + 42)
            for authored, expected in ((16 / 9, 21 / 9 if wide else 16 / 9), (1, 1)):
                self.reg('X19', self.obj)
                self.write(self.obj + 0x140, 'f', authored)
                self.put_float('S1', .4375)   # spectator register; never change vertical perspective data
                self.reg('NZCV', 0x60000000)
                self.run_hook(0x628c74)
                self.assertAlmostEqual(self.get_float('S0'), expected, places=6)
                self.assertEqual(self.get_float('S1'), .4375)
                self.assertEqual(self.reg('NZCV'), 0x60000000)

    def test_only_graphics_and_its_target_heap_grow(self):
        self.reg('X20', self.obj)
        self.u.mem_write(self.graphics_name + 0x20, b'GraphicsDebug\0')
        for wide in (False, True):
            self.wide(wide)
            for off, expected in ((self.dynamic_name, 112), (self.graphics_name, 112), (self.graphics_name + 0x20, 0)):
                self.write(self.obj, 'Q', off)
                self.reg('X8', 113664)
                self.run_hook(0x92d94c)
                self.assertEqual(self.reg('X8'), (113664 << 10) + ((expected if wide else 0) << 20))

    def test_backdrops_fill_the_wide_layout_without_stretching_text(self):
        self.reg('X0', self.obj)
        for wide in (False, True):
            self.wide(wide)
            k = 21 / 16 if wide else 1
            cases = ((0, b'RootPane', (1920, 1080), 1 / k),
                     (1, b'T_HudLabel', (1920, 1080), 1), (1, b'P_Icon', (64, 64), 1),
                     (1, b'P_MapTexDungeon_00', (1920, 1080), 1),
                     (1, b'P_Fade_00', (1920, 1080), k), (1, b'C_Capture_00', (1920, 1080), k),
                     (1, b'S_Scissor_00', (1922, 1082), k))
            for parent, name, size, scale in cases:
                self.reg('X9', parent)
                self.u.mem_write(self.obj + 0xb0, name + b'\0')
                self.write(self.obj + 0x50, 'ff', *size)
                for name, value in (('S0', 8), ('S4', 1), ('S1', 2)):
                    self.put_float(name, value)
                self.run_hook(0x10d75d8)
                self.assertAlmostEqual(self.get_float('S4'), scale, places=6)
                self.assertAlmostEqual(self.get_float('S0'), 8 if parent else 8 / k, places=6)
                self.assertEqual(self.get_float('S1'), 2)
