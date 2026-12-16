"""4K resource edits must refuse any other resource revision, even with matching old words."""
import importlib.util
import sys
import types
import hashlib
from pathlib import Path
import runpy
import struct
import tempfile
import unittest

tool = runpy.run_path(str(Path(__file__).resolve().parents[3] / 'scripts/ocarina_4k.py'))


class CanvasResources(unittest.TestCase):
    def test_checked_edits_preserve_other_bytes(self):
        data = struct.pack('<5I', 2560, 1, 1440, 2, 2560)
        digest = hashlib.sha256(data).hexdigest()
        changes = [(0, 2560, 3840), (8, 1440, 2160)]
        self.assertEqual(tool['canvas_4k'].edit(data, digest, changes), struct.pack('<5I', 3840, 1, 2160, 2, 2560))
        with self.assertRaisesRegex(ValueError, 'revision'):
            tool['canvas_4k'].edit(data + b'x', digest, changes)
        with self.assertRaisesRegex(ValueError, 'value'):
            tool['canvas_4k'].edit(data, digest, [(0, 1440, 2160)])

    def test_capacity_profiles_only_change_heap_budgets(self):
        profile = tool['PROFILE']
        self.assertEqual(profile['STOCK_WIDTH'], 2560)
        self.assertEqual(profile['SCENE_WIDTH'], 1920)
        self.assertEqual(profile['MAX_UPSCALE'], 3)
        self.assertEqual(len(profile['FILES']), 2)
        for width, extra, targets, graphics in profile['CAPACITIES']:
            source, _, edits = profile['FILES'][f"{width}/{profile['HEAP']}"]
            self.assertEqual(source, profile['HEAP'])
            self.assertEqual(edits, ((0xa54, 312320, targets), (0xaf8, 861184, graphics)))
            self.assertLessEqual(graphics - 861184, extra * 1024)
            self.assertGreaterEqual(graphics - 861184, targets - 312320)

    def test_wrong_build_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'ExeFS').mkdir()
            (root / 'ExeFS/main').write_bytes(b'NSO0' + bytes(76))
            with self.assertRaisesRegex(ValueError, 'v131072'):
                tool['build'](root, root / 'overlay', None)
            self.assertFalse((root / 'overlay').exists())


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    uc = importlib.import_module('unicorn')
    arm = importlib.import_module('unicorn.arm64_const')
except ImportError:
    uc = arm = None

spec = importlib.util.spec_from_file_location('ocarina_patches', Path(__file__).resolve().parents[2] / 'games/0400486024DEC000/patches.py')
assert spec and spec.loader
patch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patch)
FUNCTIONS = {'render scale': 0x110000, 'graphics init': 0x120000, 'scene app init': 0x130000}


@unittest.skipIf(uc is None, 'requires unicorn')
class Arm64Canvas(unittest.TestCase):
    base, area, state, frame = 0x4000000, 0x2000000, 0x9000000, 0xa000000
    def setUp(self):
        assert uc is not None and arm is not None
        self.arm = arm
        self.u = uc.Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)
        for a, n in ((self.base, 0x4000000), (self.state, 0x1000), (self.frame, 0x1000)):
            self.u.mem_map(a, n)
        self.cursor = self.area
        sites = (0x600000, FUNCTIONS['graphics init'] + 0x204, FUNCTIONS['scene app init'] + 0x168)
        ctx = types.SimpleNamespace(here=lambda: self.cursor, emit=self.emit, site=lambda off, orig: None, put=self.put, state=self.state - self.base,
                                    others=FUNCTIONS, capabilities=set(), found={'canvas': sites})
        patch.canvas_layout(ctx, sites[0])
        for site in sites[1:]:
            patch.canvas_capacity(ctx, site)
        patch.render_scale(ctx)

    def emit(self, w):
        self.u.mem_write(self.base + self.cursor, struct.pack('<I', w)); self.cursor += 4

    def put(self, off, words, why):
        self.u.mem_write(self.base + off, struct.pack('<' + 'I' * len(words), *words))


    def test_docked_canvas(self):
        # Execute both MOVK replacements after the game's MOV x8, #2560.
        for label, off in [('graphics init', 0x204), ('scene app init', 0x168)]:
            for canvas, want in [(0, (2560, 1440)), (3840 | 2160 << 32, (3840, 2160)), (5120 | 2880 << 32, (5120, 2880))]:
                with self.subTest(label=label, canvas=canvas):
                    self.u.mem_write(self.state + 0x2c0, struct.pack('<Q', canvas))
                    self.u.reg_write(self.arm.UC_ARM64_REG_X8, 2560)
                    pc = self.base + FUNCTIONS[label] + off
                    self.u.emu_start(pc, pc + 4, count=30)
                    self.assertEqual(self.u.reg_read(self.arm.UC_ARM64_REG_PC), pc + 4)
                    self.assertEqual(self.u.reg_read(self.arm.UC_ARM64_REG_X8), want[0] | want[1] << 32)

    def test_canvas_request_is_latched_and_consumed_once(self):
        u, a = self.u, self.arm
        def execute(site):
            pc = self.base + site
            u.emu_start(pc, pc + 4, count=45)
            self.assertEqual(u.reg_read(a.UC_ARM64_REG_PC), pc + 4)
        obj = self.frame
        u.reg_write(a.UC_ARM64_REG_SP, self.frame + 0x800)
        u.reg_write(a.UC_ARM64_REG_X20, obj)
        u.mem_write(self.state + 0x10, struct.pack('<f', 1.0))
        def update(w, changed):
            u.mem_write(self.state + 0x2c8, struct.pack('<II', w, w * 9 // 16))
            u.reg_write(a.UC_ARM64_REG_X0, obj)
            u.reg_write(a.UC_ARM64_REG_W9, 4)
            execute(0x60006c)
            self.assertEqual(int.from_bytes(u.mem_read(obj+8, 4), 'little'), 4 | (changed << 17))
        for w in (2560, 3840, 1920, 5120, 2560):
            update(w, 1)
            # A concurrent resize cannot change the size passed to this frame's setter.
            u.mem_write(self.state + 0x2c8, struct.pack('<II', 1280, 720))
            execute(0x60031c)
            self.assertEqual(struct.unpack('<II', u.mem_read(self.frame + 0x810, 8)), (w, w * 9 // 16))
            u.reg_write(a.UC_ARM64_REG_X0, 2 << 32)
            execute(FUNCTIONS['render scale'] + 0xce4)
            self.assertEqual(u.reg_read(a.UC_ARM64_REG_X8), 0)
            execute(FUNCTIONS['render scale'] + 0xd48)
            self.assertAlmostEqual(struct.unpack('<f', u.mem_read(obj + 0xe5c, 4))[0], 1920 / w)
            update(w, 0)
            u.reg_write(a.UC_ARM64_REG_X0, 2 << 32)
            execute(FUNCTIONS['render scale'] + 0xce4)
            self.assertEqual(u.reg_read(a.UC_ARM64_REG_X8), 2)
            u.mem_write(obj + 0xe5c, bytes(4))
            execute(FUNCTIONS['render scale'] + 0xce4)
            self.assertEqual(u.reg_read(a.UC_ARM64_REG_X8), 0)


if __name__ == '__main__':
    unittest.main()
