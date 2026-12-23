using Ryujinx.Graphics.Shader.Decoders;
using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using Ryujinx.Graphics.Shader.Translation;
using static Ryujinx.Graphics.Shader.Instructions.InstEmitAluHelper;
using static Ryujinx.Graphics.Shader.Instructions.InstEmitHelper;
using static Ryujinx.Graphics.Shader.IntermediateRepresentation.OperandHelper;

namespace Ryujinx.Graphics.Shader.Instructions
{
    static partial class InstEmit
    {
        public static void DaddR(EmitterContext context)
        {
            InstDaddR op = context.GetOp<InstDaddR>();

            Operand srcA = GetSrcReg(context, op.SrcA, isFP64: true);
            Operand srcB = GetSrcReg(context, op.SrcB, isFP64: true);

            EmitFadd(context, Instruction.FP64, srcA, srcB, op.Dest, op.NegA, op.NegB, op.AbsA, op.AbsB, false, op.WriteCC);
        }

        public static void DaddI(EmitterContext context)
        {
            InstDaddI op = context.GetOp<InstDaddI>();

            Operand srcA = GetSrcReg(context, op.SrcA, isFP64: true);
            Operand srcB = GetSrcImm(context, Imm20ToFloat(op.Imm20), isFP64: true);

            EmitFadd(context, Instruction.FP64, srcA, srcB, op.Dest, op.NegA, op.NegB, op.AbsA, op.AbsB, false, op.WriteCC);
        }

        public static void DaddC(EmitterContext context)
        {
            InstDaddC op = context.GetOp<InstDaddC>();

            Operand srcA = GetSrcReg(context, op.SrcA, isFP64: true);
            Operand srcB = GetSrcCbuf(context, op.CbufSlot, op.CbufOffset, isFP64: true);

            EmitFadd(context, Instruction.FP64, srcA, srcB, op.Dest, op.NegA, op.NegB, op.AbsA, op.AbsB, false, op.WriteCC);
        }

        public static void DfmaR(EmitterContext context)
        {
            InstDfmaR op = context.GetOp<InstDfmaR>();

            Operand srcA = GetSrcReg(context, op.SrcA, isFP64: true);
            Operand srcB = GetSrcReg(context, op.SrcB, isFP64: true);
            Operand srcC = GetSrcReg(context, op.SrcC, isFP64: true);

            EmitFfma(context, Instruction.FP64, srcA, srcB, srcC, op.Dest, op.NegA, op.NegC, false, op.WriteCC);
        }

        public static void DfmaI(EmitterContext context)
        {
            InstDfmaI op = context.GetOp<InstDfmaI>();

            Operand srcA = GetSrcReg(context, op.SrcA, isFP64: true);
            Operand srcB = GetSrcImm(context, Imm20ToFloat(op.Imm20), isFP64: true);
            Operand srcC = GetSrcReg(context, op.SrcC, isFP64: true);

            EmitFfma(context, Instruction.FP64, srcA, srcB, srcC, op.Dest, op.NegA, op.NegC, false, op.WriteCC);
        }

        public static void DfmaC(EmitterContext context)
        {
            InstDfmaC op = context.GetOp<InstDfmaC>();

            Operand srcA = GetSrcReg(context, op.SrcA, isFP64: true);
            Operand srcB = GetSrcCbuf(context, op.CbufSlot, op.CbufOffset, isFP64: true);
            Operand srcC = GetSrcReg(context, op.SrcC, isFP64: true);

            EmitFfma(context, Instruction.FP64, srcA, srcB, srcC, op.Dest, op.NegA, op.NegC, false, op.WriteCC);
        }

        public static void DfmaRc(EmitterContext context)
        {
            InstDfmaRc op = context.GetOp<InstDfmaRc>();

            Operand srcA = GetSrcReg(context, op.SrcA, isFP64: true);
            Operand srcB = GetSrcReg(context, op.SrcC, isFP64: true);
            Operand srcC = GetSrcCbuf(context, op.CbufSlot, op.CbufOffset, isFP64: true);

            EmitFfma(context, Instruction.FP64, srcA, srcB, srcC, op.Dest, op.NegA, op.NegC, false, op.WriteCC);
        }

        public static void DmulR(EmitterContext context)
        {
            InstDmulR op = context.GetOp<InstDmulR>();

            Operand srcA = GetSrcReg(context, op.SrcA, isFP64: true);
            Operand srcB = GetSrcReg(context, op.SrcB, isFP64: true);

            EmitFmul(context, Instruction.FP64, MultiplyScale.NoScale, srcA, srcB, op.Dest, op.NegA, false, op.WriteCC);
        }

        public static void DmulI(EmitterContext context)
        {
            InstDmulI op = context.GetOp<InstDmulI>();

            Operand srcA = GetSrcReg(context, op.SrcA, isFP64: true);
            Operand srcB = GetSrcImm(context, Imm20ToFloat(op.Imm20), isFP64: true);

            EmitFmul(context, Instruction.FP64, MultiplyScale.NoScale, srcA, srcB, op.Dest, op.NegA, false, op.WriteCC);
        }

        public static void DmulC(EmitterContext context)
        {
            InstDmulC op = context.GetOp<InstDmulC>();

            Operand srcA = GetSrcReg(context, op.SrcA, isFP64: true);
            Operand srcB = GetSrcCbuf(context, op.CbufSlot, op.CbufOffset, isFP64: true);

            EmitFmul(context, Instruction.FP64, MultiplyScale.NoScale, srcA, srcB, op.Dest, op.NegA, false, op.WriteCC);
        }

        public static void FaddR(EmitterContext context)
        {
            InstFaddR op = context.GetOp<InstFaddR>();

            Operand srcA = GetSrcReg(context, op.SrcA);
            Operand srcB = GetSrcReg(context, op.SrcB);

            EmitFadd(context, Instruction.FP32, srcA, srcB, op.Dest, op.NegA, op.NegB, op.AbsA, op.AbsB, op.Sat, op.WriteCC, op.RoundMode, op.Ftz);
        }

        public static void FaddI(EmitterContext context)
        {
            InstFaddI op = context.GetOp<InstFaddI>();

            Operand srcA = GetSrcReg(context, op.SrcA);
            Operand srcB = GetSrcImm(context, Imm20ToFloat(op.Imm20));

            EmitFadd(context, Instruction.FP32, srcA, srcB, op.Dest, op.NegA, op.NegB, op.AbsA, op.AbsB, op.Sat, op.WriteCC, op.RoundMode, op.Ftz);
        }

        public static void FaddC(EmitterContext context)
        {
            InstFaddC op = context.GetOp<InstFaddC>();

            Operand srcA = GetSrcReg(context, op.SrcA);
            Operand srcB = GetSrcCbuf(context, op.CbufSlot, op.CbufOffset);

            EmitFadd(context, Instruction.FP32, srcA, srcB, op.Dest, op.NegA, op.NegB, op.AbsA, op.AbsB, op.Sat, op.WriteCC, op.RoundMode, op.Ftz);
        }

        public static void Fadd32i(EmitterContext context)
        {
            InstFadd32i op = context.GetOp<InstFadd32i>();

            Operand srcA = GetSrcReg(context, op.SrcA);
            Operand srcB = GetSrcImm(context, op.Imm32);

            EmitFadd(context, Instruction.FP32, srcA, srcB, op.Dest, op.NegA, op.NegB, op.AbsA, op.AbsB, false, op.WriteCC);
        }

        public static void FfmaR(EmitterContext context)
        {
            InstFfmaR op = context.GetOp<InstFfmaR>();

            Operand srcA = GetSrcReg(context, op.SrcA);
            Operand srcB = GetSrcReg(context, op.SrcB);
            Operand srcC = GetSrcReg(context, op.SrcC);

            EmitFfma(context, Instruction.FP32, srcA, srcB, srcC, op.Dest, op.NegA, op.NegC, op.Sat, op.WriteCC, op.RoundMode, op.Fmz is Fmz.Ftz or Fmz.Fmz, op.Fmz == Fmz.Fmz);
        }

        public static void FfmaI(EmitterContext context)
        {
            InstFfmaI op = context.GetOp<InstFfmaI>();

            Operand srcA = GetSrcReg(context, op.SrcA);
            Operand srcB = GetSrcImm(context, Imm20ToFloat(op.Imm20));
            Operand srcC = GetSrcReg(context, op.SrcC);

            EmitFfma(context, Instruction.FP32, srcA, srcB, srcC, op.Dest, op.NegA, op.NegC, op.Sat, op.WriteCC, op.RoundMode, op.Fmz is Fmz.Ftz or Fmz.Fmz, op.Fmz == Fmz.Fmz);
        }

        public static void FfmaC(EmitterContext context)
        {
            InstFfmaC op = context.GetOp<InstFfmaC>();

            Operand srcA = GetSrcReg(context, op.SrcA);
            Operand srcB = GetSrcCbuf(context, op.CbufSlot, op.CbufOffset);
            Operand srcC = GetSrcReg(context, op.SrcC);

            EmitFfma(context, Instruction.FP32, srcA, srcB, srcC, op.Dest, op.NegA, op.NegC, op.Sat, op.WriteCC, op.RoundMode, op.Fmz is Fmz.Ftz or Fmz.Fmz, op.Fmz == Fmz.Fmz);
        }

        public static void FfmaRc(EmitterContext context)
        {
            InstFfmaRc op = context.GetOp<InstFfmaRc>();

            Operand srcA = GetSrcReg(context, op.SrcA);
            Operand srcB = GetSrcReg(context, op.SrcC);
            Operand srcC = GetSrcCbuf(context, op.CbufSlot, op.CbufOffset);

            EmitFfma(context, Instruction.FP32, srcA, srcB, srcC, op.Dest, op.NegA, op.NegC, op.Sat, op.WriteCC, op.RoundMode, op.Fmz is Fmz.Ftz or Fmz.Fmz, op.Fmz == Fmz.Fmz);
        }

        public static void Ffma32i(EmitterContext context)
        {
            InstFfma32i op = context.GetOp<InstFfma32i>();

            Operand srcA = GetSrcReg(context, op.SrcA);
            Operand srcB = GetSrcImm(context, op.Imm32);
            Operand srcC = GetSrcReg(context, op.Dest);

            EmitFfma(context, Instruction.FP32, srcA, srcB, srcC, op.Dest, op.NegA, op.NegC, op.Sat, op.WriteCC, fmz: op.Fmz == Fmz.Fmz);
        }

        public static void FmulR(EmitterContext context)
        {
            InstFmulR op = context.GetOp<InstFmulR>();

            Operand srcA = GetSrcReg(context, op.SrcA);
            Operand srcB = GetSrcReg(context, op.SrcB);

            EmitFmul(context, Instruction.FP32, op.Scale, srcA, srcB, op.Dest, op.NegA, op.Sat, op.WriteCC, op.RoundMode, op.Fmz is Fmz.Ftz or Fmz.Fmz, op.Fmz == Fmz.Fmz);
        }

        public static void FmulI(EmitterContext context)
        {
            InstFmulI op = context.GetOp<InstFmulI>();

            Operand srcA = GetSrcReg(context, op.SrcA);
            Operand srcB = GetSrcImm(context, Imm20ToFloat(op.Imm20));

            EmitFmul(context, Instruction.FP32, op.Scale, srcA, srcB, op.Dest, op.NegA, op.Sat, op.WriteCC, op.RoundMode, op.Fmz is Fmz.Ftz or Fmz.Fmz, op.Fmz == Fmz.Fmz);
        }

        public static void FmulC(EmitterContext context)
        {
            InstFmulC op = context.GetOp<InstFmulC>();

            Operand srcA = GetSrcReg(context, op.SrcA);
            Operand srcB = GetSrcCbuf(context, op.CbufSlot, op.CbufOffset);

            EmitFmul(context, Instruction.FP32, op.Scale, srcA, srcB, op.Dest, op.NegA, op.Sat, op.WriteCC, op.RoundMode, op.Fmz is Fmz.Ftz or Fmz.Fmz, op.Fmz == Fmz.Fmz);
        }

        public static void Fmul32i(EmitterContext context)
        {
            InstFmul32i op = context.GetOp<InstFmul32i>();

            Operand srcA = GetSrcReg(context, op.SrcA);
            Operand srcB = GetSrcImm(context, op.Imm32);

            EmitFmul(context, Instruction.FP32, MultiplyScale.NoScale, srcA, srcB, op.Dest, false, op.Sat, op.WriteCC, fmz: op.Fmz == Fmz.Fmz);
        }

        private static int Half2Mod(HalfSwizzle swizzle, bool abs, bool neg)
        {
            return ((int)swizzle & 3) | (abs ? 4 : 0) | (neg ? 8 : 0);
        }

        private static bool TryEmitHalf2Binary(
            EmitterContext context,
            OFmt ofmt,
            HalfSwizzle swA,
            Operand oa,
            bool absA,
            bool negA,
            HalfSwizzle swB,
            Operand ob,
            bool absB,
            bool negB,
            bool isAdd,
            int rd,
            bool saturate)
        {
            if (ofmt != OFmt.F16 || swA == HalfSwizzle.F32 || swB == HalfSwizzle.F32)
            {
                return false;
            }

            if (oa.Type == OperandType.Constant && ob.Type == OperandType.Constant)
            {
                return false;
            }

            int flags = Half2Mod(swA, absA, negA) | (Half2Mod(swB, absB, negB) << 4) | (saturate ? (1 << 12) : 0);
            context.Copy(GetDest(rd), context.Add(isAdd ? Instruction.Half2Add : Instruction.Half2Mul, Local(), oa, ob, Const(flags)));
            return true;
        }

        private static bool TryEmitHalf2Fma(
            EmitterContext context,
            OFmt ofmt,
            HalfSwizzle swA,
            Operand oa,
            bool negA,
            HalfSwizzle swB,
            Operand ob,
            bool negB,
            HalfSwizzle swC,
            Operand oc,
            bool negC,
            int rd,
            bool saturate)
        {
            if (ofmt != OFmt.F16 || swA == HalfSwizzle.F32 || swB == HalfSwizzle.F32 || swC == HalfSwizzle.F32)
            {
                return false;
            }

            if (oa.Type == OperandType.Constant && ob.Type == OperandType.Constant && oc.Type == OperandType.Constant)
            {
                return false;
            }

            int flags = Half2Mod(swA, false, negA) | (Half2Mod(swB, false, negB) << 4) | (Half2Mod(swC, false, negC) << 8) | (saturate ? (1 << 12) : 0);
            context.Copy(GetDest(rd), context.Add(Instruction.Half2Fma, Local(), oa, ob, oc, Const(flags)));
            return true;
        }

        public static void Hadd2R(EmitterContext context)
        {
            InstHadd2R op = context.GetOp<InstHadd2R>();
            if (TryEmitHalf2Binary(context, op.OFmt, op.ASwizzle, GetSrcReg(context, op.SrcA), op.AbsA, op.NegA, op.BSwizzle, GetSrcReg(context, op.SrcB), op.AbsB, op.NegB, isAdd: true, op.Dest, op.Sat))
            {
                return;
            }

            Operand[] srcA = GetHalfSrc(context, op.ASwizzle, op.SrcA, op.NegA, op.AbsA);
            Operand[] srcB = GetHalfSrc(context, op.BSwizzle, op.SrcB, op.NegB, op.AbsB);

            EmitHadd2Hmul2(context, op.OFmt, srcA, srcB, isAdd: true, op.Dest, op.Sat);
        }

        public static void Hadd2I(EmitterContext context)
        {
            InstHadd2I op = context.GetOp<InstHadd2I>();
            int packedImm = ((op.BimmH0 << 6) & 0xffff) | ((op.BimmH1 << 22) & unchecked((int)0xffff0000));
            if (TryEmitHalf2Binary(context, op.OFmt, op.ASwizzle, GetSrcReg(context, op.SrcA), op.AbsA, op.NegA, HalfSwizzle.F16, Const(packedImm), false, false, isAdd: true, op.Dest, op.Sat))
            {
                return;
            }

            Operand[] srcA = GetHalfSrc(context, op.ASwizzle, op.SrcA, op.NegA, op.AbsA);
            Operand[] srcB = GetHalfSrc(context, op.BimmH0, op.BimmH1);

            EmitHadd2Hmul2(context, op.OFmt, srcA, srcB, isAdd: true, op.Dest, op.Sat);
        }

        public static void Hadd2C(EmitterContext context)
        {
            InstHadd2C op = context.GetOp<InstHadd2C>();

            Operand[] srcA = GetHalfSrc(context, op.ASwizzle, op.SrcA, op.NegA, op.AbsA);
            Operand[] srcB = GetHalfSrc(context, HalfSwizzle.F32, op.CbufSlot, op.CbufOffset, op.NegB, op.AbsB);

            EmitHadd2Hmul2(context, op.OFmt, srcA, srcB, isAdd: true, op.Dest, op.Sat);
        }

        public static void Hadd232i(EmitterContext context)
        {
            InstHadd232i op = context.GetOp<InstHadd232i>();
            if (TryEmitHalf2Binary(context, OFmt.F16, op.ASwizzle, GetSrcReg(context, op.SrcA), false, op.NegA, HalfSwizzle.F16, Const(op.Imm), false, false, isAdd: true, op.Dest, op.Sat))
            {
                return;
            }

            Operand[] srcA = GetHalfSrc(context, op.ASwizzle, op.SrcA, op.NegA, false);
            Operand[] srcB = GetHalfSrc(context, op.Imm);

            EmitHadd2Hmul2(context, OFmt.F16, srcA, srcB, isAdd: true, op.Dest, op.Sat);
        }

        public static void Hfma2R(EmitterContext context)
        {
            InstHfma2R op = context.GetOp<InstHfma2R>();
            if (TryEmitHalf2Fma(context, op.OFmt, op.ASwizzle, GetSrcReg(context, op.SrcA), false, op.BSwizzle, GetSrcReg(context, op.SrcB), op.NegA, op.CSwizzle, GetSrcReg(context, op.SrcC), op.NegC, op.Dest, op.Sat))
            {
                return;
            }

            Operand[] srcA = GetHalfSrc(context, op.ASwizzle, op.SrcA, false, false);
            Operand[] srcB = GetHalfSrc(context, op.BSwizzle, op.SrcB, op.NegA, false);
            Operand[] srcC = GetHalfSrc(context, op.CSwizzle, op.SrcC, op.NegC, false);

            EmitHfma2(context, op.OFmt, srcA, srcB, srcC, op.Dest, op.Sat);
        }

        public static void Hfma2I(EmitterContext context)
        {
            InstHfma2I op = context.GetOp<InstHfma2I>();
            int packedImm = ((op.BimmH0 << 6) & 0xffff) | ((op.BimmH1 << 22) & unchecked((int)0xffff0000));
            if (TryEmitHalf2Fma(context, op.OFmt, op.ASwizzle, GetSrcReg(context, op.SrcA), false, HalfSwizzle.F16, Const(packedImm), false, op.CSwizzle, GetSrcReg(context, op.SrcC), op.NegC, op.Dest, op.Sat))
            {
                return;
            }

            Operand[] srcA = GetHalfSrc(context, op.ASwizzle, op.SrcA, false, false);
            Operand[] srcB = GetHalfSrc(context, op.BimmH0, op.BimmH1);
            Operand[] srcC = GetHalfSrc(context, op.CSwizzle, op.SrcC, op.NegC, false);

            EmitHfma2(context, op.OFmt, srcA, srcB, srcC, op.Dest, op.Sat);
        }

        public static void Hfma2C(EmitterContext context)
        {
            InstHfma2C op = context.GetOp<InstHfma2C>();

            Operand[] srcA = GetHalfSrc(context, op.ASwizzle, op.SrcA, false, false);
            Operand[] srcB = GetHalfSrc(context, HalfSwizzle.F32, op.CbufSlot, op.CbufOffset, op.NegA, false);
            Operand[] srcC = GetHalfSrc(context, op.CSwizzle, op.SrcC, op.NegC, false);

            EmitHfma2(context, op.OFmt, srcA, srcB, srcC, op.Dest, op.Sat);
        }

        public static void Hfma2Rc(EmitterContext context)
        {
            InstHfma2Rc op = context.GetOp<InstHfma2Rc>();

            Operand[] srcA = GetHalfSrc(context, op.ASwizzle, op.SrcA, false, false);
            Operand[] srcB = GetHalfSrc(context, op.CSwizzle, op.SrcC, op.NegA, false);
            Operand[] srcC = GetHalfSrc(context, HalfSwizzle.F32, op.CbufSlot, op.CbufOffset, op.NegC, false);

            EmitHfma2(context, op.OFmt, srcA, srcB, srcC, op.Dest, op.Sat);
        }

        public static void Hfma232i(EmitterContext context)
        {
            InstHfma232i op = context.GetOp<InstHfma232i>();
            if (TryEmitHalf2Fma(context, OFmt.F16, op.ASwizzle, GetSrcReg(context, op.SrcA), false, HalfSwizzle.F16, Const(op.Imm), false, HalfSwizzle.F16, GetSrcReg(context, op.Dest), op.NegC, op.Dest, saturate: false))
            {
                return;
            }

            Operand[] srcA = GetHalfSrc(context, op.ASwizzle, op.SrcA, false, false);
            Operand[] srcB = GetHalfSrc(context, op.Imm);
            Operand[] srcC = GetHalfSrc(context, HalfSwizzle.F16, op.Dest, op.NegC, false);

            EmitHfma2(context, OFmt.F16, srcA, srcB, srcC, op.Dest, saturate: false);
        }

        public static void Hmul2R(EmitterContext context)
        {
            InstHmul2R op = context.GetOp<InstHmul2R>();
            if (TryEmitHalf2Binary(context, op.OFmt, op.ASwizzle, GetSrcReg(context, op.SrcA), op.AbsA, false, op.BSwizzle, GetSrcReg(context, op.SrcB), op.AbsB, op.NegA, isAdd: false, op.Dest, op.Sat))
            {
                return;
            }

            Operand[] srcA = GetHalfSrc(context, op.ASwizzle, op.SrcA, false, op.AbsA);
            Operand[] srcB = GetHalfSrc(context, op.BSwizzle, op.SrcB, op.NegA, op.AbsB);

            EmitHadd2Hmul2(context, op.OFmt, srcA, srcB, isAdd: false, op.Dest, op.Sat);
        }

        public static void Hmul2I(EmitterContext context)
        {
            InstHmul2I op = context.GetOp<InstHmul2I>();
            int packedImm = ((op.BimmH0 << 6) & 0xffff) | ((op.BimmH1 << 22) & unchecked((int)0xffff0000));
            if (TryEmitHalf2Binary(context, op.OFmt, op.ASwizzle, GetSrcReg(context, op.SrcA), op.AbsA, op.NegA, HalfSwizzle.F16, Const(packedImm), false, false, isAdd: false, op.Dest, op.Sat))
            {
                return;
            }

            Operand[] srcA = GetHalfSrc(context, op.ASwizzle, op.SrcA, op.NegA, op.AbsA);
            Operand[] srcB = GetHalfSrc(context, op.BimmH0, op.BimmH1);

            EmitHadd2Hmul2(context, op.OFmt, srcA, srcB, isAdd: false, op.Dest, op.Sat);
        }

        public static void Hmul2C(EmitterContext context)
        {
            InstHmul2C op = context.GetOp<InstHmul2C>();

            Operand[] srcA = GetHalfSrc(context, op.ASwizzle, op.SrcA, false, op.AbsA);
            Operand[] srcB = GetHalfSrc(context, HalfSwizzle.F32, op.CbufSlot, op.CbufOffset, op.NegA, op.AbsB);

            EmitHadd2Hmul2(context, op.OFmt, srcA, srcB, isAdd: false, op.Dest, op.Sat);
        }

        public static void Hmul232i(EmitterContext context)
        {
            InstHmul232i op = context.GetOp<InstHmul232i>();
            if (TryEmitHalf2Binary(context, OFmt.F16, op.ASwizzle, GetSrcReg(context, op.SrcA), false, false, HalfSwizzle.F16, Const(op.Imm32), false, false, isAdd: false, op.Dest, op.Sat))
            {
                return;
            }

            Operand[] srcA = GetHalfSrc(context, op.ASwizzle, op.SrcA, false, false);
            Operand[] srcB = GetHalfSrc(context, op.Imm32);

            EmitHadd2Hmul2(context, OFmt.F16, srcA, srcB, isAdd: false, op.Dest, op.Sat);
        }

        private static void EmitFadd(
            EmitterContext context,
            Instruction fpType,
            Operand srcA,
            Operand srcB,
            int rd,
            bool negateA,
            bool negateB,
            bool absoluteA,
            bool absoluteB,
            bool saturate,
            bool writeCC,
            RoundMode roundMode = RoundMode.Rn, bool ftz = false)
        {
            bool isFP64 = fpType == Instruction.FP64;

            srcA = context.FPAbsNeg(srcA, absoluteA, negateA, fpType);
            srcB = context.FPAbsNeg(srcB, absoluteB, negateB, fpType);

            ftz &= roundMode != RoundMode.Rn;
            srcA = FPFlushSigned(context, srcA, ftz);
            srcB = FPFlushSigned(context, srcB, ftz);

            Operand res = roundMode != RoundMode.Rn ? FPAddRounded(context, roundMode, srcA, srcB) : context.FPAdd(srcA, srcB, fpType);
            res = context.FPSaturate(FPFlushSigned(context, res, ftz), saturate, fpType);

            SetDest(context, res, rd, isFP64);

            SetFPZnFlags(context, res, writeCC, fpType);
        }

        private static void EmitFfma(
            EmitterContext context,
            Instruction fpType,
            Operand srcA,
            Operand srcB,
            Operand srcC,
            int rd,
            bool negateB,
            bool negateC,
            bool saturate,
            bool writeCC,
            RoundMode roundMode = RoundMode.Rn, bool ftz = false, bool fmz = false)
        {
            bool isFP64 = fpType == Instruction.FP64;

            srcB = context.FPNegate(srcB, negateB, fpType);
            srcC = context.FPNegate(srcC, negateC, fpType);

            ftz &= roundMode != RoundMode.Rn;
            srcA = FPFlushSigned(context, srcA, ftz);
            srcB = FPFlushSigned(context, srcB, ftz);
            srcC = FPFlushSigned(context, srcC, ftz);

            Operand res = roundMode != RoundMode.Rn ? FPFusedMultiplyAddRounded(context, roundMode, srcA, srcB, srcC) : context.FPFusedMultiplyAdd(srcA, srcB, srcC, fpType);
            res = FPApplyFmz(context, fmz && !isFP64, srcA, srcB, res, srcC);
            res = context.FPSaturate(FPFlushSigned(context, res, ftz), saturate, fpType);

            SetDest(context, res, rd, isFP64);

            SetFPZnFlags(context, res, writeCC, fpType);
        }

        private static void EmitFmul(
            EmitterContext context,
            Instruction fpType,
            MultiplyScale scale,
            Operand srcA,
            Operand srcB,
            int rd,
            bool negateB,
            bool saturate,
            bool writeCC,
            RoundMode roundMode = RoundMode.Rn, bool ftz = false, bool fmz = false)
        {
            bool isFP64 = fpType == Instruction.FP64;

            srcB = context.FPNegate(srcB, negateB, fpType);

            if (roundMode == RoundMode.Rz && scale == MultiplyScale.NoScale && !isFP64)
            {
                Operand rzRes = context.FPMultiply(srcA, srcB, fpType);
                if (rzRes.AsgOp is Operation mulOp)
                {
                    mulOp.FmulRzFlags = FmulRzFlags.Deferred
                        | (ftz ? FmulRzFlags.Ftz : FmulRzFlags.None)
                        | (fmz ? FmulRzFlags.Fmz : FmulRzFlags.None);
                }

                rzRes = context.FPSaturate(rzRes, saturate, fpType);

                SetDest(context, rzRes, rd, isFP64);

                SetFPZnFlags(context, rzRes, writeCC, fpType);
                return;
            }

            ftz &= roundMode != RoundMode.Rn;
            srcA = FPFlushSigned(context, srcA, ftz);
            srcB = FPFlushSigned(context, srcB, ftz);

            // .FMZ looks at the factors themselves, before the scale below is folded into srcA.
            Operand zeroFactor = fmz && !isFP64 ? FPFmzZeroFactor(context, srcA, srcB) : null;

            Operand scaleConst = null;
            if (scale != MultiplyScale.NoScale)
            {
                scaleConst = scale switch
                {
                    MultiplyScale.D2 => ConstF(0.5f),
                    MultiplyScale.D4 => ConstF(0.25f),
                    MultiplyScale.D8 => ConstF(0.125f),
                    MultiplyScale.M2 => ConstF(2f),
                    MultiplyScale.M4 => ConstF(4f),
                    MultiplyScale.M8 => ConstF(8f),
                    _ => ConstF(1f), // Invalid, behave as if it had no scale.
                };

                if (scaleConst.AsFloat() == 1f)
                {
                    context.TranslatorContext.GpuAccessor.Log($"Invalid FP multiply scale \"{scale}\".");
                }

                if (isFP64)
                {
                    scaleConst = context.FP32ConvertToFP64(scaleConst);
                }

                if (roundMode == RoundMode.Rn)
                {
                    srcA = context.FPMultiply(srcA, scaleConst, fpType);
                }
            }

            Operand res = roundMode != RoundMode.Rn ? FPMultiplyRounded(context, roundMode, srcA, srcB, scaleConst) : context.FPMultiply(srcA, srcB, fpType);
            if (zeroFactor != null)
            {
                res = context.ConditionalSelect(zeroFactor, ConstF(0), res);
            }
            res = context.FPSaturate(FPFlushSigned(context, res, ftz), saturate, fpType);

            SetDest(context, res, rd, isFP64);

            SetFPZnFlags(context, res, writeCC, fpType);
        }

        private static void EmitHadd2Hmul2(
            EmitterContext context,
            OFmt swizzle,
            Operand[] srcA,
            Operand[] srcB,
            bool isAdd,
            int rd,
            bool saturate)
        {
            Operand[] res = new Operand[2];

            for (int index = 0; index < res.Length; index++)
            {
                if (isAdd)
                {
                    res[index] = context.FPAdd(srcA[index], srcB[index]);
                }
                else
                {
                    res[index] = context.FPMultiply(srcA[index], srcB[index]);
                }

                res[index] = context.FPSaturate(res[index], saturate);
            }

            context.Copy(GetDest(rd), GetHalfPacked(context, swizzle, res, rd));
        }

        public static void EmitHfma2(
            EmitterContext context,
            OFmt swizzle,
            Operand[] srcA,
            Operand[] srcB,
            Operand[] srcC,
            int rd,
            bool saturate)
        {
            Operand[] res = new Operand[2];

            for (int index = 0; index < res.Length; index++)
            {
                res[index] = context.FPFusedMultiplyAdd(srcA[index], srcB[index], srcC[index]);
                res[index] = context.FPSaturate(res[index], saturate);
            }

            context.Copy(GetDest(rd), GetHalfPacked(context, swizzle, res, rd));
        }
    }
}
