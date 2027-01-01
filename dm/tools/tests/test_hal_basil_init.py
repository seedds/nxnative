"""Replay the emitted HAL Basil engine patch across Add, task runner, CreateMaster OnSetup, and ExecuteAndWait."""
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
import nso_asm  # noqa: E402

CODE, ADD, EXECUTE, RUNNER, CREATE, ONSETUP, STOP = 0x100000, 0x110000, 0x120000, 0x130000, 0x140000, 0x150000, 0x160000
DATA, SCRATCH, STACK, WORKER_STACK, OTHER_STACK = 0x200000, 0x208000, 0x300000, 0x320000, 0x340000
ONSETUP_CALL_OFF = 0x20
RUNNER_PROLOGUE = 'ff4307d1'  # sub sp, sp, #0x1d0

VARIANTS = [
    ('forgotten_land_args_0x80', 0x80, 'f657bda9'),
    ('dream_buffet_args_0x88', 0x88, 'fd7bbda9'),
]


@unittest.skipIf(uc is None, 'instruction replay needs unicorn')
class Initialization(unittest.TestCase):
    def run_variant(self, args_offset, execute_prologue):
        assert uc is not None
        arm = importlib.import_module('unicorn.arm64_const')
        vm = uc.Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)
        for address, size in ((CODE, 0x70000), (DATA, 0x10000), (STACK, 0x60000)):
            vm.mem_map(address, size)

        def put(address, value):
            vm.mem_write(address, struct.pack('<Q', value))

        def string(address):
            return bytes(vm.mem_read(address, 128)).split(b'\0', 1)[0].decode()

        context, args, owner, instance = DATA + 0x1000, DATA + 0x2000, DATA + 0x3000, DATA + 0x4020
        task_obj = DATA + 0x4800
        put(DATA, context)
        put(context + args_offset, args)
        put(args, owner)
        put(args + 8, instance)
        put(args + 16, DATA + 0x7000)
        put(instance - 8, DATA + 0x5000)
        put(DATA + 0x5008, DATA + 0x6000)
        put(task_obj + 0x10, instance)

        vm.mem_write(ADD, bytes.fromhex('ff0302d1'))  # sub sp, sp, #0x80
        vm.mem_write(EXECUTE, bytes.fromhex(execute_prologue))
        vm.mem_write(RUNNER, bytes.fromhex(RUNNER_PROLOGUE))
        onsetup_call = CREATE + ONSETUP_CALL_OFF
        vm.mem_write(onsetup_call - 4, struct.pack('<I', nso_asm.STP_PRE(29, 30, 31, -0x10)))
        vm.mem_write(onsetup_call, struct.pack('<I', nso_asm.BL(onsetup_call, ONSETUP)))
        vm.mem_write(onsetup_call + 4, struct.pack('<II', nso_asm.LDP_POST(29, 30, 31, 0x10), 0xd65f03c0))

        words = []

        def put_site(address, instructions, reason):
            vm.mem_write(address, struct.pack('<' + 'I' * len(instructions), *instructions))

        found = {
            'args_offset': args_offset,
            'add_prologue': 'ff0302d1',
            'execute_prologue': execute_prologue,
            'runner_prologue': RUNNER_PROLOGUE,
            'onsetup_call_off': ONSETUP_CALL_OFF,
        }
        ctx = SimpleNamespace(
            base=ADD,
            others={
                'execute and wait': EXECUTE,
                'task runner': RUNNER,
                'create master': CREATE,
                'ui onsetup': ONSETUP,
            },
            found=found,
            scratch=SCRATCH,
            here=lambda: CODE + 4 * len(words),
            emit=words.append,
            site=lambda address, original: self.assertEqual(
                bytes(vm.mem_read(address, len(bytes.fromhex(original)))), bytes.fromhex(original)
            ),
            put=put_site,
        )
        engine_patches.hal_basil_initialize_base_system(ctx)
        if words:
            vm.mem_write(CODE, struct.pack('<' + 'I' * len(words), *words))

        pending, executed, onsetup_ran = [], [], []
        state = {'base_ready': False, 'replace_tex_ready': False, 'create_in_base': False, 'other_thread_master': 0}

        def invoke_in_vm(entry, x0_val, stack_top):
            saved_regs = {r: vm.reg_read(r) for r in (
                arm.UC_ARM64_REG_X0, arm.UC_ARM64_REG_X8, arm.UC_ARM64_REG_X9, arm.UC_ARM64_REG_X10,
                arm.UC_ARM64_REG_X11, arm.UC_ARM64_REG_X16, arm.UC_ARM64_REG_X17,
                arm.UC_ARM64_REG_X19, arm.UC_ARM64_REG_X20, arm.UC_ARM64_REG_X21, arm.UC_ARM64_REG_X29,
                arm.UC_ARM64_REG_X30, arm.UC_ARM64_REG_SP, arm.UC_ARM64_REG_PC,
            )}
            vm.reg_write(arm.UC_ARM64_REG_X0, x0_val)
            vm.reg_write(arm.UC_ARM64_REG_SP, stack_top)
            vm.reg_write(arm.UC_ARM64_REG_LR, STOP)
            vm.emu_start(entry, STOP, count=4000)
            self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_PC), STOP)
            self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_SP), stack_top)
            for r, val in saved_regs.items():
                vm.reg_write(r, val)

        def native_call(emu, pc, size, user):
            if pc == ADD + 4:
                self.assertEqual(emu.reg_read(arm.UC_ARM64_REG_SP) % 16, 0)
                self.assertEqual(emu.reg_read(arm.UC_ARM64_REG_X0), DATA)
                pending.append((string(DATA + 0x7000), bytes(vm.mem_read(DATA + 0x6000, 64)).split(b'\0', 1)[0].decode()))
                emu.reg_write(arm.UC_ARM64_REG_SP, emu.reg_read(arm.UC_ARM64_REG_SP) + 0x80)
                emu.reg_write(arm.UC_ARM64_REG_X0, 0xdead)
                emu.reg_write(arm.UC_ARM64_REG_PC, emu.reg_read(arm.UC_ARM64_REG_LR))
            elif pc == EXECUTE + 4:
                self.assertEqual(emu.reg_read(arm.UC_ARM64_REG_SP) % 16, 0)
                self.assertEqual(emu.reg_read(arm.UC_ARM64_REG_X0), DATA)
                # Adverse schedule: run InitializeInfo before any other queued task.
                batch = sorted(pending, key=lambda item: item[0] != 'InitializeInfo')
                pending.clear()
                for task_name, klass_name in batch:
                    vm.mem_write(DATA + 0x6000, klass_name.encode() + b'\0')
                    vm.mem_write(DATA + 0x7000, task_name.encode() + b'\0')
                    state['cur_task'] = task_name
                    invoke_in_vm(RUNNER, task_obj, WORKER_STACK + 0xfff0)
                emu.reg_write(arm.UC_ARM64_REG_SP, emu.reg_read(arm.UC_ARM64_REG_SP) + 0x30)
                emu.reg_write(arm.UC_ARM64_REG_PC, emu.reg_read(arm.UC_ARM64_REG_LR))
            elif pc == RUNNER + 4:
                self.assertEqual(emu.reg_read(arm.UC_ARM64_REG_SP) % 16, 0)
                task_name = state['cur_task']
                if task_name == 'InitializeBaseSystem':
                    state['base_ready'] = True
                    if state['create_in_base']:
                        # Call CreateMaster's OnSetup site on the SAME worker stack (offset -0x300).
                        cur_sp = emu.reg_read(arm.UC_ARM64_REG_SP)
                        invoke_in_vm(onsetup_call - 4, 0xaaaa0001, cur_sp - 0x300)
                        if state['other_thread_master']:
                            # Unrelated thread on a disjoint stack must NOT be deferred.
                            invoke_in_vm(onsetup_call - 4, state['other_thread_master'], OTHER_STACK + 0xfff0)
                elif task_name == 'InitializeInfo':
                    self.assertTrue(state['base_ready'], 'Info read BaseSystem manager before BaseSystem finished')
                    state['replace_tex_ready'] = True
                    cur_sp = emu.reg_read(arm.UC_ARM64_REG_SP)
                    invoke_in_vm(onsetup_call - 4, 0xbbbb0002, cur_sp - 0x300)
                executed.append(task_name)
                emu.reg_write(arm.UC_ARM64_REG_SP, emu.reg_read(arm.UC_ARM64_REG_SP) + 0x1d0)
                emu.reg_write(arm.UC_ARM64_REG_PC, emu.reg_read(arm.UC_ARM64_REG_LR))
            elif pc == ONSETUP:
                self.assertEqual(emu.reg_read(arm.UC_ARM64_REG_SP) % 16, 0)
                master = emu.reg_read(arm.UC_ARM64_REG_X0)
                if master == 0xaaaa0001:
                    self.assertTrue(
                        state['replace_tex_ready'],
                        'AdviceWindow.MasterImpl OnSetup ran before InitializeInfo created ReplaceTextureMaster',
                    )
                onsetup_ran.append(master)
                emu.reg_write(arm.UC_ARM64_REG_PC, emu.reg_read(arm.UC_ARM64_REG_LR))

        vm.hook_add(uc.UC_HOOK_CODE, native_call)

        def call(address):
            saved = {index: 0x900000 + index for index in range(19, 30)}
            for index, value in saved.items():
                vm.reg_write(getattr(arm, f'UC_ARM64_REG_X{index}'), value)
            vm.reg_write(arm.UC_ARM64_REG_X0, DATA)
            vm.reg_write(arm.UC_ARM64_REG_SP, STACK + 0xfff0)
            vm.reg_write(arm.UC_ARM64_REG_LR, STOP)
            vm.emu_start(address, STOP, count=8000)
            self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_PC), STOP)
            self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_SP), STACK + 0xfff0)
            for index, value in saved.items():
                self.assertEqual(vm.reg_read(getattr(arm, f'UC_ARM64_REG_X{index}')), value)

        def add(method, klass='Scn.Step.Modules'):
            vm.mem_write(DATA + 0x6000, klass.encode() + b'\0')
            vm.mem_write(DATA + 0x7000, method.encode() + b'\0')
            call(ADD)

        return add, call, pending, executed, onsetup_ran, state, put, args, owner

    def test_dependent_setup_waits_and_defers_base_system_ui_onsetup_until_info_finishes(self):
        for name, args_offset, execute_prologue in VARIANTS:
            with self.subTest(variant=name):
                add, call, pending, executed, onsetup_ran, state, put, args, owner = self.run_variant(
                    args_offset, execute_prologue
                )
                state['create_in_base'] = True
                state['other_thread_master'] = 0xcccc0003
                add('InitializeBaseSystem')
                # BaseSystem finished, other thread's master ran immediately, AdviceWindow (0xaaaa0001) is deferred.
                self.assertEqual(executed, ['InitializeBaseSystem'])
                self.assertEqual(onsetup_ran, [0xcccc0003])

                # An unrelated Parallel.Manager queue calling ExecuteAndWait must NOT flush our deferred OnSetup.
                put(args, owner + 0x400)
                call(EXECUTE)
                self.assertEqual(onsetup_ran, [0xcccc0003])
                put(args, owner)

                add('InitializeInfo')
                add('InitializeDecor')
                self.assertEqual([t for t, _ in pending], ['InitializeInfo', 'InitializeDecor'])
                call(EXECUTE)
                self.assertEqual(executed, ['InitializeBaseSystem', 'InitializeInfo', 'InitializeDecor'])
                # Info's own OnSetup ran during InitializeInfo, then deferred AdviceWindow flushed after ExecuteAndWait.
                self.assertEqual(onsetup_ran, [0xcccc0003, 0xbbbb0002, 0xaaaa0001])

    def test_other_methods_and_classes_do_not_drain_the_queue(self):
        for name, args_offset, execute_prologue in VARIANTS:
            with self.subTest(variant=name):
                add, _, pending, executed, _, _, _, _, _ = self.run_variant(args_offset, execute_prologue)
                for method, klass in [('OnUpdate', 'Scn.Step.Modules'),
                                      ('InitializeBaseSystemExtra', 'Scn.Step.Modules'),
                                      ('InitializeBaseSystem', 'Scn.Step.ModulesExtra'),
                                      ('InitializeBaseSystem', 'Other.Modules')]:
                    add(method, klass)
                self.assertEqual(len(pending), 4)
                self.assertFalse(executed)

    def test_null_instance_or_method_name_does_not_drain_or_fault(self):
        for name, args_offset, execute_prologue in VARIANTS:
            with self.subTest(variant=name):
                _, call, pending, executed, _, _, put, args, _ = self.run_variant(args_offset, execute_prologue)
                put(args + 16, 0)
                call(ADD)
                put(args + 16, DATA + 0x7000)
                put(args + 8, 0)
                call(ADD)
                self.assertEqual(len(pending), 2)
                self.assertFalse(executed)


class Emission(unittest.TestCase):
    def _check_variant(self, args_offset, execute_prologue):
        words, sites, puts = [], [], []
        onsetup_call = CREATE + ONSETUP_CALL_OFF
        ctx = SimpleNamespace(
            base=ADD,
            others={
                'execute and wait': EXECUTE,
                'task runner': RUNNER,
                'create master': CREATE,
                'ui onsetup': ONSETUP,
            },
            found={
                'args_offset': args_offset,
                'add_prologue': 'ff0302d1',
                'execute_prologue': execute_prologue,
                'runner_prologue': RUNNER_PROLOGUE,
                'onsetup_call_off': ONSETUP_CALL_OFF,
            },
            scratch=SCRATCH,
            here=lambda: CODE + 4 * len(words),
            emit=words.append,
            site=lambda address, original: sites.append((address, original)),
            put=lambda address, insns, reason: puts.append((address, insns, reason)),
        )
        engine_patches.hal_basil_initialize_base_system(ctx)
        expected_bl = struct.pack('<I', nso_asm.BL(onsetup_call, ONSETUP)).hex()
        self.assertEqual(sites, [(ADD, 'ff0302d1'), (EXECUTE, execute_prologue), (RUNNER, RUNNER_PROLOGUE), (onsetup_call, expected_bl)])
        self.assertEqual(len(puts), 4)
        self.assertEqual([p[0] for p in puts], [ADD, RUNNER, onsetup_call, EXECUTE])
        expected_ldr = 0xf9400108 | ((args_offset // 8) << 10)
        self.assertIn(expected_ldr, words)

        for key in ('execute and wait', 'task runner', 'create master', 'ui onsetup'):
            missing = dict(ctx.others)
            missing[key] = None
            self._check_missing_companion(ctx.found, missing, SCRATCH)
        self._check_missing_companion(ctx.found, ctx.others, 0)

    def _check_missing_companion(self, found, others, scratch):
        skip_words, skip_puts = [], []
        skip_ctx = SimpleNamespace(
            base=ADD, others=others, found=found, scratch=scratch, here=lambda: CODE,
            emit=skip_words.append, site=lambda a, o: None,
            put=lambda a, i, r: skip_puts.append((a, i)),
        )
        engine_patches.hal_basil_initialize_base_system(skip_ctx)
        self.assertFalse(skip_words)
        self.assertFalse(skip_puts)

    def test_emits_stub_for_both_variants_and_skips_missing_companions(self):
        for name, args_offset, execute_prologue in VARIANTS:
            with self.subTest(variant=name):
                self._check_variant(args_offset, execute_prologue)


class Locator(unittest.TestCase):
    def test_structural_locator_and_fail_closed_checks(self):
        from nso_match import MatchError

        reg_fn, reg_fn2, add_fn, exec_fn, runner_fn, create_fn, onsetup_fn = 0x200, 0x300, 0x400, 0x500, 0x600, 0x700, 0x800
        vt_va, dyn_va, rela_va, str_va = 0x2200, 0x1100, 0x1200, 0x1500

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
            runner_prologue=0xd10743ff,
            hash_reg=22,
            fn_reg=23,
            ctx_reg=8,
            args_reg=8,
            use_ldr_in_runner=False,
            drop_add_hash=False,
            drop_exec_hash=False,
            drop_cm_hash=False,
            split_reg_fns=False,
            drop_ldr10=False,
            drop_vt_reloc=False,
            bad_runner_layout=False,
            drop_onsetup_str=False,
            extra_onsetup_call=False,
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
            if not drop_cm_hash:
                r1_words.extend(mov_const32(hash_reg, engine_patches._hal_basil_create_master_hash))
                r1_words.extend(adrp_add(fn_reg, reg_fn + len(r1_words) * 4, create_fn))
            r1_words.append(0xd65f03c0)

            r2_words = [0xd65f03c0]
            if split_reg_fns and not drop_exec_hash:
                r2_words = mov_const32(hash_reg, engine_patches._hal_basil_exec_hash)
                r2_words.extend(adrp_add(fn_reg, reg_fn2 + len(r2_words) * 4, exec_fn))
                r2_words.append(0xd65f03c0)

            add_pro = 0xd10003ff | (add_frame << 10)
            a_words = [add_pro, ldr_x(ctx_reg, 0, 0)]
            a_words.extend(adrp_add(11, add_fn + len(a_words) * 4, vt_va))
            a_words.extend([
                ldr_x(args_reg, ctx_reg, args_offset),
                0xa9402413 | (args_reg << 5),
                0xd503201f if drop_ldr10 else ldr_x(10, args_reg, 0x10),
            ])
            a_words += [0xd503201f] * (16 - len(a_words))
            a_words[-1] = 0xd65f03c0

            e_words = [exec_prologue, ldr_x(ctx_reg, 0, 0), ldr_x(args_reg, ctx_reg, exec_args_offset), ldr_x(19, args_reg, 0)]
            e_words += [0xd503201f] * (16 - len(e_words))
            e_words[-1] = 0xd65f03c0

            load_inst = ldr_x(8, 19, 0x10) if use_ldr_in_runner else 0xa9410a68
            ru_words = [
                runner_prologue,
                0xaa0003f3,  # mov x19, x0
                load_inst,
                0xd503201f if bad_runner_layout else 0xf85f8108,
                0xf9400501,
                0xd65f03c0,
            ]

            cm_words = [0xd503201f, 0xd503201f, nso_asm.BL(create_fn + 8, onsetup_fn), 0xd65f03c0]
            if extra_onsetup_call:
                cm_words.insert(3, nso_asm.BL(create_fn + 12, onsetup_fn))

            os_words = [0xd10703ff]
            os_words.extend(adrp_add(0, onsetup_fn + 4, str_va))
            os_words.append(0xd65f03c0)

            funcs = {
                reg_fn: reg_fn + len(r1_words) * 4,
                reg_fn2: reg_fn2 + len(r2_words) * 4,
                add_fn: add_fn + len(a_words) * 4,
                exec_fn: exec_fn + len(e_words) * 4,
                runner_fn: runner_fn + len(ru_words) * 4,
                create_fn: create_fn + len(cm_words) * 4,
                onsetup_fn: onsetup_fn + len(os_words) * 4,
            }
            img = bytearray(0x4000)
            struct.pack_into('<I', img, 4, 0x20)
            img[0x20:0x24] = b'MOD0'
            struct.pack_into('<i', img, 0x24, dyn_va - 0x20)
            if not drop_onsetup_str:
                img[str_va:str_va + len(engine_patches._hal_basil_onsetup_fmt)] = engine_patches._hal_basil_onsetup_fmt
            for start, words in (
                (reg_fn, r1_words), (reg_fn2, r2_words), (add_fn, a_words),
                (exec_fn, e_words), (runner_fn, ru_words), (create_fn, cm_words), (onsetup_fn, os_words),
            ):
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

        add1, f1, oth1 = engine_patches._locate_hal_basil_init(build())
        self.assertEqual(add1, add_fn)
        self.assertEqual(f1, {
            'args_offset': 0x80, 'add_prologue': 'ff0302d1', 'execute_prologue': 'f657bda9',
            'runner_prologue': 'ff4307d1', 'onsetup_call_off': 8,
        })
        self.assertEqual(oth1, {'execute and wait': exec_fn, 'task runner': runner_fn, 'create master': create_fn, 'ui onsetup': onsetup_fn})

        add2, f2, oth2 = engine_patches._locate_hal_basil_init(build(
            args_offset=0x90, add_frame=0x90, exec_prologue=0xa9bd7bfd, runner_prologue=0xd10783ff,
            hash_reg=24, fn_reg=25, ctx_reg=9, args_reg=10, use_ldr_in_runner=True,
        ))
        self.assertEqual(add2, add_fn)
        self.assertEqual(f2, {
            'args_offset': 0x90, 'add_prologue': 'ff4302d1', 'execute_prologue': 'fd7bbda9',
            'runner_prologue': 'ff8307d1', 'onsetup_call_off': 8,
        })
        emitted, sites = [], []
        ctx = SimpleNamespace(
            base=add2, others=oth2, found=f2, scratch=SCRATCH,
            here=lambda: CODE + 4 * len(emitted),
            emit=emitted.append,
            site=lambda a, o: sites.append((a, o)),
            put=lambda a, w, r: None,
        )
        engine_patches.hal_basil_initialize_base_system(ctx)
        self.assertEqual(sites[:3], [(add2, 'ff4302d1'), (exec_fn, 'fd7bbda9'), (runner_fn, 'ff8307d1')])
        self.assertIn(0xf9400108 | ((0x90 // 8) << 10), emitted)
        self.assertIn(0xd10243ff, emitted)
        self.assertIn(0xd10783ff, emitted)

        bad_cases = [
            ('drop_add_hash', build(drop_add_hash=True)),
            ('drop_exec_hash', build(drop_exec_hash=True)),
            ('drop_cm_hash', build(drop_cm_hash=True)),
            ('split_reg_fns', build(split_reg_fns=True)),
            ('args_offset_mismatch', build(exec_args_offset=0x88)),
            ('drop_ldr10', build(drop_ldr10=True)),
            ('drop_vt_reloc', build(drop_vt_reloc=True)),
            ('bad_runner_prologue', build(runner_prologue=0xd503201f)),
            ('bad_runner_layout', build(bad_runner_layout=True)),
            ('drop_onsetup_str', build(drop_onsetup_str=True)),
            ('extra_onsetup_call', build(extra_onsetup_call=True)),
        ]
        for label, bad_mod in bad_cases:
            with self.subTest(label=label):
                with self.assertRaises(MatchError):
                    engine_patches._locate_hal_basil_init(bad_mod)


if __name__ == '__main__':
    unittest.main()
