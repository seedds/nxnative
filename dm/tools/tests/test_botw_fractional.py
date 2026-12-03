"""Run the emitted BotW 1.9.0 clock on ARM64 without any game files."""
from importlib import import_module
from importlib.util import find_spec
import math
from pathlib import Path
from runpy import run_path
import struct
import sys
from types import SimpleNamespace
import unittest

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
PROFILE = run_path(str(TOOLS.parent / 'games/01007EF00011E000/patches.py'))
CLOCK, = PROFILE['MATCH_FRAME_STEP']['main']
# Verified test placement of the functions in 1.9.0. Production obtains their
# addresses from the unwind functions, the global references and the import.
UPDATE = 0x151d3d0
OWNERS = dict(setter=0x11269b8, ramp=0x151d518, fade=0x125eee8, layout=0x1280e40, sound=0x1550fcc,
              solver=0x156f8e8, arrow=0x5ee668, platform=0x12d5598, angle=0xb06d4, menu=0xeb0ef0,
              interval_floor=0x112660c, interval_gpu=0x11267d8)


class ClockReferences(unittest.TestCase):
    def test_direct_call_stays_in_text(self):
        module = SimpleNamespace(image=struct.pack('<4I', 0x97ffffff, 0x94000002, 0x97ffffff, 0), text_end=12)
        branch = PROFILE['_clock_branch']
        for pc in (0, 4):   # targets -4 and +12, where Python could still index the image
            with self.assertRaisesRegex(ValueError, 'leaves the text segment'): branch(module, pc)
        self.assertEqual(branch(module, 8), 4)


@unittest.skipUnless(find_spec('unicorn'), 'optional ARM64 execution dependency: unicorn')
class FractionalClock(unittest.TestCase):
    state, vfr, stack = 0x1e9c000, 0x2100000, 0x2110000

    @classmethod
    def setUpClass(cls):
        cls.unicorn = import_module('unicorn')
        cls.arm = import_module('unicorn.arm64_const')

    def setUp(self):
        self.vm = self.unicorn.Uc(self.unicorn.UC_ARCH_ARM64, self.unicorn.UC_MODE_ARM)
        self.vm.mem_map(0, 0x2130000)
        self.install(UPDATE, OWNERS, CLOCK['reviewed'][0], 0x1ea0000)
        self.put(0x1e93890, 'Q', self.vfr)
        self.put(self.state, 'f', 60)
        self.reg('SP', self.stack + 0x8000)
        self.reg('X19', self.vfr)

    def install(self, base, owners, found, cursor):
        def emit(word):
            nonlocal cursor
            self.put(cursor, 'I', word)
            cursor += 4

        ctx = SimpleNamespace(here=lambda: cursor, emit=emit, state=self.state, capabilities=set(), base=base, others=owners, found=found,
                              site=lambda a, orig: self.vm.mem_write(a, bytes.fromhex(orig)),
                              put=lambda a, ws, why: self.put(a, f'{len(ws)}I', *ws))
        CLOCK['stub'](ctx)
        self.assertEqual(ctx.capabilities, {'FRAME_STEP_VARIABLE'})

    def put(self, addr, fmt, *values):
        self.vm.mem_write(addr, struct.pack('<' + fmt, *values))

    def get(self, addr, fmt):
        return struct.unpack('<' + fmt, self.vm.mem_read(addr, struct.calcsize('<' + fmt)))[0]

    def reg(self, name, value=None):
        key = getattr(self.arm, 'UC_ARM64_REG_' + name)
        if value is not None: self.vm.reg_write(key, value)
        return self.vm.reg_read(key)

    def fp(self, name, value=None):
        if value is not None: self.reg(name, struct.unpack('<I', struct.pack('<f', value))[0])
        return struct.unpack('<f', struct.pack('<I', self.reg(name)))[0]

    def execute(self, start, end):
        # Stop adjacent call sites exactly even when Unicorn reused a translated block.
        stop = self.vm.hook_add(self.unicorn.UC_HOOK_CODE, lambda vm, pc, size, _: vm.emu_stop(), begin=end, end=end)
        try: self.vm.emu_start(start, end, count=100)
        finally: self.vm.hook_del(stop)
        self.assertEqual(self.reg('PC'), end)

    def latch(self, ratio, step=1, legacy=1):
        self.put(self.state + 0x300, 'fI', ratio, step if ratio else 0)
        self.put(self.state + 0x20, 'I', legacy)
        self.reg('W1', 3)
        self.reg('SP', self.stack + 0x8000)
        self.execute(0x11269b8, 0x11269bc)
        return self.get(self.state + 0x30c, 'f')

    def update(self, native=1.0):
        self.reg('X0', self.vfr)
        self.reg('SP', self.stack + 0x8000)
        self.execute(0x151d3d0, 0x151d3d4)
        self.fp('S1', native)
        self.fp('S0', self.get(self.vfr + 0x3c, 'f'))
        self.execute(0x151d484, 0x151d494)
        return self.get(self.vfr + 0x3c, 'f')

    def test_once_per_setter_and_both_vfr_updates_agree(self):
        for hz in (30, 44, 53, 60, 120):
            with self.subTest(hz=hz):
                self.put(self.state + 0x18, 'd', 0)
                for _ in range(hz):
                    expected = self.latch(30 / hz)
                    self.assertEqual(self.update(), expected)
                    self.put(self.state + 0x300, 'f', 0.73)   # the next present can overlap this frame
                    self.assertEqual(self.update(), expected)
                self.assertAlmostEqual(self.get(self.state + 0x18, 'd'), 1, places=6)

    def test_fractional_pair_owns_both_values(self):
        self.assertEqual(self.latch(0.75, step=2, legacy=1), 0.75)
        self.assertEqual(self.reg('W1'), 2)
        self.assertEqual(self.latch(0, legacy=3), 0)
        self.assertEqual(self.reg('W1'), 3)
        self.put(self.state + 4, 'I', 1)
        self.assertEqual(self.latch(0.25, step=1, legacy=2), 0)
        self.assertEqual(self.reg('W1'), 2)

    def test_independently_relocated_owners_global_and_import(self):
        # Move functions independently, change the singleton's page offset and
        # poison its old slot. Exercise the users of all three relocated operands.
        base = UPDATE + 0x8010
        owners = {name: addr + 0x1000 * (i + 1) for i, (name, addr) in enumerate(OWNERS.items())}
        singleton, atan2 = 0x1e8b7b8, 0x1598120
        self.install(base, owners, {'vfr': singleton - base, 'atan2': atan2 - base}, 0x1ed4000)
        for offset, word in ((0x50, 0x52800058), (0x100, 0x1e204140), (0x104, 0x7100077f),
                             (0x13c, 0x7100091f), (0x188, 0x7100093f)):
            self.assertEqual(self.get(owners['interval_floor'] + offset, 'I'), word)
        for offset in (0x144, 0x19c):
            self.assertEqual(self.get(owners['interval_gpu'] + offset, 'I'), 0x14000003)
        self.put(0x1e93890, 'Q', 0)
        self.put(singleton, 'Q', self.vfr)
        self.put(self.state + 0x300, 'fI', 0.75, 2)
        self.execute(owners['setter'], owners['setter'] + 4)
        self.assertEqual(self.reg('W1'), 2)
        self.reg('X0', self.vfr)
        self.execute(base, base + 4)
        self.fp('S0', 0); self.fp('S1', 1)
        self.execute(base + 0xb4, base + 0xc4)
        self.assertEqual(self.get(self.vfr + 0x3c, 'f'), 0.75)
        self.put(self.vfr + 0x208, 'f', 1)
        self.reg('X8', self.vfr + 0x208)
        self.execute(owners['menu'] + 0x98, owners['menu'] + 0x9c)
        self.assertEqual(self.fp('S8'), 0.75)
        site = owners['platform'] + 0x264
        self.put(self.vfr, '4f', 0, 0, 0, 1)
        self.reg('X0', self.vfr)
        self.execute(site, atan2)
        self.fp('S0', 0); self.execute(self.reg('X30'), site + 4)
        self.put(self.state + 0x30c, 'f', 0)
        self.execute(site, owners['angle'])

    def test_override_movie_and_disabled_restore_native_step(self):
        for field, value, fmt in ((self.vfr + 0x29, 1, 'B'), (self.state + 4, 1, 'I'),
                                  (self.state, 0, 'I'), (self.state + 0x300, 0, 'I')):
            with self.subTest(field=field):
                self.put(self.state, 'f', 60)
                self.assertEqual(self.latch(0.25), 0.25)
                self.put(self.vfr + 0x2c, 'I', 2)
                self.put(field, fmt, value)
                before = self.get(self.state + 0x18, 'd')
                self.assertEqual(self.update(1.0), 1.0)   # before another setter runs
                self.assertEqual(self.get(self.state + 0x18, 'd'), before)
                self.assertEqual(self.get(self.state + 0x30c, 'f'), 0)
                if field == self.vfr + 0x29:
                    self.assertEqual(self.get(self.state + 0x24, 'I'), 2)
                    self.assertEqual(self.latch(0.25), 0)
                    self.assertEqual(self.reg('W1'), 3)
                self.put(field, fmt, 0)
        self.put(self.state, 'f', 60)
        self.put(0x1e93890, 'Q', 0)
        self.assertEqual(self.latch(0.25), 0)
        self.assertEqual(self.reg('W1'), 3)

    def test_fades_audio_and_physics_follow_elapsed_time(self):
        for ratio in (0, 0.25, 0.5, 30 / 44, 1, 1.5):
            self.latch(ratio)
            for start in (0x125f128, 0x1280ee4):
                self.fp('S0', 2); self.fp('S1', 0.5)
                self.execute(start, start + 4)
                self.assertAlmostEqual(self.fp('S0'), ratio or 1)
            for speed in (0, 0.3, 1):
                self.fp('S0', speed * ratio)
                self.execute(0x1551004, 0x1551010)
                self.assertAlmostEqual(self.fp('S8'), max(speed * ratio, 0.5 * (ratio or 1)))
            self.fp('S1', ratio); self.fp('S2', 6)
            self.execute(0x156f930, 0x156f934)
            self.assertAlmostEqual(self.fp('S2'), max(3, 6 * ratio) if ratio else 0, places=5)
            self.assertAlmostEqual(self.fp('S1'), ratio)   # the engine also stores the unrounded ratio
            self.reg('X20', self.vfr)
            self.put(self.vfr + 0x108, 'f', -0.5)
            self.execute(0x5ee734, 0x5ee738)
            self.assertAlmostEqual(self.fp('S1'), -0.5 * (ratio or 1))

    def test_small_platform_rotation_reaches_atan2f_with_both_components(self):
        for angle in (0, 0.000425, 0.0017, 0.8):
            self.latch(0.5)
            self.put(self.vfr, '4f', math.sin(angle/2), 0, 0, math.cos(angle/2))
            self.reg('X0', self.vfr)
            self.execute(0x12d57fc, 0x159ff10)
            self.fp('S0', math.atan2(self.fp('S0'), self.fp('S1')))
            self.execute(self.reg('X30'), 0x12d5800)
            self.assertAlmostEqual(self.fp('S0'), angle, places=7)
        self.latch(0)
        self.execute(0x12d57fc, 0xb06d4)   # original getAngle function

    def short_ramp(self, obj):
        # Both native paths rejoin at the same counter increment. Observe which
        # path was taken, then execute the full native increment in either case.
        self.reg('X19', obj)
        applied = False
        def stepped(vm, pc, size, _):
            nonlocal applied
            applied = True
            vm.reg_write(self.arm.UC_ARM64_REG_PC, 0x151d5b4)
        hook = self.vm.hook_add(self.unicorn.UC_HOOK_CODE, stepped, begin=0x151d584, end=0x151d584)
        try: self.execute(0x151d574, 0x151d5bc)
        finally: self.vm.hook_del(hook)
        return applied

    def test_inactive_ramps_do_not_consume_another_ramps_fraction(self):
        base = self.vfr + 0x200
        self.put(self.vfr + 0x80, 'Q', base)
        objects = [base, base + 6 * 16]   # first and last of the seven multipliers
        for hz in (44, 53, 60, 120):
            with self.subTest(hz=hz):
                updates = [0, 0]
                accepted = [0, 0]
                for obj in objects: self.put(obj + 0xc, 'I', 0)
                self.latch(30 / hz)
                for frame in range(hz * 2):
                    for i, obj in enumerate(objects):
                        if i and frame % 3 == 0: continue
                        accepted[i] += 1
                        updates[i] += self.short_ramp(obj)
                for obj, count, calls in zip(objects, updates, accepted):
                    self.assertLessEqual(abs(count - calls * 30 / hz), 0.50001)
                    self.assertEqual(self.get(obj + 0xc, 'I'), calls)
                self.latch(0); self.reg('W0', 1); self.reg('X19', objects[0])
                self.execute(0x151d574, 0x151d578)
                self.assertEqual(self.get(self.state + 0x320, 'I'), 0)
                self.assertEqual(self.get(objects[0] + 0xc, 'I'), accepted[0])

    def test_ramp_crosses_long_frames_resets_and_validates_its_slot(self):
        base = self.vfr + 0x200
        phase = self.state + 0x320
        self.put(self.vfr + 0x80, 'Q', base)
        self.put(base + 0xc, 'I', 0x12340)
        self.latch(0.625)
        self.assertTrue(self.short_ramp(base))
        self.assertEqual(self.get(phase, 'I'), 0x200001)
        for ratio in (1, 1.25):
            self.latch(ratio)
            self.reg('X19', base); self.fp('S8', ratio)
            self.execute(0x151d574, 0x151d5c0)
            self.assertEqual(self.get(phase, 'I'), 0x200001)
            self.assertEqual(self.get(base + 0xc, 'I'), 0x12341)
            self.assertEqual(self.fp('S8'), ratio)
        self.latch(0.625)
        self.assertFalse(self.short_ramp(base))
        self.assertEqual(self.get(phase, 'I'), 0xc00001)
        self.assertEqual(self.get(base + 0xc, 'I'), 0x12342)
        self.put(base + 0xc, 'I', 0)   # game reset or a new target
        self.assertTrue(self.short_ramp(base))
        self.assertEqual(self.get(phase, 'I'), 0x200001)
        self.latch(0)
        self.reg('W0', 1)
        self.execute(0x151d574, 0x151d578)
        self.assertEqual(self.get(phase, 'I'), 0)
        self.assertEqual(self.get(base + 0xc, 'I'), 1)
        self.latch(0.625)   # retain native odd parity on re-entry
        self.assertFalse(self.short_ramp(base))
        self.assertEqual(self.get(phase, 'I'), 0xa00001)
        for other in (base + 1, base + 7 * 16, base - 16):
            self.reg('W0', 1); self.reg('X19', other)
            self.execute(0x151d574, 0x151d578)
            self.assertEqual(self.get(phase, 'I'), 0xa00001)


if __name__ == '__main__': unittest.main()
