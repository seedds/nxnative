"""Run the emitted BotW 1.9.0 clock on ARM64 without any game files."""
from importlib import import_module
from importlib.util import find_spec
import math
from pathlib import Path
import platform
from runpy import run_path
import struct
import subprocess
import sys
import tempfile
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
              interval_floor=0x112660c, interval_gpu=0x11267d8,
              world_st=0x0f5be8, world_mt=0x12603c, body_free=0x11edd0, body_constr=0x120080)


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
        singleton, atan2, powf = 0x1e8b7b8, 0x1598120, 0x1598150
        self.install(base, owners, {'vfr': singleton - base, 'atan2': atan2 - base, 'powf': powf - base}, 0x1ed4000)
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
        # Relocated Havok world and body sites share the state-page table and relocated powf.
        world = self.vfr + 0x400
        self._init_havok_world(world)
        self.put(self.vfr + 0x3c, 'f', 0.5)
        powf_calls = self._hook_powf(powf)
        try:
            self.assertEqual(self._run_havok_world(owners['world_st'] + 0x238, world), 0)
            self.assertEqual(self._run_havok_body(owners['body_free'] + 0xb8c, world + 0x2b0, self.vfr + 0x900, constrained=False), (0, None))
            self.assertEqual(self._run_havok_world(owners['world_mt'] + 0x410, world), 1)
            self.assertEqual(self._run_havok_body(owners['body_constr'] + 0x74c, world + 0x2b0, self.vfr + 0x900, constrained=True), (1, 0x2a))
        finally:
            self.vm.hook_del(powf_calls[1])
        self.assertEqual(powf_calls[0], 4)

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

    def _init_havok_world(self, addr):
        self.vm.mem_write(addr, b'\x00' * 0x400)
        # BOTW 1.9.0 hkpWorld::hkpWorld deactivation classes (mult at +8, sleep_rel at +0xc).
        classes = (
            (1.0, 2.1267625e37), (1.0, 2.1267625e37),
            (0.968, 0.05), (0.9529412, 0.02), (0.94, 0.013333334), (0.936, 0.01),
        )
        for i, (mult, sleep) in enumerate(classes):
            self.put(addr + 0x314 + i * 0x20 + 8, '2f', mult, sleep)
        return classes

    def _hook_powf(self, powf_addr):
        state = [0, None]
        def on_powf(vm, pc, size, _):
            state[0] += 1
            base = self.fp('S0')
            exp = self.fp('S1')
            res = math.pow(base, exp)
            # Clobber AAPCS64 caller-saved GPRs, NZCV, V0..V7, V16..V31, and upper 64 bits of V8..V15.
            for r in ('X0', 'X1', 'X2', 'X3', 'X4', 'X5', 'X6', 'X7', 'X8', 'X9',
                      'X10', 'X11', 'X12', 'X13', 'X14', 'X15', 'X16', 'X17'):
                self.reg(r, 0xdeadbeef00000000)
            self.reg('NZCV', 0x50000000)
            for v in (0, 1, 2, 3, 4, 5, 6, 7, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31):
                self.reg(f'Q{v}', 0xbad0bad0bad0bad0bad0bad0bad0bad0)
            for v in range(8, 16):
                lo = self.reg(f'Q{v}') & ((1 << 64) - 1)
                self.reg(f'Q{v}', lo | (0xfacefeedcafe0000 << 64))
            self.fp('S0', res)
            vm.reg_write(self.arm.UC_ARM64_REG_PC, self.reg('X30'))
        state[1] = self.vm.hook_add(self.unicorn.UC_HOOK_CODE, on_powf, begin=powf_addr, end=powf_addr)
        return state

    def _run_havok_world(self, site, world, check_regs=False):
        skip, cont = site + 0x54, site + 4
        self.reg('SP', self.stack + 0x8000)
        self.reg('X8', world)
        self.put(world + 0x3ef, 'B', 0x55)
        canaries = {}
        if check_regs:
            self.reg('NZCV', 0xa0000000)
            for idx, r in enumerate(('X0', 'X1', 'X2', 'X3', 'X4', 'X5', 'X6', 'X7',
                                     'X11', 'X12', 'X13', 'X14', 'X15', 'X16', 'X17',
                                     'X19', 'X20', 'X21', 'X22', 'X23', 'X24')):
                val = 0x1111000000000000 | (idx + 1)
                self.reg(r, val); canaries[r] = val
            for v in range(32):
                val = ((0xa000 + v) << 96) | ((0xb000 + v) << 64) | ((0xc000 + v) << 32) | (0xd000 + v)
                self.reg(f'Q{v}', val); canaries[f'Q{v}'] = val
        end_pc = [None]
        def stop(vm, pc, size, _):
            if pc in (skip, cont):
                end_pc[0] = pc
                vm.emu_stop()
        h1 = self.vm.hook_add(self.unicorn.UC_HOOK_CODE, stop, begin=cont, end=cont)
        h2 = self.vm.hook_add(self.unicorn.UC_HOOK_CODE, stop, begin=skip, end=skip)
        try:
            self.vm.emu_start(site, 0, count=500)
        finally:
            self.vm.hook_del(h1); self.vm.hook_del(h2)
        self.assertIn(end_pc[0], (skip, cont))
        ran = int(end_pc[0] == cont)
        self.assertEqual(self.reg('SP'), self.stack + 0x8000)
        self.assertEqual(self.reg('X8'), world)
        if ran:
            self.assertEqual(self.reg('W10'), 0x55)
        if check_regs:
            self.assertEqual(self.reg('NZCV'), 0xa0000000)
            for r, val in canaries.items():
                self.assertEqual(self.reg(r), val, f'register {r} clobbered')
        return ran

    def _run_havok_body(self, site, solver_info, motion, constrained):
        skip, cont = site + 0x204, site + 4
        sp = self.stack + 0x8000
        self.reg('SP', sp)
        self.reg('X29', sp + 0x100)
        self.put(motion + 0xd, 'B', 0x2a)
        if constrained:
            self.reg('X26', motion)
            self.put(sp + 0x38, 'Q', solver_info)
        else:
            self.reg('X20', motion)
            self.put(sp + 0x100 - 0x78, 'Q', solver_info)
        self.reg('X10', 0xaaaa1111aaaa1111)
        self.reg('X11', 0xbbbb2222bbbb2222)
        self.reg('NZCV', 0xa0000000)
        end_pc = [None]
        def stop(vm, pc, size, _):
            if pc in (skip, cont):
                end_pc[0] = pc
                vm.emu_stop()
        h1 = self.vm.hook_add(self.unicorn.UC_HOOK_CODE, stop, begin=cont, end=cont)
        h2 = self.vm.hook_add(self.unicorn.UC_HOOK_CODE, stop, begin=skip, end=skip)
        try:
            self.vm.emu_start(site, 0, count=200)
        finally:
            self.vm.hook_del(h1); self.vm.hook_del(h2)
        self.assertIn(end_pc[0], (skip, cont))
        self.assertEqual(self.reg('SP'), sp)
        self.assertEqual(self.reg('X10'), 0xaaaa1111aaaa1111)
        self.assertEqual(self.reg('X11'), 0xbbbb2222bbbb2222)
        self.assertEqual(self.reg('NZCV'), 0xa0000000)
        ran = int(end_pc[0] == cont)
        return ran, (self.reg('W8') if ran else None)

    def test_havok_deactivation_pacing_scaling_and_register_preservation(self):
        powf_addr = UPDATE + CLOCK['reviewed'][0]['powf']
        powf_state = self._hook_powf(powf_addr)
        motion = self.vfr + 0x1000
        try:
            for hz in (30, 44, 53, 60, 120):
                with self.subTest(hz=hz):
                    self.vm.mem_write(self.state + 0x340, b'\x00' * 0x400)
                    world = self.vfr + 0x400
                    orig = self._init_havok_world(world)
                    r = 30.0 / hz
                    self.put(self.vfr + 0x3c, 'f', r)
                    powf_state[0] = 0
                    world_ticks = body_free_ticks = body_constr_ticks = 0
                    damp_accum = 1.0
                    for f in range(hz):
                        site = 0x0f5e20 if (f & 1) == 0 else 0x12644c
                        tick = self._run_havok_world(site, world, check_regs=(f < 4))
                        world_ticks += tick
                        bf, w8f = self._run_havok_body(0x11f95c, world + 0x2b0, motion, constrained=False)
                        bc, w8c = self._run_havok_body(0x1207cc, world + 0x2b0, motion, constrained=True)
                        self.assertEqual((bf, bc), (tick, tick))
                        if tick:
                            self.assertEqual((w8f, w8c), (0x2a, 0x2a))
                        body_free_ticks += bf
                        body_constr_ticks += bc
                        damp_accum *= self.get(world + 0x314 + 4 * 0x20 + 8, 'f')
                    self.assertEqual((world_ticks, body_free_ticks, body_constr_ticks), (30, 30, 30))
                    # Steady rate caches scaled classes: powf runs only on frame 0 for classes 2..5 (0 times at 30 fps).
                    self.assertEqual(powf_state[0], 0 if hz == 30 else 4)
                    self.assertAlmostEqual(damp_accum, orig[4][0] ** 30, places=4)
                    for i, (m0, s0) in enumerate(orig):
                        have_m, have_s = struct.unpack('<2f', self.vm.mem_read(world + 0x314 + i * 0x20 + 8, 8))
                        if hz == 30:
                            self.assertEqual((have_m, have_s), (struct.unpack('<f', struct.pack('<f', m0))[0],
                                                                struct.unpack('<f', struct.pack('<f', s0))[0]))
                        else:
                            self.assertAlmostEqual(have_m, 1.0 if m0 == 1.0 else m0 ** r, places=5)
                            self.assertAlmostEqual(have_s, s0 * r, delta=max(1e-6, abs(s0 * r) * 1e-5))
        finally:
            self.vm.hook_del(powf_state[1])

    def test_havok_deactivation_edge_cases_and_multi_world(self):
        powf_addr = UPDATE + CLOCK['reviewed'][0]['powf']
        powf_state = self._hook_powf(powf_addr)
        motion = self.vfr + 0x1000
        try:
            # 1. Invalid / >1.0 / null VFR ratios clamp to 1.0 and restore exact original values.
            world = self.vfr + 0x400
            orig = self._init_havok_world(world)
            self.put(self.vfr + 0x3c, 'f', 0.5)
            self.assertEqual(self._run_havok_world(0x0f5e20, world), 0)
            for bad_r in (1.0, 1.5, 0.0, -0.5, float('nan')):
                self.put(self.vfr + 0x3c, 'f', bad_r)
                self.assertEqual(self._run_havok_world(0x0f5e20, world), 1)
                for i, (m0, s0) in enumerate(orig):
                    have_m, have_s = struct.unpack('<2f', self.vm.mem_read(world + 0x314 + i * 0x20 + 8, 8))
                    self.assertEqual(have_m, struct.unpack('<f', struct.pack('<f', m0))[0])
                    self.assertEqual(have_s, struct.unpack('<f', struct.pack('<f', s0))[0])
            self.put(0x1e93890, 'Q', 0)   # null VFR singleton
            self.assertEqual(self._run_havok_world(0x0f5e20, world), 1)
            self.put(0x1e93890, 'Q', self.vfr)

            # 2. Mid-run game update to one class re-snapshots only that class without corrupting others.
            self.put(self.vfr + 0x3c, 'f', 0.5)
            self._run_havok_world(0x0f5e20, world)
            self.put(world + 0x314 + 3 * 0x20 + 8, '2f', 0.90, 0.04)
            self._run_havok_world(0x0f5e20, world)
            self.assertAlmostEqual(self.get(world + 0x314 + 3 * 0x20 + 8, 'f'), 0.90 ** 0.5, places=5)
            self.assertAlmostEqual(self.get(world + 0x314 + 3 * 0x20 + 12, 'f'), 0.02, places=5)
            self.put(self.vfr + 0x3c, 'f', 1.0)
            self._run_havok_world(0x0f5e20, world)
            self.assertAlmostEqual(self.get(world + 0x314 + 3 * 0x20 + 8, 'f'), 0.90, places=5)
            self.assertAlmostEqual(self.get(world + 0x314 + 4 * 0x20 + 8, 'f'), orig[4][0], places=5)

            # 3. Multi-world dispatch, unknown world, null solver_info, and >8 world overflow fallback.
            self.vm.mem_write(self.state + 0x340, b'\x00' * 0x400)
            worlds = [self.vfr + 0x2000 + i * 0x400 for i in range(9)]
            for w in worlds:
                self._init_havok_world(w)
            self.put(self.vfr + 0x3c, 'f', 0.5)
            self.assertEqual(self._run_havok_world(0x0f5e20, worlds[0]), 0)
            self.put(self.vfr + 0x3c, 'f', 1.0)
            self.assertEqual(self._run_havok_world(0x12644c, worlds[1]), 1)
            self.assertEqual(self._run_havok_body(0x11f95c, worlds[0] + 0x2b0, motion, False)[0], 0)
            self.assertEqual(self._run_havok_body(0x1207cc, worlds[1] + 0x2b0, motion, True)[0], 1)
            self.assertEqual(self._run_havok_body(0x11f95c, worlds[8] + 0x2b0, motion, False)[0], 1)   # unknown -> tick 1
            self.assertEqual(self._run_havok_body(0x1207cc, 0, motion, True)[0], 1)                    # null -> tick 1
            self.put(self.vfr + 0x3c, 'f', 0.5)
            for w in worlds[2:8]:
                self.assertEqual(self._run_havok_world(0x0f5e20, w), 0)
            # 9th world exceeds the 8-slot table and falls back cleanly to tick = 1.
            self.assertEqual(self._run_havok_world(0x0f5e20, worlds[8]), 1)
        finally:
            self.vm.hook_del(powf_state[1])


@unittest.skipUnless(platform.system() == 'Darwin' and platform.machine() == 'arm64', 'native Apple silicon execution')
class NativeHavokDeactivation(unittest.TestCase):
    """Execute the exact unmodified ARM64 Havok deactivation stubs from clock_step on Apple Silicon."""

    def test_emitted_havok_stubs_on_native_cpu(self):
        mem_size = 0x20000
        base, state, vfr_slot = 0x2000, 0x18000, 0x1c000
        atan2_plt, powf_plt, cursor = 0x1000, 0x1040, 0x10000
        owners = {
            'interval_floor': 0x3000, 'interval_gpu': 0x3400, 'setter': 0x3800,
            'ramp': 0x3c00, 'fade': 0x4000, 'layout': 0x4400, 'sound': 0x4800,
            'solver': 0x4c00, 'arrow': 0x5000, 'platform': 0x5400, 'angle': 0x5800,
            'menu': 0x5c00, 'world_st': 0x6000, 'world_mt': 0x6800,
            'body_free': 0x7000, 'body_constr': 0x8000,
        }
        buf = bytearray(mem_size)
        def emit(w):
            nonlocal cursor
            struct.pack_into('<I', buf, cursor, w)
            cursor += 4
        def site(a, orig):
            b = bytes.fromhex(orig)
            buf[a:a + len(b)] = b
        def put(a, ws, why):
            for i, w in enumerate(ws):
                struct.pack_into('<I', buf, a + i * 4, w)
        ctx = SimpleNamespace(
            here=lambda: cursor, emit=emit, state=state, capabilities=set(),
            base=base, others=owners,
            found={'vfr': vfr_slot - base, 'atan2': atan2_plt - base, 'powf': powf_plt - base},
            site=site, put=put,
        )
        CLOCK['stub'](ctx)
        self.assertEqual(ctx.capabilities, {'FRAME_STEP_VARIABLE'})
        # Return landing pads: cont (+4) executes ret; skip (+0x54/+0x204) advances LR by 4 then ret.
        for addr, skip_off in (
            (owners['world_st'] + 0x238, 0x54), (owners['world_mt'] + 0x410, 0x54),
            (owners['body_free'] + 0xb8c, 0x204), (owners['body_constr'] + 0x74c, 0x204),
        ):
            struct.pack_into('<I', buf, addr + 4, 0xd65f03c0)
            struct.pack_into('<2I', buf, addr + skip_off, 0x910013de, 0xd65f03c0)

        c_src = r"""
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <libkern/OSCacheControl.h>

static uint32_t g_powf_calls;
__attribute__((used)) float powf_impl(float a, float b) { g_powf_calls++; return powf(a, b); }

extern void powf_tramp(void);
extern int run_world(void *entry, uint64_t world, uint64_t *diff_out, uint32_t *w10_out);
extern int run_body(void *entry, uint64_t solver_info, uint8_t *motion, uint64_t *diff_out, uint32_t *w8_out);
__asm__(
    ".text\n.p2align 2\n"
    "_powf_tramp:\n"
    "stp x29, x30, [sp, #-16]!\n bl _powf_impl\n"
    "movz x1,#0xdead\n movz x2,#0xbeef\n movz x3,#0x1234\n movz x4,#0x5678\n"
    "movz x5,#0xaaaa\n movz x6,#0xbbbb\n movz x7,#0xcccc\n movz x8,#0xdddd\n"
    "movz x9,#0xeeee\n movz x10,#0x1111\n movz x11,#0x2222\n movz x12,#0x3333\n"
    "movz x13,#0x4444\n movz x14,#0x5555\n movz x15,#0x6666\n movz x16,#0x7777\n movz x17,#0x8888\n"
    "mov x1,#0x50000000\n msr nzcv, x1\n"
    "dup v1.4s, w2\n dup v7.4s, w3\n dup v16.4s, w4\n dup v31.4s, w5\n"
    "mov v8.d[1], x2\n mov v15.d[1], x3\n"
    "ldp x29, x30, [sp], #16\n ret\n"

    "_run_world:\n"
    "sub sp, sp, #96\n stp x29, x30, [sp, #0]\n"
    "stp x19, x20, [sp, #16]\n stp x21, x22, [sp, #32]\n stp x23, x24, [sp, #48]\n"
    "stp d8, d9, [sp, #64]\n stp d14, d15, [sp, #80]\n"
    "mov x19, x0\n mov x20, x1\n mov x21, x2\n mov x22, x3\n mov x8, x20\n"
    "mov x9,#0xa0000000\n msr nzcv, x9\n"
    "movz x0,#0x1111\n movz x1,#0x2222\n movz x2,#0x3333\n movz x3,#0x4444\n"
    "movz x4,#0x5555\n movz x5,#0x6666\n movz x6,#0x7777\n movz x7,#0x8888\n"
    "movz x10,#0xaaaa\n movz x11,#0xbbbb\n movz x12,#0xcccc\n movz x13,#0xdddd\n"
    "movz x14,#0xeeee\n movz x15,#0x1234\n movz x17,#0x5678\n"
    "dup v0.4s,w0\n dup v7.4s,w7\n dup v8.4s,w1\n dup v15.4s,w2\n dup v16.4s,w10\n dup v31.4s,w15\n"
    "blr x19\n b 1f\n b 2f\n"
    "1: mov w24,#1\n b 3f\n 2: mov w24,#0\n 3:\n"
    "mrs x23, nzcv\n mov x19,#0xa0000000\n eor x23,x23,x19\n"
    "str w10, [x22]\n"
    "movz x19,#0x1111\n eor x0,x0,x19\n orr x23,x23,x0\n"
    "movz x19,#0x2222\n eor x1,x1,x19\n orr x23,x23,x1\n"
    "movz x19,#0x3333\n eor x2,x2,x19\n orr x23,x23,x2\n"
    "movz x19,#0x4444\n eor x3,x3,x19\n orr x23,x23,x3\n"
    "movz x19,#0x5555\n eor x4,x4,x19\n orr x23,x23,x4\n"
    "movz x19,#0x6666\n eor x5,x5,x19\n orr x23,x23,x5\n"
    "movz x19,#0x7777\n eor x6,x6,x19\n orr x23,x23,x6\n"
    "movz x19,#0x8888\n eor x7,x7,x19\n orr x23,x23,x7\n"
    "eor x8,x8,x20\n orr x23,x23,x8\n"
    "movz x19,#0xbbbb\n eor x11,x11,x19\n orr x23,x23,x11\n"
    "movz x19,#0xcccc\n eor x12,x12,x19\n orr x23,x23,x12\n"
    "movz x19,#0xdddd\n eor x13,x13,x19\n orr x23,x23,x13\n"
    "movz x19,#0xeeee\n eor x14,x14,x19\n orr x23,x23,x14\n"
    "movz x19,#0x1234\n eor x15,x15,x19\n orr x23,x23,x15\n"
    "movz x19,#0x5678\n eor x17,x17,x19\n orr x23,x23,x17\n"
    "umov w0,v0.s[3]\n movz x19,#0x1111\n eor x0,x0,x19\n orr x23,x23,x0\n"
    "umov w0,v7.s[2]\n movz x19,#0x8888\n eor x0,x0,x19\n orr x23,x23,x0\n"
    "umov w0,v8.s[3]\n movz x19,#0x2222\n eor x0,x0,x19\n orr x23,x23,x0\n"
    "umov w0,v15.s[3]\n movz x19,#0x3333\n eor x0,x0,x19\n orr x23,x23,x0\n"
    "umov w0,v16.s[1]\n movz x19,#0xaaaa\n eor x0,x0,x19\n orr x23,x23,x0\n"
    "umov w0,v31.s[0]\n movz x19,#0x1234\n eor x0,x0,x19\n orr x23,x23,x0\n"
    "str x23, [x21]\n mov w0, w24\n"
    "ldp d14, d15, [sp, #80]\n ldp d8, d9, [sp, #64]\n"
    "ldp x23, x24, [sp, #48]\n ldp x21, x22, [sp, #32]\n ldp x19, x20, [sp, #16]\n"
    "ldp x29, x30, [sp, #0]\n add sp, sp, #96\n ret\n"

    "_run_body:\n"
    "sub sp, sp, #224\n stp x29, x30, [sp, #160]\n add x29, sp, #160\n"
    "stp x19, x20, [sp, #176]\n stp x21, x22, [sp, #192]\n stp x23, x26, [sp, #208]\n"
    "mov x19, x0\n stur x1, [x29, #-0x78]\n str x1, [sp, #0x38]\n"
    "mov x20, x2\n mov x26, x2\n mov x21, x3\n mov x22, x4\n"
    "movz x10,#0xaaaa\n movz x11,#0xbbbb\n mov x9,#0xa0000000\n msr nzcv, x9\n"
    "blr x19\n b 4f\n b 5f\n"
    "4: mov w0,#1\n b 6f\n 5: mov w0,#0\n 6:\n"
    "mrs x23, nzcv\n mov x19,#0xa0000000\n eor x23,x23,x19\n"
    "movz x19,#0xaaaa\n eor x10,x10,x19\n orr x23,x23,x10\n"
    "movz x19,#0xbbbb\n eor x11,x11,x19\n orr x23,x23,x11\n"
    "str x23, [x21]\n str w8, [x22]\n"
    "ldp x23, x26, [sp, #208]\n ldp x21, x22, [sp, #192]\n ldp x19, x20, [sp, #176]\n"
    "ldp x29, x30, [sp, #160]\n add sp, sp, #224\n ret\n"
);

static void init_world(uint8_t *w) {
    memset(w, 0, 0x400);
    w[0x3ef] = 0x55;
    static const float cls[6][2] = {
        {1.0f, 2.1267625e37f}, {1.0f, 2.1267625e37f},
        {0.968f, 0.05f}, {0.9529412f, 0.02f}, {0.94f, 0.013333334f}, {0.936f, 0.01f},
    };
    for (int i = 0; i < 6; i++) memcpy(w + 0x314 + i * 0x20 + 8, cls[i], 8);
}

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    FILE *fp = fopen(argv[1], "rb");
    if (!fp) return 3;
    uint8_t *tmp = malloc(0x20000);
    if (!tmp || fread(tmp, 1, 0x20000, fp) != 0x20000) return 4;
    fclose(fp);
    uint8_t *mem = mmap(NULL, 0x20000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (mem == MAP_FAILED) return 5;
    memcpy(mem, tmp, 0x18000);
    free(tmp);
    uint64_t tramp = (uint64_t)(uintptr_t)powf_tramp;
    uint32_t plt[4] = {0x58000050u, 0xd61f0200u, (uint32_t)tramp, (uint32_t)(tramp >> 32)};
    memcpy(mem + 0x1040, plt, sizeof plt);
    sys_icache_invalidate(mem, 0x18000);
    if (mprotect(mem, 0x18000, PROT_READ | PROT_EXEC) != 0) return 6;

    uint8_t vfr_obj[0x100] = {0};
    *(uint64_t *)(mem + 0x1c000) = (uint64_t)(uintptr_t)vfr_obj;
    void *world_st = mem + 0x6238, *world_mt = mem + 0x6c10;
    void *body_free = mem + 0x7b8c, *body_constr = mem + 0x874c;
    uint8_t motion[32] = {0}; motion[0xd] = 0x2a;

    const int rates[] = {30, 44, 53, 60, 120};
    for (size_t ri = 0; ri < sizeof rates / sizeof *rates; ri++) {
        int hz = rates[ri];
        float r = 30.0f / (float)hz;
        memset(mem + 0x18340, 0, 0x400);
        uint8_t world[0x400]; init_world(world);
        *(float *)(vfr_obj + 0x3c) = r;
        g_powf_calls = 0;
        int wt = 0, bft = 0, bct = 0; double damp = 1.0;
        for (int f = 0; f < hz; f++) {
            uint64_t d0 = 1, d1 = 1, d2 = 1; uint32_t w10 = 0, w8a = 0, w8b = 0;
            int t = run_world((f & 1) ? world_mt : world_st, (uint64_t)(uintptr_t)world, &d0, &w10);
            if (d0 || (t && w10 != 0x55)) return 10;
            int bf = run_body(body_free, (uint64_t)(uintptr_t)(world + 0x2b0), motion, &d1, &w8a);
            int bc = run_body(body_constr, (uint64_t)(uintptr_t)(world + 0x2b0), motion, &d2, &w8b);
            if (d1 || d2 || bf != t || bc != t || (t && (w8a != 0x2a || w8b != 0x2a))) return 11;
            wt += t; bft += bf; bct += bc;
            float m4; memcpy(&m4, world + 0x314 + 4 * 0x20 + 8, 4); damp *= (double)m4;
        }
        if (wt != 30 || bft != 30 || bct != 30) return 12;
        if (g_powf_calls != (hz == 30 ? 0u : 4u)) return 13;
        if (fabs(damp - pow(0.94, 30.0)) > 1e-4) return 14;
    }

    /* Invalid / >1.0 / null VFR ratios, single-class mutation, multi-world & >8 slot overflow */
    memset(mem + 0x18340, 0, 0x400);
    uint8_t world[0x400]; init_world(world);
    uint64_t d = 1; uint32_t w10 = 0, w8 = 0;
    *(float *)(vfr_obj + 0x3c) = 0.5f;
    if (run_world(world_st, (uint64_t)(uintptr_t)world, &d, &w10) != 0 || d) return 20;
    const float bad[] = {1.0f, 1.5f, 0.0f, -0.5f, NAN};
    for (size_t i = 0; i < sizeof bad / sizeof *bad; i++) {
        *(float *)(vfr_obj + 0x3c) = bad[i];
        if (run_world(world_st, (uint64_t)(uintptr_t)world, &d, &w10) != 1 || d) return 21;
        float m4, s4; memcpy(&m4, world + 0x314 + 4 * 0x20 + 8, 4); memcpy(&s4, world + 0x314 + 4 * 0x20 + 12, 4);
        if (m4 != 0.94f || s4 != 0.013333334f) return 22;
    }
    *(uint64_t *)(mem + 0x1c000) = 0;
    if (run_world(world_st, (uint64_t)(uintptr_t)world, &d, &w10) != 1 || d) return 23;
    *(uint64_t *)(mem + 0x1c000) = (uint64_t)(uintptr_t)vfr_obj;

    *(float *)(vfr_obj + 0x3c) = 0.5f;
    run_world(world_st, (uint64_t)(uintptr_t)world, &d, &w10);
    float custom[2] = {0.90f, 0.04f};
    memcpy(world + 0x314 + 3 * 0x20 + 8, custom, 8);
    run_world(world_st, (uint64_t)(uintptr_t)world, &d, &w10);
    float m3, s3, m4; memcpy(&m3, world + 0x314 + 3 * 0x20 + 8, 4); memcpy(&s3, world + 0x314 + 3 * 0x20 + 12, 4);
    if (fabsf(m3 - sqrtf(0.90f)) > 1e-5f || fabsf(s3 - 0.02f) > 1e-5f) return 24;
    *(float *)(vfr_obj + 0x3c) = 1.0f;
    run_world(world_st, (uint64_t)(uintptr_t)world, &d, &w10);
    memcpy(&m3, world + 0x314 + 3 * 0x20 + 8, 4); memcpy(&m4, world + 0x314 + 4 * 0x20 + 8, 4);
    if (m3 != 0.90f || m4 != 0.94f) return 25;

    memset(mem + 0x18340, 0, 0x400);
    uint8_t ws[9][0x400];
    for (int i = 0; i < 9; i++) init_world(ws[i]);
    *(float *)(vfr_obj + 0x3c) = 0.5f;
    if (run_world(world_st, (uint64_t)(uintptr_t)ws[0], &d, &w10) != 0 || d) return 30;
    *(float *)(vfr_obj + 0x3c) = 1.0f;
    if (run_world(world_mt, (uint64_t)(uintptr_t)ws[1], &d, &w10) != 1 || d) return 31;
    if (run_body(body_free, (uint64_t)(uintptr_t)(ws[0] + 0x2b0), motion, &d, &w8) != 0 || d) return 32;
    if (run_body(body_constr, (uint64_t)(uintptr_t)(ws[1] + 0x2b0), motion, &d, &w8) != 1 || d) return 33;
    if (run_body(body_free, (uint64_t)(uintptr_t)(ws[8] + 0x2b0), motion, &d, &w8) != 1 || d) return 34;
    if (run_body(body_constr, 0, motion, &d, &w8) != 1 || d) return 35;
    *(float *)(vfr_obj + 0x3c) = 0.5f;
    for (int i = 2; i < 8; i++)
        if (run_world(world_st, (uint64_t)(uintptr_t)ws[i], &d, &w10) != 0 || d) return 36;
    if (run_world(world_st, (uint64_t)(uintptr_t)ws[8], &d, &w10) != 1 || d) return 37;
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix='botw-havok-native-') as tmp:
            work = Path(tmp)
            img_path, c_path, exe_path = work / 'stubs.bin', work / 'harness.c', work / 'harness'
            img_path.write_bytes(buf)
            c_path.write_text(c_src)
            subprocess.run(['xcrun', 'clang', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
                            str(c_path), '-lm', '-o', str(exe_path)], check=True)
            res = subprocess.run([str(exe_path), str(img_path)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)


if __name__ == '__main__': unittest.main()
