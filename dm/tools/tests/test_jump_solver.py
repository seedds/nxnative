"""jump_solver: offset jump tables proved over a function's control flow, on decoded AArch64 and through the rewriter itself. Each form a game brought is here with
that game's instruction sequence (docs/reference/rewriter.md names them), and so are the ways a proof must fail."""
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import jump_solver
from nso_asm import ADRP, ADDI, ADDR, B, BR, NOP

RET, SVC, TRAP = 0xd65f03c0, 0xd4000001, 0xe7ffdefe   # TRAP: a word Capstone does not decode
EQ, NE, HS, LO, HI, LS, GE = 0, 1, 2, 3, 8, 9, 10


def cmp_w(r, n): return 0x7100001f | n << 10 | r << 5
def cmp_x(r, n): return 0xf100001f | n << 10 | r << 5
def bcond(cond, at, to): return 0x54000000 | (((to - at) >> 2) & 0x7ffff) << 5 | cond
def tbnz(r, bit, at, to): return 0x37000000 | (bit & 31) << 19 | (((to - at) >> 2) & 0x3fff) << 5 | r
def tbz(r, bit, at, to): return tbnz(r, bit, at, to) & ~0x01000000
def cbz(r, at, to): return 0x34000000 | (((to - at) >> 2) & 0x7ffff) << 5 | r
def and_w(d, s, k): return 0x12000000 | (k - 1) << 10 | s << 5 | d       # and wD, wS, #(2^k - 1)
def and_x(d, s, k): return 0x92400000 | (k - 1) << 10 | s << 5 | d       # and xD, xS, #(2^k - 1)
def zext(d, s): return 0x92407c00 | s << 5 | d                            # and xD, xS, #0xffffffff
def tst_w(s, k): return 0x72000000 | (k - 1) << 10 | s << 5 | 31          # tst wS, #(2^k - 1)
def mov_w(d, s): return 0x2a0003e0 | s << 16 | d
def mov_x(d, s): return 0xaa0003e0 | s << 16 | d
def mvn_w(d, s): return 0x2a2003e0 | s << 16 | d
def movz(d, n): return 0x52800000 | n << 5 | d
def sub_w(d, s, n): return 0x51000000 | n << 10 | s << 5 | d
def ldr_w(d): return 0xb9400000 | 2 << 10 | 31 << 5 | d                   # ldr wD, [sp, #8]: a 32-bit value
def ldr_x(d): return 0xf9400000 | 1 << 10 | 31 << 5 | d                   # ldr xD, [sp, #8]: a 64-bit one
def ldr_s(d): return 0xbd400000 | 2 << 10 | 31 << 5 | d                   # ldr sD, [sp, #8]: not a general-purpose register
def ldrsw(e, b, i): return 0xb8a07800 | i << 16 | b << 5 | e              # ldrsw xE, [xB, xI, lsl #2]
def ldrh(e, b, i): return 0x78607800 | i << 16 | b << 5 | e               # ldrh wE, [xB, xI, lsl #1]
def add_lsl2(d, n, m): return 0x8b000800 | m << 16 | n << 5 | d           # add xD, xN, xM, lsl #2
def adr(d, at, to): off = to - at; return 0x10000000 | (off & 3) << 29 | ((off >> 2) & 0x7ffff) << 5 | d
def bl(at, to): return 0x94000000 | (((to - at) >> 2) & 0x3ffffff)
def ldrb_reg(e, b, i): return 0x38606800 | i << 16 | b << 5 | e           # ldrb wE, [xB, xI]
def add_w(d, s, n): return 0x11000000 | n << 10 | s << 5 | d              # add wD, wS, #n
def subs_w(d, s, n): return 0x71000000 | n << 10 | s << 5 | d             # subs wD, wS, #n
def sub_sp(n): return 0xd10003ff | n << 10                                # sub sp, sp, #n
def add_sp(n): return 0x910003ff | n << 10                                # add sp, sp, #n
def add_x_sp(d, n): return 0x910003e0 | n << 10 | d                       # add xD, sp, #n (mov xD, sp when n == 0)
def add_x_imm(d, s, n): return 0x91000000 | n << 10 | s << 5 | d          # add xD, xS, #n
def sub_x_imm(d, s, n): return 0xd1000000 | n << 10 | s << 5 | d          # sub xD, xS, #n
def str_x_sp(r, off): return 0xf90003e0 | (off // 8) << 10 | r            # str xR, [sp, #off]
def ldr_x_sp(r, off): return 0xf94003e0 | (off // 8) << 10 | r            # ldr xR, [sp, #off]
def str_w_sp(r, off): return 0xb90003e0 | (off // 4) << 10 | r            # str wR, [sp, #off]
def ldr_w_sp(r, off): return 0xb94003e0 | (off // 4) << 10 | r            # ldr wR, [sp, #off]
def strb_sp(r, off): return 0x390003e0 | off << 10 | r                    # strb wR, [sp, #off]
def strh_sp(r, off): return 0x790003e0 | (off // 2) << 10 | r             # strh wR, [sp, #off]
def str_q_sp(q, off): return 0x3d8003e0 | (off // 16) << 10 | q           # str qQ, [sp, #off]
def stp_x_sp(a, b, off): return 0xa90003e0 | ((off // 8) & 0x7f) << 15 | b << 10 | a
def ldp_x_sp(a, b, off): return 0xa94003e0 | ((off // 8) & 0x7f) << 15 | b << 10 | a
def stp_x_sp_pre(a, b, off): return 0xa98003e0 | ((off // 8) & 0x7f) << 15 | b << 10 | a
def stur_x(r, b, off): return 0xf8000000 | (off & 0x1ff) << 12 | b << 5 | r
def ldur_x(r, b, off): return 0xf8400000 | (off & 0x1ff) << 12 | b << 5 | r
def str_x_base(r, b, off): return 0xf9000000 | (off // 8) << 10 | b << 5 | r
def str_x_idx(r, b, i): return 0xf8206800 | i << 16 | b << 5 | r          # str xR, [xB/sp, xI]
def stxr_x_sp(s, r): return 0xc8007fe0 | s << 16 | r                      # stxr wS, xR, [sp]
def sub_sp_reg(r): return 0xcb2063ff | r << 16                            # sub sp, sp, xR
def dup_v_x(v, r): return 0x4e080c00 | r << 5 | v                         # dup vV.2d, xR
def dc_zva(r): return 0xd50b7420 | r                                      # dc zva, xR
def csel_x(d, a, b): return 0x9a800000 | b << 16 | a << 5 | d             # csel xD, xA, xB, eq
def lsr_x(d, s, n): return 0xd340fc00 | n << 16 | s << 5 | d              # lsr xD, xS, #n
def ubfx_x(d, s, lsb, k): return 0xd3400000 | lsb << 16 | (lsb + k - 1) << 10 | s << 5 | d   # ubfx xD, xS, #lsb, #k
def ldp_x_sp_post(a, b, off): return 0xa8c003e0 | ((off // 8) & 0x7f) << 15 | b << 10 | a
def stp_x_base(a, b, base, off=0): return 0xa9000000 | ((off // 8) & 0x7f) << 15 | b << 10 | base << 5 | a
def blr(r): return 0xd63f0000 | r << 5
def fmov_d_x(d, r): return 0x9e670000 | r << 5 | d
LDP_D01_X0, LDP_D23_X1, LDR_S4_X2, FSQRT_S0 = 0x6d400400, 0x6d400c22, 0xbd400044, 0x1e21c000
STR_XZR_X0_POST8, LDR_W8_X0_POST4 = 0xf800841f, 0xb8404408
BRK, BTI_C, RET_AB = 0xd4200000, 0xd503245f, 0xd65f0fff
RETAB = RET_AB


class Solver(unittest.TestCase):
    TABLE = 0x4000

    def setUp(self): self.img = bytearray(0x6000)

    def table(self, targets, at=None, poison=0x1000, fmt='<i', rel=None):
        """Entries (target - rel, rel defaulting to the table itself), then a word that is no entry of this table"""
        at = self.TABLE if at is None else at; rel = at if rel is None else rel; size = struct.calcsize(fmt)
        for i, t in enumerate(targets): struct.pack_into(fmt, self.img, at + size * i, (t - rel) // (4 if fmt == '<H' else 1))
        struct.pack_into('<i', self.img, at + size * len(targets), poison)

    def solve(self, words, entries=(), outside=(), landing=None, unwound=True, callees=None):
        md = Cs(CS_ARCH_ARM64, CS_MODE_ARM); md.detail = True
        ins = [p for i, w in enumerate(words) for p in md.disasm(struct.pack('<I', w), 4 * i)]
        return jump_solver.solve(ins, self.img, lambda t: 0 <= t < 0x4000, entries, outside, landing, unwound, callees)

    def site(self, words, entries=(), outside=(), at=None, landing=None, unwound=True, callees=None):
        found, failed = self.solve(words, entries, outside, landing, unwound, callees)
        at = next(4 * i for i, w in enumerate(words) if w == BR(18)) if at is None else at
        return found.get(at)


class Bounds(Solver):
    """Each game's form, then its variations"""
    def base(self, r=4): return [ADRP(r, 0, self.TABLE), ADDI(r, r, self.TABLE & 0xfff)]

    def test_compare_and_b_hi(self):
        # Fire Emblem Engage main+0x12eec94: cmp w18,#N; b.hi; ldrsw x18,[xB,x18,lsl #2]; add x18,x18,xB
        t = [36, 40, 44, 48, 52]; self.table(t)
        w = self.base() + [ldr_w(18), cmp_w(18, 4), bcond(HI, 16, 56), ldrsw(18, 4, 18), ADDR(18, 18, 4), BR(18)] + [RET] * 6
        self.assertEqual(self.site(w), t)

    def test_constants_after_the_load_do_not_hide_its_guard(self):
        # Smash Ultimate 1.0.0 main+0xf5c9cc: unrelated register setup separates the table load from br x18.
        targets = [84, 88, 92, 96, 100]
        self.table(targets)
        words = self.base() + [ldr_w(18), cmp_w(18, 4), bcond(HI, 16, 104),
                               ldrsw(18, 4, 18), ADDR(18, 18, 4)] + [movz(9, 0)] * 12 + [BR(18)]
        self.assertEqual(self.site(words + [RET] * 7), targets)

    def test_conditional_compare_guard(self):
        # WORLD OF FINAL FANTASY MAXIMA: ccmp w13,#13,#2,ne; b.hi skips the table even when the compare is skipped.
        t = list(range(36, 92, 4)); self.table(t)
        def run(compare):
            return self.site(self.base() + [cmp_w(18, 0), compare, bcond(HI, 16, 92), mov_w(18, 13),
                                            ldrsw(18, 4, 18), ADDR(18, 18, 4), BR(18)] + [RET] * 15)
        self.assertEqual(run(cmp_w(13, 13)), t)
        self.assertIsNone(run(0x7a4d19a6))  # NZCV=6 sets Z, so the skipped compare can reach the table with any index
        self.assertEqual(run(0x7a4d19a2), t)
        # The same bound on the taken LS edge. A register comparison supplies no immediate limit.
        def taken(compare):
            return self.site(self.base() + [compare, bcond(LS, 12, 20), RET, mov_w(18, 13),
                                            ldrsw(18, 4, 18), ADDR(18, 18, 4), BR(18)] + [RET] * 14)
        self.assertEqual(taken(0x7a4d19a2), t)
        self.assertIsNone(taken(0x7a4d11a2))  # ccmp w13,w13,#2,ne

    def test_the_branch_that_acts_on_the_compare_decides(self):
        # issue #977: b.hs leaves one entry fewer than b.hi; a compare a branch does not act on bounds nothing; a nearer compare with its own guard is the bound
        t = [40, 44, 48, 52, 56]; self.table(t)
        def run(guard):
            w = self.base() + [ldr_w(18)] + guard + [ldrsw(18, 4, 18), ADDR(18, 18, 4), BR(18)]
            return self.site(w + [RET] * (16 - len(w)))
        self.assertEqual(run([cmp_w(18, 4), bcond(HS, 16, 60), NOP]), t[:4])
        self.assertEqual(run([cmp_w(18, 4), bcond(HI, 16, 60), cmp_w(18, 1)]), t)
        self.assertEqual(run([cmp_w(18, 4), bcond(HI, 16, 60), cmp_w(18, 1), bcond(HI, 24, 60)]), t[:2])
        self.assertIsNone(run([cmp_w(18, 4), NOP, NOP]))
        self.assertIsNone(run([cmp_w(18, 4), bcond(GE, 16, 60), NOP]))   # signed: a negative index passes
        self.assertIsNone(run([cmp_w(18, 4), cmp_w(0, 1), bcond(HI, 20, 60)]))   # another compare set the flags

    def test_b_ls_into_the_dispatch(self):
        t = [36, 40, 44, 48, 52]; self.table(t)
        w = self.base() + [ldr_w(18), cmp_w(18, 4), bcond(LS, 16, 24), B(20, 64), ldrsw(18, 4, 18), ADDR(18, 18, 4), BR(18)] + [RET] * 6
        self.assertEqual(self.site(w), t)

    def test_copies_before_and_after_the_check(self):
        # Link's Awakening subsdk1+0xae9a4 / Super Mario Odyssey subsdk0: cmp w21,#7; b.hi; mov w18,w21. DRAGON QUEST XI S main+0x2dd8cd0: mov w0,w18, 41 instructions, cmp w18,#4
        t = [64 + 4 * i for i in range(5)]; self.table(t)
        after = self.base() + [ldr_w(21), cmp_w(21, 4), bcond(HI, 16, 60), mov_w(18, 21), ldrsw(18, 4, 18), ADDR(18, 18, 4), BR(18)] + [RET] * 12
        self.assertEqual(self.site(after), t)
        before = self.base() + [ldr_w(18), mov_w(0, 18)] + [NOP] * 41 + [cmp_w(18, 4), bcond(HI, 4 * 46, 4 * 60), ldrsw(18, 11, 0), ADDR(18, 18, 11), BR(18)]
        before[0:2] = [ADRP(11, 0, self.TABLE), ADDI(11, 11, 0)]
        t2 = [4 * len(before) + 4 * i for i in range(5)]; self.table(t2)
        self.assertEqual(self.site(before + [RET] * 8), t2)

    def test_masked_copy_and_offset_checks(self):
        # Link's Awakening GLSLC subsdk0+0x2f403c: and w16,w18,#0x3f; cmp w16,#0xe; b.hi; ...; and x18,x18,#0x3f. subsdk0+0x1be6e8: sub w0,w18,#0xd1; cmp w0,#0x31
        t = [48 + 4 * i for i in range(15)]; self.table(t)
        w = self.base() + [ldr_w(18), and_w(16, 18, 6), cmp_w(16, 14), bcond(HI, 20, 44), and_x(18, 18, 6), ldrsw(18, 4, 18), ADDR(18, 18, 4), BR(18)] + [RET] * 20
        self.assertEqual(self.site(w), t)
        t = [44 + 4 * i for i in range(50)]; self.table(t)
        w = self.base() + [ldr_w(18), sub_w(0, 18, 0xd1), cmp_w(0, 0x31), bcond(HI, 20, 40), ldrsw(18, 4, 0), ADDR(18, 18, 4), BR(18)] + [RET] * 55
        self.assertEqual(self.site(w), t)

    def test_masked_copy_wider_than_the_low_bits(self):
        # DRAGON BALL FighterZ 1.50 main+0x252b60: and w18,w8,#0xffff; cmp w18,#0x10; b.hi; and x18,x8,#0xffff; ldrsw x18,[x14,x18,lsl #2].
        # A guard on a mask wider than 12 bits records its range on (root & mask), so any subsequent or earlier mask of the same root inherits the bound.
        def run(load, copy, again, between=()):
            head = self.base() + [load(8), copy, cmp_w(copy & 31, 16)]
            at = 4 * len(head)   # the b.hi
            body = list(between) + [again, ldrsw(18, 4, 18), ADDR(18, 18, 4), BR(18)]
            start = at + 4 + 4 * len(body)
            t = [start + 4 * i for i in range(17)]; self.table(t)
            return self.site(head + [bcond(HI, at, start + 4 * 17)] + body + [RET] * 18), t
        for load, copy in ((ldr_w, and_w(18, 8, 16)),    # the copy in x18 itself, overwritten by the index (FighterZ)
                           (ldr_w, and_w(16, 8, 16)),    # the copy in another register
                           (ldr_x, and_w(18, 8, 16))):   # a 64-bit x8: the copy reads w8 (w, and 0xffff), the index x8 (and 0xffff)
            found, t = run(load, copy, and_x(18, 8, 16))
            self.assertEqual(found, t)
        # Checked register clobbered before the second mask: the bound lives on x8's root, not on the temporary copy
        found, t = run(ldr_w, and_w(18, 8, 16), and_x(18, 8, 16), [movz(18, 0)])
        self.assertEqual(found, t)
        # Narrower submasks (15-bit and 8-bit) inherit the 16-bit bound
        for bits in (15, 8):
            found, t = run(ldr_x, and_w(18, 8, 16), and_x(18, 8, bits))
            self.assertEqual(found, t)
        # Pre-check mask on a 64-bit root: x6 is masked before the guard on w18
        head = self.base() + [ldr_x(8), and_x(6, 8, 16), and_w(18, 8, 16), cmp_w(18, 16)]
        at = 4 * len(head); body = [ldrsw(18, 4, 6), ADDR(18, 18, 4), BR(18)]
        start = at + 4 + 4 * len(body); t = [start + 4 * i for i in range(17)]; self.table(t)
        self.assertEqual(self.site(head + [bcond(HI, at, start + 4 * 17)] + body + [RET] * 18), t)
        # Phi root after an if/else join: masked bounds attach to phi roots too
        phi = self.base() + [ldr_w(0), cbz(0, 12, 24), ldr_w(8), B(20, 28), ldr_w(8), and_w(18, 8, 16), cmp_w(18, 16)]
        at = 4 * len(phi); body = [and_x(18, 8, 16), ldrsw(18, 4, 18), ADDR(18, 18, 4), BR(18)]
        start = at + 4 + 4 * len(body); t = [start + 4 * i for i in range(17)]; self.table(t)
        self.assertEqual(self.site(phi + [bcond(HI, at, start + 4 * 17)] + body + [RET] * 18), t)
        # Post-mask offset check: sub w0, w18, #5; cmp w0, #16; b.hi; and x18, x8, #0xffff; sub w18, w18, #5
        off = self.base() + [ldr_x(8), and_w(18, 8, 16), sub_w(0, 18, 5), cmp_w(0, 16)]
        at = 4 * len(off); body = [and_x(18, 8, 16), sub_w(18, 18, 5), ldrsw(18, 4, 18), ADDR(18, 18, 4), BR(18)]
        start = at + 4 + 4 * len(body); t = [start + 4 * i for i in range(17)]; self.table(t)
        self.assertEqual(self.site(off + [bcond(HI, at, start + 4 * 17)] + body + [RET] * 18), t)
        # Refusals: wider mask, x8 overwritten after check, and an unchecked path joining before the load
        found, _ = run(ldr_w, and_w(16, 8, 16), and_x(18, 8, 17))
        self.assertIsNone(found)
        for copy in (and_w(18, 8, 16), and_w(16, 8, 16)):
            found, _ = run(ldr_w, copy, and_x(18, 8, 16), [ldr_w(8)])
            self.assertIsNone(found)
        unchecked = self.base() + [ldr_w(0), ldr_w(8), cbz(0, 16, 32), and_w(18, 8, 16), cmp_w(18, 16), bcond(HI, 28, 48 + 4 * 17),
                                   and_x(18, 8, 16), ldrsw(18, 4, 18), ADDR(18, 18, 4), BR(18)]
        t = [48 + 4 * i for i in range(17)]; self.table(t)
        self.assertIsNone(self.site(unchecked + [RET] * 18))

    def test_masked_range_soundness(self):
        # Non-contiguous mask must not collapse into full range or filter low 12 bits; submask loses its lower bound if a cleared bit may be set
        c = jump_solver._mk(5, 10, jump_solver.FULL, ((0xff00, 0, 0),))
        self.assertEqual(c[:2], (5, 10))
        self.assertEqual(c[2], jump_solver._pattern(5, 10))
        self.assertEqual(c[3], ((0xff00, 0, 0),))
        c2 = jump_solver._mk(0, jump_solver.M64, jump_solver.FULL, ((0xffff, 5, 0x9000),))
        self.assertEqual(jump_solver._mrange(c2, 0x7fff), (0, 0x7fff))
        c3 = jump_solver._mk(0, jump_solver.M64, jump_solver.FULL, ((0xffff, 5, 0x10),))
        self.assertEqual(jump_solver._mrange(c3, 0x7fff), (5, 0x10))
        self.assertEqual(jump_solver._mrange(c3, 0x1ffff), (0, 0x1ffff))

    def test_64_bit_compare_and_32_bit_values(self):
        # OCTOPATH TRAVELER main+0x1676f30: cmp x22,#0x10 bounds the 64-bit index. A 32-bit compare bounds it only where the upper half is known zero
        t = [36 + 4 * i for i in range(5)]; self.table(t)
        def run(load, check):
            return self.site(self.base() + [load, check, bcond(HI, 16, 56), ldrsw(18, 4, 22), ADDR(18, 18, 4), BR(18)] + [RET] * 10)
        self.assertEqual(run(ldr_x(22), cmp_x(22, 4)), t)
        self.assertEqual(run(ldr_w(22), cmp_w(22, 4)), t)
        self.assertIsNone(run(ldr_x(22), cmp_w(22, 4)))   # ldr x22: the upper half is unknown, the index is not bounded

    def test_spilled_32_bit_index_reloaded_as_64_bit(self):
        # Sonic Racing: CrossWorlds 1.41 main+0x726afc (issue #3383): subs w4, w8, #1 (zero upper half) spilled to [sp, #0x80] across two bl calls,
        # reloaded as ldr x4, [sp, #0x80], joined with the direct path, then guarded by cmp w4, #5; b.hi; ldrsw x0, [x17, x4, lsl #2]; adr x18; add; br x18.
        def build(prologue=(), between=(), spill=None, reload_=None):
            spill = [str_x_sp(4, 0x80)] if spill is None else list(spill)
            reload_ = [ldr_x_sp(4, 0x80)] if reload_ is None else list(reload_)
            # Layout: prologue; subs w4, w8, #1; cbz w0, spill_blk; B join; spill_blk: spill; between; reload; join: cmp w4, #5; b.hi exit; base; adr; ldrsw; add; br; targets...
            head = list(prologue) + [subs_w(4, 8, 1)]
            cbz_at = 4 * len(head)
            spill_at = cbz_at + 8
            mid = spill + list(between) + reload_
            join_at = spill_at + 4 * len(mid)
            adr_at = join_at + 16
            tail_len = 8
            t0 = join_at + 4 * tail_len
            t = [t0 + 4 * i for i in range(6)]
            exit_at = t0 + 4 * 6
            self.table(t, rel=adr_at)
            tail = [
                cmp_w(4, 5), bcond(HI, join_at + 4, exit_at),
                ADRP(17, join_at + 8, self.TABLE), ADDI(17, 17, self.TABLE & 0xfff),
                adr(18, adr_at, adr_at), ldrsw(0, 17, 4), ADDR(18, 18, 0), BR(18),
            ]
            w = head + [cbz(0, cbz_at, spill_at), B(cbz_at + 4, join_at)] + mid + tail + [RET] * 7
            return w, t
        # Basic spill/reload across two calls inside an allocated frame (with standard AAPCS64 frame pointer x29 = sp + 0x90)
        w, t = build(prologue=[sub_sp(0xa0), add_x_sp(29, 0x90)], between=[bl(0, 0x400), bl(0, 0x400)])
        self.assertEqual(self.site(w), t)
        # Two-stage prologue: stp x29, x30, [sp, #-0x20]!; mov x29, sp; sub sp, sp, #0xa0 (shifts x29 to sp + 0xa0)
        w, t = build(prologue=[stp_x_sp_pre(29, 30, -0x20), add_x_sp(29, 0), sub_sp(0xa0)], between=[bl(0, 0x400)])
        self.assertEqual(self.site(w), t)
        # Spill via stp and reload via ldp, and via frame pointer stur/ldur [x29, #-0x10] (x29 = sp + 0x90 -> sp + 0x80)
        w, t = build(prologue=[sub_sp(0xa0)], spill=[stp_x_sp(4, 5, 0x80)], between=[bl(0, 0x400)], reload_=[ldp_x_sp(4, 5, 0x80)])
        self.assertEqual(self.site(w), t)
        w, t = build(prologue=[sub_sp(0xa0), add_x_sp(29, 0x90)], spill=[stur_x(4, 29, -0x10)], between=[bl(0, 0x400)], reload_=[ldur_x(4, 29, -0x10)])
        self.assertEqual(self.site(w), t)
        # Non-overlapping write to another slot (str w0, [sp, #0x70]; str q0, [sp, #0x60]) and non-stack store (str x0, [x1]) keep [sp, #0x80] intact
        w, t = build(prologue=[sub_sp(0xa0)], between=[str_w_sp(0, 0x70), str_q_sp(0, 0x60), str_x_base(0, 1, 0), bl(0, 0x400)])
        self.assertEqual(self.site(w), t)
        # Temporary sub sp / add sp around a call shifts and preserves the slot
        w, t = build(prologue=[sub_sp(0xa0)], between=[sub_sp(0x20), bl(0, 0x400), add_sp(0x20)])
        self.assertEqual(self.site(w), t)
        # Reloading the low 32 bits (ldr w4) of an 8-byte spill works too
        w, t = build(prologue=[sub_sp(0xa0)], between=[bl(0, 0x400)], reload_=[ldr_w_sp(4, 0x80)])
        self.assertEqual(self.site(w), t)
        # Spilled table base and pre-guarded index survive a call too
        t3 = [64, 68, 72]; self.table(t3)
        w_base = [sub_sp(0x40), ADRP(4, 4, self.TABLE), ADDI(4, 4, 0), str_x_sp(4, 0x10), ldr_w(5), cmp_w(5, 2), bcond(HI, 24, 76),
                  str_x_sp(5, 0x18), bl(32, 0x400), ldr_x_sp(4, 0x10), ldr_x_sp(5, 0x18), ldrsw(18, 4, 5), ADDR(18, 18, 4), BR(18), NOP, NOP] + [RET] * 5
        self.assertEqual(self.site(w_base), t3)
        # Loop that updates and spills a 32-bit index on every iteration widens cleanly while preserving width 32
        t_loop = [68, 72, 76, 80]; self.table(t_loop)
        w_loop = [sub_sp(0x40), ADRP(19, 4, self.TABLE), ADDI(19, 19, 0), ldr_w(8),
                  # loop @ 16: subs w4, w8, #1; str x4, [sp,#0x10]; bl; ldr x4, [sp,#0x10]; cmp w4, #3; b.hi exit; ldrsw; add; br
                  subs_w(4, 8, 1), str_x_sp(4, 0x10), bl(24, 0x400), ldr_x_sp(4, 0x10), cmp_w(4, 3), bcond(HI, 36, 84),
                  ldrsw(18, 19, 4), ADDR(18, 18, 19), BR(18), NOP, NOP, NOP, NOP,
                  add_w(8, 8, 1), B(72, 16), RET, RET, RET]
        self.table([68, 76, 80, 84])
        self.assertEqual(self.site(w_loop), [68, 76, 80, 84])

    def test_stack_slot_soundness_refusals(self):
        # Every aliasing, escape, overlap, frame-bounds, or width violation must refuse the proof (even though all 6 table targets lie in the function).
        def build(prologue=(), between=(), spill=None, reload_=None, entries=()):
            spill = [str_x_sp(4, 0x80)] if spill is None else list(spill)
            reload_ = [ldr_x_sp(4, 0x80)] if reload_ is None else list(reload_)
            head = list(prologue) + [subs_w(4, 8, 1)]
            cbz_at = 4 * len(head); spill_at = cbz_at + 8
            mid = spill + list(between) + reload_
            join_at = spill_at + 4 * len(mid); adr_at = join_at + 16
            t0 = join_at + 32; t = [t0 + 4 * i for i in range(6)]; exit_at = t0 + 24
            self.table(t, rel=adr_at)
            tail = [cmp_w(4, 5), bcond(HI, join_at + 4, exit_at), ADRP(17, join_at + 8, self.TABLE), ADDI(17, 17, self.TABLE & 0xfff),
                    adr(18, adr_at, adr_at), ldrsw(0, 17, 4), ADDR(18, 18, 0), BR(18)]
            return self.site(head + [cbz(0, cbz_at, spill_at), B(cbz_at + 4, join_at)] + mid + tail + [RET] * 7, entries=entries)
        # 1. No frame allocated / slot outside frame (caller's stack may already be aliased)
        self.assertIsNone(build(prologue=[]))
        self.assertIsNone(build(prologue=[sub_sp(0x80)]))   # 0x80..0x88 lies past frame size 0x80
        self.assertIsNone(build(prologue=[sub_sp(0x84)]))   # partial overlap with caller's frame
        # 2. 64-bit reload from a 32-bit spill leaves upper 32 bits unknown
        self.assertIsNone(build(prologue=[sub_sp(0xa0)], spill=[str_w_sp(4, 0x80)], reload_=[ldr_x_sp(4, 0x80)]))
        # 3. Overlapping writes to the slot (same offset, upper half, byte, halfword, 16-byte vector, stp, fp-relative stur, indexed store, stxr)
        for killer in (
            [str_x_sp(9, 0x80)],
            [str_w_sp(9, 0x84)],
            [strb_sp(9, 0x83)],
            [strh_sp(9, 0x86)],
            [str_q_sp(0, 0x80)],
            [stp_x_sp(9, 10, 0x78)],
            [stur_x(9, 29, -0x10)],
            [str_x_idx(9, 31, 0)],
            [add_sp(0x80), stxr_x_sp(0, 9), sub_sp(0x80)],
        ):
            with self.subTest(killer=killer):
                self.assertIsNone(build(prologue=[sub_sp(0xa0), add_x_sp(29, 0x90)], between=killer))
        # 4. Stack pointer escape to a call (via sp, via x29, via x8 sret, or before the spill)
        for esc in (
            [add_x_sp(0, 0x20), bl(0, 0x400)],
            [add_x_sp(8, 0x20), bl(0, 0x400)],
            [sub_x_imm(0, 29, 0x70), bl(0, 0x400)],
            [add_x_sp(0, 0), bl(0, 0x400)],
            [SVC],
        ):
            with self.subTest(esc=esc):
                self.assertIsNone(build(prologue=[sub_sp(0xa0), add_x_sp(29, 0x90)], between=esc))
        # Escape before the spill still invalidates later spills across calls (callee could have saved the pointer)
        self.assertIsNone(build(prologue=[sub_sp(0xa0), add_x_sp(0, 0x20), bl(0, 0x400)], between=[bl(0, 0x400)]))
        # Callee-saved stack pointer survives one call but kills overlapping store via [x19, #0x60] and escapes if passed to a later call
        self.assertIsNone(build(prologue=[sub_sp(0xa0), add_x_sp(19, 0x20)], between=[bl(0, 0x400), str_x_base(9, 19, 0x60)]))
        self.assertIsNone(build(prologue=[sub_sp(0xa0), add_x_sp(19, 0x20)], between=[bl(0, 0x400), mov_x(0, 19), bl(0, 0x400)]))
        # 5. Stack pointer escape to memory or unhandled instruction (dup, dc zva, csel, dynamic sub sp, mov w0 from sp-reg)
        for esc in (
            [add_x_sp(9, 0x20), str_x_base(9, 1, 0)],
            [add_x_sp(9, 0x20), str_x_sp(9, 0x10)],
            [add_x_sp(9, 0x20), dup_v_x(0, 9)],
            [add_x_sp(9, 0x20), dc_zva(9)],
            [add_x_sp(9, 0x20), csel_x(10, 9, 1)],
            [add_x_sp(9, 0x20), mov_w(10, 9)],
            [sub_sp_reg(0)],
        ):
            with self.subTest(esc=esc):
                self.assertIsNone(build(prologue=[sub_sp(0xa0)], between=esc))
        # 6. Mismatched ('sp', off) across a join marks stack escaped
        # Prologue: sub sp, #0xa0; cbz w1, +8; add x9, sp, #0x20; b +8; add x9, sp, #0x30; (join with x9 mismatched -> escaped)
        self.assertIsNone(build(prologue=[sub_sp(0xa0), cbz(1, 4, 16), add_x_sp(9, 0x20), B(12, 20), add_x_sp(9, 0x30)], between=[bl(0, 0x400)]))
        # 7. External entry skipping the prologue (frame == 0 on that path) invalidates stack proof
        self.assertIsNone(build(prologue=[sub_sp(0xa0)], between=[bl(0, 0x400)], entries=[4]))
        # 8. Unspilled 64-bit reload is still refused even though all 6 targets lie inside the function
        self.assertIsNone(build(prologue=[sub_sp(0xa0)], spill=[], reload_=[ldr_x_sp(4, 0x80)]))
        # 9. Stack-probe loop (sub sp, sp, #0x1000 in a loop) still terminates cleanly
        t2 = [48, 52, 56]; self.table(t2)
        probe = [sub_sp(0x100), cbz(0, 4, 16), sub_sp(0x100), B(12, 4), ADRP(4, 16, self.TABLE), ADDI(4, 4, 0),
                 ldr_w(18), cmp_w(18, 2), bcond(HI, 32, 60), ldrsw(18, 4, 18), ADDR(18, 18, 4), BR(18)] + [RET] * 5
        self.assertEqual(self.site(probe), t2)
        # 10. C++ landing pad preserves a non-escaped slot across a throwing call, and drops it if escaped
        t4 = [56, 60, 64, 68]; self.table(t4)
        lp = [sub_sp(0x40), ADRP(19, 4, self.TABLE), ADDI(19, 19, 0), subs_w(4, 8, 1), str_x_sp(4, 0x10), bl(20, 0x400), RET,
              ldr_x_sp(4, 0x10), cmp_w(4, 3), bcond(HI, 36, 72), ldrsw(18, 19, 4), ADDR(18, 18, 19), BR(18), NOP] + [RET] * 6
        self.assertEqual(self.site(lp, landing={28: [(20, 24)]}), t4)
        lp_esc = [sub_sp(0x40), ADRP(19, 4, self.TABLE), ADDI(19, 19, 0), subs_w(4, 8, 1), str_x_sp(4, 0x10), add_x_sp(0, 0x20), bl(24, 0x400), RET,
                  ldr_x_sp(4, 0x10), cmp_w(4, 3), bcond(HI, 40, 76), ldrsw(18, 19, 4), ADDR(18, 18, 19), BR(18)] + [RET] * 6
        self.assertIsNone(self.site(lp_esc, landing={32: [(24, 28)]}))

    def _put_code(self, addr, words):
        for i, w in enumerate(words):
            struct.pack_into('<I', self.img, addr + 4 * i, w)

    def _install_plt(self, plt_addr, got_addr, sym_name, bti=False):
        # Minimal MOD0 + DT_DYNAMIC + R_AARCH64_JUMP_SLOT + PLT stub in self.img (away from code < 0x4000 and TABLE at 0x4000).
        mod0, dyn, strtab, symtab, jmprel = 0x5000, 0x5040, 0x5100, 0x5140, 0x5180
        struct.pack_into('<I', self.img, 4, mod0)
        self.img[mod0:mod0 + 4] = b'MOD0'
        struct.pack_into('<i', self.img, mod0 + 4, dyn - mod0)
        ents = [(5, strtab), (6, symtab), (20, 7), (23, jmprel), (2, 24), (0, 0)]
        for i, (tag, val) in enumerate(ents):
            struct.pack_into('<qQ', self.img, dyn + 16 * i, tag, val)
        raw_name = b'\0' + sym_name.encode() + b'\0'
        self.img[strtab:strtab + len(raw_name)] = raw_name
        struct.pack_into('<IBBHQQ', self.img, symtab + 24, 1, 0x12, 0, 0, 0, 0)
        struct.pack_into('<QQq', self.img, jmprel, got_addr, (1 << 32) | 1026, 0)
        off = plt_addr
        stub = []
        if bti:
            stub.append(BTI_C)
            off += 4
        lo = got_addr & 0xfff
        stub += [ADRP(16, off, got_addr), 0xf9400211 | ((lo // 8) << 10), ADDI(16, 16, lo), 0xd61f0220]
        self._put_code(plt_addr, stub)

    def _build_callee_dispatch(self, callee_setup, between=(), extra_loop_back=False):
        """Sonic Racing: CrossWorlds 1.41 main+0x726244 frame (sub sp,#0x140; add x29,sp,#0x110) with a call passing
        stack-local pointers and a spilled 32-bit index at [sp,#0x80] reloaded as 64-bit before cmp w4,#5; b.hi; br x18."""
        self.img = bytearray(0x6000)
        # Prologue: sub sp, #0x140; stp x29, x30, [sp, #0x110]; add x29, sp, #0x110
        head = [sub_sp(0x140), stp_x_sp(29, 30, 0x110), add_x_sp(29, 0x110)]
        loop_at = 4 * len(head)
        # Loop body: subs w4, w8, #1; cbz w0, spill_blk; callee_setup; mov x0, #0; mov x1, #0; b loop (or join)
        call_blk = list(callee_setup)
        body_pre = [subs_w(4, 8, 1)]
        cbz_at = loop_at + 4 * len(body_pre)
        call_at = cbz_at + 4
        spill_at = call_at + 4 * (len(call_blk) + 1)
        mid = [str_x_sp(4, 0x80)] + list(between) + [ldr_x_sp(4, 0x80)]
        join_at = spill_at + 4 * len(mid)
        adr_at = join_at + 16
        t0 = join_at + 32
        t = [t0 + 4 * i for i in range(6)]
        exit_at = t0 + 24
        self.table(t, rel=adr_at)
        call_end = call_at + 4 * len(call_blk)
        call_branch = B(call_end, loop_at if extra_loop_back else join_at)
        tail = [
            cmp_w(4, 5), bcond(HI, join_at + 4, exit_at),
            ADRP(17, join_at + 8, self.TABLE), ADDI(17, 17, self.TABLE & 0xfff),
            adr(18, adr_at, adr_at), ldrsw(0, 17, 4), ADDR(18, 18, 0), BR(18),
        ]
        # Replace placeholder bl targets encoded relative to 0 with actual PC-relative offsets where needed? Caller supplies PC-aware builder or fixed addresses.
        w = head + body_pre + [cbz(0, cbz_at, spill_at)] + call_blk + [call_branch] + mid + tail + [RET] * 7
        return w, t, call_at

    def test_bounded_callee_preserves_spilled_index(self):
        # Sonic Racing: CrossWorlds 1.41 main+0x726244 + callee 0x38c5fb0 (issue #3383): two calls in the same loop pass
        # x0 = x29 - 0x40 (sp+0xd0) and x1 = x29 - 0x10 (sp+0x100) to a read-only helper whose slow path calls sqrtf.
        callee_at, sqrtf_at, plt_at = 0x2000, 0x2200, 0x2800
        # 1. Read-only framed callee calling local sqrtf on slow path, leaving x0/x1 untouched on fast path, looping back to the spill path
        w, t, call_at = self._build_callee_dispatch(
            [sub_x_imm(0, 29, 0x40), sub_x_imm(1, 29, 0x10), mov_x(2, 9), bl(0x14 + 12, callee_at),
             sub_x_imm(0, 29, 0x40), sub_x_imm(1, 29, 0x10), bl(0x14 + 24, callee_at),
             movz(0, 0), movz(1, 0)],
            between=[bl(0, 0x400), bl(0, 0x400)], extra_loop_back=True)
        self.assertEqual(call_at, 0x14)
        self._put_code(sqrtf_at, [FSQRT_S0, RET])
        self._put_code(callee_at, [
            stp_x_sp_pre(29, 30, -0x20), add_x_sp(29, 0),
            LDP_D01_X0, LDP_D23_X1, LDR_S4_X2,
            cbz(2, callee_at + 20, callee_at + 28),
            bl(callee_at + 24, sqrtf_at),
            ldp_x_sp_post(29, 30, 0x20), RET,
        ])
        self.assertEqual(self.site(w), t)
        # 2. Same callee whose slow path calls sqrtf via an AArch64 PLT stub (and Switch 2 BTI PLT stub) while x0/x1 remain untouched
        for bti in (False, True):
            with self.subTest(bti=bti):
                w, t, _ = self._build_callee_dispatch(
                    [sub_x_imm(0, 29, 0x40), sub_x_imm(1, 29, 0x10), mov_x(2, 9), bl(0x14 + 12, callee_at),
                     movz(0, 0), movz(1, 0)],
                    between=[bl(0, 0x400)], extra_loop_back=True)
                self._install_plt(plt_at, 0x5200, 'sqrtf', bti=bti)
                self._put_code(callee_at, [
                    stp_x_sp_pre(29, 30, -0x20), add_x_sp(29, 0),
                    LDP_D01_X0, LDP_D23_X1, LDR_S4_X2,
                    cbz(2, callee_at + 20, callee_at + 28),
                    bl(callee_at + 24, plt_at),
                    ldp_x_sp_post(29, 30, 0x20), RET,
                ])
                self.assertEqual(self.site(w), t)
        # 3. Read-only callee with a post-increment read loop over x0 (converges as read-only)
        w, t, _ = self._build_callee_dispatch(
            [sub_x_imm(0, 29, 0x40), bl(0x14 + 4, callee_at), movz(0, 0)],
            between=[bl(0, 0x400)], extra_loop_back=True)
        self._put_code(callee_at, [LDR_W8_X0_POST4, subs_w(2, 2, 1), bcond(NE, callee_at + 8, callee_at), RET])
        self.assertEqual(self.site(w), t)
        # 4. Bounded-range writer callee writing [x0, #0..#16) at sp+0xd0 (disjoint from [sp, #0x80])
        w, t, _ = self._build_callee_dispatch(
            [sub_x_imm(0, 29, 0x40), bl(0x14 + 4, callee_at), movz(0, 0)],
            between=[sub_x_imm(0, 29, 0x40), bl(0x14 + 16 + 8, callee_at), movz(0, 0), bl(0, 0x400)], extra_loop_back=True)
        self._put_code(callee_at, [stp_x_base(8, 9, 0, 0), RET])
        self.assertEqual(self.site(w), t)
        # 5. Callee with a cold brk path and a normal ret path still proves read-only
        w, t, _ = self._build_callee_dispatch(
            [sub_x_imm(0, 29, 0x40), bl(0x14 + 4, callee_at), movz(0, 0)],
            between=[bl(0, 0x400)], extra_loop_back=True)
        self._put_code(callee_at, [LDP_D01_X0, cbz(2, callee_at + 4, callee_at + 12), RET, BRK])
        self.assertEqual(self.site(w), t)
        # 6. Mismatched ('sp', off) across a join that is overwritten before any read or call does not escape the frame
        w, t, _ = self._build_callee_dispatch(
            [cbz(1, 0x14, 0x20), add_x_sp(9, 0x20), B(0x1c, 0x24), add_x_sp(9, 0x30), movz(9, 0)],
            between=[bl(0, 0x400)], extra_loop_back=True)
        self.assertEqual(self.site(w), t)

    def test_bounded_callee_soundness_refusals(self):
        # Negative cases: overlapping bounded writes (including negative offset from a disjoint base), unbounded/loop writes,
        # pointer capture/return/escape, writes above callee sp, pointer-taking PLT imports, and unproved/trap/recursive callees.
        callee_at, plt_at = 0x2000, 0x2800

        def run_between_call(setup, callee_words, post_call=(), plt=None):
            # Spill [sp,#0x80], run setup + bl callee_at + post_call + unknown bl 0x400, reload [sp,#0x80].
            # Compute bl address inside mid: head(3) + subs(1) + cbz(1) + call_blk(0) + B(1) + str(1) = 7 words = 0x1c.
            bl_at = 0x1c + 4 * len(setup)
            between = list(setup) + [bl(bl_at, callee_at)] + list(post_call) + [bl(0, 0x400)]
            w, t, call_at = self._build_callee_dispatch([], between=between)
            self.assertEqual(call_at + 8 + 4 * len(setup), bl_at)
            if plt is not None:
                self._install_plt(plt_at, 0x5200, plt)
            if callee_words is not None:
                self._put_code(callee_at, callee_words)
            return self.site(w), t

        # Sanity check: with a read-only callee and cleared x0, run_between_call resolves all 6 targets (so every refusal below is due to the tested failure mode)
        found, t = run_between_call([sub_x_imm(0, 29, 0x40)], [LDP_D01_X0, RET], [movz(0, 0)])
        self.assertEqual(found, t)
        # 1. Overlapping bounded writes: direct [sp+0x80], partial [sp+0x7c..0x84), and negative offset [x0 - 0x50] from x0 = sp+0xd0
        self.assertIsNone(run_between_call([add_x_sp(0, 0x80)], [str_x_base(8, 0, 0), RET], [movz(0, 0)])[0])
        self.assertIsNone(run_between_call([add_x_sp(0, 0x7c)], [str_x_base(8, 0, 0), RET], [movz(0, 0)])[0])
        self.assertIsNone(run_between_call([sub_x_imm(0, 29, 0x40)], [sub_x_imm(8, 0, 0x50), str_x_base(9, 8, 0), RET], [movz(0, 0)])[0])
        self.assertIsNone(run_between_call([sub_x_imm(0, 29, 0x40)], [0xf81b0009, RET], [movz(0, 0)])[0])   # stur x9, [x0, #-0x50]
        # 2. Unbounded / indexed / loop / derived-offset writes through x0
        for bad_write in (
            [str_x_idx(8, 0, 1), RET],
            [STR_XZR_X0_POST8, subs_w(2, 2, 1), bcond(NE, callee_at + 8, callee_at), RET],
            [0x8b020008, str_x_base(9, 8, 0), RET],   # add x8, x0, x2; str x9, [x8]
        ):
            with self.subTest(bad_write=bad_write):
                self.assertIsNone(run_between_call([sub_x_imm(0, 29, 0x40)], bad_write, [movz(0, 0)])[0])
        # 3. Pointer capture / escape inside callee (stored to heap/global, moved to FP/SIMD, dc zva, blr, br, svc, udf, brk-only, pointer-taking PLT, recursion)
        for bad_escape in (
            [str_x_base(0, 2, 0), RET],
            [fmov_d_x(0, 0), RET],
            [dup_v_x(0, 0), RET],
            [dc_zva(0), RET],
            [blr(2), RET],
            [BR(2)],
            [SVC, RET],
            [0x00000000],                              # udf #0 (zero-filled)
            [BRK],                                     # no reachable ret
            [bl(callee_at, callee_at), RET],           # direct recursion cycle
            [bl(callee_at, 0x400), RET],               # unproved nested callee while x0 holds caller pointer
            [mov_x(19, 0), RET],                       # leaks x0 in callee-saved x19
            [stur_x(8, 29, -0x90), RET],               # writes through caller's x29 into [sp, #0x80]
        ):
            with self.subTest(bad_escape=bad_escape):
                self.assertIsNone(run_between_call([sub_x_imm(0, 29, 0x40)], bad_escape, [movz(0, 0)])[0])
        # Pointer-taking PLT imports (modff / frexpf / memcpy) must NOT be treated as safe no-pointer calls
        for ptr_plt in ('modff', 'frexpf', 'memcpy'):
            with self.subTest(ptr_plt=ptr_plt):
                self.assertIsNone(run_between_call(
                    [sub_x_imm(0, 29, 0x40)],
                    [stp_x_sp_pre(29, 30, -0x20), bl(callee_at + 4, plt_at), ldp_x_sp_post(29, 30, 0x20), RET],
                    [movz(0, 0)], plt=ptr_plt)[0])
        # 4. Callee returns caller pointer (identity: ret) and caller writes through returned x0 or passes it untouched to an unproved bl
        self.assertIsNone(run_between_call([add_x_sp(0, 0x80)], [RET], [str_x_base(9, 0, 0), movz(0, 0)])[0])
        self.assertIsNone(run_between_call([sub_x_imm(0, 29, 0x40)], [RET], [])[0])   # x0 stays ('sp', 0xd0) into bl 0x400
        self.assertIsNone(run_between_call([sub_x_imm(0, 29, 0x40)], [csel_x(0, 0, 2), RET], [str_x_base(9, 0, 0), movz(0, 0)])[0])
        # 5. Callee writes outside its own frame (above entry sp into caller's stack)
        self.assertIsNone(run_between_call([sub_x_imm(0, 29, 0x40)], [str_x_sp(8, 0x80), RET], [movz(0, 0)])[0])
        self.assertIsNone(run_between_call([sub_x_imm(0, 29, 0x40)], [sub_sp(0x20), str_x_sp(8, 0x20), add_sp(0x20), RET], [movz(0, 0)])[0])
        # 6. Callee spills x0 to its own stack and passes its own stack pointer to an unproved nested call
        self.assertIsNone(run_between_call(
            [sub_x_imm(0, 29, 0x40)],
            [sub_sp(0x20), str_x_sp(0, 0x10), add_x_sp(0, 0x10), bl(callee_at + 12, 0x400), add_sp(0x20), RET],
            [movz(0, 0)])[0])

    NORET = 0x2000

    def _after_a_call(self, callee, pad=()):
        """Sonic Racing: CrossWorlds 1.41 main+0x726240 / +0x726244 (issue #3383): one function ends with bl to `callee` and the next starts right after it, entered
        by bl from elsewhere. The first passes sp to an unproved call before that bl, so its state has lost the stack; the second spills a 32-bit index to
        [sp, #0x80] across a call and reloads it as 64-bit before cmp w4, #5; b.hi; ldrsw; br x18. (words, targets, the second function's start)"""
        self._put_code(self.NORET, callee)
        first = [add_x_sp(0, 0), bl(4, 0x404), mov_x(0, 1), bl(12, self.NORET)] + list(pad)
        at = 4 * len(first)
        # at: sub sp; add x29; subs w4, w8, #1; cbz w0, spill; b join; spill: str x4, [sp, #0x80]; bl; ldr x4, [sp, #0x80]; join: cmp; b.hi; adrp; add; adr; ldrsw; add; br
        spill, join = at + 20, at + 32
        adr_at = join + 16
        t = [join + 32 + 4 * i for i in range(6)]
        self.table(t, rel=adr_at)
        second = [sub_sp(0xa0), add_x_sp(29, 0x90), subs_w(4, 8, 1), cbz(0, at + 12, spill), B(at + 16, join),
                  str_x_sp(4, 0x80), bl(spill + 4, spill + 0x404), ldr_x_sp(4, 0x80),
                  cmp_w(4, 5), bcond(HI, join + 4, t[-1] + 4), ADRP(17, join + 8, self.TABLE), ADDI(17, 17, self.TABLE & 0xfff),
                  adr(18, adr_at, adr_at), ldrsw(0, 17, 4), ADDR(18, 18, 0), BR(18)] + [RET] * 7
        return first + second, t, at

    def test_a_call_that_never_returns_ends_the_block(self):
        # 0x103840: stp x29, x30, [sp, #-0x10]!; mov x29, sp; mov x3, x0; mov w1, #8; bl (a reporting function that returns); b .; udf
        n = self.NORET
        self._put_code(0x2100, [RET])
        reporter = [stp_x_sp_pre(29, 30, -0x10), add_x_sp(29, 0), mov_x(3, 0), movz(1, 8), bl(n + 16, 0x2100), B(n + 20, n + 20), 0]
        w, t, at = self._after_a_call(reporter)
        self.assertEqual(self.site(w, entries=(at,)), t)
        # Even when the inner reporting helper exceeds CALLEE_INSNS, the outer b . still proves noreturn without descending into it
        self._put_code(0x2100, [NOP] * (jump_solver.CALLEE_INSNS + 8) + [RET])
        self.assertEqual(self.site(w, entries=(at,)), t)
        # In text without unwind entries (unwound=False), udf padding after a non-returning bl starts an indirect-only function cleanly
        w_pad, t_pad, _ = self._after_a_call(reporter, pad=(0,))
        self.assertEqual(self.site(w_pad, unwound=False), t_pad)

    def test_dead_code_after_unannotated_noreturn_does_not_poison_table(self):
        # Inside one function, an unannotated fatal helper called after cmp w4,#5; b.hi may be followed by dead fall-through code (b dispatch).
        # Ending the block without falsely seeding that unpadded dead block must keep the guarded table proved (both unwound=True and unwound=False).
        n = self.NORET
        self._put_code(n, [B(n, n)])
        # 0: ldr w4; 4: cmp w4,#5; 8: b.hi exit(52); 12: cbz w0, disp(24); 16: bl NORET; 20: b disp(24) [dead];
        # 24: adrp x17; 28: add x17; 32: adr x18; 36: ldrsw x0,[x17,x4,lsl #2]; 40: add x18,x18,x0; 44: br x18; 48..72: targets; 76: ret
        t = [48 + 4 * i for i in range(6)]
        self.table(t, rel=32)
        w = [ldr_w(4), cmp_w(4, 5), bcond(HI, 8, 72), cbz(0, 12, 24), bl(16, n), B(20, 24),
             ADRP(17, 24, self.TABLE), ADDI(17, 17, self.TABLE & 0xfff), adr(18, 32, 32), ldrsw(0, 17, 4), ADDR(18, 18, 0), BR(18)] + [RET] * 7
        self.assertEqual(self.site(w, unwound=True), t)
        self.assertEqual(self.site(w, unwound=False), t)

    def test_noreturn_call_still_feeds_exception_landing_pad(self):
        # A throwing noreturn call (__cxa_throw) still passes its post-call state to an LSDA landing pad catching that call.
        plt_at = 0x2800
        self._install_plt(plt_at, 0x5200, '__cxa_throw')
        # 0..8: base(x19) [callee-saved]; 8: ldr w20; 12: cmp w20,#3; 16: b.hi exit(48); 20: bl __cxa_throw;
        # 24 (landing pad): ldrsw x18,[x19,x20,lsl #2]; 28: add x18,x18,x19; 32: br x18; 36..48: targets; 52: ret
        t = [36 + 4 * i for i in range(4)]
        self.table(t)
        w = [ADRP(19, 0, self.TABLE), ADDI(19, 19, self.TABLE & 0xfff), ldr_w(20), cmp_w(20, 3), bcond(HI, 16, 52),
             bl(20, plt_at), ldrsw(18, 19, 20), ADDR(18, 18, 19), BR(18)] + [RET] * 5
        self.assertEqual(self.site(w, landing={24: [(20, 24)]}), t)

    def test_callees_that_end_the_block(self):
        n, plt_at = self.NORET, 0x2800
        cases = {
            'self-branch': [B(n, n)],
            'multi-instruction infinite loop': [NOP, B(n + 4, n)],
            'brk on one path, b . on the other': [cbz(0, n, n + 8), B(n + 4, n + 4), BRK],
            'a call to a callee that never returns': [stp_x_sp_pre(29, 30, -0x10), bl(n + 4, 0x2100), ldp_x_sp_post(29, 30, 0x10), RET],
            'a huge returning call then a call that never returns': [stp_x_sp_pre(29, 30, -0x10), bl(n + 4, 0x2c00), bl(n + 8, 0x2100), ldp_x_sp_post(29, 30, 0x10), RET],
            'a tail call to it': [B(n, 0x2100)],
            'a call to the abort import': [stp_x_sp_pre(29, 30, -0x10), bl(n + 4, plt_at), 0],
        }
        for name, callee in cases.items():
            with self.subTest(name):
                self.img = bytearray(0x6000)
                self._put_code(0x2100, [movz(0, 1), B(0x2104, 0x2104)])
                self._put_code(0x2c00, [NOP] * (jump_solver.CALLEE_INSNS + 8) + [RET])
                self._install_plt(plt_at, 0x5200, 'abort')
                w, t, at = self._after_a_call(callee)
                callees = jump_solver.CalleeAnalyzer(self.img, lambda a: 0 <= a < 0x4000)
                self.assertTrue(callees.noreturn(n))
                if 'huge' in name: self.assertNotIn(0x2c00, callees._noret)   # inner CALLEE_INSNS cap fell back locally without aborting outer proof
                self.assertEqual(self.site(w, entries=(at,), callees=callees), t)

    def test_callees_that_may_return_keep_the_fall_through(self):
        # fail closed: the fall-through stays, carrying the lost stack into the second function, whose table is then refused
        n, plt_at = self.NORET, 0x2800
        cases = {
            'a ret on one path': [cbz(0, n, n + 8), B(n + 4, n + 4), RET],
            'an indirect branch': [cbz(0, n, n + 8), B(n + 4, n + 4), BR(2)],
            'an indirect call then a ret': [blr(2), RET],
            'a tail call to a function that returns': [B(n, 0x2100)],
            'zero fill': [0],
            'padding': [BRK],
            'a word that does not decode': [TRAP],
            'past the end of the code': [B(n, 0x4000)],
            'recursion': [bl(n, n), RET],
            'longer than the walk may go': [NOP] * (jump_solver.CALLEE_INSNS + 1) + [B(n + 4 * (jump_solver.CALLEE_INSNS + 1), n + 4 * (jump_solver.CALLEE_INSNS + 1))],
            'a call to an import that returns': [stp_x_sp_pre(29, 30, -0x10), bl(n + 4, plt_at), ldp_x_sp_post(29, 30, 0x10), RET],
            'a tail call to it': [B(n, plt_at)],
        }
        for name, callee in cases.items():
            with self.subTest(name):
                self.img = bytearray(0x6000)
                self._put_code(0x2100, [RET])
                self._install_plt(plt_at, 0x5200, 'memcpy')
                w, t, at = self._after_a_call(callee)
                callees = jump_solver.CalleeAnalyzer(self.img, lambda a: 0 <= a < 0x4000)
                self.assertFalse(callees.noreturn(n))
                self.assertIsNone(self.site(w, entries=(at,), callees=callees))
                # Shared CalleeAnalyzer caches returning callees as False as well
                self.assertIn(n, callees._noret)
                self.assertFalse(callees._noret[n])

    def test_shifted_down_then_a_32_bit_compare(self):
        # ASTRAL CHAIN main+0x6db104: lsr x17,x11,#32; cmp w17,#5; b.hi; ldrsw x17,[x13,x17,lsl #2]: the shift leaves the upper half zero
        t = [40 + 4 * i for i in range(5)]; self.table(t)
        def run(shift): return self.site(self.base() + [ldr_x(11), shift, cmp_w(22, 4), bcond(HI, 20, 60), ldrsw(18, 4, 22), ADDR(18, 18, 4), BR(18)] + [RET] * 10)
        self.assertEqual(run(lsr_x(22, 11, 32)), t)
        self.assertEqual(run(ubfx_x(22, 11, 8, 32)), t)
        self.assertIsNone(run(lsr_x(22, 11, 31)))   # 33 bits: the compare leaves the top one unknown

    def test_widening_keeps_the_parts_that_held(self):
        # ASTRAL CHAIN main+0x6db1a4: w12 - 2 checked against 3 on four paths of a loop; the root's full range grows past the visits allowed, its low 32 bits do not
        r = ('p', 1, 12, 64)
        old = jump_solver._mk(2, 5, jump_solver.FULL, ((jump_solver.M32, 2, 5),))
        new = jump_solver._mk(0, jump_solver.M64, jump_solver.FULL, ((jump_solver.M32, 2, 5),))
        self.assertEqual(jump_solver._mrange(jump_solver._widen(old, new, r), jump_solver.M32), (2, 5))
        self.assertEqual(jump_solver._widen(new, jump_solver._mk(0, jump_solver.M64, jump_solver.FULL, ((jump_solver.M32, 0, 9),)), r), jump_solver._default(r))
        # A 16-bit masked range widens independently of the full range as well
        old16 = jump_solver._mk(0, 16, jump_solver.FULL, ((0xffff, 0, 16),))
        new16 = jump_solver._mk(0, jump_solver.M64, jump_solver.FULL, ((0xffff, 0, 16),))
        self.assertEqual(jump_solver._mrange(jump_solver._widen(old16, new16, r), 0xffff), (0, 16))
        self.assertEqual(jump_solver._widen(new16, jump_solver._mk(0, jump_solver.M64, jump_solver.FULL, ((0xffff, 0, 32),)), r), jump_solver._default(r))

    def test_guard_root_keeps_w_register_width_during_widening(self):
        # Timespinner: sub w10,w14,#1; cmp w10,#3; b.hi. The taken interval cannot be inverted across the wrap.
        m = jump_solver.M32
        value = ('s', ('d', 0, 14, 32), (('add', -1, 32),))
        state = jump_solver.State([value] * 31, {}, None)
        self.assertTrue(jump_solver._refine(state, value, 10, ('cmp', 'hi', 3, 32, True), (4, m)))
        narrowed = state.regs[10]
        root = narrowed[1]
        self.assertNotEqual(narrowed, value)
        prior = jump_solver._mk(4, 100, jump_solver.FULL)
        state.cons[root] = jump_solver._widen(prior, state.con(root), root)
        widened = jump_solver._eval(state, narrowed)
        assert widened is not None
        self.assertEqual(widened.hi, m)

    def test_zero_extended_after_the_check(self):
        # Mario Tennis Aces main+0x35837c: cmp w8,#4; b.hi; and x18,x8,#0xffffffff
        t = [40 + 4 * i for i in range(5)]; self.table(t)
        w = self.base(16) + [ldr_x(8), cmp_w(8, 4), bcond(HI, 16, 60), zext(18, 8), ldrsw(18, 16, 18), ADDR(18, 18, 16), BR(18)] + [RET] * 8
        self.assertEqual(self.site(w), t)

    def test_complemented_index(self):
        # Return of the Obra Dinn main+0x6eea88: tst w17,#7; b.eq; mvn w17,w17; and x18,x17,#7: 1..7 complemented, 7 entries where the mask allows 8
        t = [44 + 4 * i for i in range(7)]; self.table(t)
        w = self.base(16) + [ldr_w(17), tst_w(17, 3), bcond(EQ, 16, 72), mvn_w(17, 17), and_x(18, 17, 3), ldrsw(18, 16, 18), ADDR(18, 18, 16), BR(18)] + [RET] * 10
        self.assertEqual(self.site(w), t)
        w[5] = NOP   # no test: the mask's 8 entries, the eighth not an instruction
        self.assertIsNone(self.site(w))

    def test_mask_whose_highest_value_leaves(self):
        # Tied Together: and w18,w17,#7; cmp w18,#7; b.eq: 7 entries
        t = [40 + 4 * i for i in range(7)]; self.table(t)
        w = self.base(16) + [ldr_w(17), and_w(18, 17, 3), cmp_w(18, 7), bcond(EQ, 20, 68), ldrsw(18, 16, 18), ADDR(18, 18, 16), BR(18)] + [RET] * 10
        self.assertEqual(self.site(w), t)

    def test_bit_test_before_and_after_the_mask(self):
        # ULTRA STREET FIGHTER II main+0x590ee8: tbnz w17,#3; and x18,x17,#0xf. Manual Samuel main+0x6d9d44: and w13,w17,#7; tbnz w17,#2; ldrsw x13,[x14,x13,lsl #2]
        t = [44 + 4 * i for i in range(8)]; self.table(t)
        w = self.base(13) + [ldr_w(17), tbnz(17, 3, 12, 40), and_x(18, 17, 4), ldrsw(18, 13, 18), ADDR(18, 18, 13), BR(18), RET] + [RET] * 10
        self.assertEqual(self.site(w), t)
        t = [40 + 4 * i for i in range(4)]; self.table(t)
        w = self.base(14) + [ldr_w(17), and_w(13, 17, 3), tbnz(17, 2, 16, 40), ldrsw(13, 14, 13), ADDR(18, 13, 14), movz(11, 0), BR(18)] + [RET] * 6
        self.assertEqual(self.site(w), t)
        for guard in (tbnz(16, 2, 16, 40), tbnz(17, 1, 16, 40), tbz(17, 2, 16, 40)):   # another register, another bit, the other way
            with self.subTest(guard=hex(guard)):
                w[4] = guard
                self.assertIsNone(self.site(w))
        for bit in (0, 1):   # and wI,wS,#2^(t+1)-1; tbnz wS,#t: 2^t entries, the next one poisoned
            with self.subTest(bit=bit):
                t = [40 + 4 * i for i in range(1 << bit)]; self.table(t)
                w[3:5] = [and_w(13, 17, bit + 1), tbnz(17, bit, 16, 40)]
                self.assertEqual(self.site(w), t)

    def test_check_on_a_mask_made_in_another_block(self):
        # FINAL FANTASY CRYSTAL CHRONICLES Remastered main+0x2d103cc: and x6,x17,#0x7ff; cbz ... in the predecessor; and w18,w17,#0x7ff; cmp w18,#3; b.hi; ldrsw x18,[x27,x6,lsl #2]
        t = [56 + 4 * i for i in range(4)]; self.table(t)
        w = self.base(27) + [ldr_w(17), and_x(6, 17, 11), cbz(17, 16, 28), B(20, 28), RET,
                             and_w(18, 17, 11), cmp_w(18, 3), bcond(HI, 36, 72), ldrsw(18, 27, 6), ADDR(18, 18, 27), BR(18)] + [RET] * 8
        self.assertEqual(self.site(w), t)
        w[3] = and_x(6, 17, 8)   # a narrower mask in the predecessor: S & 0x7ff <= 3 bounds S & 0xff as well
        self.assertEqual(self.site(w), t)
        w[3] = and_x(6, 17, 12)   # a wider one does not: bit 11 is free, 0x804 entries
        self.assertIsNone(self.site(w))

    def test_adr_relative_entries_and_halfword_tables(self):
        # Tears of the Kingdom main+0x393bb0: adr x18,#L; ldrsw x1,[x17,x0,lsl #2]; add x18,x18,x1. Animal Crossing: New Horizons: ldrh; adr; add x18,x18,xE,lsl #2
        t = [40 + 4 * i for i in range(6)]; self.table(t, rel=24)
        w = self.base(17) + [ldr_w(0), cmp_w(0, 5), bcond(HI, 16, 64), NOP, adr(18, 24, 24), ldrsw(1, 17, 0), ADDR(18, 18, 1), BR(18)] + [RET] * 10
        self.assertEqual(self.site(w), t)
        t = [40 + 4 * i for i in range(3)]; self.table(t, fmt='<H', rel=24)
        w[7:9] = [ldrh(1, 17, 0), add_lsl2(18, 18, 1)]; w[3] = cmp_w(0, 2)
        self.assertEqual(self.site(w), t)

    def test_bases_far_back_copied_and_set_later(self):
        # ASTRAL CHAIN main+0x6db4a0: x24 set 441 instructions back; Super Smash Bros. Ultimate main+0x2b74458: adrp x7 + add, mov x30,x7 ... mov x7,x30;
        # Blasphemous main+0xae95f8: the loop's base set after the dispatch in address order, then a branch back
        n = 450
        w = self.base(24) + [mov_x(30, 24)] + [NOP] * n + [mov_x(7, 30), ldr_w(18), cmp_w(18, 2), bcond(HI, 4 * (n + 6), 4 * (n + 14)), ldrsw(18, 7, 18), ADDR(18, 18, 7), BR(18)] + [RET] * 6
        t = [4 * (n + 10) + 4 * i for i in range(3)]; self.table(t)
        self.assertEqual(self.site(w), t)
        w = [B(0, 28), ldr_w(18), cmp_w(18, 2), bcond(HI, 12, 40), ldrsw(18, 17, 18), ADDR(18, 18, 17), BR(18), ADRP(17, 28, self.TABLE), ADDI(17, 17, 0), B(36, 4), RET, RET, RET]
        t = [40, 44, 48]; self.table(t)
        self.assertEqual(self.site(w), t)

    def test_page_zero_numbers_are_no_base(self):
        # Cuphead 1.3.7 main+0x59dc90: x12 is one loop's base and another's constant 1 (mov w12,#1); a path with a number in page zero never reaches a table load
        t = [48, 52, 56]; self.table(t)
        w = [ldr_w(8), cbz(8, 4, 20), ADRP(12, 8, self.TABLE), ADDI(12, 12, 0), B(16, 24), movz(12, 1), ldr_w(18), cmp_w(18, 2), bcond(HI, 32, 60),
             ldrsw(18, 12, 18), ADDR(18, 18, 12), BR(18)] + [RET] * 6
        self.assertEqual(self.site(w), t)
        w[5] = ADRP(12, 20, 0x5000)   # another real base on that path: two tables, no proof
        self.assertIsNone(self.site(w))


class FoundOnTheCorpus(Solver):
    """Forms the comparison with the recognizers on every supported game's modules brought out"""
    def test_index_loaded_from_a_byte_table(self):
        # OCTOPATH TRAVELER subsdk0+0x1a7210 (a movie middleware): ldrb w10,[x9,x10]; cmp w10,#0xa; b.hi; ldrsw x10,[x11,x10,lsl #2]: the loaded byte is the index
        t = [44 + 4 * i for i in range(11)]; self.table(t)
        w = [ADRP(11, 0, self.TABLE), ADDI(11, 11, 0), ldr_x(9), ldr_w(10), ldrb_reg(10, 9, 10), cmp_w(10, 10), bcond(HI, 24, 96), ldrsw(10, 11, 10), ADDR(18, 10, 11), BR(18)] + [RET] * 16
        self.assertEqual(self.site(w), t)

    def test_index_from_the_high_nibble_of_a_byte_load(self):
        # STAR OCEAN First Departure R main+0x30e4c0: ldrb w2,[x12,#1]; lsr w18,w2,#4; cmp w18,#0xf; b.eq default.
        targets = [36 + 4 * i for i in range(15)]
        self.table(targets)
        load_byte = 0x39400582  # ldrb w2, [x12, #1]
        shift_nibble = 0x53047c52  # lsr w18, w2, #4
        words = [ADRP(17, 0, self.TABLE), ADDI(17, 17, 0), load_byte, shift_nibble, cmp_w(18, 15), bcond(EQ, 20, 96),
                 ldrsw(18, 17, 18), ADDR(18, 18, 17), BR(18)] + [RET] * 16
        self.assertEqual(self.site(words), targets)
        words[2] = 0x39c00582  # ldrsb w2, [x12, #1]: the sign-extended byte can index past the table
        self.assertIsNone(self.site(words))

    def test_pointer_authenticated_returns(self):
        # the Switch 2 SDK's sdk module ends functions with retab: a return, not unknown control flow
        t = [36 + 4 * i for i in range(3)]; self.table(t)
        w = [ADRP(4, 0, self.TABLE), ADDI(4, 4, 0), ldr_w(18), cmp_w(18, 2), bcond(HI, 16, 48), ldrsw(18, 4, 18), ADDR(18, 18, 4), BR(18), RETAB, RETAB, RETAB, RETAB, RETAB]
        self.assertEqual(self.site(w), t)

    def test_functions_entered_by_calls_inside_the_range(self):
        # DRAGON QUEST XI S main: 70 MB of text without unwind entries is analysed in pieces of many functions, each entered by a bl from another
        t = [52 + 4 * i for i in range(3)]; self.table(t)
        w = [bl(0, 12), RET, NOP, ADRP(4, 12, self.TABLE), ADDI(4, 4, 0), ldr_w(18), cmp_w(18, 2), bcond(HI, 28, 64), ldrsw(18, 4, 18), ADDR(18, 18, 4), BR(18), RET, RET] + [RET] * 6
        self.assertEqual(self.site(w), t)

    def test_function_starts_in_text_without_unwind_entries(self):
        # DRAGON QUEST XI S main+0x3edcbf0: a virtual function after another's ret and its trap padding, in text without unwind entries: only an indirect call reaches it
        t = [48 + 4 * i for i in range(3)]; self.table(t)
        w = [RET, 0, ADRP(4, 8, self.TABLE), ADDI(4, 4, 0), ldr_w(18), cmp_w(18, 2), bcond(HI, 20, 60), ldrsw(18, 4, 18), ADDR(18, 18, 4), BR(18), RET, RET] + [RET] * 6
        md = Cs(CS_ARCH_ARM64, CS_MODE_ARM); md.detail = True
        ins = [p for i, x in enumerate(w) for p in md.disasm(struct.pack('<I', x), 4 * i)]
        self.assertNotIn(36, jump_solver.solve(ins, self.img, lambda a: True)[0])   # a function its FDE describes: dead code
        self.assertEqual(jump_solver.solve(ins, self.img, lambda a: True, unwound=False)[0].get(36), t)

    def test_a_copy_stays_tied_to_its_source_through_a_loop(self):
        # Mario + Rabbids Kingdom Battle subsdk0+0x7340b8: mov w18,w17 at the loop's head, then w17 checked again before the dispatch; w17 counts up around the loop
        t = [48 + 4 * i for i in range(5)]; self.table(t)
        w = [ADRP(9, 0, self.TABLE), ADDI(9, 9, 0), ldr_w(17), mov_w(18, 17), cmp_w(17, 4), bcond(HI, 20, 68), ldrsw(18, 9, 18), ADDR(18, 18, 9), BR(18), RET, RET,
             RET, add_w(17, 17, 1), B(52, 12), RET, RET, RET, RET]
        self.table([48, 52, 56, 60, 64])
        self.assertEqual(self.site(w), [48, 52, 56, 60, 64])


class Refusals(Solver):
    """What a proof must not survive"""
    T = [36 + 4 * i for i in range(5)]

    def words(self):
        self.table(self.T)
        return [ADRP(4, 0, self.TABLE), ADDI(4, 4, 0), ldr_w(18), cmp_w(18, 4), bcond(HI, 16, 56), ldrsw(18, 4, 18), ADDR(18, 18, 4), BR(18)] + [RET] * 10

    def test_writes_between_the_check_and_the_load(self):
        for word in (mov_w(18, 0), ADDI(18, 18, 1), ldr_w(18), bl(20, 52), SVC):
            with self.subTest(word=hex(word)):
                w = self.words(); w.insert(5, word); w[4] = bcond(HI, 16, 60)
                self.assertIsNone(self.site(w))
        for word in (NOP, ldr_s(18), mov_x(9, 0), cmp_x(18, 0)):   # not the index, or only the flags after the branch
            with self.subTest(word=hex(word)):
                w = self.words(); w.insert(5, word); w[4] = bcond(HI, 16, 60)
                self.assertEqual(self.site(w), self.T)

    def test_a_call_keeps_callee_saved_registers(self):
        t = [40 + 4 * i for i in range(5)]; self.table(t)
        w = [ADRP(19, 0, self.TABLE), ADDI(19, 19, 0), ldr_w(20), cmp_w(20, 4), bcond(HI, 16, 60), bl(20, 60), ldrsw(18, 19, 20), ADDR(18, 18, 19), BR(18)] + [RET] * 8
        self.assertEqual(self.site(w), t)
        w[0:2] = [ADRP(4, 0, self.TABLE), ADDI(4, 4, 0)]; w[6:8] = [ldrsw(18, 4, 20), ADDR(18, 18, 4)]   # x4 is caller-saved
        self.assertIsNone(self.site(w))

    def test_entries_past_the_check(self):
        # a landing pad (nso_code.landing_pads) branching into the run: the unwinder enters it from the call it catches, with x18 whatever the callee left
        t = [36 + 4 * i for i in range(5)]; self.table(t)
        w = [ADRP(19, 0, self.TABLE), ADDI(19, 19, 0), bl(8, 80), ldr_w(18), cmp_w(18, 4), bcond(HI, 20, 60), ldrsw(18, 19, 18), ADDR(18, 18, 19), BR(18)] + [RET] * 9 + [B(72, 24)]
        self.assertEqual(self.site(w), t)   # nothing says 72 runs: dead code
        self.assertIsNone(self.site(w, landing={72: [(8, 12)]}))
        self.assertEqual(self.site(w, landing={72: [(100, 104)]}), t)   # it catches no call of this function
        w = self.words()
        for entry in (8, 20, 24):   # a branch from another function: past the base's initialization or past the check
            with self.subTest(entry=entry):
                self.assertIsNone(self.site(w, entries=[entry]))
                self.assertIsNone(self.site(w, outside=[entry]))   # a table in another function
        self.assertEqual(self.site(w, entries=[0]), self.T)

    def test_a_branch_back_from_the_tables_own_targets(self):
        # code at a target returns into the run with its index still checked: provable, where a syntactic check refused any branch past the guard
        self.table(self.T)
        w = [ADRP(4, 0, self.TABLE), ADDI(4, 4, 0), ldr_w(19), cmp_w(19, 4), bcond(HI, 16, 56), ldrsw(18, 4, 19), ADDR(18, 18, 4), BR(18), RET, B(36, 20)] + [RET] * 8
        self.assertEqual(self.site(w), self.T)
        w[9] = B(36, 24)   # past the load: the add then reads a target, not an entry
        self.assertIsNone(self.site(w))
        w = self.words(); w[9] = B(36, 20)   # back to the load, but x18 now holds a target, not the index
        self.assertIsNone(self.site(w))

    def test_base_paths_and_clobbers(self):
        w = self.words(); w[1] = mov_w(4, 0)   # a 32-bit write of the base
        self.assertIsNone(self.site(w))
        w = [ldr_w(8), cbz(8, 4, 16), ADRP(4, 8, self.TABLE), B(12, 20), ADRP(4, 16, 0x5000), ADDI(4, 4, 0), ldr_w(18), cmp_w(18, 4), bcond(HI, 32, 64),
             ldrsw(18, 4, 18), ADDR(18, 18, 4), BR(18)] + [RET] * 8
        self.assertIsNone(self.site(w))   # two bases reach the load

    def test_tables_and_targets_must_be_real(self):
        w = self.words()
        for bad in (20, 38, 0x1000):   # the load again with x18 a target, not an index; misaligned; outside the function
            with self.subTest(bad=bad):
                self.table([bad] + self.T[1:])
                self.assertIsNone(self.site(w))
        self.table([8] + self.T[1:])   # back before the check: fine
        self.assertEqual(self.site(w), [8] + self.T[1:])
        w[0] = ADRP(4, 0, 0x6000)   # past the image
        self.assertIsNone(self.site(w))

    def test_undecoded_words_and_unknown_control_flow(self):
        w = self.words(); w.insert(5, TRAP); w[4] = bcond(HI, 16, 60)
        self.assertIsNone(self.site(w))   # nothing falls through an undecoded word into the load
        w = self.words(); w[2] = 0xd63f0000   # blr x0 replaces the index
        self.assertIsNone(self.site(w))

    def test_loop_state_constants_stay_tied_to_their_register(self):
        # Manual Samuel main+0x6d9d44: mov w17,#4 is one of the table's own targets, then and w13,w17,#7; tbnz w17,#2: 4 never reaches the load
        t = [36, 40, 44, 48]; self.table(t)
        w = [ADRP(14, 0, self.TABLE), ADDI(14, 14, 0), ldr_w(17), and_w(13, 17, 3), tbnz(17, 2, 16, 52), ldrsw(13, 14, 13), ADDR(18, 13, 14), BR(18), RET,
             movz(17, 4), B(40, 12), B(44, 12), movz(17, 1), RET]
        self.table([36, 40, 44, 48])
        self.assertEqual(self.site(w), [36, 40, 44, 48])


class Driver(unittest.TestCase):
    """The rewriter's driver: the solver's tables in the site list, and entries from other functions found in the whole module"""
    TABLE = 0x2040

    def rewrite(self, incoming=None, byte_table=False):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_nso_match import image
        words = [ADRP(11, 0x100, self.TABLE), ADDI(11, 11, self.TABLE & 0xfff), ldr_w(15), and_w(13, 15, 3), tbnz(15, 2, 0x10c, 0x128), ldrsw(13, 11, 13), ADDR(18, 13, 11),
                 BR(18), RET, RET, RET, RET, RET]
        functions = {0x100: words}
        if incoming is not None: functions[0x200] = [B(0x200, incoming), RET]
        if byte_table:   # adr x18,#L; ldrb w0,[x17,x16]; add x18,x18,x0,lsl #2; br x18: 256 pads from L, here the first function's start
            functions[0x200] = [adr(18, 0x200, 0x100), 0x38706a20, add_lsl2(18, 18, 0), BR(18), RET]
        raw = image(functions)
        for i, target in enumerate([0x100, 0x120, 0x124, 0x128]): struct.pack_into('<i', raw, self.TABLE + 4 * i, target - self.TABLE)
        struct.pack_into('<i', raw, self.TABLE + 16, 0x1000)
        raw[0x1100:0x111c] = raw[0x20:0x3c]; struct.pack_into('<I', raw, 4, 0x1100)
        struct.pack_into('<ii', raw, 0x1110, 0x3000 - 0x1100, 0x300c + 8 * len(functions) - 0x1100)
        raw[0x10:0x14] = b'NRO0'; struct.pack_into('<I', raw, 0x18, len(raw))
        struct.pack_into('<6I', raw, 0x20, 0, 0x1000, 0x1000, 0x2000, 0x3000, 0x1000); struct.pack_into('<I', raw, 0x38, 0)
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'input.nro'; src.write_bytes(raw)
            run = subprocess.run([sys.executable, str(TOOLS / 'patch_nso.py'), str(src), tmp, 'nro0'],
                                 env=os.environ | {'DM_GAME': '010015100B514000', 'DM_REWRITE_J': '1'}, capture_output=True, text=True)
            path = Path(tmp) / 'nro0.sites.tsv'
            rows = [line.split('\t') for line in path.read_text().splitlines()] if path.exists() else []
        return run, [[int(t, 0) for t in row[2].split()] for row in rows if row[1] == 'T']

    def test_exact_targets(self):
        run, targets = self.rewrite()
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(targets, [[0x100, 0x120, 0x124, 0x128]])

    def test_branches_from_other_functions(self):
        run, _ = self.rewrite(incoming=0x110)   # the tbnz: the mask is skipped
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('jump table 11c', run.stderr)
        run, _ = self.rewrite(incoming=0x10c)   # the mask, with whatever x11 holds there: no base
        self.assertNotEqual(run.returncode, 0)
        run, targets = self.rewrite(incoming=0x100)   # the function's start
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(targets, [[0x100, 0x120, 0x124, 0x128]])

    def test_tables_in_other_functions(self):
        run, _ = self.rewrite(byte_table=True)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('an entry from another function is not proved', run.stderr)


if __name__ == '__main__': unittest.main()
