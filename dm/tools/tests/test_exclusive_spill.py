"""patch_nso.py's lowering of atomic-exchange loops with an intervening stack spill (exclusive_swap_spill_sites), without game files."""
import ast
from pathlib import Path
import re
import struct
from typing import Any
import unittest
import capstone

tree = ast.parse((Path(__file__).resolve().parents[1] / 'patch_nso.py').read_text())
ns: dict[str, Any] = {'struct': struct, 're': re}
wanted = {'exclusive_order_sites', 'exclusive_swap_spill_sites'}
exec(compile(ast.Module([n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in wanted], []), 'patch_nso.py', 'exec'), ns)
order_sites = ns['exclusive_order_sites']
spill_sites = ns['exclusive_swap_spill_sites']

MD = capstone.Cs(capstone.CS_ARCH_ARM64, capstone.CS_MODE_ARM)
NOP = 0xD503201F

def img(*w): return b''.join(struct.pack('<I', x) for x in w)
def dis(words): return [f'{i.mnemonic} {i.op_str}'.strip() for i in MD.disasm(img(*words), 0)]
def ldaxr(sz, rt, rn): return sz << 30 | 0x085FFC00 | rn << 5 | rt
def ldxr(sz, rt, rn): return sz << 30 | 0x085F7C00 | rn << 5 | rt
def stlxr(sz, ws, rv, rn): return sz << 30 | 0x0800FC00 | ws << 16 | rn << 5 | rv
def stxr(sz, ws, rv, rn): return sz << 30 | 0x08007C00 | ws << 16 | rn << 5 | rv
def str_uimm(sz, rt, rb, imm_bytes): return sz << 30 | 0x39000000 | (imm_bytes >> sz) << 10 | rb << 5 | rt
def stur(sz, rt, rb, simm): return sz << 30 | 0x38000000 | (simm & 0x1FF) << 12 | rb << 5 | rt
def cbnz(ws, disp_insns=-3, sf=0): return sf << 31 | 0x35000000 | (disp_insns & 0x7FFFF) << 5 | ws
def b_rel(disp_insns): return 0x14000000 | (disp_insns & 0x3FFFFFF)
def beq_rel(disp_insns): return 0x54000000 | (disp_insns & 0x7FFFF) << 5
def tbz_rel(rt, bit, disp_insns): return 0x36000000 | (bit & 31) << 19 | (disp_insns & 0x3FFF) << 5 | rt


class ExclusiveSwapSpill(unittest.TestCase):
    def test_arceus_exact_sites(self):
        # Pokémon Legends: Arceus 1.1.1 main+0x1e916b8 and main+0x1a5aea4
        cases = [
            (0xC85FFD09, 0xF90053E9, 0xC809FD1F, 0x35FFFFA9,
             ['swpal xzr, x9, [x8]', 'str x9, [sp, #0xa0]', 'mov w9, wzr', 'nop']),
            (0xC85FFF48, 0xF90047E8, 0xC808FF5F, 0x35FFFFA8,
             ['swpal xzr, x8, [x26]', 'str x8, [sp, #0x88]', 'mov w8, wzr', 'nop']),
        ]
        for w0, w1, w2, w3, expect in cases:
            code = img(NOP, w0, w1, w2, w3, NOP)
            got = spill_sites(code, [(0, len(code))])
            self.assertEqual(len(got), 1)
            o, swpal, st, clr = got[0]
            self.assertEqual(o, 4)
            self.assertEqual(dis([swpal, st, clr, NOP]), expect)

    def test_all_widths_bases_and_value_regs(self):
        cases = [
            # (sz, rt, rn, st_word, ws, rv, sf, expect)
            (0, 9, 8, str_uimm(0, 9, 31, 0x11), 9, 31, 0,
             ['swpalb wzr, w9, [x8]', 'strb w9, [sp, #0x11]', 'mov w9, wzr', 'nop']),
            (1, 9, 8, str_uimm(1, 9, 31, 0x12), 10, 1, 0,
             ['swpalh w1, w9, [x8]', 'strh w9, [sp, #0x12]', 'mov w10, wzr', 'nop']),
            (2, 9, 8, stur(2, 9, 29, -0x14), 10, 1, 0,
             ['swpal w1, w9, [x8]', 'stur w9, [x29, #-0x14]', 'mov w10, wzr', 'nop']),
            (2, 9, 8, str_uimm(3, 9, 31, 0x20), 9, 31, 0,  # 64-bit spill of zero-extended 32-bit ldaxr
             ['swpal wzr, w9, [x8]', 'str x9, [sp, #0x20]', 'mov w9, wzr', 'nop']),
            (3, 9, 31, stur(3, 9, 29, -0x28), 10, 2, 1,   # Rn=sp, 64-bit cbnz
             ['swpal x2, x9, [sp]', 'stur x9, [x29, #-0x28]', 'mov w10, wzr', 'nop']),
        ]
        for sz, rt, rn, st, ws, rv, sf, expect in cases:
            code = img(ldaxr(sz, rt, rn), st, stlxr(sz, ws, rv, rn), cbnz(ws, -3, sf))
            got = spill_sites(code, [(0, len(code))])
            self.assertEqual(len(got), 1, expect)
            o, swpal, st_out, clr = got[0]
            self.assertEqual(o, 0)
            self.assertEqual(dis([swpal, st_out, clr, NOP]), expect)

    def test_composes_after_exclusive_order_sites(self):
        buf = bytearray(img(ldxr(3, 9, 8), str_uimm(3, 9, 31, 0xa0), stxr(3, 9, 31, 8), cbnz(9)))
        self.assertEqual(spill_sites(buf, [(0, len(buf))]), [])
        for o in order_sites(buf, [(0, len(buf))]):
            struct.pack_into('<I', buf, o, struct.unpack_from('<I', buf, o)[0] | 0x8000)
        got = spill_sites(buf, [(0, len(buf))])
        self.assertEqual(len(got), 1)
        self.assertEqual(dis([got[0][1], got[0][2], got[0][3], NOP]),
                         ['swpal xzr, x9, [x8]', 'str x9, [sp, #0xa0]', 'mov w9, wzr', 'nop'])

    def test_rejects_non_stack_store(self):
        # Sonic Superstars main+0x1c02410: ldaxr x8,[x24]; str x8,[x21]; stlxr w8,x21,[x24]; cbnz w8
        code = img(ldaxr(3, 8, 24), str_uimm(3, 8, 21, 0), stlxr(3, 8, 21, 24), cbnz(8))
        self.assertEqual(spill_sites(code, [(0, len(code))]), [])

    def test_rejects_writeback_and_wrong_store(self):
        # Pre-index writeback: str x9, [sp, #-16]! (0xF81F0FE9)
        pre = 0xF81F0FE9
        post = 0xF80107E9  # str x9, [sp], #16
        wrong_reg = str_uimm(3, 10, 31, 0xa0)
        load_inst = 0xF94053E9  # ldr x9, [sp, #0xa0]
        for st in (pre, post, wrong_reg, load_inst):
            code = img(ldaxr(3, 9, 8), st, stlxr(3, 9, 31, 8), cbnz(9))
            self.assertEqual(spill_sites(code, [(0, len(code))]), [], hex(st))

    def test_rejects_register_and_branch_hazards(self):
        st = str_uimm(3, 9, 31, 0xa0)
        bad = [
            # Rv == Rt (writing back loaded value, not a swap with an independent value)
            img(ldaxr(3, 9, 8), st, stlxr(3, 10, 9, 8), cbnz(10)),
            # Width mismatch (64-bit load, 32-bit store)
            img(ldaxr(3, 9, 8), st, stlxr(2, 9, 31, 8), cbnz(9)),
            # Rn mismatch
            img(ldaxr(3, 9, 8), st, stlxr(3, 9, 31, 10), cbnz(9)),
            # Ws == Rn, Ws == Rv, Ws == Rb (x29), Ws == 31
            img(ldaxr(3, 9, 8), st, stlxr(3, 8, 31, 8), cbnz(8)),
            img(ldaxr(3, 9, 8), st, stlxr(3, 10, 10, 8), cbnz(10)),
            img(ldaxr(3, 9, 8), stur(3, 9, 29, -8), stlxr(3, 29, 31, 8), cbnz(29)),
            img(ldaxr(3, 9, 8), st, stlxr(3, 31, 31, 8), cbnz(31)),
            # x18 in Rn, Rt, Rv, Ws
            img(ldaxr(3, 9, 18), st, stlxr(3, 9, 31, 18), cbnz(9)),
            img(ldaxr(3, 18, 8), str_uimm(3, 18, 31, 0xa0), stlxr(3, 18, 31, 8), cbnz(18)),
            img(ldaxr(3, 9, 8), st, stlxr(3, 9, 18, 8), cbnz(9)),
            img(ldaxr(3, 9, 8), st, stlxr(3, 18, 31, 8), cbnz(18)),
            # Wrong cbnz offset or cbz
            img(ldaxr(3, 9, 8), st, stlxr(3, 9, 31, 8), cbnz(9, -4)),
            img(ldaxr(3, 9, 8), st, stlxr(3, 9, 31, 8), 0x34FFFFA9),
        ]
        for code in bad:
            self.assertEqual(spill_sites(code, [(0, len(code))]), [])

    def test_rejects_branch_into_interior_allows_head(self):
        loop = (ldaxr(3, 9, 8), str_uimm(3, 9, 31, 0xa0), stlxr(3, 9, 31, 8), cbnz(9))
        # Branch to loop head (+0, offset 4 from index 0 -> disp +1) is allowed
        ok = img(b_rel(1), *loop)
        self.assertEqual([c[0] for c in spill_sites(ok, [(0, len(ok))])], [4])
        # Branch to +4, +8, +12 via b, b.eq, tbz must reject
        for br in (b_rel(2), b_rel(3), b_rel(4), beq_rel(2), tbz_rel(0, 0, 3)):
            code = img(br, *loop)
            self.assertEqual(spill_sites(code, [(0, len(code))]), [], hex(br))

    def test_ranges_respected(self):
        code = img(ldaxr(3, 9, 8), str_uimm(3, 9, 31, 0xa0), stlxr(3, 9, 31, 8), cbnz(9))
        self.assertEqual(spill_sites(code, [(0, 12)]), [])
        self.assertEqual(len(spill_sites(code, [(0, 16)])), 1)


if __name__ == '__main__':
    unittest.main()
