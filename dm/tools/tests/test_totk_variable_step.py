"""Execute TotK's measured clock, secondary animation and integer fades without game files."""
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from runpy import run_path
import struct
import sys
import types
import unittest

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
variable_step = run_path(str(TOOLS.parent / 'games/0100F2C0115B6000/patches.py'))['_variable_step']


@unittest.skipUnless(find_spec('unicorn'), 'optional ARM64 execution dependency: unicorn')
class Timing(unittest.TestCase):
    read, state, area = 0x4010, 0x10000, 0x14000
    inline = (0x5000, 0x5100)
    calls, callee = (0x6000, 0x6100), 0x7000
    fades = (0x8000, 0x8100, 0x8200, 0x8300)
    obj, stack = 0x20000, 0x24000

    @classmethod
    def setUpClass(cls):
        cls.uc = import_module('unicorn')
        cls.arm = import_module('unicorn.arm64_const')

    def setUp(self):
        self.u = self.uc.Uc(self.uc.UC_ARCH_ARM64, self.uc.UC_MODE_ARM)
        self.u.mem_map(0x1000, 0x25000)
        pos = self.area
        def emit(w):
            nonlocal pos
            self.write(pos, 'I', w); pos += 4
        def put(at, words, why):
            self.u.mem_write(at, struct.pack(f'<{len(words)}I', *words))
        ctx = types.SimpleNamespace(base=self.read-0x34, state=self.state, here=lambda: pos, emit=emit,
                                    put=put, site=lambda at, original: None, capabilities=set())
        sites = (*self.inline, *self.calls, self.callee, *self.fades)
        variable_step(ctx, (0x34, 0x4c, 19), tuple(at - ctx.base for at in sites))
        self.assertEqual(ctx.capabilities, {'FRAME_STEP_VARIABLE'})
        self.registers()

    def registers(self):
        self.u.reg_write(self.arm.UC_ARM64_REG_SP, self.stack)
        self.u.reg_write(self.arm.UC_ARM64_REG_X19, self.obj)
        self.write(self.state, 'f', 60)

    def write(self, at, fmt, value): self.u.mem_write(at, struct.pack('<'+fmt, value))
    def value(self, at, fmt): return struct.unpack('<'+fmt, self.u.mem_read(at, struct.calcsize(fmt)))[0]
    def fp_put(self, reg, value): self.u.reg_write(reg, struct.unpack('<I', struct.pack('<f',value))[0])
    def fp(self, reg): return struct.unpack('<f', struct.pack('<I', self.u.reg_read(reg)))[0]

    def run_to(self, at, end):
        mark = self.u.hook_add(self.uc.UC_HOOK_CODE, lambda u, pc, size, d: u.emu_stop(), begin=end, end=end)
        try: self.u.emu_start(at, end, count=100)
        finally: self.u.hook_del(mark)
        self.assertEqual(self.u.reg_read(self.arm.UC_ARM64_REG_PC), end)
        self.assertEqual(self.u.reg_read(self.arm.UC_ARM64_REG_SP), self.stack)

    def frame(self, ratio, ticks, end=None):
        self.u.mem_write(self.state+0x300, struct.pack('<fI', ratio, ticks))
        self.write(self.state+0x20, 'I', 3)   # independent whole-mode sample
        self.run_to(self.read-16, self.read if end is None else end)

    def test_frame_and_fade_consume_coherent_samples(self):
        accesses = []
        def record(u, access, address, size, value, data):
            accesses.append((access, address-self.state, size))
        hook = self.u.hook_add(self.uc.UC_HOOK_MEM_READ | self.uc.UC_HOOK_MEM_WRITE, record,
                               begin=self.state+0x300, end=self.state+0x30f)
        self.frame(.75, 2)
        self.assertEqual(accesses, [(self.uc.UC_MEM_READ, 0x300, 8), (self.uc.UC_MEM_READ, 0x308, 4),
                                    (self.uc.UC_MEM_WRITE, 0x308, 8)])
        accesses.clear()
        self.fp_put(self.arm.UC_ARM64_REG_S0, .75*2.1)
        self.run_to(self.fades[0], self.fades[0]+4)
        self.assertEqual(accesses, [(self.uc.UC_MEM_READ, 0x308, 8)])
        self.u.hook_del(hook)

    def test_clock_latch_and_original_branches(self):
        expected = 0
        for flags in (0, 0x60000000):   # ordinary setter and the game's branch over it
            for ratio in (.5, 30/53, 30/44, 1, 1.5):
                self.u.reg_write(self.arm.UC_ARM64_REG_NZCV, flags)
                self.u.reg_write(self.arm.UC_ARM64_REG_X16, 123); self.u.reg_write(self.arm.UC_ARM64_REG_X17, 456)
                self.frame(ratio, 1)
                expected += ratio / 30
                self.assertAlmostEqual(self.value(self.obj+0x224, 'f'), 30/ratio, places=4)
                self.assertAlmostEqual(self.value(self.state+0x18, 'd'), expected, places=7)
                self.assertEqual(self.value(self.state+0x30, 'Q'), 0)
                self.assertEqual((self.u.reg_read(self.arm.UC_ARM64_REG_X16), self.u.reg_read(self.arm.UC_ARM64_REG_X17)), (123,456))
                self.assertEqual(self.u.reg_read(self.arm.UC_ARM64_REG_NZCV), flags)
            for target, movie, ratio in ((60, 0, 0), (60, 1, 0.75), (0, 0, 0.75)):
                self.write(self.state, 'f', target); self.write(self.state+4, 'I', movie)
                self.write(self.state+0x30c, 'f', 1); self.write(self.state+0x308, 'I', 5)
                self.frame(ratio, 2, self.read if flags else self.read-12)
                self.assertEqual(self.value(self.state+0x308, 'Q'), 0)
                self.assertEqual(self.u.reg_read(self.arm.UC_ARM64_REG_NZCV), flags)
            self.write(self.state, 'f', 60); self.write(self.state+4, 'I', 0)

    def test_actor_time_factors_and_ordinary_clock(self):
        for hz in (30, 44, 53, 60):
            for active in (False, True):
                self.write(self.state+0x30c, 'f', 30/hz if active else 0)
                self.write(self.state+0x300, 'f', 1.25)   # a later host sample must not change this frame's actors
                for factor in (0, .25, 1, 2):
                    ratio = factor * (30/hz if active else 1)
                    for site, dst, src, field in ((self.inline[0], 0, 10, 0x364), (self.inline[1], 1, 0, 0x114)):
                        self.fp_put(self.arm.UC_ARM64_REG_S0+dst, 1/30); self.fp_put(self.arm.UC_ARM64_REG_S0+src, factor)
                        self.write(self.stack+field, 'f', factor)
                        self.run_to(site, site+4)
                        self.assertAlmostEqual(self.fp(self.arm.UC_ARM64_REG_S0+dst), ratio/30)
                        self.assertAlmostEqual(self.value(self.stack+field, 'f'), ratio, places=6)
                        self.assertEqual(self.fp(self.arm.UC_ARM64_REG_S0+src), factor)
                    for site in self.calls:
                        for i, v in enumerate((.125, .75, factor/30, factor)): self.fp_put(self.arm.UC_ARM64_REG_S0+i, v)
                        self.run_to(site, self.callee)
                        self.assertEqual(self.u.reg_read(self.arm.UC_ARM64_REG_LR), site+4)
                        self.assertEqual((self.fp(self.arm.UC_ARM64_REG_S0), self.fp(self.arm.UC_ARM64_REG_S1)), (.125,.75))
                        self.assertAlmostEqual(self.fp(self.arm.UC_ARM64_REG_S2), ratio/30)
                        self.assertAlmostEqual(self.fp(self.arm.UC_ARM64_REG_S3), ratio, places=6)

    def test_integer_fades_conserve_whole_ticks_on_each_active_window(self):
        for hz in (44, 53):
            previous, totals, hidden = 0, [0]*4, [0]*4
            self.write(self.state+0x308, 'I', 0)
            for frame in range(1, 2*hz+1):
                ticks = int(frame*60/hz+.5)
                self.frame(30/hz, ticks-previous); previous=ticks
                for i, (site, factor) in enumerate(zip(self.fades, (1, .5, .25, 1))):
                    if hz//2 < frame <= hz: continue   # actor hidden or paused until the next frame
                    self.fp_put(self.arm.UC_ARM64_REG_S0, 2.1*(30/hz)*factor)
                    self.run_to(site, site+4)
                    inc = self.u.reg_read(self.arm.UC_ARM64_REG_W8 if i < 2 else self.arm.UC_ARM64_REG_W10)
                    totals[i] += inc
                    if frame > hz: hidden[i] += inc
            self.assertEqual(hidden, [60, 30, 0, 60])   # full second after restart
            for actual, factor in zip(totals, (1,.5,.25,1)):
                expected = (hz//2+hz) * (30/hz) * int(2.1*factor)
                self.assertLessEqual(abs(actual-expected), 1)
            self.assertEqual(int(2.1*30/hz)*hz, hz)    # original loses 16 or 7 units per second
