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


class Locator(unittest.TestCase):
    def test_structural_locator_and_fail_closed_checks(self):
        import nso_asm
        from nso_match import MatchError

        reg_fn, reg_fn2, add_fn, exec_fn, runner_fn = 0x200, 0x300, 0x400, 0x500, 0x600
        vt_va, dyn_va, rela_va = 0x2200, 0x1100, 0x1200

        def mov_const32(reg, val):
            return [0x52800000 | ((val & 0xffff) << 5) | reg, 0x72a00000 | (((val >> 16) & 0xffff) << 5) | reg]

        def ldr_x(rt, rn, off=0):
            return 0xf9400000 | ((off // 8) << 10) | (rn << 5) | rt

        def adrp_add(reg, pc, va):
            return [nso_asm.ADRP(reg, pc, va), nso_asm.ADDI(reg, reg, va & 0xfff)]

        def build(
            *,
            args_offset=0x80,
            exec_args_offset=None,
            add_frame=0x80,
            exec_prologue=0xa9bd57f6,
            hash_reg=22,
            fn_reg=23,
            ctx_reg=8,
            args_reg=8,
            use_ldr_in_runner=False,
            drop_add_hash=False,
            drop_exec_hash=False,
            split_reg_fns=False,
            drop_ldr10=False,
            drop_vt_reloc=False,
            bad_runner_layout=False,
        ):
            if exec_args_offset is None:
                exec_args_offset = args_offset
            r1_words = []
            if not drop_add_hash:
                r1_words.extend(mov_const32(hash_reg, engine_patches._hal_basil_add_hash))
                r1_words.extend(adrp_add(fn_reg, reg_fn + len(r1_words) * 4, add_fn))
            if not drop_exec_hash and not split_reg_fns:
                r1_words.extend(mov_const32(hash_reg, engine_patches._hal_basil_exec_hash))
                r1_words.extend(adrp_add(fn_reg, reg_fn + len(r1_words) * 4, exec_fn))
            r1_words.append(0xd65f03c0)

            r2_words = [0xd65f03c0]
            if split_reg_fns and not drop_exec_hash:
                r2_words = mov_const32(hash_reg, engine_patches._hal_basil_exec_hash)
                r2_words.extend(adrp_add(fn_reg, reg_fn2 + len(r2_words) * 4, exec_fn))
                r2_words.append(0xd65f03c0)

            # Add: sub sp, sp, #add_frame; ldr xCtx, [x0]; adrp+add x11, vt_va; ldr xArgs, [xCtx, #args_offset]; ldp x19, x9, [xArgs]; ldr x10, [xArgs, #0x10]
            add_pro = 0xd10003ff | (add_frame << 10)
            a_words = [add_pro, ldr_x(ctx_reg, 0, 0)]
            a_words.extend(adrp_add(11, add_fn + len(a_words) * 4, vt_va))
            a_words.extend([
                ldr_x(args_reg, ctx_reg, args_offset),
                0xa9402413 | (args_reg << 5),  # ldp x19, x9, [xArgs]
                0xd503201f if drop_ldr10 else ldr_x(10, args_reg, 0x10),
            ])
            a_words += [0xd503201f] * (16 - len(a_words))
            a_words[-1] = 0xd65f03c0

            # ExecuteAndWait: exec_prologue; ldr xCtx, [x0]; ldr xArgs, [xCtx, #exec_args_offset]; ldr x19, [xArgs]
            e_words = [exec_prologue, ldr_x(ctx_reg, 0, 0), ldr_x(args_reg, ctx_reg, exec_args_offset), ldr_x(19, args_reg, 0)]
            e_words += [0xd503201f] * (16 - len(e_words))
            e_words[-1] = 0xd65f03c0

            # task runner: mov x19, x0; ldp/ldr x8, [x19, #0x10]; ldur x8, [x8, #-8]; ldr x1, [x8, #8]; ret
            load_inst = ldr_x(8, 19, 0x10) if use_ldr_in_runner else (0xa9410a68)  # ldp x8, x2, [x19, #0x10]
            ru_words = [
                0xaa0003f3,  # mov x19, x0
                load_inst,
                0xd503201f if bad_runner_layout else 0xf85f8108,  # ldur x8, [x8, #-8]
                0xf9400501,  # ldr x1, [x8, #8]
                0xd65f03c0,
            ]

            funcs = {
                reg_fn: reg_fn + len(r1_words) * 4,
                reg_fn2: reg_fn2 + len(r2_words) * 4,
                add_fn: add_fn + len(a_words) * 4,
                exec_fn: exec_fn + len(e_words) * 4,
                runner_fn: runner_fn + len(ru_words) * 4,
            }
            img = bytearray(0x4000)
            struct.pack_into('<I', img, 4, 0x20)
            img[0x20:0x24] = b'MOD0'
            struct.pack_into('<i', img, 0x24, dyn_va - 0x20)
            for start, words in ((reg_fn, r1_words), (reg_fn2, r2_words), (add_fn, a_words), (exec_fn, e_words), (runner_fn, ru_words)):
                struct.pack_into('<' + 'I' * len(words), img, start, *words)
            relas = [] if drop_vt_reloc else [(vt_va + 0x18, runner_fn)]
            if relas:
                struct.pack_into('<qQqQqQ', img, dyn_va, 7, rela_va, 8, len(relas) * 24, 0, 0)
                for idx, (slot, val) in enumerate(relas):
                    struct.pack_into('<QQq', img, rela_va + idx * 24, slot, 1027, val)
            else:
                struct.pack_into('<qQ', img, dyn_va, 0, 0)
            text_words = memoryview(bytes(img[:0x1000])).cast('I')
            return SimpleNamespace(image=bytes(img), text_end=0x1000, functions=funcs, text=text_words)

        # Positive 1: Forgotten Land layout (args_offset=0x80, ldp in runner).
        add1, f1, oth1 = engine_patches._locate_hal_basil_init(build())
        self.assertEqual(add1, add_fn)
        self.assertEqual(f1, {'args_offset': 0x80, 'add_prologue': 'ff0302d1', 'execute_prologue': 'f657bda9'})
        self.assertEqual(oth1, {'execute and wait': exec_fn, 'task runner': runner_fn})

        # Positive 2: Shifted args_offset=0x90, custom add_frame=0x90, reallocated regs, ldr in runner.
        add2, f2, oth2 = engine_patches._locate_hal_basil_init(build(
            args_offset=0x90, add_frame=0x90, exec_prologue=0xa9bd7bfd,
            hash_reg=24, fn_reg=25, ctx_reg=9, args_reg=10, use_ldr_in_runner=True,
        ))
        self.assertEqual(add2, add_fn)
        self.assertEqual(f2, {'args_offset': 0x90, 'add_prologue': 'ff4302d1', 'execute_prologue': 'fd7bbda9'})
        self.assertEqual(oth2, {'execute and wait': exec_fn, 'task runner': runner_fn})
        # Verify stub emits the dynamic args_offset (0x90) and add_prologue (0xd10243ff).
        emitted, sites = [], []
        ctx = SimpleNamespace(
            base=add2, others=oth2, found=f2,
            here=lambda: CODE + 4 * len(emitted),
            emit=emitted.append,
            site=lambda a, o: sites.append((a, o)),
            put=lambda a, w, r: None,
        )
        engine_patches.hal_basil_initialize_base_system(ctx)
        self.assertEqual(sites, [(add2, 'ff4302d1'), (exec_fn, 'fd7bbda9')])
        self.assertIn(0xf9400108 | ((0x90 // 8) << 10), emitted)
        self.assertIn(0xd10243ff, emitted)

        # Fail-closed rejections on every broken invariant.
        bad_cases = [
            ('drop_add_hash', build(drop_add_hash=True)),
            ('drop_exec_hash', build(drop_exec_hash=True)),
            ('split_reg_fns', build(split_reg_fns=True)),
            ('args_offset_mismatch', build(exec_args_offset=0x88)),
            ('drop_ldr10', build(drop_ldr10=True)),
            ('drop_vt_reloc', build(drop_vt_reloc=True)),
            ('bad_runner_layout', build(bad_runner_layout=True)),
        ]
        for label, bad_mod in bad_cases:
            with self.subTest(label=label):
                with self.assertRaises(MatchError):
                    engine_patches._locate_hal_basil_init(bad_mod)


if __name__ == '__main__':
    unittest.main()
