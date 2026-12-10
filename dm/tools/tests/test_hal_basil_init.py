"""Replay the emitted HAL Basil engine patch at its native Add/ExecuteAndWait boundary."""
import importlib
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import unittest

try:
    uc = importlib.import_module('unicorn')
except ImportError:
    uc = None

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'dm/tools'))
import engine_patches  # noqa: E402

CODE, ADD, EXECUTE, STOP = 0x100000, 0x110000, 0x120000, 0x130000
DATA, STACK = 0x200000, 0x300000

VARIANTS = [
    ('forgotten_land_args_0x80', engine_patches.hal_basil_initialize_base_system_80, 0x80, 'f657bda9'),
    ('dream_buffet_args_0x88', engine_patches.hal_basil_initialize_base_system_88, 0x88, 'fd7bbda9'),
]


@unittest.skipIf(uc is None, 'instruction replay needs unicorn')
class Initialization(unittest.TestCase):
    def run_variant(self, stub, args_offset, execute_prologue):
        assert uc is not None
        arm = importlib.import_module('unicorn.arm64_const')
        vm = uc.Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)
        for address, size in ((CODE, 0x40000), (DATA, 0x10000), (STACK, 0x10000)):
            vm.mem_map(address, size)

        def put(address, value):
            vm.mem_write(address, struct.pack('<Q', value))

        def string(address):
            return bytes(vm.mem_read(address, 128)).split(b'\0', 1)[0].decode()

        context, args, owner, instance = DATA + 0x1000, DATA + 0x2000, DATA + 0x3000, DATA + 0x4020
        put(DATA, context)
        put(context + args_offset, args)
        put(args, owner)
        put(args + 8, instance)
        put(args + 16, DATA + 0x7000)
        put(instance - 8, DATA + 0x5000)
        put(DATA + 0x5008, DATA + 0x6000)
        vm.mem_write(ADD, bytes.fromhex('ff0302d1'))  # original first instruction: sub sp,sp,#0x80
        vm.mem_write(EXECUTE, bytes.fromhex(execute_prologue))
        words = []

        def put_site(address, instructions, reason):
            vm.mem_write(address, struct.pack('<' + 'I' * len(instructions), *instructions))

        ctx = SimpleNamespace(
            base=ADD,
            others={'execute and wait': EXECUTE, 'task runner': 0x140000},
            here=lambda: CODE + 4 * len(words),
            emit=words.append,
            site=lambda address, original: self.assertEqual(
                bytes(vm.mem_read(address, len(bytes.fromhex(original)))), bytes.fromhex(original)
            ),
            put=put_site,
        )
        stub(ctx)
        if words:
            vm.mem_write(CODE, struct.pack('<' + 'I' * len(words), *words))
        pending, executed = [], []
        base_ready = False

        def native_call(emu, pc, size, user):
            nonlocal base_ready
            if pc not in (ADD + 4, EXECUTE):
                return
            self.assertEqual(emu.reg_read(arm.UC_ARM64_REG_SP) % 16, 0)
            self.assertEqual(emu.reg_read(arm.UC_ARM64_REG_X0), DATA)
            if pc == ADD + 4:
                pending.append(string(DATA + 0x7000))
                emu.reg_write(arm.UC_ARM64_REG_SP, emu.reg_read(arm.UC_ARM64_REG_SP) + 0x80)
                emu.reg_write(arm.UC_ARM64_REG_X0, 0xdead)  # Add does not return its original context.
            else:
                # An allowed adverse schedule: Info consumes its dependency first
                # if both jobs were incorrectly left in the same parallel batch.
                for task in sorted(pending, key=lambda name: name != 'InitializeInfo'):
                    if task == 'InitializeInfo':
                        self.assertTrue(base_ready, 'Info read a BaseSystem manager before BaseSystem finished')
                    if task == 'InitializeBaseSystem':
                        base_ready = True
                    executed.append(task)
                pending.clear()
            emu.reg_write(arm.UC_ARM64_REG_PC, emu.reg_read(arm.UC_ARM64_REG_LR))

        vm.hook_add(uc.UC_HOOK_CODE, native_call)

        def call(address):
            saved = {index: 0x900000 + index for index in range(19, 30)}
            for index, value in saved.items():
                vm.reg_write(getattr(arm, f'UC_ARM64_REG_X{index}'), value)
            vm.reg_write(arm.UC_ARM64_REG_X0, DATA)
            vm.reg_write(arm.UC_ARM64_REG_SP, STACK + 0xfff0)
            vm.reg_write(arm.UC_ARM64_REG_LR, STOP)
            vm.emu_start(address, STOP, count=2000)
            self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_PC), STOP)
            self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_SP), STACK + 0xfff0)
            for index, value in saved.items():
                self.assertEqual(vm.reg_read(getattr(arm, f'UC_ARM64_REG_X{index}')), value)

        def add(method, klass='Scn.Step.Modules'):
            vm.mem_write(DATA + 0x6000, klass.encode() + b'\0')
            vm.mem_write(DATA + 0x7000, method.encode() + b'\0')
            call(ADD)

        return add, call, pending, executed, put, args

    def test_dependent_setup_waits_but_independent_jobs_stay_queued(self):
        for name, stub, args_offset, execute_prologue in VARIANTS:
            with self.subTest(variant=name):
                add, call, pending, executed, _, _ = self.run_variant(stub, args_offset, execute_prologue)
                add('InitializeBaseSystem')
                add('InitializeInfo')
                add('InitializeDecor')
                self.assertEqual(pending, ['InitializeInfo', 'InitializeDecor'])
                call(EXECUTE)
                self.assertEqual(executed, ['InitializeBaseSystem', 'InitializeInfo', 'InitializeDecor'])

    def test_other_methods_and_classes_do_not_drain_the_queue(self):
        for name, stub, args_offset, execute_prologue in VARIANTS:
            with self.subTest(variant=name):
                add, _, pending, executed, _, _ = self.run_variant(stub, args_offset, execute_prologue)
                for method, klass in [('OnUpdate', 'Scn.Step.Modules'),
                                      ('InitializeBaseSystemExtra', 'Scn.Step.Modules'),
                                      ('InitializeBaseSystem', 'Scn.Step.ModulesExtra'),
                                      ('InitializeBaseSystem', 'Other.Modules')]:
                    add(method, klass)
                self.assertEqual(len(pending), 4)
                self.assertFalse(executed)

    def test_null_instance_or_method_name_does_not_drain_or_fault(self):
        for name, stub, args_offset, execute_prologue in VARIANTS:
            with self.subTest(variant=name):
                _, call, pending, executed, put, args = self.run_variant(stub, args_offset, execute_prologue)
                put(args + 16, 0)
                call(ADD)
                put(args + 16, DATA + 0x7000)
                put(args + 8, 0)
                call(ADD)
                self.assertEqual(len(pending), 2)
                self.assertFalse(executed)


class Emission(unittest.TestCase):
    def _check_variant(self, stub, args_offset, execute_prologue):
        words, sites, puts = [], [], []
        ctx = SimpleNamespace(
            base=ADD,
            others={'execute and wait': EXECUTE, 'task runner': 0x140000},
            here=lambda: CODE + 4 * len(words),
            emit=words.append,
            site=lambda address, original: sites.append((address, original)),
            put=lambda address, insns, reason: puts.append((address, insns, reason)),
        )
        stub(ctx)
        self.assertEqual(sites, [(ADD, 'ff0302d1'), (EXECUTE, execute_prologue)])
        self.assertEqual(len(puts), 1)
        self.assertEqual(puts[0][0], ADD)
        self.assertEqual(puts[0][1], [0x14000000 | (((CODE - ADD) >> 2) & 0x3ffffff)])
        # Verify ldr x8, [x8, #args_offset] is emitted.
        expected_ldr = 0xf9400108 | ((args_offset // 8) << 10)
        self.assertIn(expected_ldr, words)

        for missing in ({'execute and wait': None, 'task runner': 0x140000},
                        {'execute and wait': EXECUTE, 'task runner': None}):
            self._check_missing_companion(stub, missing)

    def _check_missing_companion(self, stub, missing):
        skip_words, skip_puts = [], []
        skip_ctx = SimpleNamespace(
            base=ADD, others=missing, here=lambda: CODE,
            emit=skip_words.append, site=lambda a, o: None,
            put=lambda a, i, r: skip_puts.append((a, i)),
        )
        stub(skip_ctx)
        self.assertFalse(skip_words)
        self.assertFalse(skip_puts)

    def test_emits_stub_for_both_variants_and_skips_missing_companions(self):
        for name, stub, args_offset, execute_prologue in VARIANTS:
            with self.subTest(variant=name):
                self._check_variant(stub, args_offset, execute_prologue)


if __name__ == '__main__':
    unittest.main()
