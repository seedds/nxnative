"""RE Engine projection sites, exercised on synthetic cameras without a game image."""
from importlib import import_module
from pathlib import Path
import runpy
import struct
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
profile = runpy.run_path(str(Path(__file__).resolve().parents[2] / 'games/0400569027BF4000/patches.py'))


class CameraTests(unittest.TestCase):
    state, back = 0x11374000, 0x11380000

    def setUp(self):
        self.sites, self.code, self.areas = {}, {}, []
        self.pc = self.back

        def emit(word):
            self.code[self.pc] = word
            self.pc += 4

        def put(at, words, why):
            self.assertEqual(len(words), 1)
            self.code[at] = words[0]

        def site(at, original):
            self.sites[at] = struct.unpack('<I', bytes.fromhex(original))[0]

        self.ctx = SimpleNamespace(state=self.state, use_area=self.areas.append, here=lambda: self.pc,
                                   emit=emit, site=site, put=put)
        profile['STUBS'][profile['build']](self.ctx)

    def test_checked_sites_and_return_paths(self):
        self.assertEqual(profile['CAPABILITIES'], {profile['build']: ('ULTRAWIDE',)})
        self.assertEqual(self.ctx.ultrawide_width, 1920)
        self.assertEqual(self.areas, [0x9c0fab8, 0x9c0fc38, 0xab09808, 0xabc9ea0])
        self.assertEqual(self.areas, list(self.sites))

        def target(pc):
            word = self.code[pc]
            self.assertEqual(word >> 26, 5)
            return pc + 4 * (((word & 0x3ffffff) ^ 0x2000000) - 0x2000000)

        entries = [target(at) for at in self.areas]
        self.assertEqual(entries[0], self.back)
        for at, end in zip(self.areas, entries[1:] + [self.pc]):
            self.assertEqual(self.code[end - 8], self.sites[at])
            self.assertEqual(target(end - 4), at + 4)

    def test_perspective_only_and_original_fallback(self):
        try:
            uc = import_module('unicorn')
            arm = import_module('unicorn.arm64_const')
        except ModuleNotFoundError:
            self.skipTest('optional ARM64 execution dependency: unicorn')
        cpu = uc.Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)
        for page in {pc & ~4095 for pc in self.code} | {self.state, 0x4000, 0x5000, 0x6000}:
            cpu.mem_map(page, 4096)
        for pc, word in self.code.items():
            cpu.mem_write(pc, struct.pack('<I', word))
        cpu.reg_write(arm.UC_ARM64_REG_SP, 0x6000)   # original LDP and STP after the projection
        cpu.reg_write(arm.UC_ARM64_REG_X19, 0x4000)
        cpu.reg_write(arm.UC_ARM64_REG_X20, 0x5000)
        for at, dest in zip(self.areas, (None, 2, 5, None)):
            for mode in range(3 if at == 0x9c0fc38 else 1):
                for aspect in (16 / 9, 1, 4 / 3, 2.4):
                    for scale in (1, 20 / 27, 0, 0.5, 1.25):
                        cpu.mem_write(0x504c, struct.pack('<I', mode))
                        cpu.mem_write(self.state + 0x4c, struct.pack('<f', scale))
                        where = 0x4040 if at == 0xabc9ea0 else 0x4000
                        cpu.mem_write(where, struct.pack('<f', 1.125))
                        for reg in (8, 10, 2, 5):
                            value = aspect if reg in (8, 10) else 1.125
                            cpu.reg_write(arm.UC_ARM64_REG_S0 + reg, int.from_bytes(struct.pack('<f', value), 'little'))
                        cpu.emu_start(at, at + 4, count=32)
                        self.assertEqual(cpu.reg_read(arm.UC_ARM64_REG_PC), at + 4)
                        data = (cpu.reg_read(arm.UC_ARM64_REG_S0 + dest).to_bytes(4, 'little')
                                if dest else cpu.mem_read(where, 4))
                        expected = 1.125 * scale if mode == 0 and aspect == 16 / 9 and 0 < scale < 1 else 1.125
                        self.assertAlmostEqual(struct.unpack('<f', data)[0], expected, places=6)
