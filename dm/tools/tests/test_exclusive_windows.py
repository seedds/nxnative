"""Synthetic AArch64 exclusive windows, without game binaries."""
import ast
from itertools import combinations
from pathlib import Path
import os
import re
import struct
import subprocess
import sys
import tempfile
import unittest

from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import nso_asm

md = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
md.detail = True
scope = dict(vars(nso_asm), re=re, struct=struct, combinations=combinations, md=md,
             patch=bytearray(), PATCH_BASE=0x10000, KEY_PAGE_OFF=0x8000,
             KEY_INDEX={'K18': 0}, fix=[])
names = {'here', 'emit', 'emit_key_addr', 'emit_slot_addr', 'dis', 'regset', 'num',
         'has18', 'regs_in', 'pick', 'subst', 'retry_block', 'backward_retries', 'split_window', 'find_windows', 'window_adrp', 'check_window_branches', 'site_window', 'site_retry_window', 'BX', 'reach_via'}   # BX and reach_via (with REACH, _holes and _hops): the site's branches, through a hop where a b does not reach
tree = ast.parse((TOOLS / 'patch_nso.py').read_text())
exec(compile(ast.Module(body=[n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names or isinstance(n, ast.Assign) and {getattr(t, 'id', None) for t in ast.walk(n.targets[0])} & {'REACH', '_holes'}],
                        type_ignores=[]), str(TOOLS / 'patch_nso.py'), 'exec'), scope)
scope['EXCL_LD'] = ('ldxr', 'ldaxr', 'ldxp', 'ldaxp', 'ldxrb', 'ldaxrb', 'ldxrh', 'ldaxrh')
scope['EXCL_ST'] = ('stxr', 'stlxr', 'stxp', 'stlxp', 'stxrb', 'stlxrb', 'stxrh', 'stlxrh')


def decode(words, base=0x1000):
    return list(md.disasm(struct.pack('<' + 'I' * len(words), *words), base))


def cbz(reg, frm, to):
    return 0x34000000 | (((to - frm) >> 2) & 0x7ffff) << 5 | reg


# ldaxrb w18,[x1]; cbz w18, store; clrex; b out;
# stlxrb w2,w3,[x1]; cbz w2, load
LDAXRB = 0x085ffc00 | 1 << 5 | 18
STLXRB = 0x0800fc00 | 2 << 16 | 1 << 5 | 3
CLREX = 0xd5033f5f


class ExclusiveWindows(unittest.TestCase):
    def setUp(self):
        scope['patch'].clear()
        scope['fix'].clear()

    def rewrite(self, functions):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_nso_match import image

        raw = image(functions)
        raw[0x1100:0x111c] = raw[0x20:0x3c]
        struct.pack_into('<I', raw, 4, 0x1100)
        struct.pack_into('<ii', raw, 0x1110, 0x3000 - 0x1100, 0x300c + 8 * len(functions) - 0x1100)
        raw[0x10:0x14] = b'NRO0'
        struct.pack_into('<I', raw, 0x18, len(raw))
        struct.pack_into('<6I', raw, 0x20, 0, 0x1000, 0x1000, 0x2000, 0x3000, 0x1000)
        struct.pack_into('<I', raw, 0x38, 0)
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'input.nro'
            src.write_bytes(raw)
            run = subprocess.run([sys.executable, str(TOOLS / 'patch_nso.py'), str(src), tmp, 'nro0'],
                                 env=os.environ | {'DM_GAME': '', 'DM_REWRITE_J': '1'},
                                 capture_output=True, text=True)
            sites = Path(tmp) / 'nro0.sites.tsv'
            rows = [line.split('\t') for line in sites.read_text().splitlines()] if sites.exists() else []
            changed = Path(tmp) / 'nro0.changed.tsv'
            ch_rows = [line.split('\t') for line in changed.read_text().splitlines() if not line.startswith('#')] if changed.exists() else []
            self._last_changed = [(int(a, 0), int(n, 0)) for a, n in ch_rows]
            return run, rows

    def test_real_rewriter_accepts_branch_to_store_inside_window(self):
        words = [LDAXRB, cbz(18, 0x104, 0x110), CLREX,
                 nso_asm.B(0x10c, 0x118), STLXRB, cbz(2, 0x114, 0x100), 0xd65f03c0]
        run, rows = self.rewrite({0x100: words})
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn(['0x100', 'W', '0x118'], rows)

    def backward_loop(self):
        # The initial path skips the store. Compare mismatch clears the reservation; a failed store retries the same load.
        return [nso_asm.B(0x100, 0x120), 0xc802fc23, nso_asm.CBNZW(2, 0x108, 0x120),
                nso_asm.B(0x10c, 0x134), CLREX, nso_asm.NOP, nso_asm.B(0x118, 0x120), nso_asm.NOP,
                0xc85ffc24, nso_asm.CMPR(4, 18), 0x54000000 | (((0x104 - 0x128) >> 2) & 0x7ffff) << 5,
                nso_asm.B(0x12c, 0x110), nso_asm.NOP, 0xd65f03c0]

    def test_store_first_retry_keeps_comparison_and_store_in_one_copy(self):
        rb = scope['backward_retries'](decode(self.backward_loop(), 0x100))
        self.assertEqual(len(rb), 1)
        self.assertEqual([[x.address for x in part] for part in rb[0]], [[0x120, 0x124, 0x128], [0x104, 0x108]])
        scope['site_retry_window']([(rb[0][0], 0x12c), (rb[0][1], 0x10c)])
        copied = list(md.disasm(bytes(scope['patch']), scope['PATCH_BASE']))
        load = next(x for x in copied if x.mnemonic == 'ldaxr')
        store = next(x for x in copied if x.mnemonic == 'stlxr')
        self.assertEqual(next(x for x in copied if x.mnemonic == 'b.eq').operands[-1].imm, store.address)
        self.assertEqual(next(x for x in copied if x.mnemonic == 'cbnz').operands[-1].imm, load.address)
        self.assertFalse(any(scope['has18'](x) for x in copied))
        run, rows = self.rewrite({0x100: self.backward_loop()})
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("'retry_window': 1", run.stdout)
        self.assertFalse(any(row[0] == '0x124' for row in rows), 'the x18 comparison must not get its own reservation-breaking stub')

    def test_store_first_retry_rejects_other_address_or_no_clear(self):
        words = self.backward_loop(); words[1] = 0xc802fc43  # store through x2, load through x1
        self.assertEqual(scope['backward_retries'](decode(words, 0x100)), [])
        words = self.backward_loop(); words[4] = nso_asm.NOP
        self.assertEqual(scope['backward_retries'](decode(words, 0x100)), [])

    def test_external_branch_cannot_enter_store_first_retry_tail(self):
        run, _ = self.rewrite({0x100: self.backward_loop(), 0x200: [nso_asm.B(0x200, 0x104), 0xd65f03c0]})
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('branch into backward retry copy 200', run.stderr)

    def test_external_function_cannot_enter_window_interior(self):
        words = [LDAXRB, cbz(18, 0x104, 0x110), CLREX,
                 nso_asm.B(0x10c, 0x118), STLXRB, cbz(2, 0x114, 0x100), 0xd65f03c0]
        run, _ = self.rewrite({0x100: words, 0x200: [nso_asm.B(0x200, 0x110), 0xd65f03c0]})
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('branch into window from another function 200', run.stderr)

    def test_retry_tail_cannot_reenter_uncopied_window_prefix(self):
        words = [LDAXRB, cbz(18, 0x104, 0x110), CLREX,
                 nso_asm.B(0x10c, 0x118), STLXRB, cbz(2, 0x114, 0x108)]
        words += [nso_asm.NOP] * ((0x200 - 0x118) // 4)
        words += [LDAXRB, cbz(18, 0x204, 0x110), 0xd65f03c0]
        run, _ = self.rewrite({0x100: words})
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('retry copy branches into window 114', run.stderr)

    def test_undecoded_gap_in_window_is_rejected(self):
        words = [LDAXRB, nso_asm.B(0x104, 0x10c), 0xffffffff, STLXRB,
                 cbz(2, 0x110, 0x100), 0xd65f03c0]
        run, _ = self.rewrite({0x100: words})
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('noncontiguous window 100', run.stderr)

    def check_unconditional_branch(self, target):
        words = [LDAXRB, CLREX, nso_asm.B(0x1008, target), STLXRB, cbz(2, 0x1010, 0x1000)]
        seg = decode(words)
        scope['site_window'](seg)
        copied = list(md.disasm(bytes(scope['patch']), scope['PATCH_BASE']))
        load = next(x for x in copied if x.mnemonic == 'ldaxrb')
        branch = next(x for x in copied if x.address == load.address + 8)
        self.assertEqual(branch.mnemonic, 'b')
        dest = branch.operands[0].imm
        if 0x1000 <= target < 0x1014:
            self.assertEqual(dest, load.address + target - 0x1000)
        else:
            stub = [x for x in copied if dest <= x.address < dest + 16]
            self.assertEqual([x.mnemonic for x in stub], ['str', 'ldp', 'b', 'nop'])
            self.assertEqual(stub[2].operands[0].imm, target)
        fallthrough = [x for x in copied if load.address + 20 <= x.address < load.address + 36]
        self.assertEqual([x.mnemonic for x in fallthrough], ['str', 'ldp', 'b', 'nop'])
        self.assertEqual(fallthrough[2].operands[0].imm, 0x1014)

    def test_unconditional_branch_to_internal_store(self):
        self.check_unconditional_branch(0x100c)

    def test_unconditional_branch_to_internal_head(self):
        self.check_unconditional_branch(0x1000)

    def test_unconditional_branch_to_outside(self):
        self.check_unconditional_branch(0x1020)

    def test_external_branch_with_live_reservation_is_rejected(self):
        seg = decode([LDAXRB, nso_asm.B(0x1004, 0x1020), STLXRB])
        with self.assertRaisesRegex(AssertionError, 'branch leaves window with live reservation'):
            scope['site_window'](seg)

    def test_branch_skipping_clrex_is_rejected(self):
        seg = decode([LDAXRB, cbz(18, 0x1004, 0x100c), CLREX,
                      nso_asm.B(0x100c, 0x1020), STLXRB])
        with self.assertRaisesRegex(AssertionError, 'branch leaves window with live reservation'):
            scope['site_window'](seg)

    def test_internal_branch_skipping_store_cannot_fall_out_live(self):
        seg = decode([LDAXRB, nso_asm.B(0x1004, 0x100c), STLXRB,
                      cbz(2, 0x100c, 0x1000)])
        with self.assertRaisesRegex(AssertionError, 'branch leaves window with live reservation'):
            scope['site_window'](seg)

    def test_internal_branch_cannot_leave_conditionally_live(self):
        seg = decode([LDAXRB, nso_asm.B(0x1004, 0x1008),
                      cbz(18, 0x1008, 0x1020), STLXRB])
        with self.assertRaisesRegex(AssertionError, 'branch leaves window with live reservation'):
            scope['site_window'](seg)

    def test_retry_copy_keeps_both_branches_in_copy(self):
        retry = decode([LDAXRB, cbz(18, 0x2004, 0x1010)], 0x2000)
        tail = decode([STLXRB, cbz(2, 0x1014, 0x2000)], 0x1010)
        scope['site_retry_window']([(retry, 0x2008), (tail, 0x1018)])
        copied = list(md.disasm(bytes(scope['patch']), scope['PATCH_BASE']))
        load = next(x for x in copied if x.mnemonic == 'ldaxrb')
        store = next(x for x in copied if x.mnemonic == 'stlxrb')
        branches = [x for x in copied if x.mnemonic == 'cbz']
        self.assertEqual([x.operands[-1].imm for x in branches], [store.address, load.address])
        fallthrough = [x for x in copied if load.address + 8 <= x.address < load.address + 24]
        self.assertEqual([x.mnemonic for x in fallthrough], ['str', 'ldp', 'b', 'nop'])
        self.assertEqual(fallthrough[2].operands[0].imm, 0x2008)

    def test_split_window_skips_unrelated_block_with_branches(self):
        # 0x100: cbnz x0, 0x118; 0x104: ldaxrb w18,[x1]; 0x108: cbz w18, 0x100; 0x10c: b 0x11c;
        # 0x110..0x118: unrelated block ending in ret; 0x11c: nop; 0x120: stlxrb; 0x124: cbnz w2, 0x100; 0x128: ret
        cbnz = lambda reg, frm, to: 0x35000000 | (((to - frm) >> 2) & 0x7ffff) << 5 | reg
        words = [
            cbnz(0, 0x100, 0x118), LDAXRB, cbz(18, 0x108, 0x100), nso_asm.B(0x10c, 0x11c),
            nso_asm.NOP, nso_asm.NOP, 0xd65f03c0,
            nso_asm.NOP, STLXRB, cbnz(2, 0x124, 0x100), 0xd65f03c0,
        ]
        run, rows = self.rewrite({0x100: words})
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn(['0x104', 'W', '0x110', '0x11c', '0x128'], rows)
        changed_addrs = {a + k for a, n in self._last_changed for k in range(0, n, 4)}
        self.assertTrue({0x104, 0x108, 0x10c, 0x11c, 0x120, 0x124} <= changed_addrs)
        self.assertTrue({0x110, 0x114, 0x118}.isdisjoint(changed_addrs))

    def test_split_window_backward_tail(self):
        # 0x100: b 0x118; 0x104: nop; 0x108: stlxrb; 0x10c: cbnz w2, 0x118; 0x110: ret; 0x114: ret;
        # 0x118: ldaxrb w18,[x1]; 0x11c: cbz w18, 0x110; 0x120: b 0x104
        cbnz = lambda reg, frm, to: 0x35000000 | (((to - frm) >> 2) & 0x7ffff) << 5 | reg
        words = [
            nso_asm.B(0x100, 0x118), nso_asm.NOP, STLXRB, cbnz(2, 0x10c, 0x118), 0xd65f03c0, 0xd65f03c0,
            LDAXRB, cbz(18, 0x11c, 0x110), nso_asm.B(0x120, 0x104),
        ]
        run, rows = self.rewrite({0x100: words})
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn(['0x118', 'W', '0x124', '0x104', '0x110'], rows)

    def test_split_window_rejects_external_branch_into_tail(self):
        cbnz = lambda reg, frm, to: 0x35000000 | (((to - frm) >> 2) & 0x7ffff) << 5 | reg
        words = [
            cbnz(0, 0x100, 0x11c), LDAXRB, cbz(18, 0x108, 0x100), nso_asm.B(0x10c, 0x11c),
            nso_asm.NOP, nso_asm.NOP, 0xd65f03c0,
            nso_asm.NOP, STLXRB, cbnz(2, 0x124, 0x100), 0xd65f03c0,
        ]
        run, _ = self.rewrite({0x100: words})
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('branch into window 100', run.stderr)

    def test_split_window_rejects_other_function_branch_into_tail(self):
        cbnz = lambda reg, frm, to: 0x35000000 | (((to - frm) >> 2) & 0x7ffff) << 5 | reg
        words = [
            cbnz(0, 0x100, 0x118), LDAXRB, cbz(18, 0x108, 0x100), nso_asm.B(0x10c, 0x11c),
            nso_asm.NOP, nso_asm.NOP, 0xd65f03c0,
            nso_asm.NOP, STLXRB, cbnz(2, 0x124, 0x100), 0xd65f03c0,
        ]
        run, _ = self.rewrite({0x100: words, 0x200: [nso_asm.B(0x200, 0x11c), 0xd65f03c0]})
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('branch into window from another function 200', run.stderr)

    def test_split_window_rejects_fallthrough_into_tail(self):
        # 0x118 is nop instead of ret, so the intervening block falls through into 0x11c
        cbnz = lambda reg, frm, to: 0x35000000 | (((to - frm) >> 2) & 0x7ffff) << 5 | reg
        words = [
            cbnz(0, 0x100, 0x118), LDAXRB, cbz(18, 0x108, 0x100), nso_asm.B(0x10c, 0x11c),
            nso_asm.NOP, nso_asm.NOP, nso_asm.NOP,
            nso_asm.NOP, STLXRB, cbnz(2, 0x124, 0x100), 0xd65f03c0,
        ]
        run, _ = self.rewrite({0x100: words})
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('branch into window 100', run.stderr)

    def test_non_x18_split_window_does_not_swallow_x18_in_gap(self):
        # Head and tail do not use x18; intervening block uses x18 and is jumped to externally
        ldaxrb_w4 = 0x085ffc00 | 1 << 5 | 4
        add_x18 = 0x91000652   # add x18, x18, #1
        cbnz = lambda reg, frm, to: 0x35000000 | (((to - frm) >> 2) & 0x7ffff) << 5 | reg
        words = [
            cbnz(0, 0x100, 0x10c), ldaxrb_w4, nso_asm.B(0x108, 0x114),
            add_x18, 0xd65f03c0,
            STLXRB, cbnz(2, 0x118, 0x104), 0xd65f03c0,
        ]
        run, rows = self.rewrite({0x100: words})
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn(['0x10c', 'x18'], rows)
        self.assertFalse(any(r[1] == 'W' for r in rows))

    def test_split_window_copy_relocates_b_without_head_fallthrough(self):
        head = decode([LDAXRB, cbz(18, 0x1004, 0x1080), nso_asm.B(0x1008, 0x1020)], 0x1000)
        tail = decode([nso_asm.NOP, STLXRB, cbz(2, 0x1028, 0x1000)], 0x1020)
        scope['site_retry_window']([(head, None), (tail, 0x102c)])
        copied = list(md.disasm(bytes(scope['patch']), scope['PATCH_BASE']))
        load = next(x for x in copied if x.mnemonic == 'ldaxrb')
        br = next(x for x in copied if x.address == load.address + 8)
        nop = next(x for x in copied if x.address == load.address + 12)
        self.assertEqual(br.mnemonic, 'b')
        self.assertEqual(br.operands[0].imm, nop.address)
        self.assertEqual(nop.mnemonic, 'nop')
        fallthrough = [x for x in copied if nop.address + 12 <= x.address < nop.address + 28]
        self.assertEqual([x.mnemonic for x in fallthrough], ['str', 'ldp', 'b', 'nop'])
        self.assertEqual(fallthrough[2].operands[0].imm, 0x102c)


if __name__ == '__main__':
    unittest.main()
