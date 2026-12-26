"""Exercise the two Ui2d passes with synthetic uniforms and the emitted ARM64 stubs."""
from importlib import import_module
from pathlib import Path
import runpy
import struct
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
profile = Path(__file__).resolve().parents[2] / 'games/01008CF01BAAC000/patches.py'


class LayoutTests(unittest.TestCase):
    state, info, pane = 0x4000000, 0x4001000, 0x4002000

    def setUp(self):
        try:
            uc = import_module('unicorn')
            self.arm = import_module('unicorn.arm64_const')
        except ModuleNotFoundError:
            self.skipTest('optional ARM64 execution dependency: unicorn')
        self.cpu = uc.Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)
        self.cpu.mem_map(self.state, 0x3000)
        self.cpu.mem_map(0x50000, 0x1000)
        self.cpu.mem_map(0x86000, 0x1000)
        code, words = 0x3000000, []

        def put(at, instructions, why):
            if at in (0x50b78, 0x868e0, 0x505a0, 0x50784):
                self.cpu.mem_write(at, struct.pack('<I', *instructions))

        ctx = SimpleNamespace(state=self.state, here=lambda: code + len(words) * 4,
                              emit=words.append, site=lambda *_: None, put=put)
        runpy.run_path(str(profile))['ultrawide'](ctx)
        self.cpu.mem_map(code, 0x1000)
        self.cpu.mem_write(code, struct.pack(f'<{len(words)}I', *words))

    def run_pane(self, width, height, rect, tex, scale, tail=0x505a0, site=0x50b78):
        cpu, arm = self.cpu, self.arm
        cpu.mem_write(self.state + 0x4c, struct.pack('<f', scale))
        matrix = struct.pack('<8f', 2 / width, 0, 0, 0, 0, 2 / height, 0, 0)
        cpu.mem_write(self.info + 16, matrix)
        cpu.mem_write(self.pane + 0x210, struct.pack('<4f', *rect))
        cpu.mem_write(self.pane + 0x1c0, struct.pack('<2f', 1 / tex[0], 1 / tex[1]))
        cpu.reg_write(arm.UC_ARM64_REG_X0, self.info)
        cpu.reg_write(arm.UC_ARM64_REG_X1, self.pane)
        cpu.reg_write(arm.UC_ARM64_REG_X2, self.info + 16)
        cpu.reg_write(arm.UC_ARM64_REG_Q0, int.from_bytes(matrix[:16], 'little'))
        cpu.reg_write(arm.UC_ARM64_REG_Q1, int.from_bytes(matrix[16:], 'little'))
        cpu.emu_start(site, site + 4, count=64)
        if site == 0x50b78:
            cpu.emu_start(tail, tail + 4, count=100)
            self.assertEqual(cpu.reg_read(arm.UC_ARM64_REG_X1), self.pane + 64)
        x, y = struct.unpack('<f16xf', cpu.mem_read(self.pane, 24))
        return x * width / 2, y * height / 2

    def test_quick_select_applies_the_correction_once(self):
        for scale in (1, 20 / 27, 32 / 43):
            for site in (0x50b78, 0x868e0):
                x, _ = self.run_pane(1920, -500, (134, 134, -67, 67), (134, 134), scale, site=site)
                for tail in (0x505a0, 0x50784):
                    row, y = self.run_pane(1920, 1080, (1920, 500, -960, 250), (1920, 500), scale, tail)
                    self.assertAlmostEqual(x * row, scale, places=6)
                    self.assertAlmostEqual(y, 1, places=6)

    def test_artwork_blur_grid_and_offscreen_layouts(self):
        scale = 20 / 27
        screen = (1920, 1080, -960, 540)
        for w, h, rect, tex, expected in (
            (1920, 1080, screen, (480, 270), (1, 1)),
            (1920, 1080, screen, (1920, 1080), (1, 1 / scale)),
            (1920, 1080, (1920, 173, -960, 0), (64, 178), (1, 1)),
            (1920, 1080, (720, 136, -480, 0), (240, 136), (1, 1)),
            (1920, 1080, (104, 104, -52, 52), (104, 104), (scale, 1)),
            (1920, 1080, (1920, 500, -960, 250), (256, 256), (scale, 1)),
            (300, -300, screen, (480, 270), (1, 1)),
            (1920, -1080, screen, (1920, 1080), (1, 1)),
        ):
            with self.subTest(width=w, height=h, rect=rect, tex=tex):
                x, y = self.run_pane(w, h, rect, tex, scale)
                self.assertAlmostEqual(x, expected[0], places=6)
                self.assertAlmostEqual(y, expected[1], places=6)
