#!/usr/bin/env python3
"""FP64 F2F (op9 0x110) and FP64 DADD (0x029) / DMUL (0x028) / DFMA (0x02b) as Tears of the Kingdom Switch 2
Edition encodes them, through the offline translator. Its 185 shaders hold 2,224 F2F (1,345 F64→F32 and 879
F32→F64) and 2,852 FP64 arithmetic instructions (DMUL 239, DADD 1,187, DFMA 1,426), every F64 operand an
even-aligned register pair or a cbuf double read as two consecutive words, no modifier bits set.
AmpereFloat64 in test_dmsh_ampere_alu.py covers register and immediate operands; these tests add the
constant-buffer forms (DADD form 3, DMUL form 5, DFMA forms 3 and 5), which the game's shaders use. Each test
translates (translate()'s own rc=0 check), produces MSL with no error text, and stores its result to the
kept() sink (the shared-memory store through Rd, or Rd:Rd+1 for F64 destinations). The Switch 1 Maxwell
twins of the same .bfsha / .esetb sources already translated through Ryujinx's DaddR / DmulR / DfmaR.
I2f64 adds I2F.F64's constant-buffer source (the movie upscaler f5aa4f8bf92f407b takes c[2][0]) and I2f64OnGpu
the conversion's rounding on the GPU.
Instruction encodings from the game's shaders (582c88426ab4f34c, 914bb94515ae9f29), rd adapted to R6.
Needs DMSH_TEST_XLATE (the translator)."""
import re, shutil, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_dmsh_ampere_alu import EXIT, Alu, FloatRed, HalfRed, MOV_R8_UR4, MOV_R9_UR5, ULDC_SB0, inst, waiting   # noqa: E402  (the same folder: run_tool_tests.py loads each file as a module)
import metal_kernel   # noqa: E402


class FP64(Alu):
    """Shared assertion: translate() checks rc=0 (before the emitters the translator exited 1 on
    NotSupportedException), the MSL stores to shared memory (the destination register was written), and no
    error text appears in the MSL or the translator's notes."""
    def assert_translated(self, msl):
        notes = ' '.join(self.res.get('notes', []))
        self.assertNotIn('not implemented', msl + notes)
        self.assertNotIn('Exception', msl + notes)
        self.assertRegex(msl, r'\w+\[int\(\w+\)\] = ')   # the kept() sink: the result was written to Rd (or Rd:Rd+1)
        return msl


class F2F64(FP64):
    # Form 1 (register source), pred 7 (as the game encodes it), rd = rb = R6:
    # lo = op12 0x310 | pred 7<<12 | rd 6<<16 | ra RZ<<24 | rb 6<<32
    # hi modifiers (bits 8..31 = the 24-bit 128-bit field at 72..95): dstSize 75..77, srcSize 84..86
    F64_F32 = (0x000e220000201800, 0x0000000600667310)   # dstSize=3 (F64 dst at R6:R7), srcSize=2 (F32 src R6)
    F32_F64 = (0x000e220000301000, 0x0000000600667310)   # dstSize=2 (F32 dst at R6), srcSize=3 (F64 src R6:R7)

    def test_f32_to_f64_translates(self):
        """F2F.F64.F32: the 32-bit source converts to F64, WriteFP splits the result to Rd:Rd+1."""
        self.assert_translated(self.kept(self.F64_F32, srcs=(6,)))

    def test_f64_to_f32_translates(self):
        """F2F.F32.F64: AGetHigh packs Rb:Rb+1 as a double, EmitF2F converts, the f32 result in Rd."""
        self.assert_translated(self.kept(self.F32_F64, srcs=(6, 7)))


class Dadd64(FP64):
    # Form 1: second operand from the C64 slot (hi bits 0..7 = R6), B slot RZ as the game encodes it
    # lo = op12 0x229 | pred 0<<12 | rd 6<<16 | ra 12<<24 | RZ<<32; hi = control, no modifiers
    FORM1 = (0x000e220000000000, 0x00000006000c7229)   # DADD.F64 R6, R12, R6
    # Form 3: second operand from cbuf (two words at c[1][0])
    FORM3 = (0x000e220000000000, 0x00000c06000c7629)   # DADD.F64 R6, R12, c[1][0]

    def test_form1_register_pair(self):
        """DADD.F64 form 1: OpFAdd on two %double register pairs, the second from the C64 slot."""
        self.assert_translated(self.kept(self.FORM1, srcs=(6, 7, 12, 13)))

    def test_form3_cbuf(self):
        """DADD.F64 form 3: OpFAdd on a register pair and a cbuf double (two words packed)."""
        self.assert_translated(self.kept(self.FORM3, srcs=(6, 7, 12, 13)))


class Dmul64(FP64):
    # Form 1: both from register pairs (Ra=12, Rb=6)
    FORM1 = (0x000e220000000000, 0x00000006000c7a28)   # DMUL.F64 R6, R12, R6
    # Form 5: second operand from cbuf (c[1][0])
    FORM5 = (0x000e220000000000, 0x00400606000c7a28)   # DMUL.F64 R6, c[1][0], R6

    def test_form1_register_pair(self):
        """DMUL.F64 form 1: OpFMul on two %double register pairs."""
        self.assert_translated(self.kept(self.FORM1, srcs=(6, 7, 12, 13)))

    def test_form5_cbuf(self):
        """DMUL.F64 form 5: OpFMul on a register pair and a cbuf double."""
        self.assert_translated(self.kept(self.FORM5, srcs=(6, 7, 12, 13)))


class Dfma64(FP64):
    # Form 1: all three from register pairs (Ra=12, Rb=6, C64=6)
    FORM1 = (0x000e220000000000, 0x00000006000c762b)   # DFMA.F64 R6, R12, R6, R6
    # Form 3: B from C64 (R6), C from cbuf (c[1][0])
    FORM3 = (0x000e220000000000, 0x00000c06000c762b)   # DFMA.F64 R6, R12, R6, c[1][0]
    # Form 5: B from cbuf (c[1][0]), C from C64 (R6)
    FORM5 = (0x000e220000000000, 0x00400606000c762b)   # DFMA.F64 R6, c[1][0], R6

    def test_form1_all_registers(self):
        """DFMA.F64 form 1: OpFma on three %double register pairs."""
        self.assert_translated(self.kept(self.FORM1, srcs=(6, 7, 12, 13)))

    def test_form3_cbuf_addend(self):
        """DFMA.F64 form 3: OpFma with B from the C64 slot and C from cbuf."""
        self.assert_translated(self.kept(self.FORM3, srcs=(6, 7, 12, 13)))

    def test_form5_cbuf_multiplicand(self):
        """DFMA.F64 form 5: OpFma with B from cbuf and C from the C64 slot."""
        self.assert_translated(self.kept(self.FORM5, srcs=(6, 7, 12, 13)))


class I2f64(FP64):
    """I2F.F64 (op9 0x112) with its 64-bit integer source in the other operand forms. The movie upscaler f5aa4f8bf92f407b of the Switch 2 Edition takes it at +0x900 from
    c[2][0] (form 5, the game's instruction below with its destination moved to R6); the translator took a register pair only (form 1) and stopped the shader there."""
    GAME_C2 = (0x000e300000309000, 0x0040000000067b12)       # I2F.F32.F64.RP R6, c[2][0]: bank 2 at bits 54..58, offset 0 at 38..53, unsigned (bit 74 clear)
    C1 = (0x000e300000301000, 0x0040400000067b12)             # I2F.F32.F64 R6, c[1][0x10], round to nearest
    C1_SIGNED = (0x000e300000301400, 0x0040400000067b12)      # the same, signed (bit 74)
    IMMEDIATE = (0x000e200000301000, 0x0000000100067912)      # I2F.F32.F64 R6, 0x1 (form 4): a 32-bit immediate as a 64-bit source, not seen in any shader

    def words_low_first(self, msl, word):
        """Both words of the source are read, the low one first: top = (high word is zero) ? low : high"""
        self.assertRegex(msl, rf'\? as_type<int>\([^;]*_m0\[{word}\]\.x\) : as_type<int>\([^;]*_m0\[{word}\]\.y\)')

    def test_the_games_c2_words_translate(self):
        msl = self.assert_translated(self.kept(self.GAME_C2))
        self.words_low_first(msl, 0)

    def test_c1_words_translate(self):
        msl = self.assert_translated(self.kept(self.C1))
        self.words_low_first(msl, 16)   # c[1][0x10] and c[1][0x14]: two words of the c1 binding
        msl = self.assert_translated(self.kept(self.C1_SIGNED))
        for word in ('x', 'y'):   # signed: the magnitude of the two's complement, both words
            self.assertRegex(msl, rf'_m0\[16\]\.{word}\)')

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


class I2f64OnGpu(FP64):
    """The conversion on this Mac's GPU: one thread loads a 64-bit integer from storage buffer 0, converts it and adds the float to word 0, which starts at 0"""
    LDG64 = (HalfRed.LDG_R6[0] | 1 << 9, 0x0000083f08047981)   # LDG.E.64 R4, [R8.64 + 8]
    RED = (FloatRed.RED_E[0], FloatRed.RED_E[1] | 7 << 12)     # RED.E.F32.FTZ.RN [R8.64], R6, not predicated
    VALUES = (0x0000000001000001, 0x0000000001000003, 0x000000007fffffff, 0x0123456789abcdef, 0x8000000000000001, 0xffffffffffffffff)

    def convert(self, value, signed, rnd):
        i2f = (0x000fe20000000000 | (int(signed) << 10) | (2 << 11) | (rnd << 14) | (3 << 20), 0x112 | 1 << 9 | 7 << 12 | 6 << 16 | 4 << 32)   # I2F.F32.F64 R6, R4:R5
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


if __name__ == '__main__':
    unittest.main()
