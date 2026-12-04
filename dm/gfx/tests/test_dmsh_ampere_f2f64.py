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
Instruction encodings from the game's shaders (582c88426ab4f34c, 914bb94515ae9f29), rd adapted to R6.
Needs DMSH_TEST_XLATE (the translator)."""
import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_dmsh_ampere_alu import Alu   # noqa: E402  (the same folder: run_tool_tests.py loads each file as a module)


class FP64(Alu):
    """Shared assertion: translate() checks rc=0 (before the emitters the translator exited 1 on
    NotSupportedException), the MSL stores to shared memory (the destination register was written), and no
    error text appears in the MSL or the translator's notes."""
    def assert_translated(self, msl):
        notes = ' '.join(self.res.get('notes', []))
        self.assertNotIn('not implemented', msl + notes)
        self.assertNotIn('Exception', msl + notes)
        self.assertIn('_18[int(', msl)   # the kept() sink: the result was written to Rd (or Rd:Rd+1)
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


if __name__ == '__main__':
    unittest.main()
