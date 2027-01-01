#!/usr/bin/env python3
"""Ampere ALU instructions through the offline translator (dmsh_xlate, arch sm86), on registers the translator cannot fold, their result stored to shared memory so
that it is kept: BREV, and HADD2 / HMUL2 with an immediate (test_dmsh_ampere_mem.py's Pokopia class has those two on constants, a negative immediate's sign, F2FP.MERGE_C,
F2I from a half, UP2UR, MEMBAR and ERRBAR). Needs DMSH_TEST_XLATE (the translator) like the other translator tests."""
import math, os, re, shutil, struct, subprocess, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_dmsh_ampere_mem import EXIT, GuardedWrites, PixelCovered, Translated, inst

STORE = (0x000fe8000000c800, 0x0000080609007388)   # STS.U32 [R9 * 16 + 8], R6 (unpredicated PT): the sink, R9 the thread index


# The 64-bit address of storage buffer 0 in R8:R9, as agl's analysis shaders and Bananza's muck normal pass take theirs
ULDC_SB0 = (0x000fe20000000a00, 0x0000040000047ab9)   # ULDC.64 UR4, c[0][0x10]: storage entry 0 of an NVN2 compute c0 with one storage slot
MOV_R8_UR4, MOV_R9_UR5 = (0x000fe20008000000, 0x0000000400087c02), (0x000fe20008000000, 0x0000000500097c02)


def waiting(i): return (i[0] | 0x3f << 52, i[1])   # the instruction waits on every scoreboard (control bits 116..121): it reads what an S2R before it wrote
def s2r_tid(rd): return (0x000e260000002100, 0x0000000000007919 | rd << 16)   # S2R Rd, SR_TID.X (Mario Kart World's encoding, write barrier 0)


class Alu(Translated):
    def kept(self, *code, srcs=()):
        """code between S2R R9 (and each register of srcs) = the thread index and the store of R6"""
        pre = b''.join(inst(*s2r_tid(r)) for r in (9, *srcs))
        body = b''.join(inst(*waiting(i)) for i in code)
        return self.translate(pre + body + inst(*waiting(STORE)) + inst(*EXIT), shared=0x1000)


class FloatRed(Translated):
    """RED.F32.FTZ.RN (0x98e, type 3 at bits 73..76, add): agl's scene analysis sums luminance with it (Ocarina of Time's probe_analyze 6e28359aa3558f61). Dropped with a log line, the exposure the CPU
    reads back from those buffers was several times too bright. A compare-and-swap loop on the word. On a storage buffer, dmsh_rewrite.float_add_msl makes the loop one native
    atomic add: test_storage_add_is_one_native_add fails when the translator or spirv-cross changes the loop's shape so that the rewrite no longer finds it (PR #1930)"""
    RED = (0x000fe20000000000 | 3 << 9, 0x0000000608ff098e)   # RED.F32.FTZ.RN [R8], R6: (control and type, opcode and registers)
    RED_E = (RED[0] | 1 << 8, RED[1])   # RED.E.F32.FTZ.RN [R8.64], R6: the 64-bit address of that storage buffer, as agl's analysis shaders add into theirs

    def test_adds_in_a_loop(self):
        msl = self.translate(b''.join(inst(*waiting(i)) for i in (s2r_tid(6), s2r_tid(8), s2r_tid(9), self.RED)) + inst(*EXIT))
        self.assertIn('atomic_compare_exchange_weak_explicit', msl)
        self.assertNotIn('atomic_fetch_add', msl)

    def test_storage_add_is_one_native_add(self):
        import dmsh_rewrite
        def red_e(off): return (self.RED_E[0], (self.RED_E[1] & ~(0xffffff << 40)) | ((off & 0xffffff) << 40))
        code = (b''.join(inst(*i) for i in (ULDC_SB0, MOV_R8_UR4, MOV_R9_UR5))
                + b''.join(inst(*waiting(i)) for i in (s2r_tid(6), red_e(0), red_e(4), red_e(8)))
                + inst(*EXIT))
        for reduced in (True, False):   # dmsh_build's default (an add) and XLATE_REDUCED=0 (spvFAdd)
            with self.subTest(reduced=reduced):
                msl = self.translate(code, nvn2_cs=[0, 1, 0, 0x20, 0], reduced=reduced)
                self.assertIn('cp_s0', msl)   # traced to the storage buffer, not the memory pool table
                self.assertRegex(msl, r'\(\*spvDescriptorSet0\.cp_s0\)\._m0\[int\(_\d+\)\]')
                out = dmsh_rewrite.float_add_msl(dmsh_rewrite.select_guards(msl))
                self.assertIn('static __attribute__((noinline)) void dm_atomic_add_f32', out)
                for w in (0, 1, 2):
                    self.assertRegex(out, rf'dm_atomic_add_f32\(\(device atomic_float\*\)&\(\*spvDescriptorSet0\.cp_s0\)\._m0\[{w}\], _\d+\);')
                self.assertNotIn('atomic_compare_exchange_weak_explicit', out)


class HalfRed(Translated):
    """RED.E.ADD.F16x2.FTZ.RN (0x98e, type 4 at bits 73..75): Donkey Kong Bananza's muck normal pass (be71d8f78b52e62f, e5f7ed151822e560) adds each face normal into its vertices'
    half4 normal, two halves per word. Dropped with a log line, the normals stayed the zeros the mesh pass writes, and normalizing them made NaN: black blots in the scene"""
    RED = (FloatRed.RED[0] & ~(7 << 9) | 4 << 9, FloatRed.RED[1])   # RED.F16x2.FTZ.RN [R8], R6

    RED_E_PT = (RED[0] | 1 << 8, RED[1] | 7 << 12)   # RED.E.F16x2.FTZ.RN [R8.64], R6, unpredicated (PT)

    def test_adds_in_a_loop(self):
        msl = self.translate(b''.join(inst(*waiting(i)) for i in (s2r_tid(6), s2r_tid(8), s2r_tid(9), self.RED)) + inst(*EXIT))
        self.assertNotIn('Invalid reduction type', ' '.join(self.res.get('notes', [])))
        self.assertIn('atomic_compare_exchange_weak_explicit', msl)

    LDG_R6 = (0x000fe2200c1e1900, 0x0000043f08067981)   # LDG.E R6, [R8.64 + 4]: the value from the word after the sum, so the GPU unpacks it (an immediate would be folded)

    def on_gpu(self, value, word, threads):
        """The translator's own kernel on this Mac's GPU: threads each add the half pair value (read from storage word 1) into storage word 0, which starts at word; word 0 after"""
        import metal_kernel
        code = b''.join(inst(*i) for i in (ULDC_SB0, MOV_R8_UR4, MOV_R9_UR5, self.LDG_R6)) + inst(*waiting(self.RED_E_PT)) + inst(*EXIT)
        msl = self.translate(code, nvn2_cs=[0, 1, 0, 0x20, 0])
        self.assertNotIn('if (false)', msl)
        return metal_kernel.run(msl, 'main0', [word, value], threads, argument_buffer=True)[0]

    @unittest.skipUnless(sys.platform == 'darwin' and shutil.which('xcrun'), 'needs Metal')
    def test_sums_on_gpu(self):   # 1,024 threads each add (1.0, 0.5): exactly (1024.0, 512.0)
        self.assertEqual(self.on_gpu(0x38003c00, 0, 1024), 0x60006400)

    @unittest.skipUnless(sys.platform == 'darwin' and shutil.which('xcrun'), 'needs Metal')
    def test_rounds_to_nearest_even_on_gpu(self):
        # (2048.0, 2048.0) + (3.0, 1.5): 2051 is a tie between 2050 and 2052, the even one is 2052 (0x6802); 2049.5 rounds to 2050 (0x6801). Toward zero would give 2050 and 2048
        self.assertEqual(self.on_gpu(0x3e004200, 0x68006800, 1), 0x68016802)


class DeadChannel(Translated):
    """An image read whose .x is dead and whose .y is used: the optimizer's RemoveNode followed the read as if it were removed, so the chain computing its coordinate lost its last use and went, and the
    shader read an uninitialized variable (Ocarina of Time's wind solver 04942f42cae10d0f, the encodings below are from it: its velocity field oscillated and the grass flickered at 10 Hz)"""
    Y_MINUS_1 = (0x000fe40007ffe0ff, 0xffffffff01077810)   # IADD R7, R1, -1
    SULD = (0x000f6200001e0300, 0x6000080006047b97)        # SULD.XY R4, [R6, R7]: R5 is .y
    STORE_Y = (STORE[0], 0x0000080509008388)               # STS.U32 [R9 * 16 + 8], R5

    def test_coordinate_survives(self):
        msl = self.translate(b''.join(inst(*waiting(i)) for i in (s2r_tid(1), s2r_tid(6), s2r_tid(9), self.Y_MINUS_1, self.SULD, self.STORE_Y)) + inst(*EXIT), shared=0x1000)
        self.assertRegex(msl, r'\+ \(-1\)|- 1\b')
        self.assertNotRegex(msl, r'(?m)^\s+int (_\d+);\n\s+int _\d+ = \1;')


class Brev(Alu):
    BREV = (0x001e240000000000, 0x0000001300067301)   # BREV R6, R19 (Pokémon Pokopia 6e8db04c25a53d8c, whose destination is R3)

    def test_reverses_the_bits(self):
        self.assertIn('reverse_bits', self.kept(self.BREV, srcs=(19,)))


class F2ip(Alu):
    """F2IP.U8 (0x243): Ocarina of Time's FoliageShader 83df46a0b1b379b4 packs colour with it, its foliage mesh shaders one byte at a time"""
    PAIR = (0x000fc400000004ff, 0x000000152c067243)   # F2IP.U8 R6, R44, R21
    ONE = (0x000fe4000000c4ff, 0x00000009ff067243)    # F2IP.U8.TRUNC R6, RZ, R9

    def test_packs_two_bytes(self):
        msl = self.kept(self.PAIR, srcs=(44, 21))
        self.assertIn('rint(', msl)
        self.assertIn('255.0', msl)

    def test_truncates(self):
        self.assertIn('trunc(', self.kept(self.ONE, srcs=(9,)))


class CarriesAndModifiers(Alu):
    """Constant inputs the translator folds, the result stored: IADD3's two carry predicates (sum >= 2^32 and sum >= 2 * 2^32, Mesa NAK's OpIAdd3 fold, checked on
    hardware), PLOP3's second table on the sources as they were, POPC / FLO with an immediate whose top bit (63) is no bitwise not, LEA.HI.SX32's sign-extended high
    word and LEA's negated B (~B + 1 with its carry; with .X the bitwise not). Encodings built for the test, each checked with nvdisasm 13.5 (sm_86)"""
    SEL_P0 = (0x000fc200040000ff, 0x00000001ff067807)   # SEL R6, RZ, 0x1, !P0: R6 = P0 ? 1 : 0

    def stored(self, *code):
        m = re.findall(r'\] = (\w+);', self.kept(*code))
        return m[-1] if m else None

    def test_popc_immediate_top_bit_is_no_not(self):
        self.assertEqual(self.stored((0x000fc20000000000, 0x800000ffff067909)), '9u')    # POPC R6, 0x800000ff

    def test_flo_immediate_top_bit_is_no_not(self):
        msl = self.kept((0x000fc200000e0000, 0x800400ffff067900))                         # FLO.U32 R6, 0x800400ff
        self.assertIn('spvFindUMSB(2147746047u)', msl)                                    # 0x800400ff itself, not its bitwise not

    def test_iadd3_carry_of_two_sets_both_predicates(self):
        iadd3 = (0x000fc2000791e9ff, 0xffffffffff077810)                                  # IADD3 R7, P0, P1, -RZ, -0x1, -RZ: 2^32 + 0xffffffff + 2^32
        self.assertEqual(self.stored(iadd3, self.SEL_P0), '1u')

    def test_plop3_second_table_reads_the_old_source(self):
        isetp = (0x000fc20003f42070, 0x000000ffff00720c)                                  # ISETP.EQ.U32.AND P2, PT, RZ, RZ, PT: P2 = true
        plop3 = (0x000fc2000104e070, 0x0000000000f0781c)                                  # PLOP3.LUT P2, P0, P2, PT, PT, 0x0, 0xf0: P2 = false, P0 = the old P2
        self.assertEqual(self.stored(isetp, plop3, self.SEL_P0), '1u')

    def test_lea_hi_sx32_sign_extends(self):
        mov = (0x000fc20000000fff, 0x80000000ff057802)                                    # MOV R5, 0x80000000
        lea = (0x000fc200078f0aff, 0x000000ff05067211)                                    # LEA.HI.SX32 R6, R5, RZ, 0x1: (0xffffffff:R5) >> 31
        self.assertEqual(self.stored(mov, lea), '4294967295u')

    def test_lea_negated_zero_b_carries(self):
        lea = (0x000fc200078000ff, 0x800000ffff067211)                                    # LEA R6, P0, RZ, -RZ, 0x0: ~0 + 1 carries out
        self.assertEqual(self.stored(lea, self.SEL_P0), '1u')

    def test_lea_x_not_b(self):
        lea = (0x000fc200038e04ff, 0x800000ffff067211)                                    # LEA.X R6, RZ, ~RZ, 0x0, PT: 0 + 0xffffffff + 1
        self.assertEqual(self.stored(lea), '0u')


class HalfImmediate(Alu):
    """HADD2 / HMUL2 Rd, Ra, imm (form 2): the second source is the immediate at bits 32..63, not the register field at 64 that HFMA2's B uses in that form. Pokopia's
    blur 85446a6753300fc8 steps its loop with HADD2 R6, R6, 2.0h; reading R0 there, the loop never ended and the GPU hung"""
    HADD2 = (0x000fe20000000800, 0x4000400006067430)   # HADD2 R6, R6, 2, 2 (field 64 = R0)
    HMUL2 = (HADD2[0], HADD2[1] & ~0xfff | 0x432)      # HMUL2 R6, R6, 2, 2: the same fields (no game encoding met)

    def test_hadd2_adds_the_immediate(self):
        msl = self.kept(self.HADD2, srcs=(6,))
        self.assertIn('spvFAdd', msl)
        self.assertRegex(msl, r'\b2\.0\b')   # read from R0 (never written) it was 0, and the add folded away

    def test_hmul2_multiplies_by_the_immediate(self):
        msl = self.kept(self.HMUL2, srcs=(6,))
        self.assertIn('spvFMul', msl)
        self.assertRegex(msl, r'\b2\.0\b')


class HalfFmaAlias(Alu):
    """HFMA2.MMA shares decoding and result modifiers with ordinary HFMA2.
    These are synthetic translation checks, including forms absent from the Orin recording."""
    R2UR = (0x000fe200000e0000, 0x00000000130473c2)   # R2UR UR4, R19

    def test_all_operand_forms_and_result_modifiers(self):
        for form in range(1, 8):
            slot32 = (21 << 32 if form == 1 else 0x3c003c00 << 32 if form in (2, 4) else
                      (3 << 54 | 0x10 << 38) if form in (3, 5) else 4 << 32)
            lo = 0x031 | form << 9 | 7 << 12 | 6 << 16 | 19 << 24 | slot32
            for modifier in (0, 1 << (77 - 64), 1 << (78 - 64), 1 << (79 - 64), 1 << (80 - 64)):
                with self.subTest(form=form, modifier=modifier):
                    hi = 0x000fe20000000014 | modifier   # the register in the 64-bit slot is R20
                    normal = self.kept(self.R2UR, (hi, lo), srcs=(19, 20, 21))
                    if modifier == 1 << (78 - 64):
                        self.assertNotIn('fma(half(', normal)
                        self.assertNotIn('fma(as_type<half2>', normal)
                    elif modifier == 1 << (80 - 64):
                        self.assertIn('fma(half(', normal)
                    else:
                        self.assertTrue('fma(as_type<half2>' in normal or 'fma(half2(' in normal, normal)
                    normal_info = self.res
                    mma = self.kept(self.R2UR, (hi, lo | 4), srcs=(19, 20, 21))
                    self.assertEqual(mma, normal)
                    self.assertEqual(self.res, normal_info)

    def test_f32_source_in_each_slot_uses_float_fma(self):
        lo = 0x0000001513067231
        hi = 0x000fe20000000014
        for source, words in (('A', (hi | 1 << (74 - 64), lo)),
                              ('B', (hi, lo | 1 << 60)),
                              ('C', (hi | 1 << (81 - 64), lo))):
            with self.subTest(source=source):
                msl = self.kept(words, srcs=(19, 20, 21))
                self.assertIn('fma(', msl)
                self.assertNotIn('fma(half(', msl)


class GlobalMemory(Alu):
    """Global memory. desc[URb][Ra.64] (bit 76 of LDG / STG, bit 71 of ATOMG / RED; nvdisasm): URb is a memory descriptor, not part of the address, which is Ra.64 (plus the offset)
    alone; [Ra.64+URb] adds it. The descriptor's value was added to the address. ATOMG.CAS (0x3a9) was refused; ATOMG / RED INC and DEC had no case in EmitAtomicOp (the operation
    vanished). A GPU cross-check of 300 LDG / STG / ATOMG / RED through the host's gmem_map (one-thread compute shaders, production options): 135 identical to 300. Encodings
    built from the sm_86 oracle corpus and checked with nvdisasm"""
    R2UR = (0x000fe200000e0000, 0x00000000130473c2)       # R2UR UR4, R19
    LDG_DESC = (0x000fe2200c1e1900, 0x0000000414067981)   # LDG.E R6, desc[UR4][R20.64]
    LDG_URZ = (0x000fe2200c1e1900, 0x0000003f14067981)    # LDG.E R6, desc[URZ][R20.64]
    CAS = (0x000fe200001ee116, 0x00000013140673a9)        # ATOMG.E.CAS.STRONG.GPU PT, R6, [R20], R19, R22
    INC = (0x000fe200019ee100, 0x00000013140673a8)        # ATOMG.E.INC.STRONG.GPU PT, R6, [R20], R19

    def test_a_descriptor_is_not_an_offset(self):   # the same code whatever the descriptor register holds
        self.assertEqual(self.kept(self.R2UR, self.LDG_DESC, srcs=(19, 20, 21)), self.kept(self.R2UR, self.LDG_URZ, srcs=(19, 20, 21)))

    def test_atomg_cas_is_translated(self):
        self.assertIn('atomic_compare_exchange', self.kept(self.CAS, srcs=(19, 20, 21, 22)))

    def test_atomg_inc_is_a_compare_and_swap_loop(self):
        self.assertIn('atomic_compare_exchange', self.kept(self.INC, srcs=(19, 20, 21)))



class SharedAtomics(Alu):
    """ATOMS.INC / ATOMS.DEC (operations 3 and 4) had no case in EmitAtomicOp: the result was the constant 0 and shared memory was not touched. They are a compare-and-swap loop.
    ATOMS.CAS with bit 87 clear is CUDA's atomicCAS: Rd is the old value; CAST (87) and CAST.SPIN (87, 88) keep Rd = 1 when the swap happened. A GPU cross-check of 400 shared
    accesses against a reference (one thread, production options): INC / DEC / CAS 84 mismatches, none with the fix. Encodings built from the sm_86 oracle corpus, checked with nvdisasm"""
    INC = (0x000fe20001800000, 0x000000141306738c)    # ATOMS.INC R6, [R19], R20
    DEC = (0x000fe20002000000, 0x000000141306738c)    # ATOMS.DEC R6, [R19], R20
    CAS = (0x000fe20000000015, 0x000000141306738d)    # ATOMS.CAS R6, [R19], R20, R21
    SPIN = (0x000fe20001800015, 0x000000141306738d)   # ATOMS.CAST.SPIN R6, [R19], R20, R21

    def test_inc_is_a_compare_and_swap_loop(self):
        self.assertIn('atomic_compare_exchange', self.kept(self.INC, srcs=(19, 20)))

    def test_dec_is_a_compare_and_swap_loop(self):
        self.assertIn('atomic_compare_exchange', self.kept(self.DEC, srcs=(19, 20)))

    def test_cas_gives_the_old_value(self):   # the success test of CAST.SPIN is not there
        cas, spin = self.kept(self.CAS, srcs=(19, 20, 21)), self.kept(self.SPIN, srcs=(19, 20, 21))
        self.assertIn('atomic_compare_exchange', cas)
        success = r'bool _\d+ = int\(_\d+\) =='   # the old value compared with the expected one (not the swap loop's own test)
        self.assertRegex(spin, success)
        self.assertNotRegex(cas, success)


class HalfSwizzle(Alu):
    """A half-pair operand's swizzle (A 74..75, the 32 slot 60..61, the 64 slot 81..82: 0 as is, 1 .F32, 2 .H0_H0, 3 .H1_H1) applies to a constant too: nvdisasm prints
    HMUL2 R37, R37.H0_H0, c[0x0] [0x168].H0_H0 (bits 60..61 = 2), a half scaled by one half of a uniform. Read as is, the high lane took the constant's other half.
    Value 1 is .F32, the 32-bit float itself in both lanes (nvdisasm: R20.F32), not .H1_H1. Encodings from the sm_86 oracle corpus, registers renamed"""
    C_H0 = (0x000fe20000000800, 0x20005a0013067a32)    # HMUL2 R6, R19.H0_H0, c[0x0] [0x168].H0_H0
    C_H1 = (0x000fe20000000c00, 0x30005a0013067a32)    # HMUL2 R6, R19.H1_H1, c[0x0] [0x168].H1_H1
    F32 = (0x000fe20000000800, 0x1000001413067232)     # HMUL2 R6, R19.H0_H0, R20.F32
    LANE = re.compile(r'as_type<half2>\([^;]*?\)\)?\.(xx|yy|[xy])\b')

    def lanes(self, *code, srcs=(19,)):
        msl = self.kept(*code, srcs=srcs)
        return msl, {m[0] for m in self.LANE.findall(msl)}

    def test_constant_low_half_in_both_lanes(self):
        msl, read = self.lanes(self.C_H0)
        self.assertEqual(read, {'x'}, msl)   # A and the constant: their low halves only

    def test_constant_high_half_in_both_lanes(self):
        msl, read = self.lanes(self.C_H1)
        self.assertEqual(read, {'y'}, msl)

    def test_f32_operand_is_the_float(self):
        msl, read = self.lanes(self.F32, srcs=(19, 20))
        self.assertEqual(msl.count('as_type<half2>'), 1, msl)   # A's unpack alone: R20 is used as a float, not split into halves
        self.assertEqual(read, {'x'}, msl)


class HalfCompareFtz(Alu):
    """HSETP2 / HSET2 .FTZ (bit 80): a subnormal half compares as zero, as FSETP.FTZ's float does (CompareFtz). The lanes are unpacked to 32-bit floats, where a half's
    subnormals are normal, so the half's own bound (2^-14) flushes them. Encodings built from the sm_86 oracle corpus and checked with nvdisasm"""
    HSETP2 = (0x000fca0003f14000, 0x0000001413007234)      # HSETP2.GT.FTZ.AND P0, PT, R19, R20, PT
    HSETP2_NO = (0x000fca0003f04000, 0x0000001413007234)   # HSETP2.GT.AND P0, PT, R19, R20, PT
    HSET2 = (0x000fe20003814080, 0x0000001413067233)       # HSET2.BF.GT.FTZ.AND R6, R19, R20, PT
    BOUND = re.compile(r'6\.10351\d*e-05')

    def test_hsetp2_flushes_both_operands(self):   # only P0 (the low lanes) is read: the high lanes' comparison goes to PT and is dropped with its flushes
        msl = self.kept(self.HSETP2, (0x000fe40000000000, 0x0000001413067208), srcs=(19, 20))
        self.assertEqual(len(self.BOUND.findall(msl)), 2, msl)

    def test_hset2_flushes_both_lanes_of_both_operands(self):
        msl = self.kept(self.HSET2, srcs=(19, 20))
        self.assertEqual(len(self.BOUND.findall(msl)), 4, msl)

    def test_without_ftz_compares_as_is(self):
        self.assertFalse(self.BOUND.search(self.kept(self.HSETP2_NO, (0x000fe40000000000, 0x0000001413067208), srcs=(19, 20))))


class DirectedRounding(Alu):
    """I2F (32-bit source, 32-bit float) and F2F.F16.F32 with .RM / .RP / .RZ (78..79): the result rounded to nearest is compared with the exact value and stepped to
    its neighbour. The compiler's 32-bit division starts with I2F.U32.RP; rounded to nearest, a value above 2^24 came out one ulp off in about half the cases (a GPU
    cross-check against an exact reference: 45 mismatches in 300 I2F, none with the fix). Encodings built from the sm_86 oracle corpus and checked with nvdisasm"""
    I2F_RP = (0x000fe20000209000, 0x0000001300067306)     # I2F.U32.RP R6, R19
    I2F_RN = (0x000fe20000201000, 0x0000001300067306)     # I2F.U32 R6, R19
    F2F_RP = (0x000fe20000208800, 0x0000001300067304)     # F2F.F16.F32.RP R6, R19
    F2F_RN = (0x000fe20000200800, 0x0000001300067304)     # F2F.F16.F32 R6, R19

    def test_i2f_rp_checks_against_the_integer(self):
        msl = self.kept(self.I2F_RP, srcs=(19,))
        self.assertIn('4294967296', msl)                     # the bound above which the rounded float is above every u32
        self.assertRegex(msl, r'as_type<int>\(_\d+\) \+ 1\b')   # the float's bits stepped up

    def test_i2f_to_nearest_is_plain(self):
        self.assertNotIn('4294967296', self.kept(self.I2F_RN, srcs=(19,)))

    def test_f2f_rp_reads_the_half_back(self):   # through a mask: an unpack of the pack would be folded into the float itself (PropagatePack)
        self.assertIn('& 65535', self.kept(self.F2F_RP, srcs=(19,)))

    def test_f2f_to_nearest_is_plain(self):
        self.assertNotIn('& 65535', self.kept(self.F2F_RN, srcs=(19,)))


class Frnd(Alu):
    """FRND rounds a float to an integer value; FRND.F16 does so on a half (PRAGMATA: 65 shaders did not translate). The half is rounded in 32 bits and packed, which is
    exact. PRAGMATA's encodings (000ff000001008000000000400057307 and, with .FLOOR, 000e2600001048000000000c00257307) with the registers of this file"""
    F16 = (0x000fe20000100800, 0x0000001300067307)        # FRND.F16 R6, R19
    F16_FLOOR = (0x000fe20000104800, 0x0000001300067307)  # FRND.F16.FLOOR R6, R19
    F32 = (0x000fe20000201000, 0x0000001300067307)        # FRND R6, R19

    def test_a_half_is_unpacked_rounded_and_packed(self):
        msl = self.kept(self.F16, srcs=(19,))
        self.assertRegex(msl, r'float2\(as_type<half2>\(as_type<uint>\(_\d+\)\)\)\.x')
        self.assertRegex(msl, r'half2\(float2\(_\d+, 0\.0\)\)')
        self.assertIn('rint(', msl)

    def test_a_half_floor(self):
        self.assertIn('floor(', self.kept(self.F16_FLOOR, srcs=(19,)))

    def test_a_float_stays_a_float(self):
        msl = self.kept(self.F32, srcs=(19,))
        self.assertIn('rint(', msl); self.assertNotIn('half2', msl)


class I2fImmediate(Alu):
    """I2F of an immediate (form 4): bits 32..63 are the value, so 60..62 select no byte. PRAGMATA's I2F.F16.S32 of -2 (000e620000200c00fffffffe000f7906, 3 compute
    shaders) was refused as a byte select of a 32-bit source"""
    I2F_F16_M2 = (0x000fe20000200c00, 0xfffffffe00067906)   # I2F.F16.S32 R6, -2

    def test_translates(self):
        self.kept(self.I2F_F16_M2)


class CompareFtz(Alu):
    """FSETP / FSET .FTZ (bit 80): a denormal operand compares as zero, as on NVIDIA; Apple's GPUs keep denormals. Mario Kart World's deferred lighting 635061c90d75a8d1
    normalises its four depth-weighted samples by 1 / sum only where FSETP.NEU.FTZ says sum != 0: a denormal sum passed, its reciprocal overflowed, and the NaN came out
    of a min(x, 1.0) as a fully lit dot. test_dmsh_maxwell_ftz.py has Maxwell's"""
    FSETP = (0x000fca0003f1d000, 0x800000141300720b)   # FSETP.NEU.FTZ.AND P0, PT, R19, -R20, PT (the game's guard, there on R35 and -R10)
    FSET = (0x000fe2000381d000, 0x800000141306720a)    # FSET.NEU.FTZ.AND R6, R19, -R20, PT
    FSEL = (0x000fe40000000000, 0x0000001413067208)    # FSEL R6, R19, R20, P0: keeps the predicate
    FLUSH = '1.1754943508222875'                       # FLT_MIN, the bound under which an operand is flushed

    def test_fsetp_flushes_both_operands(self):
        self.assertEqual(self.kept(self.FSETP, self.FSEL, srcs=(19, 20)).count(self.FLUSH), 2)

    def test_fset_flushes_both_operands(self):
        self.assertEqual(self.kept(self.FSET, srcs=(19, 20)).count(self.FLUSH), 2)

    def test_without_ftz_compares_as_is(self):
        self.assertNotIn(self.FLUSH, self.kept((self.FSETP[0] & ~(1 << 16), self.FSETP[1]), self.FSEL, srcs=(19, 20)))

    def test_against_zero_flushes_one(self):
        self.assertEqual(self.kept((self.FSETP[0], 0x000000ff1300720b), self.FSEL, srcs=(19, 20)).count(self.FLUSH), 1)

    def test_against_normal_nonzero_const_skips_ftz(self):
        # FSETP.NEU.FTZ.AND P0, PT, R19, 1.0f, PT (form 4 imm32 = 0x3f800000): every denormal compares identically to 0.0 against 1.0
        msl = self.kept((self.FSETP[0], 0x3f8000001300780b), self.FSEL, srcs=(19, 20))
        self.assertNotIn(self.FLUSH, msl)
        self.assertNotIn('isnan(', msl)

    def test_unordered_compare_avoids_isnan(self):
        # FSETP.NEU / FSETP.LTU lower to negated ordered comparisons instead of cmp || isnan(a) || isnan(b)
        self.assertNotIn('isnan(', self.kept(self.FSETP, self.FSEL, srcs=(19, 20)))
        ltu = ((self.FSETP[0] & ~(0xf << 12)) | (0x9 << 12), self.FSETP[1])
        self.assertNotIn('isnan(', self.kept(ltu, self.FSEL, srcs=(19, 20)))

    def test_self_compare_folds_to_isnan_and_skips_ftz(self):
        # FSETP.NEU.FTZ / FSETP.EQ.FTZ R19, R19 (clear bit 63 NegB from FSETP) fold to isnan(R19) / !isnan(R19) without FTZ or self-compare
        fsetp_pos = (self.FSETP[0], self.FSETP[1] & ~(1 << 63))
        self_neu = (fsetp_pos[0], (fsetp_pos[1] & ~(0xff << 32)) | (19 << 32))
        msl_neu = self.kept(self_neu, self.FSEL, srcs=(19, 20))
        self.assertNotIn(self.FLUSH, msl_neu)
        self.assertIn('isnan(', msl_neu)
        self.assertNotIn('==', msl_neu)
        self_eq = ((self_neu[0] & ~(0xf << 12)) | (0x2 << 12), self_neu[1])
        msl_eq = self.kept(self_eq, self.FSEL, srcs=(19, 20))
        self.assertNotIn(self.FLUSH, msl_eq)
        self.assertIn('isnan(', msl_eq)
        self.assertNotIn('==', msl_eq)
        # Copy-propagated self-compare: MOV R20, R19; FSETP.NEU.FTZ R19, R20
        mov_20_19 = (0x000fe20000000f00, 0x0000001300147202)
        msl_mov = self.kept(mov_20_19, fsetp_pos, self.FSEL, srcs=(19,))
        self.assertNotIn(self.FLUSH, msl_mov)
        self.assertIn('isnan(', msl_mov)
        self.assertNotIn('==', msl_mov)

    def test_ftz_cse_deduplicates_same_operand_across_compares(self):
        # Two FSETP.NEU.FTZ compares of R19 against RZ (writing P0 and P1) share one FTZ flush of R19
        fsetp_p0 = (self.FSETP[0], 0x000000ff1300720b)                       # P0 = (R19 !=u 0)
        fsetp_p1 = ((self.FSETP[0] & ~(7 << 17)) | (1 << 17), 0x000000ff1300720b)  # P1 = (R19 !=u 0)
        fsel_p1 = ((self.FSEL[0] & ~(7 << 23)) | (1 << 23), (self.FSEL[1] & ~(0xff << 16)) | (7 << 16))  # FSEL R7, R19, R20, P1
        fadd_6_7 = (0x000fe20000000000, 0x0000000706067221)                 # FADD R6, R6, R7
        msl = self.kept(fsetp_p0, fsetp_p1, self.FSEL, fsel_p1, fadd_6_7, srcs=(19, 20))
        self.assertEqual(msl.count(self.FLUSH), 1, msl)

    def test_i2f_operand_skips_ftz_flush(self):
        # I2F.S32 cannot produce a subnormal f32, so FSETP.NEU.FTZ against RZ needs no FLT_MIN flush
        i2f_s32 = (0x000fe20000201400, 0x0000001300147306)                  # I2F.F32.S32 R20, R19
        fsetp_r20_rz = (self.FSETP[0], 0x000000ff1400720b)                  # FSETP.NEU.FTZ.AND P0, PT, R20, RZ, PT
        msl = self.kept(i2f_s32, fsetp_r20_rz, self.FSEL, srcs=(19,))
        self.assertNotIn(self.FLUSH, msl)


class FmnmxConstZero(Alu):
    """FMNMX signed-zero tie-break (<< 1 == 0) is omitted when either operand is a non-zero constant, and kept when both can be zero.
    Identical operands (min/max(x, x) = x) and opposite-sign operands (max(x, -x) = abs(x), min(x, -x) = -abs(x)) fold directly."""
    FMNMX_IMM1 = (0x000fe20003800000, 0x3f80000013067809)      # FMNMX R6, R19, 1.0f, PT
    FMNMX_RZ = (0x000fe20003800000, 0x000000ff13067209)        # FMNMX R6, R19, RZ, PT
    FMNMX_SAME = (0x000fe20003800000, 0x0000001313067209)      # FMNMX R6, R19, R19, PT
    FMNMX_MAX_NEGB = (0x000fe20007800000, 0x8000001313067209)  # FMNMX R6, R19, -R19, !PT (max -> abs)
    FMNMX_MAX_NEGA = (0x000fe20007800100, 0x0000001313067209)  # FMNMX R6, -R19, R19, !PT (max -> abs)
    FMNMX_MIN_NEGB = (0x000fe20003800000, 0x8000001313067209)  # FMNMX R6, R19, -R19, PT  (min -> -abs)
    FMNMX_P0_NEGB = (0x000fe20000000000, 0x8000001313067209)   # FMNMX R6, R19, -R19, P0  (dynamic -> P0 ? -abs : abs)

    def test_nonzero_const_skips_signed_zero_check(self):
        msl = self.kept(self.FMNMX_IMM1, srcs=(19,))
        self.assertIn('min(', msl)
        self.assertNotIn('<< 1', msl)
        self.assertNotIn('max(', msl)

    def test_zero_operand_keeps_signed_zero_check(self):
        msl = self.kept(self.FMNMX_RZ, srcs=(19,))
        self.assertIn('<< 1', msl)
        self.assertNotIn('max(', msl)

    def test_opposite_sign_max_folds_to_abs(self):
        for op in (self.FMNMX_MAX_NEGB, self.FMNMX_MAX_NEGA):
            msl = self.kept(op, srcs=(19,))
            self.assertIn('abs(', msl)
            self.assertNotIn('<< 1', msl)
            self.assertNotIn('max(', msl)

    def test_opposite_sign_min_folds_to_neg_abs(self):
        msl = self.kept(self.FMNMX_MIN_NEGB, srcs=(19,))
        self.assertIn('abs(', msl)
        self.assertNotIn('<< 1', msl)
        self.assertNotIn('min(', msl)

    def test_opposite_sign_dynamic_pred_folds_to_abs_select(self):
        msl = self.kept(CompareFtz.FSETP, self.FMNMX_P0_NEGB, srcs=(19, 20))
        self.assertIn('abs(', msl)
        self.assertNotIn('<< 1', msl)
        self.assertNotIn('min(', msl)
        self.assertNotIn('max(', msl)

    def test_same_operand_folds_to_operand(self):
        msl = self.kept(self.FMNMX_SAME, srcs=(19,))
        self.assertNotIn('<< 1', msl)
        self.assertNotIn('min(', msl)
        self.assertNotIn('max(', msl)

    def test_nonneg_and_i2f_elide_signed_zero_while_sat_and_dynamic_keep_it(self):
        # I2F.S32 and FADD(|a|, |b|) cannot produce -0.0 -> FMNMX(..., 0.0) elides << 1.
        i2f_s32 = (0x000fe20000201400, 0x0000001300137306)                  # I2F.F32.S32 R19, R19
        self.assertNotIn('<< 1', self.kept(i2f_s32, self.FMNMX_RZ, srcs=(19,)))
        # FADD.SAT produces clamp(x, 0.0, 1.0) which can still return -0.0 when x == -0.0 -> keeps << 1.
        fadd_sat = (0x000fe20000002000, 0x0000001413137221)                 # FADD.SAT R19, R19, R20 (bit 77 = SAT)
        self.assertIn('<< 1', self.kept(fadd_sat, self.FMNMX_RZ, srcs=(19, 20)))
        # Dynamic max/min with RZ still keeps signed-zero tie-break when hi could be -0.0.
        fmnmx_max_rz = (0x000fe20007800000, 0x000000ff13137209)             # FMNMX R19, R19, RZ, !PT (max(R19, +0.0))
        fmnmx_min_r20 = (0x000fe20003800000, 0x0000001413137209)            # FMNMX R19, R19, R20, PT (min(..., R20))
        self.assertIn('<< 1', self.kept(fmnmx_max_rz, fmnmx_min_r20, self.FMNMX_RZ, srcs=(19, 20)))


class Vote(Alu):
    """VOTEU (0x886) writes the uniform predicate UPd and leaves the lane predicate of that number alone; VOTE (0x806) writes the lane predicate. nvdisasm reads 0x886 as
    VOTEU.ANY UP0, P0 (CuAssembler's sm_86 records) and NAK encodes it with a uniform destination at 81..84. Yoshi and the Mysterious Book's cbd80cb96ad38a61 votes P0 into
    UP0, guards a handle's bounds mask on !UP0 and its TEX on !P0: written to P0, UP0 stayed undefined and every lane's guard became the subgroup's"""
    VOTEU = (0x000fe20000000100, 0x00000000003f7886)   # VOTEU.ANY UP0, P0 (the game's, destination register URZ)
    VOTE = (0x000fe20000000100, 0x0000000000ff7806)    # VOTE.ANY P0, P0 (destination register RZ)
    FSETP = CompareFtz.FSETP                           # P0 from R19 and R20: differs across a subgroup
    MOV_P0 = (0x000fe20000000f00, 0x0000001300060202)  # @P0 MOV R6, R19: a lane guard
    UR4_0 = (0x000fe20000000000, 0x0000003f00047c82)   # UMOV UR4, URZ
    UR4_UP0 = (0x000fe20000000000, 0x0000123400040882)   # @UP0 UMOV UR4, 0x1234: a uniform guard
    MOV_UR4 = (0x000fe20000000f00, 0x0000000400067c02)   # MOV R6, UR4

    def test_voteu_writes_the_uniform_predicate(self):
        msl = self.kept(self.FSETP, self.VOTEU, self.UR4_0, self.UR4_UP0, self.MOV_UR4, srcs=(19, 20))
        self.assertIn('simd_any', msl)
        self.assertNotIn('if (false)', msl)   # an unwritten predicate reads false, so the uniform guard never held

    def test_voteu_leaves_the_lane_predicate(self):   # nothing reads UP0: MOV_P0 reads the comparison, not the vote
        self.assertNotIn('simd_any', self.kept(self.FSETP, self.VOTEU, self.MOV_P0, srcs=(6, 19, 20)))

    def test_vote_writes_the_lane_predicate(self):
        self.assertIn('simd_any', self.kept(self.FSETP, self.VOTE, self.MOV_P0, srcs=(6, 19, 20)))


class ImadWideCarry(Alu):
    """The carry out of IMAD.WIDE's 64-bit addition (Pd at 81..84): UIMAD.WIDE (0x0a5) writes the uniform predicate UPd, as it reads its carry in from one, and leaves the lane
    predicate of that number alone; IMAD.WIDE (0x025) writes the lane predicate. Like VOTEU (class Vote), the uniform form wrote the lane predicate: UPd stayed unwritten and
    read false. No game met so far uses the uniform form's carry (Hyrule Warriors: Age of Imprisonment and Ocarina of Time have UIMAD.WIDE only with PT there), so the encodings
    are built from the fields the translator decodes: form 1 (0x2a5 / 0x225), a 24, b 32, c 64 (the pair c, c + 1), carry in off (bit 74 clear, !PT at 87..90)"""
    R2UR_4 = GlobalMemory.R2UR                           # R2UR UR4, R19: uniform sources the translator cannot fold
    R2UR_5 = (0x000fe200000e0000, 0x00000000140573c2)    # R2UR UR5, R20
    UIMAD = (0x000fe20007800004, 0x00000005040672a5)     # UIMAD.WIDE.U32 UR6, UP0, UR4, UR5, UR4 (c = UR5:UR4)
    IMAD = (0x000fe20007800013, 0x00000014130a7225)      # IMAD.WIDE.U32 R10, P0, R19, R20, R19 (c = R20:R19)
    FSETP = CompareFtz.FSETP                             # P0 from R19 and R20
    MOV_P0 = Vote.MOV_P0                                 # @P0 MOV R6, R19: a lane guard
    UR8_0 = (0x000fe20000000000, 0x0000003f00087c82)     # UMOV UR8, URZ
    UR8_UP0 = (0x000fe20000000000, 0x0000123400080882)   # @UP0 UMOV UR8, 0x1234: a uniform guard
    MOV_UR8 = (0x000fe20000000f00, 0x0000000800067c02)   # MOV R6, UR8
    HIGH = 'mulhi('                                      # the high word of the multiply, which only the carry needs here

    def test_uimad_wide_writes_the_uniform_predicate(self):
        msl = self.kept(self.R2UR_4, self.R2UR_5, self.UIMAD, self.UR8_0, self.UR8_UP0, self.MOV_UR8, srcs=(19, 20))
        self.assertIn(self.HIGH, msl)
        self.assertNotIn('if (false)', msl)   # an unwritten predicate reads false, so the uniform guard never held

    def test_uimad_wide_leaves_the_lane_predicate(self):   # nothing reads UP0: the guard reads the comparison, and the multiply is dead
        self.assertNotIn(self.HIGH, self.kept(self.FSETP, self.R2UR_4, self.R2UR_5, self.UIMAD, self.MOV_P0, srcs=(6, 19, 20)))

    def test_imad_wide_writes_the_lane_predicate(self):
        self.assertIn(self.HIGH, self.kept(self.FSETP, self.IMAD, self.MOV_P0, srcs=(6, 19, 20)))


class SingleInstructionSemantics(Alu):
    """Constant inputs the translator folds, the result stored (R6). From uncraftablexd's offline per-instruction tester (PR #1800: single instructions with nvdisasm-checked
    encodings run on the GPU against an interpreter on Mesa NAK's folds).
    - SETP's two results: Pd1 reads the accumulator P as it was, also when Pd0 is P (Pd1 was computed after Pd0 had been written).
    - IMAD has no negation of B: bit 63 (B a register, constant or uniform register) and bit 75 (B the 64-slot register of forms 2, 3, 7) are not printed
      by nvdisasm and are not modifiers; B was negated."""
    SEL_P0 = (0x000fc200040000ff, 0x00000001ff067807)   # SEL R6, RZ, 0x1, !P0: R6 = P0 ? 1 : 0
    P2_TRUE = (0x000fc20003f42070, 0x000000ffff00720c)  # ISETP.EQ.U32.AND P2, PT, RZ, RZ, PT: P2 = true
    MOV_R5_3 = (0x000fc20000000fff, 0x00000003ff057802)  # MOV R5, 0x3

    def stored(self, *code):
        m = re.findall(r'\] = (\w+);', self.kept(*code))
        return m[-1] if m else None

    def test_isetp_second_result_reads_the_old_accumulator(self):
        isetp = (0x000fc2000104507f, 0x000000ffffff720c)   # ISETP.NE.U32.AND P2, P0, RZ, RZ, P2: P2 = false AND P2, P0 = true AND the old P2 (true)
        self.assertEqual(self.stored(self.P2_TRUE, isetp, self.SEL_P0), '1u')

    def test_fsetp_second_result_reads_the_old_accumulator(self):
        fsetp = (0x000fc200010450ff, 0x000000ffffff720b)   # FSETP.NE.AND P2, P0, RZ, RZ, P2
        self.assertEqual(self.stored(self.P2_TRUE, fsetp, self.SEL_P0), '1u')

    def test_imad_bit_63_is_no_negation(self):
        imad = (0x000fc200078e02ff, 0x8000000505067224)    # IMAD R6, R5, R5, RZ with bit 63 set: 9, not -9
        self.assertEqual(self.stored(self.MOV_R5_3, imad), '9u')

    def test_imad_bit_75_of_the_c_slot_forms_is_no_negation(self):
        imad = (0x000fc200078e0a05, 0x0000000105067424)    # IMAD R6, R5, R5, 0x1 (form 2) with bit 75 set: 10, not -8
        self.assertEqual(self.stored(self.MOV_R5_3, imad), '10u')


class PrmtModes(Alu):
    """Reserved PRMT / UPRMT mode 7 fails translation."""

    def test_reserved_mode_7_is_rejected(self):
        ctrl = 0x000fe20000000000
        for name, op in (
            ('prmt_r', (ctrl | 7 << 8 | 20, 0x0000001513067216)),
            ('prmt_i', (ctrl | 7 << 8 | 20, 0x0000000213067816)),
            ('uprmt_r', (ctrl | 7 << 8 | 5, 0x00000006040a7296)),
            ('uprmt_i', (ctrl | 7 << 8 | 5, 0x00000002040a7896)),
        ):
            with self.subTest(form=name):
                with self.assertRaises(AssertionError) as ctx:
                    self.kept(op, srcs=(19, 20, 21))
                self.assertIn('PRMT mode 7', str(ctx.exception))


class I2iSat(Alu):
    """I2I.<dst>.S32.SAT (0x038): rejects non-B-slot forms and unrecognized modifier fields; allows form-4 negative immediates."""
    CTRL = 0x000fe20000000000

    def test_unsupported_forms_are_rejected(self):
        for form in (0, 2, 3, 7):
            with self.subTest(form=form):
                op = (self.CTRL | (1 << 12), 0x0000001300067038 | (form << 9))
                with self.assertRaises(AssertionError) as ctx:
                    self.kept(op, srcs=(19,))
                self.assertIn(f'I2I form {form}', str(ctx.exception))

    def test_nonzero_modifier_fields_are_rejected(self):
        cases = (
            ('bits_72_75', (self.CTRL | (1 << 8) | (1 << 12), 0x0000001300067238)),
            ('bits_78_90', (self.CTRL | (1 << 14) | (1 << 12), 0x0000001300067238)),
            ('reg_bit_62', (self.CTRL | (1 << 12), 0x4000001300067238)),
            ('reg_bit_63', (self.CTRL | (1 << 12), 0x8000001300067238)),
            ('cbuf_bit_63', (self.CTRL | (1 << 12), 0x8000000000067a38 | (3 << 54) | (20 << 38))),
            ('ureg_bit_60', (self.CTRL | (1 << 12), 0x1000000400067c38)),
        )
        for name, op in cases:
            with self.subTest(case=name):
                with self.assertRaises(AssertionError) as ctx:
                    self.kept(op, srcs=(19,))
                self.assertIn('I2I with fields', str(ctx.exception))

    def test_negative_immediate_top_bits_are_not_rejected(self):
        # I2I.S8.S32.SAT R6, -1000 (0xfffffc18): bits 60..63 are 0xf and must clamp to -128 (0xffffff80 = 4294967168u).
        op = (self.CTRL | (1 << 12), 0xfffffc1800067838)
        m = re.findall(r'\] = (\w+);', self.kept(op))
        self.assertEqual(m[-1] if m else None, '4294967168u')


class Plop3Sign(Alu):
    """PLOP3.LUT on register sign bits (0x21f): rejects non-register forms and unverified modifier, Pd1, and lut1 fields."""
    # PLOP3.LUT P0, PT, R19.SIGN, R20.SIGN, R21.SIGN, 0x2, 0x0
    BASE_HI = 0x000fe20000700215
    BASE_LO = 0x000000141300721f
    SEL_P0 = CarriesAndModifiers.SEL_P0

    def test_unverified_fields_are_rejected(self):
        cases = (
            ('bits_16_23', (self.BASE_HI, self.BASE_LO | (0x40 << 16))),
            ('bit_40', (self.BASE_HI, self.BASE_LO | (1 << 40))),
            ('bit_63', (self.BASE_HI, self.BASE_LO | (1 << 63))),
            ('bit_80', (self.BASE_HI | (1 << 16), self.BASE_LO)),
            ('pd1_p1', ((self.BASE_HI & ~(7 << 20)) | (1 << 20), self.BASE_LO)),
            ('bits_87_90', (self.BASE_HI | (1 << 23), self.BASE_LO)),
            ('pd0_pt_with_lut1', (self.BASE_HI | (7 << 17), self.BASE_LO | (0x02 << 16))),
        )
        for name, op in cases:
            with self.subTest(case=name):
                with self.assertRaises(AssertionError) as ctx:
                    self.kept(op, self.SEL_P0, srcs=(19, 20, 21))
                self.assertIn('PLOP3.SIGN with fields', str(ctx.exception))

    def test_non_register_forms_are_rejected(self):
        for form in (0, 2, 3, 4, 5, 6, 7):
            with self.subTest(form=form):
                lo = (self.BASE_LO & ~(7 << 9)) | (form << 9)
                with self.assertRaises(AssertionError) as ctx:
                    self.kept((self.BASE_HI, lo), self.SEL_P0, srcs=(19, 20, 21))
                self.assertIn('is not implemented', str(ctx.exception))


class Hmnmx2Modifiers(Alu):
    """HMNMX2.NAN / .BF16_V2 modifier guards: unsupported .F32 / .XORSIGN, bf16 .FTZ, bf16 .F32 source swizzles,
    and HFMA2.BF16_V2 stay refused while form-4 bf16 immediates with bits 60..61 == 1 and plain f16 HMNMX2 translate."""
    # HMNMX2 R6, R19, R20, PT
    BASE_HI = 0x000fe20003800000
    BASE_LO = 0x0000001413067240
    BF16 = 1 << 21  # bit 85

    def test_unsupported_hmnmx2_modifiers_are_rejected(self):
        cases = (
            ('f16_f32_dst', (self.BASE_HI | (1 << 14), self.BASE_LO), 'HMNMX2 .F32 / .XORSIGN'),
            ('f16_xorsign', (self.BASE_HI | (1 << 18), self.BASE_LO), 'HMNMX2 .F32 / .XORSIGN'),
            ('bf16_f32_dst', (self.BASE_HI | self.BF16 | (1 << 14), self.BASE_LO), 'HMNMX2 .F32 / .XORSIGN'),
            ('bf16_xorsign', (self.BASE_HI | self.BF16 | (1 << 18), self.BASE_LO), 'HMNMX2 .F32 / .XORSIGN'),
            ('bf16_ftz', (self.BASE_HI | self.BF16 | (1 << 16), self.BASE_LO), 'HMNMX2 .BF16 .FTZ'),
            ('bf16_swizzle_a_f32', (self.BASE_HI | self.BF16 | (1 << 10), self.BASE_LO), 'BF16 .F32 source swizzle'),
            ('bf16_swizzle_b_f32', (self.BASE_HI | self.BF16, self.BASE_LO | (1 << 60)), 'BF16 .F32 source swizzle'),
        )
        for name, op, expected in cases:
            with self.subTest(case=name):
                with self.assertRaises(AssertionError) as ctx:
                    self.kept(op, srcs=(19, 20))
                self.assertIn(expected, str(ctx.exception))

    def test_bf16_immediate_bits_60_61_are_not_rejected(self):
        # Form 4 immediate 0x1f800001 has bits 60..61 == 1 and must translate as a bf16 pair (0x00010000 / 0x1f800000), not .F32 swizzle.
        lo = (self.BASE_LO & ~(7 << 9) & ~(0xffffffff << 32)) | (4 << 9) | (0x1f800001 << 32)
        msl = self.kept((self.BASE_HI | self.BF16, lo), srcs=(19,))
        self.assertIn('65536', msl)
        self.assertIn('528482304', msl)

    def test_hfma2_bf16_stays_rejected(self):
        op = (0x000fe20000200006, 0x0000001413067231)  # HFMA2.BF16_V2 R6, R19, R20, R6
        with self.assertRaises(AssertionError) as ctx:
            self.kept(op, srcs=(19, 20, 6))
        self.assertIn('BF16 half pair', str(ctx.exception))

    def test_plain_f16_hmnmx2_emits_no_nan_override(self):
        msl = self.kept((self.BASE_HI, self.BASE_LO), srcs=(19, 20))
        self.assertNotIn('isnan(', msl)
        self.assertNotIn('32767', msl)
        self.assertIn('half2 ', msl)
        self.assertRegex(msl, r'\bmin\(_\d+, _\d+\)')

    def test_hmnmx2_same_and_opposite_sign_short_circuits(self):
        same = (self.BASE_HI, (self.BASE_LO & ~(0xff << 32)) | (19 << 32))
        msl_same = self.kept(same, srcs=(19,))
        self.assertNotIn('min(', msl_same)
        self.assertNotIn('max(', msl_same)
        opp_max = (self.BASE_HI | (1 << 26), same[1] | (1 << 63))            # HMNMX2 R6, R19, -R19, !PT -> abs(half2)
        msl_opp = self.kept(opp_max, srcs=(19,))
        self.assertIn('abs(as_type<half2>(', msl_opp)
        self.assertNotIn('max(', msl_opp)
        opp_min = (self.BASE_HI, same[1] | (1 << 63))                       # HMNMX2 R6, R19, -R19, PT -> -abs(half2)
        msl_min = self.kept(opp_min, srcs=(19,))
        self.assertIn('-abs(as_type<half2>(', msl_min)
        self.assertNotIn('min(', msl_min)

    @unittest.skipUnless(os.environ.get('DMSH_TEST_GPU') and sys.platform == 'darwin' and shutil.which('xcrun'), 'set DMSH_TEST_GPU=1 on Mac')
    def test_half2_gpu_relaxed_bit_exact(self):
        """Native packed half2 HADD2/HMUL2/HFMA2/HMNMX2 (with SAT/RELU/H0_NH1) on GPU via metal_kernel."""
        import metal_kernel

        def pack_h2(lo, hi):
            return struct.unpack('<H', struct.pack('<e', lo))[0] | (struct.unpack('<H', struct.pack('<e', hi))[0] << 16)

        ldg = lambda rd, off: (0x000fe2200c1e1900, (off << 40) | (0x3f << 32) | (8 << 24) | (rd << 16) | 0x7981)
        stg_r6 = (0x000fe2200c101900, 0x0000000608ff7986)                    # STG.E [R8.64], R6
        hadd2 = (0x000fe20000000000, 0x0000000201067230)                     # HADD2 R6, R1, R2
        hmul2 = (0x000fe20000000000, 0x0000000201067232)                     # HMUL2 R6, R1, R2
        hfma2_sat = (0x000fe20000002003, 0x0000000201067231)                 # HFMA2.SAT R6, R1, R2, R3
        hfma2_relu = (0x000fe20000008003, 0x0000000201067231)                # HFMA2.RELU R6, R1, R2, R3
        hfma2_nh1 = (0x000fe20000400003, 0x0000000201067231)                 # HFMA2 R6, R1, R2.H0_NH1, R3
        hmnmx2_min = (0x000fe20003800000, 0x0000000201067240)                # HMNMX2 R6, R1, R2, PT
        hmnmx2_max = (0x000fe20007800000, 0x0000000201067240)                # HMNMX2 R6, R1, R2, !PT

        def eval_op(op_inst, a, b, c=0):
            code = (b''.join(inst(*i) for i in (ULDC_SB0, MOV_R8_UR4, MOV_R9_UR5, ldg(1, 4), ldg(2, 8), ldg(3, 12)))
                    + inst(*waiting(op_inst)) + inst(*waiting(stg_r6)) + inst(*EXIT))
            msl = self.translate(code, nvn2_cs=[0, 1, 0, 0x20, 0])
            return metal_kernel.run(msl, 'main0', [0, a, b, c], 1, argument_buffer=True)[0]

        a0, b0, c0 = pack_h2(1.5, -2.25), pack_h2(0.5, 4.0), pack_h2(-0.25, 10.0)
        self.assertEqual(eval_op(hadd2, a0, b0), pack_h2(2.0, 1.75))
        self.assertEqual(eval_op(hmul2, a0, b0), pack_h2(0.75, -9.0))
        self.assertEqual(eval_op(hfma2_sat, a0, b0, c0), pack_h2(0.5, 1.0))
        self.assertEqual(eval_op(hfma2_sat, 0x7e003c00, pack_h2(2.0, 3.0), pack_h2(0.5, 0.5)) >> 16, 0x0000)   # SAT clamps NaN to +0.0
        self.assertEqual(eval_op(hfma2_relu, a0, b0, c0), pack_h2(0.5, 1.0))
        self.assertEqual(eval_op(hfma2_relu, pack_h2(-0.0, 0.0), pack_h2(0.0, -0.0), pack_h2(0.0, -1.0)) >> 16, 0x0000)
        self.assertGreater((eval_op(hfma2_relu, 0x7e003c00, pack_h2(2.0, 3.0), pack_h2(0.5, 0.5)) >> 16) & 0x7fff, 0x7c00)
        # H0_NH1: lo = 1.5 * (-4.0) + (-0.25) = -6.25, hi = (-2.25) * 0.5 + 10.0 = 8.875
        self.assertEqual(eval_op(hfma2_nh1, a0, b0, c0), pack_h2(-6.25, 8.875))
        self.assertEqual(eval_op(hmnmx2_min, a0, b0), pack_h2(0.5, -2.25))
        self.assertEqual(eval_op(hmnmx2_max, a0, b0), pack_h2(1.5, 4.0))
        self.assertEqual(eval_op(hmnmx2_max, 0x7e003c00, pack_h2(2.0, 3.0)), pack_h2(2.0, 3.0))
        # Signed-zero tie-break: min(+0.0, -0.0) == -0.0, max(+0.0, -0.0) == +0.0
        self.assertEqual(eval_op(hmnmx2_min, pack_h2(0.0, -0.0), pack_h2(-0.0, 0.0)), 0x80008000)
        self.assertEqual(eval_op(hmnmx2_max, pack_h2(0.0, -0.0), pack_h2(-0.0, 0.0)), 0x00000000)


class Imma(Alu):
    """IMMA (0x237): rejects unsupported shapes, 4-bit sources, sparse/layout/reserved fields (even with Rd = RZ), and non-register forms."""
    # IMMA.16832.S8.S8 R6, R8.ROW, R12.COL, R16
    BASE_HI = 0x000fe20000405c10
    BASE_LO = 0x0000000c08067237

    def test_unsupported_shapes_and_4bit_sources_are_rejected(self):
        cases = []
        for size in (1, 2, 3, 6, 7):
            hi = (self.BASE_HI & ~((1 << (75 - 64)) | (3 << (85 - 64)))) | ((size & 1) << (75 - 64)) | ((size >> 1) << (85 - 64))
            cases.append((f'size_{size}', (hi, self.BASE_LO)))
        cases.append(('a_4bit', (self.BASE_HI | (1 << (83 - 64)), self.BASE_LO)))
        cases.append(('b_4bit', (self.BASE_HI | (1 << (84 - 64)), self.BASE_LO)))
        for name, op in cases:
            with self.subTest(case=name):
                with self.assertRaises(AssertionError) as ctx:
                    self.kept(op, srcs=(8, 9, 10, 11, 12, 13, 16, 17, 18, 19))
                self.assertIn('IMMA size', str(ctx.exception))

    def test_unverified_fields_are_rejected(self):
        cases = (
            ('bits_40_63', (self.BASE_HI, self.BASE_LO | (0x08 << 40))),
            ('sparse_bit_72', (self.BASE_HI | (1 << (72 - 64)), self.BASE_LO)),
            ('a_col_bit_73', (self.BASE_HI | (1 << (73 - 64)), self.BASE_LO)),
            ('b_row_bit_74_clear', (self.BASE_HI & ~(1 << (74 - 64)), self.BASE_LO)),
            ('bit_77', (self.BASE_HI | (1 << (77 - 64)), self.BASE_LO)),
            ('bit_79', (self.BASE_HI | (1 << (79 - 64)), self.BASE_LO)),
            ('bit_80', (self.BASE_HI | (1 << (80 - 64)), self.BASE_LO)),
            ('bit_81', (self.BASE_HI | (1 << (81 - 64)), self.BASE_LO)),
            ('bit_87', (self.BASE_HI | (1 << (87 - 64)), self.BASE_LO)),
            ('bit_91', (self.BASE_HI | (1 << (91 - 64)), self.BASE_LO)),
            ('rd_rz_with_sparse', (self.BASE_HI | (1 << (72 - 64)), (self.BASE_LO & ~(0xff << 16)) | (255 << 16))),
        )
        for name, op in cases:
            with self.subTest(case=name):
                with self.assertRaises(AssertionError) as ctx:
                    self.kept(op, srcs=(8, 9, 10, 11, 12, 13, 16, 17, 18, 19))
                self.assertIn('IMMA with fields', str(ctx.exception))

    def test_non_register_forms_are_rejected(self):
        for form in (0, 2, 3, 4, 5, 6, 7):
            with self.subTest(form=form):
                lo = (self.BASE_LO & ~(7 << 9)) | (form << 9)
                with self.assertRaises(AssertionError) as ctx:
                    self.kept((self.BASE_HI, lo), srcs=(8, 9, 10, 11, 12, 13, 16, 17, 18, 19))
                self.assertIn('is not implemented', str(ctx.exception))


class NarrowFmulRz(Alu):
    """Narrowed directed f32 FMUL.RZ: skip software .RZ emulation for compiler-boilerplate IPA perspective divides
    (centre or exact EmitIpa pixel-offset form), while keeping directed .RZ for general multiplies, arbitrary FADD chains,
    mismatched IPA forms and every 1/(2pi) product, the MUFU.SIN/COS pre-multiply included: games draw the same geometry with
    several shaders and need the same rounding in each (OoT's debris pebbles drew white when a depth pre-pass kept .RZ and
    its EQUAL colour pass did not)."""
    FMUL_TRIG_IMM_RZ = (0x000fe2000041c000, 0x3e22f98307067820)  # FMUL.FTZ.RZ R6, R7, 0x3e22f983
    FMUL_REG_RZ = (0x000fe2000041c000, 0x0000000807067220)       # FMUL.FTZ.RZ R6, R7, R8
    MUFU_SIN_R6 = (0x000fe20000000400, 0x0000000600067308)       # MUFU.SIN R6, R6
    MUFU_SIN_R8_R6 = (0x000fe20000000400, 0x0000000600087308)    # MUFU.SIN R8, R6
    MUFU_COS_R9_R6 = (0x000fe20000000000, 0x0000000600097308)    # MUFU.COS R9, R6
    FADD_R6_R8_R9 = (0x000fe20000010000, 0x0000000908067221)     # FADD.FTZ R6, R8, R9
    STORE_R8 = (STORE[0], 0x0000080809008388)                    # STS.U32 [R9 * 16 + 8], R8
    MOV_R10_R6 = (0x000fe20000000f00, 0x00000006000a7202)        # MOV R10, R6: a copy nothing reads (dead until a later pass)

    # Fragment shader helpers (loc0 perspective, color0 RGBA in R0..R3)
    PS_SPH = struct.pack('<32I', *([0x000c5482] + [0] * 5 + [0x000000aa] + [0] * 11 + [0xf] + [0] * 13))
    SAMPLE_R5 = (0x040e0200000ec000, 0x0000000000057925)         # PIXLD sample index -> R5 (non-constant offset)
    IPA_W_R10 = (0x000fe20000000000 | (0x7c >> 2), 0x000000ff000a7326)
    IPA_W_OFF_R10 = (0x000fe20000002000 | (0x7c >> 2), 0x00000005000a7326)
    IPA_A0_R0 = (0x000fe20000000000 | (0x80 >> 2), 0x000000ff00007326)
    IPA_A0_OFF_R0 = (0x000fe20000002000 | (0x80 >> 2), 0x0000000500007326)
    MUFU_RCP_R10 = (0x000fe20000001000, 0x0000000a000a7308)
    FMUL_RZ_R0_R0_R10 = (0x000fe2000041c000, 0x0000000a00007220)
    FMUL_RZ_R0_R10_R0 = (0x000fe2000041c000, 0x000000000a007220)
    FADD_R0_1 = (0x000fe20000010000, 0x3f80000000007821)         # FADD.FTZ R0, R0, 1.0
    FADD_R10_1 = (0x000fe20000010000, 0x3f8000000a0a7821)        # FADD.FTZ R10, R10, 1.0

    def ps_msl(self, *ops):
        class _Runner:
            SPH = self.PS_SPH
            assertEqual = self.assertEqual
        msl, log = PixelCovered.run_job(_Runner(), *(waiting(op) for op in ops))
        self.assertIsNotNone(msl, log)
        return msl

    def test_trig_premul_keeps_software_rz(self):
        msl = self.kept(self.FMUL_TRIG_IMM_RZ, self.MUFU_SIN_R6, srcs=(7,))
        self.assertIn('sin(', msl)
        self.assertIn('2139095039u', msl)

    def test_trig_premul_shared_sin_cos_keeps_software_rz(self):
        msl = self.kept(self.FMUL_TRIG_IMM_RZ, self.MUFU_SIN_R8_R6, self.MUFU_COS_R9_R6, self.FADD_R6_R8_R9, srcs=(7,))
        self.assertIn('sin(', msl)
        self.assertIn('cos(', msl)
        self.assertIn('2139095039u', msl)

    def test_trig_premul_rounds_the_same_with_a_dead_copy(self):
        # the narrowing this replaced looked at the product's uses before dead code was removed: a leftover register copy made the same
        # FMUL.RZ round toward zero in one shader and to nearest in another (OoT's debris, mesh shaders e6df2f14 and bc9d26e2)
        plain = self.kept(self.FMUL_TRIG_IMM_RZ, self.MUFU_SIN_R6, srcs=(7,))
        copied = self.kept(self.FMUL_TRIG_IMM_RZ, self.MOV_R10_R6, self.MUFU_SIN_R6, srcs=(7,))
        self.assertIn('2139095039u', plain)
        self.assertIn('2139095039u', copied)

    def test_trig_literal_stored_keeps_software_rz(self):
        msl = self.kept(self.FMUL_TRIG_IMM_RZ, srcs=(7,))
        self.assertIn('2139095039u', msl)

    def test_trig_literal_mixed_use_keeps_software_rz(self):
        msl = self.kept(self.FMUL_TRIG_IMM_RZ, self.MUFU_SIN_R8_R6, self.STORE_R8, srcs=(7,))
        self.assertIn('sin(', msl)
        self.assertIn('2139095039u', msl)

    def test_general_fmul_rz_keeps_software_rz(self):
        msl = self.kept(self.FMUL_REG_RZ, srcs=(7, 8))
        self.assertIn('2139095039u', msl)

    def test_ipa_centre_perspective_divide_skips_rz_and_cancels(self):
        msl = self.ps_msl(self.IPA_W_R10, self.MUFU_RCP_R10, self.IPA_A0_R0, self.FMUL_RZ_R0_R0_R10)
        self.assertNotIn('2139095039u', msl)
        self.assertNotIn('gl_FragCoord.w', msl)

    def test_ipa_centre_perspective_divide_swapped_skips_rz_and_cancels(self):
        msl = self.ps_msl(self.IPA_W_R10, self.MUFU_RCP_R10, self.IPA_A0_R0, self.FMUL_RZ_R0_R10_R0)
        self.assertNotIn('2139095039u', msl)
        self.assertNotIn('gl_FragCoord.w', msl)

    def test_ipa_offset_perspective_divide_skips_rz(self):
        msl = self.ps_msl(self.SAMPLE_R5, self.IPA_W_OFF_R10, self.MUFU_RCP_R10, self.IPA_A0_OFF_R0, self.FMUL_RZ_R0_R0_R10)
        self.assertIn('dfdx(', msl)
        self.assertNotIn('2139095039u', msl)

    def test_ipa_plus_fadd_keeps_rz(self):
        msl = self.ps_msl(self.IPA_W_R10, self.MUFU_RCP_R10, self.IPA_A0_R0, self.FADD_R0_1, self.FMUL_RZ_R0_R0_R10)
        self.assertIn('2139095039u', msl)

    def test_ipa_w_plus_fadd_keeps_rz(self):
        msl = self.ps_msl(self.IPA_W_R10, self.FADD_R10_1, self.MUFU_RCP_R10, self.IPA_A0_R0, self.FMUL_RZ_R0_R0_R10)
        self.assertIn('2139095039u', msl)

    def test_ipa_mismatched_centre_and_offset_keeps_rz(self):
        msl = self.ps_msl(self.SAMPLE_R5, self.IPA_W_OFF_R10, self.MUFU_RCP_R10, self.IPA_A0_R0, self.FMUL_RZ_R0_R0_R10)
        self.assertIn('2139095039u', msl)

    @unittest.skipUnless(sys.platform == 'darwin' and shutil.which('xcrun'), 'needs Metal')
    def test_trig_premul_finite_on_gpu(self):
        import metal_kernel
        ldg_r7 = (0x000fe2200c1e1900, 0x0000043f08077981)   # LDG.E R7, [R8.64 + 4]
        stg_r6 = (0x000fe2200c101900, 0x0000000608ff7986)   # STG.E [R8.64], R6
        code = (b''.join(inst(*i) for i in (ULDC_SB0, MOV_R8_UR4, MOV_R9_UR5, ldg_r7))
                + b''.join(inst(*waiting(i)) for i in (self.FMUL_TRIG_IMM_RZ, self.MUFU_SIN_R6, stg_r6))
                + inst(*EXIT))
        msl = self.translate(code, nvn2_cs=[0, 1, 0, 0x20, 0])
        self.assertIn('2139095039u', msl)
        x = 1.25
        x_bits = struct.unpack('<I', struct.pack('<f', x))[0]
        out_bits = metal_kernel.run(msl, 'main0', [0, x_bits], 1, argument_buffer=True)[0]
        got = struct.unpack('<f', struct.pack('<I', out_bits))[0]
        self.assertTrue(math.isfinite(got), f'non-finite trig output: {got!r}')
        self.assertAlmostEqual(got, math.sin(x), places=4)

    @unittest.skipUnless(sys.platform == 'darwin' and shutil.which('xcrun'), 'needs Metal')
    def test_ipa_perspective_divide_finite_pixels_on_gpu(self):
        """Render translated centre and offset IPA FMUL.RZ fragment shaders on a varying-w triangle and verify finite perspective-interpolated pixels."""
        import dmsh_chain
        vs_msl = (
            '#include <metal_stdlib>\nusing namespace metal;\n'
            'struct vs_out { float4 pos [[position]]; float4 loc0 [[user(locn0)]]; };\n'
            'vertex vs_out test_vs(uint vid [[vertex_id]]) {\n'
            '  const float2 ndc[3] = { float2(-1, -1), float2(3, -1), float2(-1, 3) };\n'
            '  const float ws[3] = { 1.0, 4.0, 2.0 };\n'
            '  const float gs[3] = { 0.0, 1.0, 0.0 };\n'
            '  float w = ws[vid];\n'
            '  return { float4(ndc[vid] * w, 0.0, w), float4(gs[vid], 0.0, 0.0, 1.0) };\n'
            '}\n'
        )
        runner_m = (
            '#import <Foundation/Foundation.h>\n#import <Metal/Metal.h>\n#include <stdio.h>\n'
            'int main(int ac, char **av) { @autoreleasepool {\n'
            '  id<MTLDevice> d = MTLCreateSystemDefaultDevice(); NSError *e = nil;\n'
            '  id<MTLLibrary> vl = [d newLibraryWithURL:[NSURL fileURLWithPath:@(av[1])] error:&e];\n'
            '  id<MTLLibrary> fl = [d newLibraryWithURL:[NSURL fileURLWithPath:@(av[2])] error:&e];\n'
            '  MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new];\n'
            '  pd.vertexFunction = [vl newFunctionWithName:@"test_vs"];\n'
            '  pd.fragmentFunction = [fl newFunctionWithName:@"main0"];\n'
            '  pd.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA32Float;\n'
            '  id<MTLRenderPipelineState> pso = [d newRenderPipelineStateWithDescriptor:pd error:&e];\n'
            '  if (!pso) { fprintf(stderr, "%s\\n", e.description.UTF8String); return 1; }\n'
            '  MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA32Float width:16 height:16 mipmapped:NO];\n'
            '  td.usage = MTLTextureUsageRenderTarget; td.storageMode = MTLResourceStorageModeShared;\n'
            '  id<MTLTexture> tex = [d newTextureWithDescriptor:td];\n'
            '  MTLRenderPassDescriptor *rpd = [MTLRenderPassDescriptor renderPassDescriptor];\n'
            '  rpd.colorAttachments[0].texture = tex; rpd.colorAttachments[0].loadAction = MTLLoadActionClear;\n'
            '  rpd.colorAttachments[0].storeAction = MTLStoreActionStore; rpd.colorAttachments[0].clearColor = MTLClearColorMake(-1, -1, -1, -1);\n'
            '  id<MTLCommandQueue> q = [d newCommandQueue]; id<MTLCommandBuffer> cb = [q commandBuffer];\n'
            '  id<MTLRenderCommandEncoder> enc = [cb renderCommandEncoderWithDescriptor:rpd];\n'
            '  [enc setRenderPipelineState:pso]; [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];\n'
            '  [enc endEncoding]; [cb commit]; [cb waitUntilCompleted];\n'
            '  float px[16 * 16 * 4]; [tex getBytes:px bytesPerRow:16 * 16 fromRegion:MTLRegionMake2D(0, 0, 16, 16) mipmapLevel:0];\n'
            '  for (int i = 0; i < 16 * 16; i++) printf("%.6f%c", px[i * 4], i + 1 < 256 ? \' \' : \'\\n\');\n'
            '  return 0;\n} }\n'
        )
        # Pixel (8, 8) -> ndc (0.0625, -0.0625) -> screen bary (0.5, 0.265625, 0.234375); perspective loc0.x = (b1/w1) / (b0/w0 + b1/w1 + b2/w2)
        b0, b1, b2 = 0.5, 0.265625, 0.234375
        expected = (b1 / 4.0) / (b0 / 1.0 + b1 / 4.0 + b2 / 2.0)
        cases = (
            ('centre', (self.IPA_W_R10, self.MUFU_RCP_R10, self.IPA_A0_R0, self.FMUL_RZ_R0_R0_R10)),
            ('offset', (self.SAMPLE_R5, self.IPA_W_OFF_R10, self.MUFU_RCP_R10, self.IPA_A0_OFF_R0, self.FMUL_RZ_R0_R0_R10)),
        )
        with tempfile.TemporaryDirectory(prefix='ipa_gpu_') as td:
            w = Path(td)
            (w / 'vs.metal').write_text(vs_msl)
            (w / 'r.m').write_text(runner_m)
            subprocess.run([*dmsh_chain.mac_metal(), str(w / 'vs.metal'), '-o', str(w / 'vs.air')], check=True, capture_output=True)
            subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(w / 'vs.air'), '-o', str(w / 'vs.metallib')], check=True, capture_output=True)
            subprocess.run(['clang', '-fobjc-arc', '-framework', 'Metal', '-framework', 'Foundation', str(w / 'r.m'), '-o', str(w / 'r')], check=True, capture_output=True)
            for name, ops in cases:
                with self.subTest(case=name):
                    msl = self.ps_msl(*ops)
                    self.assertNotIn('2139095039u', msl)
                    (w / f'{name}.metal').write_text(msl)
                    subprocess.run([*dmsh_chain.mac_metal(), str(w / f'{name}.metal'), '-o', str(w / f'{name}.air')], check=True, capture_output=True)
                    subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(w / f'{name}.air'), '-o', str(w / f'{name}.metallib')], check=True, capture_output=True)
                    out = subprocess.run([str(w / 'r'), str(w / 'vs.metallib'), str(w / f'{name}.metallib')], check=True, capture_output=True, text=True)
                    vals = [float(v) for v in out.stdout.split()]
                    self.assertEqual(len(vals), 256)
                    self.assertTrue(all(math.isfinite(v) for v in vals), f'non-finite pixel in {name}')
                    self.assertAlmostEqual(vals[8 * 16 + 8], expected, places=3)


class AmpereFloat64(Alu):
    """Ampere 64-bit float ALU (F2F 0x110, DADD 0x029, DMUL 0x028, DFMA 0x02b, DSETP 0x02a, FRND 0x113, F2I/I2F F64): TotK Switch 2 Edition (0400F2C0115B6001) hit 0x310
    (F2F.F64.F32) in 185 shaders (issue #3696). Translated to FP64 IR and lowered to FP32 via DoubleToFloat for Metal; 32-bit F64 immediates supply the high double word."""
    # Exact TotK Switch 2 Edition encodings from issue #3696: F2F.F64.F32 R38, R38 and F2F.F64.F32 R18, R19
    TOTK_F2F_R38 = (0x000e220000201800, 0x0000002600267310)
    TOTK_F2F_R18_R19 = (0x000e620000201800, 0x0000001300127310)

    @staticmethod
    def _alu(op9, form, rd=0, ra=0, rb=0, rc=0, imm=None, hi_extra=0):
        lo = (op9 & 0x1ff) | ((form & 7) << 9) | (7 << 12) | ((rd & 0xff) << 16) | ((ra & 0xff) << 24)
        if imm is not None:
            lo |= (imm & 0xffffffff) << 32
        else:
            lo |= (rb & 0xff) << 32
        hi = 0x000fe20000000000 | (rc & 0xff) | hi_extra
        return (hi, lo)

    @classmethod
    def _f2f(cls, rd, rb=0, src_sz=2, dst_sz=3, form=1, imm=None, rnd=0):
        op9 = 0x110 if (src_sz == 3 or dst_sz == 3) else 0x104
        hi_extra = ((dst_sz & 3) << 11) | ((rnd & 3) << 14) | ((src_sz & 3) << 20)
        return cls._alu(op9, form, rd=rd, rb=rb, imm=imm, hi_extra=hi_extra)

    @classmethod
    def _frnd64(cls, rd, rb, rnd=0):
        return cls._alu(0x113, 1, rd=rd, rb=rb, hi_extra=(3 << 11) | ((rnd & 3) << 14) | (3 << 20))

    @classmethod
    def _f2i64(cls, rd, rb, src_sz=3, dst_sz=2, signed=True, rnd=3):
        hi_extra = ((1 if signed else 0) << 8) | ((dst_sz & 3) << 11) | ((rnd & 3) << 14) | ((src_sz & 3) << 20)
        return cls._alu(0x111, 1, rd=rd, rb=rb, hi_extra=hi_extra)

    @classmethod
    def _i2f64(cls, rd, rb, src_sz=2, dst_sz=3, signed=True, rnd=0):
        hi_extra = ((1 if signed else 0) << 10) | ((dst_sz & 3) << 11) | ((rnd & 3) << 14) | ((src_sz & 3) << 20)
        return cls._alu(0x112, 1, rd=rd, rb=rb, hi_extra=hi_extra)

    def test_totk_f2f_f64_f32_encodings_translate_and_lower(self):
        # Issue #3696 raw words: F2F.F64.F32 followed by F2F.F32.F64 to R6
        for raw, src_r, pair_r in ((self.TOTK_F2F_R38, 38, 38), (self.TOTK_F2F_R18_R19, 19, 18)):
            with self.subTest(src=src_r, pair=pair_r):
                msl = self.kept(raw, self._f2f(6, pair_r, src_sz=3, dst_sz=2), srcs=(src_r,))
                self.assertIn('FP64 lowered to FP32 (DoubleToFloat)', self.res.get('notes', []))
                self.assertNotIn('double', msl)

    def test_f2f_f32_f64_immediate_uses_high_word(self):
        # F2F.F32.F64 R6, 0x40080000 (3.0 in IEEE-754 double high word): low word 0, high word 0x40080000
        f2f_imm = self._f2f(6, form=4, imm=0x40080000, src_sz=3, dst_sz=2)
        msl = self.kept(f2f_imm)
        self.assertIn('FP64 lowered to FP32 (DoubleToFloat)', self.res.get('notes', []))
        self.assertRegex(msl, r'int _\d+ = 0;\s+int _\d+ = 1074266112;')
        self.assertNotIn('double', msl)

    def test_f2f_half_double_conversions(self):
        # F2F.F64.F16 R12, R7 -> F2F.F16.F64 R6, R12
        msl = self.kept(self._f2f(12, 7, src_sz=1, dst_sz=3), self._f2f(6, 12, src_sz=3, dst_sz=1), srcs=(7,))
        self.assertIn('FP64 lowered to FP32 (DoubleToFloat)', self.res.get('notes', []))
        self.assertNotIn('double', msl)

    def test_dadd_dmul_dfma_dsetp_translate_and_lower(self):
        # Exact Jetson Orin hardware encodings for DADD R4, R4, R6 (slot C: rc=6, rb=0) and DMUL R4, R4, R6 (slot B: rb=6, rc=0)
        dadd_orin = (0x0040520000000006, 0x0000000004047229)
        dmul_orin = (0x0040520000000000, 0x0000000604047228)
        dadd_imm = self._alu(0x029, 2, rd=4, ra=4, imm=0x3ff00000)   # DADD R4, R4, 1.0
        dfma_rrr = self._alu(0x02b, 1, rd=4, ra=4, rb=6, rc=12)      # DFMA R4, R4, R6, R12
        # DSETP.LT.AND P0, PT, R4, R6, PT (FComp.Lt = 1 at bits 76..79, BoolOp.And = 0 at 74..75, dst0=P0 at 81..83, dst1=PT at 84..86, accum=PT at 87..89)
        dsetp = self._alu(0x02a, 1, ra=4, rb=6, hi_extra=(1 << 12) | (0 << 17) | (7 << 20) | (7 << 23))
        sel_p0 = self._alu(0x007, 4, rd=6, ra=4, imm=0x3f800000, hi_extra=0 << 23)   # SEL R6, R4, 1.0f, P0
        setup = (self._f2f(4, 10, src_sz=2, dst_sz=3), self._f2f(6, 11, src_sz=2, dst_sz=3), self._f2f(12, 14, src_sz=2, dst_sz=3))
        for name, op in (('dadd_orin', dadd_orin), ('dadd_imm', dadd_imm), ('dmul_orin', dmul_orin), ('dfma_rrr', dfma_rrr)):
            with self.subTest(op=name):
                msl = self.kept(*setup, op, self._f2f(6, 4, src_sz=3, dst_sz=2), srcs=(10, 11, 14))
                self.assertIn('FP64 lowered to FP32 (DoubleToFloat)', self.res.get('notes', []))
                self.assertNotIn('double', msl)
        msl = self.kept(*setup, dsetp, sel_p0, srcs=(10, 11, 14))
        self.assertIn('FP64 lowered to FP32 (DoubleToFloat)', self.res.get('notes', []))
        self.assertNotIn('double', msl)

    def test_frnd64_f2i64_i2f64_double_forms(self):
        # FRND.F64 (all four rounding modes), F2I.{S32,U32,S64}.F64, I2F.F64.{S32,U32,S64}
        to_f64 = self._f2f(4, 10, src_sz=2, dst_sz=3)
        to_f32 = self._f2f(6, 4, src_sz=3, dst_sz=2)
        for rnd in range(4):
            with self.subTest(frnd=rnd):
                msl = self.kept(to_f64, self._frnd64(4, 4, rnd=rnd), to_f32, srcs=(10,))
                self.assertNotIn('double', msl)
        for dst_sz, signed in ((2, True), (2, False), (3, True)):
            with self.subTest(f2i=(dst_sz, signed)):
                msl = self.kept(to_f64, self._f2i64(6, 4, src_sz=3, dst_sz=dst_sz, signed=signed), srcs=(10,))
                self.assertNotIn('double', msl)
        for src_sz, signed in ((2, True), (2, False), (3, True)):
            with self.subTest(i2f=(src_sz, signed)):
                msl = self.kept(self._i2f64(4, 10, src_sz=src_sz, dst_sz=3, signed=signed), to_f32, srcs=(10, 11))
                self.assertNotIn('double', msl)


class I2f64(Alu):
    """I2F from 64-bit integer (op9 0x112) in the other operand forms. The movie upscaler f5aa4f8bf92f407b of the Switch 2 Edition takes it at +0x900 from
    c[1][0] (form 5, the game's instruction below with its destination moved to R6); the translator took a register pair only (form 1) and stopped the shader there"""
    GAME_C1 = (0x000e300000309000, 0x0040000000067b12)        # I2F.F32.U64.RP R6, c[1][0]: bank 1 at bits 54..58, byte offset 0 at 38..53, unsigned (bit 74 clear)
    C1 = (0x000e300000301000, 0x0040400000067b12)             # I2F.F32.U64 R6, c[1][0x100], round to nearest (vec4 16)
    C1_SIGNED = (0x000e300000301400, 0x0040400000067b12)      # I2F.F32.S64 R6, c[1][0x100], signed (bit 74)
    ULDC_C1 = (0x000fe20000000a00, 0x0040000000047ab9)        # ULDC.64 UR4, c[1][0]
    UREG = (0x000e300000301000, 0x0000000400067d12)           # I2F.F32.U64 R6, UR4:UR5 (form 6)
    IMMEDIATE = (0x000e200000301000, 0x0000000100067912)      # I2F.F32.U64 R6, 0x1 (form 4): a 32-bit immediate as a 64-bit source, not seen in any shader

    def assert_translated(self, msl):
        notes = ' '.join(self.res.get('notes', []))
        self.assertNotIn('not implemented', msl + notes)
        self.assertNotIn('Exception', msl + notes)
        self.assertRegex(msl, r'\w+\[int\(\w+\)\] = ')   # the kept() sink: the result was written to Rd (or Rd:Rd+1)
        return msl

    def words_low_first(self, msl, word):
        """Both words of the source are read, the low one first: top = (high word is zero) ? low : high"""
        self.assertRegex(msl, rf'\? as_type<int>\([^;]*_m0\[{word}\]\.x\) : as_type<int>\([^;]*_m0\[{word}\]\.y\)')

    def test_the_games_c1_words_translate(self):
        msl = self.assert_translated(self.kept(self.GAME_C1))
        self.assertIn(1, [c['slot'] for c in self.res['cbufs']])
        self.words_low_first(msl, 0)

    def test_c1_words_translate(self):
        msl = self.assert_translated(self.kept(self.C1))
        self.assertIn(1, [c['slot'] for c in self.res['cbufs']])
        self.words_low_first(msl, 16)   # c[1][0x100] and c[1][0x104]: two words of the c1 binding
        msl = self.assert_translated(self.kept(self.C1_SIGNED))
        for word in ('x', 'y'):   # signed: the magnitude of the two's complement, both words
            self.assertRegex(msl, rf'_m0\[16\]\.{word}\)')

    def test_uniform_pair_translates(self):
        msl = self.assert_translated(self.kept(self.ULDC_C1, self.UREG))
        self.assertIn(1, [c['slot'] for c in self.res['cbufs']])
        self.words_low_first(msl, 0)

    def test_a_64_bit_immediate_is_refused(self):
        """What a 32-bit immediate means as a 64-bit integer source is not known, so it is not guessed"""
        with self.assertRaises(AssertionError) as raised:
            self.kept(self.IMMEDIATE)
        self.assertIn('I2F from a 64-bit immediate', str(raised.exception))


def i2f32_bits(value, signed, rnd):
    """The float32 bits of a 64-bit integer (two's complement when signed), rounded as rnd: 0 nearest (a tie to even), 1 down, 2 up, 3 toward zero. Whole numbers only"""
    sign = 0x80000000 if signed and value >> 63 else 0
    m = (1 << 64) - value if sign else value
    if m == 0: return 0
    e = m.bit_length() - 1
    q, r = (m << (23 - e), 0) if e <= 23 else divmod(m, 1 << (e - 23))
    if r:
        half = 1 << (e - 24)
        up = r > half or (r == half and q & 1) if rnd == 0 else (bool(sign) if rnd == 1 else not sign if rnd == 2 else False)
        if up: q += 1
    if q == 1 << 24: q >>= 1; e += 1
    return sign | ((e + 127) << 23) | (q & 0x7fffff)


class I2f64OnGpu(Alu):
    """The conversion on this Mac's GPU: one thread loads a 64-bit integer from storage buffer 0, converts it and adds the float to word 0, which starts at 0"""
    LDG64 = (HalfRed.LDG_R6[0] | 1 << 9, 0x0000083f08047981)   # LDG.E.64 R4, [R8.64 + 8]
    RED = (FloatRed.RED_E[0], FloatRed.RED_E[1] | 7 << 12)     # RED.E.F32.FTZ.RN [R8.64], R6, not predicated
    VALUES = (0x0000000001000001, 0x0000000001000003, 0x000000007fffffff, 0x0123456789abcdef, 0x8000000000000001, 0xffffffffffffffff)

    def convert(self, value, signed, rnd):
        import metal_kernel
        i2f = (0x000fe20000000000 | (int(signed) << 10) | (2 << 11) | (rnd << 14) | (3 << 20), 0x112 | 1 << 9 | 7 << 12 | 6 << 16 | 4 << 32)   # I2F.F32.{U,S}64 R6, R4:R5
        msl = self.translate(b''.join(inst(*i) for i in (ULDC_SB0, MOV_R8_UR4, MOV_R9_UR5, self.LDG64)) + inst(*waiting(i2f)) + inst(*waiting(self.RED)) + inst(*EXIT),
                             nvn2_cs=[0, 1, 0, 0x20, 0])
        return metal_kernel.run(msl, 'main0', [0, 0, value & 0xffffffff, value >> 32], 1, argument_buffer=True)[0]

    @unittest.skipUnless(sys.platform == 'darwin' and shutil.which('xcrun'), 'needs Metal')
    def test_rounds_as_the_modes_say(self):
        # Unsigned and signed, nearest and up (the movie upscaler's instruction rounds up). Unsigned 2^24 + 1 is a tie: nearest goes to the even 2^24, up to 2^24 + 2.
        # Signed, the same words are negatives: 0x8000000000000001 is -(2^63 - 1), next to 2^63, whose next float below is 2^63 - 2^39: nearest -2^63, up (toward zero) -(2^63 - 2^39)
        for signed in (False, True):
            for rnd in (0, 2):
                for value in self.VALUES:
                    with self.subTest(signed=signed, rnd=rnd, value=hex(value)):
                        self.assertEqual(self.convert(value, signed, rnd), i2f32_bits(value, signed, rnd))


class DeferredWrites(Alu):
    """Scoreboard writes deferred to the first wait (Translator.EmitOpsAmpere): how many shadow registers a block holds at once is unbounded. A guarded write holds two,
    its value and the guard as it was at issue. Tears of the Kingdom Switch 2 Edition's movie upscaler shaders 32a8e9fb72b6396c, 37263a996082ba77, 738a7ae40b71def4 and
    ab432a6f2ceb2edb hold 362 in their first block, and the translator previously stopped each at 256 with "more deferred register writes pending at once than shadow registers\""""

    @staticmethod
    def guarded_s2r(rd):   # @P0 S2R Rd, SR_TID.X: write barrier 0, waits on nothing (s2r_tid under P0 instead of PT)
        hi, lo = s2r_tid(rd)
        return (hi, lo & ~(7 << 12))

    def test_more_writes_at_once_than_the_old_256_shadow_limit(self):
        regs = [r for r in range(160) if r not in (5, 9)][:150]   # 150 registers, R6 among them; not R5 (P0 reads it) nor R9 (the store's index)
        msl = self.translate(inst(*GuardedWrites.MOV_R5) + inst(*GuardedWrites.P0) + b''.join(inst(*self.guarded_s2r(r)) for r in regs) + inst(*waiting(STORE)) + inst(*EXIT), shared=0x1000)
        self.assertEqual(msl.count('? 1065353216 : 0;'), 150)   # every deferred register keeps its guard as it was at issue
        self.assertRegex(msl, r'\w+\[int\(\w+\)\] = uint\(')   # and the one the store reads is copied to its register at the wait under that guard


class ConstantBranchFold(Alu):
    """Constant-condition branch folding and unreachable-block pruning (Optimizer.FoldConstantBranches):
    - Ampere's guard-band cull 0x80d (AGuardCull) sets Pd = false before @Pd EXIT. Previously that leaked an unreachable `if (false) { return out; }` into SPIR-V/MSL,
      blocking dmsh_fetch.screen_varyings (BOTW Switch 2 decals, Back to the Dawn) and dmsh_reflect.far_plane / raster_facts across thousands of Switch 2 vertex shaders.
    - Constant-folded taken/untaken conditional branches also prune dead paths and dead PhiNode sources."""
    SPH_VS = struct.pack('<32I', *([0x000c0481] + [0] * 31))   # SPH v4, VertexB
    CULL_PT = (0x000fc80003fe0000, 0xc43211110000780d)         # 0x80d PT, 0xc4321111
    CULL_P0 = (0x000fe20003f06000, 0x800000000000780d)         # 0x80d P0, 0x80000000 (AGuardCull -> P0 = false)
    EXIT_P0 = (0x000fea0003800000, 0x000000000000094d)         # @P0 EXIT
    ALD_A0 = (0x001e280000000c00, 0x000080ffff007321)          # ALD.128 R0, [0x80] (in.m_0.xyzw)
    MOV_R2_R3 = (0x000fe20000000f00, 0x0000000300027202)       # MOV R2, R3 (z = w -> far_plane)
    FADD_X_W = (0x000fe20000000000, 0x0000000300047221)        # FADD R4, R0, R3
    FADD_W_NY = (0x000fe20000000000, 0x8000000103057221)       # FADD R5, R3, -R1
    FMUL_R4_HALF = (0x000fe20000400000, 0x3f00000004047820)    # FMUL R4, R4, 0.5
    FMUL_R5_HALF = (0x000fe20000400000, 0x3f00000005057820)    # FMUL R5, R5, 0.5
    MOV_R7_R3 = (0x000fe20000000f00, 0x0000000300077202)       # MOV R7, R3 (screen.w = gl_Position.w)
    AST_POS = (0x000fe80000000cff, 0x00007000ff007322)         # AST.128 [0x70], R0 (gl_Position)
    AST_LOC4 = (0x000fe80000000cff, 0x0000c004ff007322)        # AST.128 [0xc0], R4 (user(locn4))

    def test_guard_cull_dead_exit_is_pruned(self):
        import dmsh_entry, dmsh_fetch, dmsh_reflect
        ops = (self.ALD_A0, self.CULL_PT, self.CULL_P0, self.EXIT_P0,
               self.MOV_R2_R3, self.FADD_X_W, self.FADD_W_NY, self.FMUL_R4_HALF, self.FMUL_R5_HALF,
               self.MOV_R7_R3, self.AST_POS, self.AST_LOC4, EXIT)
        msl = self.translate(self.SPH_VS + b''.join(inst(*waiting(o)) for o in ops), stage='vs', reduced=True)
        single, full = dmsh_entry.vs_depth(msl)
        self.assertNotIn('if (false)', full)
        self.assertEqual(single.count('return out;'), 1)
        self.assertEqual(dmsh_fetch.screen_varyings(full), [4])
        self.assertEqual(dmsh_reflect.raster_facts('vs', single).get('far'), 1)

    @staticmethod
    def bra(pred, skip_insts):
        return (0x000fea0003800000, ((skip_insts * 4) << 34) | (pred << 12) | 0x947)

    @staticmethod
    def mov_r6(imm):
        return (0x000fe20000000f00, (imm << 32) | 0x00000000ff067802)

    def test_constant_taken_and_untaken_branches_prune_dead_paths_and_phis(self):
        # ISETP.EQ.U32.AND P0, PT, RZ, RZ, PT (true) and ISETP.NE.U32.AND P0, PT, RZ, RZ, PT (false):
        # diamond CFG writing 111 vs 222 into R6, then storing R6 to shared memory.
        p0_true = (0x000fc20003f02070, 0x000000ffff00720c)
        p0_false = (0x000fc20003f05070, 0x000000ffff00720c)
        for pred_op, live, dead in ((p0_true, '222u', '111u'), (p0_false, '111u', '222u')):
            with self.subTest(live=live):
                msl = self.kept(pred_op, self.bra(0, 2), self.mov_r6(111), self.bra(7, 1), self.mov_r6(222))
                self.assertNotIn('if (false)', msl)
                self.assertNotIn('if (true)', msl)
                self.assertIn(f'] = {live};', msl)
                self.assertNotIn(dead, msl)


if __name__ == '__main__':
    unittest.main()
