using Ryujinx.Graphics.Shader.Decoders;
using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using Ryujinx.Graphics.Shader.Translation;
using System;

using static Ryujinx.Graphics.Shader.Instructions.InstEmitHelper;
using static Ryujinx.Graphics.Shader.IntermediateRepresentation.OperandHelper;

namespace Ryujinx.Graphics.Shader.Instructions
{
    static partial class InstEmit
    {
        public static void PrmtR(EmitterContext context)
        {
            InstPrmtR op = context.GetOp<InstPrmtR>();
            EmitPrmt(context, GetSrcReg(context, op.SrcA), GetSrcReg(context, op.SrcB), GetSrcReg(context, op.SrcC), op.Dest, op.PMode);
        }

        public static void PrmtI(EmitterContext context)
        {
            InstPrmtI op = context.GetOp<InstPrmtI>();
            EmitPrmt(context, GetSrcReg(context, op.SrcA), GetSrcImm(context, Imm20ToSInt(op.Imm20)), GetSrcReg(context, op.SrcC), op.Dest, op.PMode);
        }

        public static void PrmtC(EmitterContext context)
        {
            InstPrmtC op = context.GetOp<InstPrmtC>();
            EmitPrmt(context, GetSrcReg(context, op.SrcA), GetSrcCbuf(context, op.CbufSlot, op.CbufOffset), GetSrcReg(context, op.SrcC), op.Dest, op.PMode);
        }

        public static void PrmtRc(EmitterContext context)
        {
            InstPrmtRc op = context.GetOp<InstPrmtRc>();
            // The register at bit 39 is the selector; the constant buffer supplies the upper four bytes.
            EmitPrmt(context, GetSrcReg(context, op.SrcA), GetSrcReg(context, op.SrcC), GetSrcCbuf(context, op.CbufSlot, op.CbufOffset), op.Dest, op.PMode);
        }

        private static void EmitPrmt(EmitterContext context, Operand a, Operand selector, Operand b, int rd, PMode mode)
        {
            if ((uint)mode > (uint)PMode.Rc16)
            {
                throw new InvalidOperationException($"Maxwell PRMT mode {(int)mode} is not supported.");
            }

            context.Copy(GetDest(rd), EmitPrmtValue(context, a, selector, b, mode));
        }

        // PRMT byte permutation shared by Maxwell and Ampere: byte i of the result is byte k of {high:low} (k & 4 picks high).
        // Mode 0 (generic/index) reads nibble i of selector and replicates that byte's sign when bit 3 is set.
        // Modes 1..6 (F4E, B4E, RC8, ECL, ECR, RC16) take s = selector & 3 with no sign replication (NVIDIA PTX ISA, prmt):
        //   F4E k = s + i, B4E k = (s - i) & 7, RC8 k = s, ECL k = max(s, i), ECR k = min(s, i), RC16 k = 2(s & 1) + (i & 1).
        private static Operand EmitPrmtValue(EmitterContext context, Operand low, Operand selector, Operand high, PMode mode)
        {
            Operand result = Const(0);
            Operand select = mode == 0 || selector.Type == OperandType.Constant ? null : context.BitwiseAnd(selector, Const(3));

            for (int i = 0; i < 4; i++)
            {
                Operand byteValue;

                if (selector.Type == OperandType.Constant)
                {
                    int k = mode == 0 ? (selector.Value >> (i * 4)) & 0xf : PrmtIndex(mode, selector.Value & 3, i);
                    Operand source = (k & 4) != 0 ? high : low;
                    byteValue = context.BitfieldExtractU32(source, Const((k & 3) * 8), Const(8));

                    if ((k & 8) != 0)
                    {
                        byteValue = context.ShiftRightS32(context.ShiftLeft(byteValue, Const(24)), Const(31));
                    }
                }
                else
                {
                    Operand index = mode switch
                    {
                        0 => context.BitfieldExtractU32(selector, Const(i * 4), Const(4)),
                        PMode.F4e => context.IAdd(select, Const(i)),
                        PMode.B4e => context.BitwiseAnd(context.ISubtract(select, Const(i)), Const(7)),
                        PMode.Rc8 => select,
                        PMode.Ecl => context.IMaximumU32(select, Const(i)),
                        PMode.Ecr => context.IMinimumU32(select, Const(i)),
                        PMode.Rc16 => context.IAdd(context.ShiftLeft(context.BitwiseAnd(select, Const(1)), Const(1)), Const(i & 1)),
                        _ => throw new InvalidOperationException(),
                    };
                    Operand source = context.ConditionalSelect(context.ICompareNotEqual(context.BitwiseAnd(index, Const(4)), Const(0)), high, low);
                    Operand shift = context.ShiftLeft(context.BitwiseAnd(index, Const(3)), Const(3));
                    byteValue = context.BitfieldExtractU32(source, shift, Const(8));

                    if (mode == 0)
                    {
                        Operand sign = context.ShiftRightS32(context.ShiftLeft(byteValue, Const(24)), Const(31));
                        byteValue = context.ConditionalSelect(context.ICompareNotEqual(context.BitwiseAnd(index, Const(8)), Const(0)), sign, byteValue);
                    }
                }

                result = context.BitwiseOr(result, context.ShiftLeft(context.BitwiseAnd(byteValue, Const(0xff)), Const(i * 8)));
            }

            return result;
        }

        private static int PrmtIndex(PMode mode, int s, int i)
        {
            return mode switch
            {
                PMode.F4e => s + i,
                PMode.B4e => (s - i) & 7,
                PMode.Rc8 => s,
                PMode.Ecl => Math.Max(s, i),
                PMode.Ecr => Math.Min(s, i),
                PMode.Rc16 => (s & 1) * 2 + (i & 1),
                _ => throw new InvalidOperationException(),
            };
        }
    }
}
