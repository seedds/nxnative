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
            if (selector.Type == OperandType.Constant)
            {
                return EmitConstPrmtValue(context, low, selector.Value, high, mode);
            }

            Operand result = Const(0);
            Operand select = mode == 0 ? null : context.BitwiseAnd(selector, Const(3));

            for (int i = 0; i < 4; i++)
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
                Operand byteValue = context.BitfieldExtractU32(source, shift, Const(8));

                if (mode == 0)
                {
                    Operand sign = context.ShiftRightS32(context.ShiftLeft(byteValue, Const(24)), Const(31));
                    byteValue = context.ConditionalSelect(context.ICompareNotEqual(context.BitwiseAnd(index, Const(8)), Const(0)), sign, byteValue);
                }

                result = context.BitwiseOr(result, context.ShiftLeft(context.BitwiseAnd(byteValue, Const(0xff)), Const(i * 8)));
            }

            return result;
        }

        // nxnative: fold constant-selector PRMT using shift+mask grouping rather than per-byte BitfieldExtractU32.
        // Grouping bytes with equal (source, dstByte - srcByte) collapses identity copies (0x3210/0x7654) to zero ops,
        // half2 packs (0x7610/0x5410/0x7632/0x5432) to 2-3 ops, and removes opaque air.ubfe intrinsics that block LLVM -O1 folding.
        private static Operand EmitConstPrmtValue(EmitterContext context, Operand low, int selectorValue, Operand high, PMode mode)
        {
            uint constResult = 0;
            Span<uint> shiftMasks = stackalloc uint[14]; // [isHigh * 7 + (delta + 3)], delta = dstByte - srcByte in [-3..3]
            Span<uint> signMasks = stackalloc uint[8];   // [isHigh * 4 + srcByte]

            for (int i = 0; i < 4; i++)
            {
                int k = mode == 0 ? (selectorValue >> (i * 4)) & 0xf : PrmtIndex(mode, selectorValue & 3, i);
                int isHigh = (k >> 2) & 1;
                int srcByte = k & 3;
                bool signExt = (k & 8) != 0;
                Operand source = isHigh != 0 ? high : low;

                if (source.Type == OperandType.Constant)
                {
                    uint raw = ((uint)source.Value >> (srcByte * 8)) & 0xffu;
                    uint val = signExt ? ((raw & 0x80u) != 0 ? 0xffu : 0u) : raw;
                    constResult |= val << (i * 8);
                }
                else if (signExt)
                {
                    signMasks[isHigh * 4 + srcByte] |= 0xffu << (i * 8);
                }
                else
                {
                    int delta = i - srcByte;
                    shiftMasks[isHigh * 7 + (delta + 3)] |= 0xffu << (i * 8);
                }
            }

            Operand result = constResult != 0 ? Const(unchecked((int)constResult)) : null;

            for (int isHigh = 0; isHigh < 2; isHigh++)
            {
                Operand source = isHigh != 0 ? high : low;
                for (int delta = -3; delta <= 3; delta++)
                {
                    uint dstMask = shiftMasks[isHigh * 7 + (delta + 3)];
                    if (dstMask == 0)
                    {
                        continue;
                    }

                    Operand term = delta > 0
                        ? context.ShiftLeft(source, Const(delta * 8))
                        : delta < 0
                            ? context.ShiftRightU32(source, Const(-delta * 8))
                            : source;
                    uint shiftedFull = delta > 0
                        ? 0xffffffffu << (delta * 8)
                        : delta < 0
                            ? 0xffffffffu >> (-delta * 8)
                            : 0xffffffffu;

                    if (dstMask != shiftedFull)
                    {
                        term = context.BitwiseAnd(term, Const(unchecked((int)dstMask)));
                    }

                    result = result == null ? term : context.BitwiseOr(result, term);
                }
            }

            for (int isHigh = 0; isHigh < 2; isHigh++)
            {
                Operand source = isHigh != 0 ? high : low;
                for (int srcByte = 0; srcByte < 4; srcByte++)
                {
                    uint dstMask = signMasks[isHigh * 4 + srcByte];
                    if (dstMask == 0)
                    {
                        continue;
                    }

                    int lshift = (3 - srcByte) * 8;
                    Operand shifted = lshift != 0 ? context.ShiftLeft(source, Const(lshift)) : source;
                    Operand signWord = context.ShiftRightS32(shifted, Const(31));
                    Operand term = dstMask != 0xffffffffu
                        ? context.BitwiseAnd(signWord, Const(unchecked((int)dstMask)))
                        : signWord;

                    result = result == null ? term : context.BitwiseOr(result, term);
                }
            }

            return result ?? Const(0);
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
