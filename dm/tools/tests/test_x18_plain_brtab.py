"""Unit tests for site_plain x18_readonly/x18_writeonly elision and site_br_tab >8 binary search."""
import ast
import struct
import unittest

from dm.tools.tests import test_x18_sysreg as slots

SITE = slots.SITE
PATCH = slots.PATCH_BASE
KEY = slots.KEY_PAGE
TSD = slots.TSD
K18 = slots.SLOT['K18']
STACK = slots.STACK

scope = dict(slots.scope, patch=bytearray(), fix=[], text_end=0x200000)
functions = {'here', 'emit', 'emit_key_addr', 'emit_slot_addr', 'subst', 'sp_delta',
             'x18_readonly', 'x18_writeonly', 'site_plain', 'site_br_tab'}
constants = {'SELECT_WRITES'}
nodes: list[ast.stmt] = [
    n for n in slots.tree.body
    if (isinstance(n, ast.FunctionDef) and n.name in functions)
    or (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in constants for t in n.targets))
]
exec(compile(ast.Module(body=nodes, type_ignores=[]), str(slots.TOOLS / 'patch_nso.py'), 'exec'), scope)


def dis_word(word: int, addr: int = SITE):
    return scope['dis'](word, addr)


def emit_plain(word: int, addr: int = SITE):
    scope['patch'].clear()
    scope['fix'].clear()
    ins = dis_word(word, addr)
    start = scope['site_plain'](ins)
    raw = bytes(scope['patch'])
    decoded = list(slots.md.disasm(raw, start))
    return ins, start, raw, decoded


def sim_br_tab(raw: bytes, start: int, guest_x18: int) -> tuple[str, int, int]:
    """Simulate site_br_tab from the first ADRP after the K18 load; returns ('branch', target, steps) or ('brk', imm, steps)."""
    insns = {ins.address: ins for ins in slots.md.disasm(raw, start)}
    # Advance past prologue: stur x16, stur x17, mrs x16, adrp/add/ldr/add (slot addr), ldr x16,[x16]
    pc = start
    while insns[pc].mnemonic != 'ldr' or insns[pc].op_str != 'x16, [x16]':
        pc += 4
    pc += 4
    x16 = guest_x18
    x17 = 0
    z_flag = False
    hi_flag = False
    steps = 0
    while steps < 256:
        steps += 1
        ins = insns[pc]
        m = ins.mnemonic
        w = struct.unpack('<I', ins.bytes)[0]
        if m == 'adrp':
            immhi = (w >> 5) & 0x7FFFF
            immlo = (w >> 29) & 0x3
            imm = (immhi << 2) | immlo
            if imm & (1 << 20):
                imm -= 1 << 21
            x17 = ((pc & ~0xFFF) + (imm << 12)) & 0xFFFFFFFFFFFFFFFF
            pc += 4
        elif m == 'add':
            imm12 = (w >> 10) & 0xFFF
            x17 = (x17 + imm12) & 0xFFFFFFFFFFFFFFFF
            pc += 4
        elif m == 'cmp':
            z_flag = (x16 == x17)
            hi_flag = (x16 > x17)
            pc += 4
        elif m == 'b.eq':
            imm19 = (w >> 5) & 0x7FFFF
            if imm19 & (1 << 18):
                imm19 -= 1 << 19
            pc = (pc + imm19 * 4) if z_flag else (pc + 4)
        elif m == 'b.hi':
            imm19 = (w >> 5) & 0x7FFFF
            if imm19 & (1 << 18):
                imm19 -= 1 << 19
            pc = (pc + imm19 * 4) if hi_flag else (pc + 4)
        elif m == 'ldur':
            pc += 4
        elif m == 'b':
            imm26 = w & 0x3FFFFFF
            if imm26 & (1 << 25):
                imm26 -= 1 << 26
            return ('branch', pc + imm26 * 4, steps)
        elif m == 'brk':
            return ('brk', (w >> 5) & 0xFFFF, steps)
        else:
            raise AssertionError(f'unexpected instruction at {pc:#x}: {m} {ins.op_str}')
    raise AssertionError('exceeded step limit in site_br_tab simulation')


class TestX18PlainClassification(unittest.TestCase):
    def test_readonly_positive(self):
        # cmp x18, x0 | tst x18, #1 | str x18, [x0, #8] | stp x18, x1, [x0] | stlr x18, [x0] |
        # add x0, x18, #4 | mov x0, x18 | ldr x0, [x18, #8] | prfm pldl1keep, [x18]
        words = [
            0xEB00025F,   # cmp x18, x0
            0xF240025F,   # tst x18, #1
            0xF9000412,   # str x18, [x0, #8]
            0xA9000412,   # stp x18, x1, [x0]
            0xC89FFC12,   # stlr x18, [x0]
            0x91001240,   # add x0, x18, #4
            0xAA1203E0,   # mov x0, x18
            0xF9400640,   # ldr x0, [x18, #8]
            0xF9800240,   # prfm pldl1keep, [x18]
        ]
        for w in words:
            ins = dis_word(w)
            with self.subTest(ins=f'{ins.mnemonic} {ins.op_str}'):
                self.assertTrue(scope['x18_readonly'](ins))
                self.assertFalse(scope['x18_writeonly'](ins))

    def test_writeonly_positive(self):
        # mov x18, x0 | add x18, x0, x1 | adds w18, w0, w1 | ldr x18, [x0, #8] |
        # ldrb w18, [x0] | movz x18, #0x1234 | csel x18, x0, x1, eq | ubfx x18, x0, #4, #8
        words = [
            0xAA0003F2,   # mov x18, x0
            0x8B010012,   # add x18, x0, x1
            0x2B010012,   # adds w18, w0, w1
            0xF9400412,   # ldr x18, [x0, #8]
            0x39400012,   # ldrb w18, [x0]
            0xD2824692,   # movz x18, #0x1234
            0x9A810012,   # csel x18, x0, x1, eq
            0xD3442C12,   # ubfx x18, x0, #4, #8
        ]
        for w in words:
            ins = dis_word(w)
            with self.subTest(ins=f'{ins.mnemonic} {ins.op_str}'):
                self.assertFalse(scope['x18_readonly'](ins))
                self.assertTrue(scope['x18_writeonly'](ins))

    def test_rmw_and_writeback_are_neither(self):
        # Must keep BOTH load and store-back:
        words = [
            0x91000652,   # add x18, x18, #1 (reads and writes x18)
            0xF9400252,   # ldr x18, [x18] (reads x18 as base and writes x18)
            0xF8008E40,   # str x0, [x18, #8]! (pre-index writeback updates x18)
            0xF8008640,   # str x0, [x18], #8 (post-index writeback updates x18)
            0xF8408C12,   # ldr x18, [x0, #8]! (writeback)
            0xF2824692,   # movk x18, #0x1234 (partial overwrite preserves other 48 bits)
            0xB3401C12,   # bfi x18, x0, #0, #8 (partial overwrite)
            0xA9404820,   # ldp x0, x18, [x1] (writes x18 as second destination)
            0xC8127C20,   # stxr w18, x0, [x1] (writes status into w18)
        ]
        for w in words:
            ins = dis_word(w)
            with self.subTest(ins=f'{ins.mnemonic} {ins.op_str}'):
                self.assertFalse(scope['x18_readonly'](ins))
                self.assertFalse(scope['x18_writeonly'](ins))

    def test_site_plain_trampoline_omits_dead_load_or_store(self):
        # RMW (add x18, x18, #1): both load and store present
        _, _, _, rmw = emit_plain(0x91000652)
        # RO (add x0, x18, #4): 1 instruction shorter than RMW (no STRX store-back)
        _, _, _, ro = emit_plain(0x91001240)
        # WO (add x18, x0, x1): 1 instruction shorter than RMW (no LDRX load)
        _, _, _, wo = emit_plain(0x8B010012)
        self.assertEqual(len(ro), len(rmw) - 1)
        self.assertEqual(len(wo), len(rmw) - 1)
        # Verify no instruction in any emitted trampoline names x18/w18
        for group in (rmw, ro, wo):
            for ins in group:
                self.assertNotRegex(ins.op_str, r'\b[xw]18\b')


class TestSiteBrTabBinarySearch(unittest.TestCase):
    def test_small_linear_and_large_bst_tables(self):
        br_x18 = dis_word(0xD61F0240, SITE)
        for n in (1, 4, 8, 9, 17, 32, 65):
            # Include unsorted order and duplicates; span multiple 4 KiB pages
            targets = [0x40000 + k * 0x134 for k in range(n)]
            noisy = list(reversed(targets)) + targets[: min(3, n)]
            scope['patch'].clear()
            scope['fix'].clear()
            # Pre-populate patch with a non-zero prefix to verify offset math is relative to full buffer
            scope['patch'].extend(b'\x1f\x20\x03\xd5' * 3)
            start = scope['site_br_tab'](br_x18, noisy)
            raw = bytes(scope['patch'][start - PATCH:])
            insns = list(slots.md.disasm(raw, start))
            has_bhi = any(i.mnemonic == 'b.hi' for i in insns)
            with self.subTest(n=n):
                self.assertEqual(has_bhi, n > 8)
                max_steps = 0
                for t in targets:
                    kind, dest, steps = sim_br_tab(raw, start, t)
                    self.assertEqual((kind, dest), ('branch', t))
                    max_steps = max(max_steps, steps)
                # Out-of-range values below min, between entries, and above max must trap with brk #0x18
                for miss in (targets[0] - 4, targets[len(targets) // 2] + 4, targets[-1] + 4):
                    kind, imm, _ = sim_br_tab(raw, start, miss)
                    self.assertEqual((kind, imm), ('brk', 0x18))
                # For 65 targets, BST search must take far fewer steps than 65 * 4 = 260
                if n == 65:
                    self.assertLess(max_steps, 60)


@unittest.skipIf(slots.uc is None, 'optional ARM64 execution dependency: unicorn')
class TestX18PlainUnicorn(unittest.TestCase):
    def _run_plain(self, word: int, init_k18: int, regs: dict[int, int]):
        uc, arm = slots.uc, slots.arm
        _, start, raw, _ = emit_plain(word)
        mu = uc.Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)
        for base in (0, PATCH, KEY, TSD, STACK):
            mu.mem_map(base, 0x10000)
        mu.mem_write(start, raw)
        mu.mem_write(KEY, struct.pack('<Q', K18))
        mu.mem_write(TSD + K18, struct.pack('<Q', init_k18))
        mu.reg_write(arm.UC_ARM64_REG_TPIDRRO_EL0, TSD)
        mu.reg_write(arm.UC_ARM64_REG_SP, STACK + 0x8000)
        mu.reg_write(arm.UC_ARM64_REG_X18, 0xDEAD0000BEEF)
        for r, v in regs.items():
            mu.reg_write(arm.UC_ARM64_REG_X0 + r, v)
        mu.emu_start(start, SITE + 4)
        k18_out = struct.unpack('<Q', mu.mem_read(TSD + K18, 8))[0]
        x18_host = mu.reg_read(arm.UC_ARM64_REG_X18)
        self.assertEqual(x18_host, 0xDEAD0000BEEF)
        return mu, k18_out

    def test_ro_wo_rmw_execution(self):
        arm = slots.arm
        # RO: add x0, x18, #4 -> x0 updated, K18 untouched
        mu, k18 = self._run_plain(0x91001240, 0x1000, {0: 0})
        self.assertEqual(mu.reg_read(arm.UC_ARM64_REG_X0), 0x1004)
        self.assertEqual(k18, 0x1000)
        # WO: adds w18, w0, w1 -> K18 overwritten with 32-bit zero-extended sum, NZCV updated
        mu, k18 = self._run_plain(0x2B010012, 0xFFFFFFFF11111111, {0: 5, 1: 7})
        self.assertEqual(k18, 12)
        # RMW: add x18, x18, #1 -> K18 incremented
        mu, k18 = self._run_plain(0x91000652, 0x2000, {})
        self.assertEqual(k18, 0x2001)


if __name__ == '__main__':
    unittest.main()
