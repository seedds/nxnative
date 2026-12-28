"""Sword/Shield send-out matching and ARM64 pose replay without game files."""
import importlib
import importlib.util
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine_patches
import nso_asm as asm


def fixture(update=0x5000, slot=0xc8, model=8, temp=9):
    image = bytearray(0x10000)
    words = memoryview(image).cast('I')
    constructor = update - 0x400
    setters = (0x1120, 0x1240, 0x1360)
    functions = {}

    def put(start, instructions):
        functions[start] = start + 4 * len(instructions)
        struct.pack_into(f'<{len(instructions)}I', image, start, *instructions)

    def address(site, target):
        return [asm.ADRP(temp, site, target), asm.ADDI(temp, temp, target & 4095)]

    for setter, field in zip(setters, (12, 14, 18), strict=True):
        put(setter, [asm.LDRX(model, 0), asm.LDRX(temp, 1, 1), asm.STRX(temp, model, field + 1),
                     asm.LDRX(temp, 1), asm.STRX(temp, model, field), 0xd65f03c0])
    put(constructor, address(constructor, setters[2]) + address(constructor + 8, setters[1]))
    body = [asm.MOVX(19, 0), *address(update + 4, setters[0])]
    for delta in (0, 0x40, 0x20):
        member = (slot + delta) // 8
        body.extend([asm.LDRX(20, 19, member), 0xb4000314, 0x2956a688, 0x1100052a, 0x6b0a011f,
                     0x1a89b509, 0xb900ba89, 0x340000a8, 0x1e220120, 0x1e220101, 0x1e211808])
        branch = update + 4 * len(body)
        padding = 1 if delta else slot // 8
        body.append(asm.B(branch, branch + 4 + padding * 4))
        body.extend([asm.NOP] * padding)
        body.extend([0x3dc02680, 0xb940b288])
        body.extend([asm.ADRP(21, update + 4 * len(body), 0x2000), 0xd37df116, asm.NOP, 0x3dc02a80,
                     asm.NOP, asm.LDRX(21, 21), 0xf8766aa8, asm.NOP, asm.BLR(8), asm.STRX(31, 19, member)])
    put(update, body)
    put(0x3000, [0xd65f03c0])
    module = SimpleNamespace(image=image, text=words, text_end=len(image), functions=functions)
    return module, [(update, body[0])], {update: {constructor}}, {0x2000: 0x2100, 0x2100: 0x3000}


class SendOut(unittest.TestCase):
    def test_match_by_layout_and_pure_setters(self):
        locate = engine_patches._swsh_send_out
        for update, slot, model, temp in ((0x5000, 0xc8, 8, 9), (0x7f00, 0xd0, 12, 14)):
            args = fixture(update, slot, model, temp)
            self.assertEqual(locate(*args), (0, slot, tuple(address - update for address in (0x1120, 0x1240, 0x1360))))
            self.assertIsNone(locate(args[0], args[1] * 2, *args[2:]))
            args[2][update].add(0x1000)
            self.assertIsNone(locate(*args))
        for address in (0x1120, 0x1240, 0x1360, 0x3000, 0x500c):
            args = fixture()
            args[0].text[address // 4] = asm.NOP
            self.assertIsNone(locate(*args))

    @unittest.skipUnless(importlib.util.find_spec('unicorn'), 'ARM64 replay needs unicorn')
    def test_only_pose_changes_on_skipped_steps(self):
        uc = importlib.import_module('unicorn')
        arm = importlib.import_module('unicorn.arm64_const')
        vm = uc.Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)
        vm.mem_map(0, 0x50000)
        args = fixture()
        vm.mem_write(0, bytes(args[0].image))
        rule = engine_patches.sword_shield_battle_timing
        found = dict(rule['reviewed'][0], counted_words=(asm.NOP,) * 5, send_out=engine_patches._swsh_send_out(*args))
        others = {label: 0x2000 + index * 0x1000 for index, label in enumerate(rule['others'])}
        code = []

        def put(site, instructions, reason):
            vm.mem_write(site, struct.pack('<I', *instructions))

        rule['stub'](SimpleNamespace(base=0x10000, others=others, found=found, scratch=0x30008,
                                     fps_mode=0x30000, site=lambda *args: None, put=put, emit=code.append,
                                     here=lambda: 0x20000 + 4 * len(code)))
        vm.mem_write(0x20000, struct.pack(f'<{len(code)}I', *code))
        task, curve, model, stack, stop = 0x31000, 0x32000, 0x33000, 0x40000, 0x41000
        # The original function body has a distinct return value for this test.
        vm.mem_write(others['counted_0'] + 4, struct.pack('<II', 0x52800020, 0xd65f03c0))

        def run(step=0, fps=60, function='counted_0'):
            vm.mem_write(0x30000, bytes([fps == 60]))
            vm.reg_write(arm.UC_ARM64_REG_SP, stack)
            vm.reg_write(arm.UC_ARM64_REG_LR, stop)
            vm.reg_write(arm.UC_ARM64_REG_X0, task)
            vm.reg_write(arm.UC_ARM64_REG_W1, step)
            vm.emu_start(others[function], stop, count=200)
            self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_PC), stop)
            self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_SP), stack)
            return vm.reg_read(arm.UC_ARM64_REG_X0)

        self.assertEqual(run(), 1)  # spawn, even on a zero step
        self.assertEqual(run(step=1), 1)
        for offset, setter, duration, field in ((0xc8, 0x1120, 5, 96), (0xe8, 0x1240, 7, 112), (0x108, 0x1360, 7, 144)):
            vm.mem_write(task + offset, struct.pack('<Q', curve))
            vm.mem_write(curve + 0x10, struct.pack('<Q', setter))
            vm.mem_write(curve + 0x30, struct.pack('<Q', model))
            vm.mem_write(curve + 0x90, struct.pack('<8f', 0, 2, 3, 9, duration, 2, 3 - duration, 9))
            for elapsed in range(duration + 2):
                vm.mem_write(curve + 0xb0, struct.pack('<III', 0, duration, elapsed))
                before = vm.mem_read(task, 0x2100)
                self.assertEqual(run(), task)
                if 0 < elapsed < duration:
                    struct.pack_into('<4f', before, model - task + field, elapsed + 0.5, 2, 2.5 - elapsed, 0)
                self.assertEqual(vm.mem_read(task, 0x2100), before)
            vm.mem_write(task + offset, bytes(8))

        vm.mem_write(task + 0x108, struct.pack('<Q', curve))
        for selector, duration, setter, fps, function in (
            (1, 7, 0x1360, 60, 'counted_0'), (0, 8, 0x1360, 60, 'counted_0'),
            (0, 7, 0x1240, 60, 'counted_0'), (0, 7, 0x1360, 30, 'counted_0'),
            (0, 7, 0x1360, 60, 'counted_1'),
        ):
            vm.mem_write(curve + 0x10, struct.pack('<Q', setter))
            vm.mem_write(curve + 0xb0, struct.pack('<III', selector, duration, 2))
            before = vm.mem_read(task, 0x2100)
            run(fps=fps, function=function)
            self.assertEqual(vm.mem_read(task, 0x2100), before)
