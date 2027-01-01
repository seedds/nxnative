using Ryujinx.Graphics.Shader.Decoders;
using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using Ryujinx.Graphics.Shader.Translation;
using System;
using System.Collections.Generic;
using static Ryujinx.Graphics.Shader.Instructions.InstEmitHelper;
using static Ryujinx.Graphics.Shader.IntermediateRepresentation.OperandHelper;

namespace Ryujinx.Graphics.Shader.Instructions
{
    static class InstEmitAluHelper
    {
        // Try to resolve an FP32 operand to its constant 32-bit IEEE representation (handles Const, RZ, and Copy/FPAbs/FPNeg wrappers).
        public static bool TryGetConstF32Bits(Operand v, out int bits)
        {
            for (int depth = 0; depth < 8 && v != null; depth++)
            {
                if (v.Type == OperandType.Constant)
                {
                    bits = v.Value;
                    return true;
                }
                if (v.Type == OperandType.Register &&
                    v.GetRegister() is { Type: RegisterType.Gpr, Index: RegisterConsts.RegisterZeroIndex })
                {
                    bits = 0;
                    return true;
                }
                if (v is { Type: OperandType.LocalVariable, AsgOp: Operation op })
                {
                    if (op.Inst == Instruction.Copy)
                    {
                        v = op.GetSource(0);
                        continue;
                    }
                    if (op.Inst == (Instruction.Absolute | Instruction.FP32) && TryGetConstF32Bits(op.GetSource(0), out int innerAbs))
                    {
                        bits = innerAbs & 0x7fffffff;
                        return true;
                    }
                    if (op.Inst == (Instruction.Negate | Instruction.FP32) && TryGetConstF32Bits(op.GetSource(0), out int innerNeg))
                    {
                        bits = innerNeg ^ int.MinValue;
                        return true;
                    }
                }
                break;
            }
            bits = 0;
            return false;
        }

        private static bool TryGetConstPred(Operand p, out bool value)
        {
            bool invert = false;
            for (int depth = 0; depth < 8 && p != null; depth++)
            {
                if (p.Type == OperandType.Constant)
                {
                    value = (p.Value != 0) ^ invert;
                    return true;
                }
                if (p.Type == OperandType.Register &&
                    p.GetRegister() is { Type: RegisterType.Predicate or RegisterType.UniformPredicate, Index: RegisterConsts.PredicateTrueIndex })
                {
                    value = !invert;
                    return true;
                }
                if (p is { Type: OperandType.LocalVariable, AsgOp: Operation op })
                {
                    if (op.Inst == Instruction.Copy)
                    {
                        p = op.GetSource(0);
                        continue;
                    }
                    if (op.Inst == Instruction.BitwiseNot)
                    {
                        invert = !invert;
                        p = op.GetSource(0);
                        continue;
                    }
                }
                break;
            }
            value = false;
            return false;
        }

        public static bool IsNonZeroConstF32(Operand v) =>
            TryGetConstF32Bits(v, out int bits) && (bits & 0x7fffffff) != 0;

        public static bool IsNonNanConstF32(Operand v) =>
            TryGetConstF32Bits(v, out int bits) && (bits & 0x7fffffff) <= 0x7f800000;

        // A normal non-zero float (|c| >= FLT_MIN) or ±Inf: every denormal has the same ordering against c as 0.0, so FTZ on the other operand is a no-op.
        public static bool IsNormalNonZeroConstF32(Operand v) =>
            TryGetConstF32Bits(v, out int bits) && (bits & 0x7f800000) != 0 && (bits & 0x7fffffff) <= 0x7f800000;

        // True when an FP32 value provably cannot be a subnormal (0 < |v| < 2^-126): ±0.0, normals, ±Inf, and NaN all compare identically with or without FTZ.
        public static bool IsProvablyNonSubnormalF32(Operand v, int depth = 0)
        {
            if (v == null || depth > 8)
            {
                return false;
            }

            if (TryGetConstF32Bits(v, out int bits))
            {
                return (bits & 0x7f800000) != 0 || (bits & 0x7fffffff) == 0;
            }

            if (v is { Type: OperandType.LocalVariable, AsgOp: Operation op })
            {
                switch (op.Inst)
                {
                    case Instruction.Copy:
                        return IsProvablyNonSubnormalF32(op.GetSource(0), depth + 1);

                    case Instruction.UnpackHalf2x16:
                    case Instruction.ConvertS32ToFP32:
                    case Instruction.ConvertU32ToFP32:
                    case Instruction.FP32 | Instruction.Floor:
                    case Instruction.FP32 | Instruction.Ceiling:
                    case Instruction.FP32 | Instruction.Truncate:
                    case Instruction.FP32 | Instruction.Round:
                    case Instruction.FP32 | Instruction.SquareRoot:
                    case Instruction.FP32 | Instruction.ReciprocalSquareRoot:
                    case Instruction.FP32 | Instruction.LogarithmB2:
                        return true;

                    case Instruction.FP32 | Instruction.Absolute:
                    case Instruction.FP32 | Instruction.Negate:
                        return IsProvablyNonSubnormalF32(op.GetSource(0), depth + 1);

                    case Instruction.FP32 | Instruction.Clamp:
                    {
                        Operand lo = op.GetSource(1);
                        Operand hi = op.GetSource(2);
                        if (TryGetConstF32Bits(lo, out int loBits) &&
                            TryGetConstF32Bits(hi, out int hiBits) &&
                            loBits >= 0x00800000 && loBits <= 0x7f800000 &&
                            hiBits >= loBits && hiBits <= 0x7f800000)
                        {
                            return true;
                        }
                        return IsProvablyNonSubnormalF32(op.GetSource(0), depth + 1) &&
                               IsProvablyNonSubnormalF32(lo, depth + 1) &&
                               IsProvablyNonSubnormalF32(hi, depth + 1);
                    }

                    case Instruction.FP32 | Instruction.Minimum:
                    case Instruction.FP32 | Instruction.Maximum:
                        return IsProvablyNonSubnormalF32(op.GetSource(0), depth + 1) &&
                               IsProvablyNonSubnormalF32(op.GetSource(1), depth + 1);

                    case Instruction.FP32 | Instruction.Add:
                    {
                        Operand a = op.GetSource(0);
                        Operand b = op.GetSource(1);
                        if (IsProvablyNonNegativeF32(a, depth + 1) && TryGetConstF32Bits(b, out int bBits) && bBits >= 0x00800000 && bBits <= 0x7f800000)
                        {
                            return true;
                        }
                        if (IsProvablyNonNegativeF32(b, depth + 1) && TryGetConstF32Bits(a, out int aBits) && aBits >= 0x00800000 && aBits <= 0x7f800000)
                        {
                            return true;
                        }
                        return false;
                    }

                    case Instruction.ConditionalSelect:
                        if (TryUnwrapFlushDenormal(v, out _))
                        {
                            return true;
                        }
                        return IsProvablyNonSubnormalF32(op.GetSource(1), depth + 1) &&
                               IsProvablyNonSubnormalF32(op.GetSource(2), depth + 1);
                }
            }

            return false;
        }

        // True when an FP32 value is provably >= +0.0 (positive sign bit, never -0.0 or negative finite/-Inf; may be NaN).
        public static bool IsProvablyNonNegativeF32(Operand v, int depth = 0)
        {
            if (v == null || depth > 8)
            {
                return false;
            }

            if (TryGetConstF32Bits(v, out int bits))
            {
                return bits >= 0 && bits <= 0x7f800000;
            }

            if (v is { Type: OperandType.LocalVariable, AsgOp: Operation op })
            {
                switch (op.Inst)
                {
                    case Instruction.Copy:
                        return IsProvablyNonNegativeF32(op.GetSource(0), depth + 1);

                    case Instruction.FP32 | Instruction.Absolute:
                    case Instruction.FP32 | Instruction.ExponentB2:
                    case Instruction.ConvertU32ToFP32:
                        return true;

                    case Instruction.FP32 | Instruction.SquareRoot:
                        return CannotBeNegZeroF32(op.GetSource(0), depth + 1);

                    case Instruction.FP32 | Instruction.Add:
                        return IsProvablyNonNegativeF32(op.GetSource(0), depth + 1) &&
                               IsProvablyNonNegativeF32(op.GetSource(1), depth + 1);

                    case Instruction.FP32 | Instruction.Multiply:
                        return IsSameFloatOperand(op.GetSource(0), op.GetSource(1)) ||
                               (IsProvablyNonNegativeF32(op.GetSource(0), depth + 1) &&
                                IsProvablyNonNegativeF32(op.GetSource(1), depth + 1));

                    case Instruction.FP32 | Instruction.Clamp:
                    {
                        Operand lo = op.GetSource(1);
                        Operand hi = op.GetSource(2);
                        if (TryGetConstF32Bits(lo, out int loBits) && loBits > 0 && loBits <= 0x7f800000 &&
                            TryGetConstF32Bits(hi, out int hiBits) && hiBits >= loBits && hiBits <= 0x7f800000)
                        {
                            return true;
                        }
                        return IsProvablyNonNegativeF32(op.GetSource(0), depth + 1) &&
                               IsProvablyNonNegativeF32(lo, depth + 1) &&
                               IsProvablyNonNegativeF32(hi, depth + 1);
                    }

                    case Instruction.FP32 | Instruction.Minimum:
                    case Instruction.FP32 | Instruction.Maximum:
                        return IsProvablyNonNegativeF32(op.GetSource(0), depth + 1) &&
                               IsProvablyNonNegativeF32(op.GetSource(1), depth + 1);

                    case Instruction.ConditionalSelect:
                        return IsProvablyNonNegativeF32(op.GetSource(1), depth + 1) &&
                               IsProvablyNonNegativeF32(op.GetSource(2), depth + 1);
                }
            }

            return false;
        }

        // True when an FP32 value provably cannot have bit pattern 0x80000000 (-0.0f).
        // When both operands of FPMinMax satisfy CannotBeNegZeroF32, the (-0.0, +0.0) signed-zero tie-break is unreachable.
        public static bool CannotBeNegZeroF32(Operand v, int depth = 0)
        {
            if (v == null || depth > 8)
            {
                return false;
            }

            if (TryGetConstF32Bits(v, out int bits))
            {
                return bits != int.MinValue;
            }

            if (v is { Type: OperandType.LocalVariable, AsgOp: Operation op })
            {
                switch (op.Inst)
                {
                    case Instruction.Copy:
                        return CannotBeNegZeroF32(op.GetSource(0), depth + 1);

                    case Instruction.FP32 | Instruction.Absolute:
                    case Instruction.FP32 | Instruction.ExponentB2:
                    case Instruction.FP32 | Instruction.ReciprocalSquareRoot:
                    case Instruction.ConvertS32ToFP32:
                    case Instruction.ConvertU32ToFP32:
                        return true;

                    case Instruction.FP32 | Instruction.SquareRoot:
                        return CannotBeNegZeroF32(op.GetSource(0), depth + 1);

                    case Instruction.FP32 | Instruction.Add:
                        return IsProvablyNonNegativeF32(op.GetSource(0), depth + 1) &&
                               IsProvablyNonNegativeF32(op.GetSource(1), depth + 1);

                    case Instruction.FP32 | Instruction.Multiply:
                        return IsSameFloatOperand(op.GetSource(0), op.GetSource(1)) ||
                               (IsProvablyNonNegativeF32(op.GetSource(0), depth + 1) &&
                                IsProvablyNonNegativeF32(op.GetSource(1), depth + 1));

                    case Instruction.FP32 | Instruction.Clamp:
                    {
                        Operand lo = op.GetSource(1);
                        Operand hi = op.GetSource(2);
                        if (TryGetConstF32Bits(lo, out int loBits) && loBits > 0 && loBits <= 0x7f800000 &&
                            TryGetConstF32Bits(hi, out int hiBits) && hiBits >= loBits && hiBits <= 0x7f800000)
                        {
                            return true;
                        }
                        return CannotBeNegZeroF32(op.GetSource(0), depth + 1) &&
                               CannotBeNegZeroF32(lo, depth + 1) &&
                               CannotBeNegZeroF32(hi, depth + 1);
                    }

                    case Instruction.FP32 | Instruction.Minimum:
                    case Instruction.FP32 | Instruction.Maximum:
                        return CannotBeNegZeroF32(op.GetSource(0), depth + 1) &&
                               CannotBeNegZeroF32(op.GetSource(1), depth + 1);

                    case Instruction.ConditionalSelect:
                        if (TryUnwrapFlushDenormal(v, out _))
                        {
                            return true;
                        }
                        // Both-zero-protected FPMaximum(x, +0.0): returns +0.0 for x <= 0 or NaN, and x for x > 0 -> never -0.0.
                        if (TryGetConstF32Bits(op.GetSource(1), out int zBits) && zBits == 0 &&
                            op.GetSource(2).AsgOp is Operation maxOp &&
                            maxOp.Inst == (Instruction.FP32 | Instruction.Maximum) &&
                            op.GetSource(0).AsgOp is Operation eqOp &&
                            eqOp.Inst == Instruction.CompareEqual &&
                            eqOp.GetSource(1).Type == OperandType.Constant && eqOp.GetSource(1).Value == 0 &&
                            eqOp.GetSource(0).AsgOp is Operation shlOp &&
                            shlOp.Inst == Instruction.ShiftLeft &&
                            shlOp.GetSource(1).Type == OperandType.Constant && shlOp.GetSource(1).Value == 1 &&
                            ((TryGetConstF32Bits(maxOp.GetSource(0), out int m0b) && m0b == 0 && IsSameFloatOperand(shlOp.GetSource(0), maxOp.GetSource(1))) ||
                             (TryGetConstF32Bits(maxOp.GetSource(1), out int m1b) && m1b == 0 && IsSameFloatOperand(shlOp.GetSource(0), maxOp.GetSource(0)))))
                        {
                            return true;
                        }
                        return CannotBeNegZeroF32(op.GetSource(1), depth + 1) &&
                               CannotBeNegZeroF32(op.GetSource(2), depth + 1);
                }
            }

            return false;
        }

        private static bool TryUnwrapNeg32(Operand operand, out Operand inner)
        {
            if (operand.AsgOp is Operation op && op.Inst == (Instruction.FP32 | Instruction.Negate))
            {
                inner = op.GetSource(0);
                return true;
            }

            inner = null;
            return false;
        }

        // nxnative: FMNMX and HMNMX2 order -0 below +0 whatever the operand order: min(+0, -0) is -0 and max(+0, -0) is +0. Metal's fmin and fmax may return
        // either zero. Where both operands are zeros, the minimum is their bits ORed (-0 if either is) and the maximum their bits ANDed (+0 unless both are -0).
        // The test is on the bits, so a NaN (never a zero) keeps fmin and fmax's own result and fast math, which assumes no signed zeros, cannot fold it away.
        // When either operand is a non-zero constant, or neither operand can be -0.0, the signed-zero tie-break is unreachable and omitted; a constant predicate emits only one side.
        // Identical operands (min/max(x, x) = x) and opposite-sign operands (max(x, -x) = |x|, min(x, -x) = -|x|, which NVIDIA compilers emit for abs(x))
        // satisfy the signed-zero ordering directly and avoid the 7-op tie-break expansion (which in UE4's DiaphragmDOF gather kernels pushed AGX3 / applegpu_g17*
        // and g18p past an LLVM backend encoding failure, issue #4093).
        public static Operand FPMinMax(EmitterContext context, Operand isMin, Operand a, Operand b)
        {
            bool hasConstPred = TryGetConstPred(isMin, out bool pickMin);
            if (IsSameFloatOperand(a, b))
            {
                return a;
            }

            Operand oppBase = null;
            if (TryUnwrapNeg32(b, out Operand nb) && IsSameFloatOperand(a, nb))
            {
                oppBase = a;
            }
            else if (TryUnwrapNeg32(a, out Operand na) && IsSameFloatOperand(na, b))
            {
                oppBase = b;
            }

            if (oppBase != null)
            {
                Operand absVal = context.FPAbsolute(oppBase);
                if (hasConstPred)
                {
                    return pickMin ? context.FPNegate(absVal) : absVal;
                }
                return context.ConditionalSelect(isMin, context.FPNegate(absVal), absVal);
            }

            if (IsNonZeroConstF32(a) || IsNonZeroConstF32(b) || (CannotBeNegZeroF32(a) && CannotBeNegZeroF32(b)))
            {
                if (hasConstPred)
                {
                    return pickMin ? context.FPMinimum(a, b) : context.FPMaximum(a, b);
                }
                return context.ConditionalSelect(isMin, context.FPMinimum(a, b), context.FPMaximum(a, b));
            }

            Operand or = context.BitwiseOr(a, b);
            Operand bothZero = context.ICompareEqual(context.ShiftLeft(or, Const(1)), Const(0));
            if (hasConstPred)
            {
                return pickMin
                    ? context.ConditionalSelect(bothZero, or, context.FPMinimum(a, b))
                    : context.ConditionalSelect(bothZero, context.BitwiseAnd(a, b), context.FPMaximum(a, b));
            }

            Operand min = context.ConditionalSelect(bothZero, or, context.FPMinimum(a, b));
            Operand max = context.ConditionalSelect(bothZero, context.BitwiseAnd(a, b), context.FPMaximum(a, b));

            return context.ConditionalSelect(isMin, min, max);
        }

        // A float comparison with .FTZ (FSET and FSETP, Maxwell's FCMP): a denormal operand compares as zero, as on NVIDIA; Apple's GPUs keep fp32 denormals. The compilers set the flag on nearly
        // every comparison, so an immediate or RZ, the usual second operand, is decided here and adds no code
        public static Operand FlushDenormal(EmitterContext context, Operand v)
        {
            if (v.Type == OperandType.Constant)
            {
                return float.IsSubnormal(v.AsFloat()) ? ConstF(0) : v;
            }

            if (IsProvablyNonSubnormalF32(v))
            {
                return v;
            }

            return context.ConditionalSelect(context.FPCompareLess(context.FPAbsolute(v), ConstF(1.17549435e-38f)), ConstF(0), v);
        }

        // Flush denormals for an FP32 comparison: skip flushing one operand when the other is a normal non-zero constant (|c| >= FLT_MIN or ±Inf),
        // because every denormal compares identically to 0.0 against c under all 16 IEEE/SASS comparison modes. Also skip flushing when both
        // operands denote the exact same value, because cmp(ftz(x), ftz(x)) === cmp(x, x) for all 16 modes.
        public static (Operand A, Operand B) FlushDenormalForCompare(EmitterContext context, Operand a, Operand b, bool ftz)
        {
            if (!ftz || IsSameFloatOperand(a, b))
            {
                return (a, b);
            }
            Operand fa = IsNormalNonZeroConstF32(b) ? a : FlushDenormal(context, a);
            Operand fb = IsNormalNonZeroConstF32(a) ? b : FlushDenormal(context, b);
            return (fa, fb);
        }

        public static bool TryUnwrapFlushDenormal(Operand operand, out Operand inner)
        {
            if (operand.AsgOp is Operation sel &&
                sel.Inst == Instruction.ConditionalSelect &&
                sel.GetSource(1).Type == OperandType.Constant &&
                sel.GetSource(1).Value == 0 &&
                sel.GetSource(0).AsgOp is Operation lt &&
                lt.Inst == (Instruction.FP32 | Instruction.CompareLess) &&
                lt.GetSource(1).Type == OperandType.Constant &&
                lt.GetSource(1).Value == 0x00800000 &&
                lt.GetSource(0).AsgOp is Operation abs &&
                abs.Inst == (Instruction.FP32 | Instruction.Absolute) &&
                IsSameFloatOperand(abs.GetSource(0), sel.GetSource(2)))
            {
                inner = sel.GetSource(2);
                return true;
            }

            inner = null;
            return false;
        }

        // True when two float operands provably denote the exact same value (same register/constant/cbuf/SSA local,
        // or identical unary FP Abs/Neg/FTZ wrappers around the same value).
        public static bool IsSameFloatOperand(Operand a, Operand b)
        {
            if (ReferenceEquals(a, b))
            {
                return true;
            }

            if (a.Type == b.Type && a.Type is OperandType.Register or OperandType.Constant or OperandType.ConstantBuffer)
            {
                return a.Value == b.Value;
            }

            if (a.AsgOp is Operation oa && b.AsgOp is Operation ob && oa.Inst == ob.Inst)
            {
                if (oa.Inst is (Instruction.FP32 | Instruction.Absolute) or (Instruction.FP32 | Instruction.Negate)
                            or (Instruction.FP64 | Instruction.Absolute) or (Instruction.FP64 | Instruction.Negate))
                {
                    return IsSameFloatOperand(oa.GetSource(0), ob.GetSource(0));
                }

                if (TryUnwrapFlushDenormal(a, out Operand ua) && TryUnwrapFlushDenormal(b, out Operand ub))
                {
                    return IsSameFloatOperand(ua, ub);
                }
            }

            return false;
        }

        // Unwrap Abs / Neg / FTZ wrappers when feeding IsNan: isnan(|x|) === isnan(-x) === isnan(ftz(x)) === isnan(x).
        public static Operand UnwrapForIsNan(Operand v)
        {
            while (true)
            {
                if (TryUnwrapFlushDenormal(v, out Operand inner))
                {
                    v = inner;
                }
                else if (v.AsgOp is Operation op &&
                         op.Inst is (Instruction.FP32 | Instruction.Absolute) or (Instruction.FP32 | Instruction.Negate)
                                 or (Instruction.FP64 | Instruction.Absolute) or (Instruction.FP64 | Instruction.Negate))
                {
                    v = op.GetSource(0);
                }
                else
                {
                    return v;
                }
            }
        }

        private readonly struct OpEmitter
        {
            private readonly EmitterContext _context;
            private readonly LinkedListNode<INode> _before;

            public OpEmitter(EmitterContext context)
            {
                _context = context;
                _before = null;
            }

            public OpEmitter(LinkedListNode<INode> before)
            {
                _context = null;
                _before = before;
            }

            public Operand Emit(Instruction inst, params Operand[] srcs)
            {
                if (_context != null)
                {
                    return _context.Add(inst, Local(), srcs);
                }

                Operand dst = Local();
                _before.List.AddBefore(_before, new Operation(inst, dst, srcs));
                return dst;
            }
        }

        // .FMZ (Direct3D 9 / NVIDIA multiply-zero mode): a product with a zero factor is zero whatever the other factor
        // (0 times Inf or NaN gives 0, not NaN). Shared by Maxwell (FMUL / FFMA / FMUL32I / FFMA32I) and Ampere (AFmul / AFfma).
        public static Operand FPFmzZeroFactor(EmitterContext context, Operand a, Operand b) =>
            FPFmzZeroFactor(new OpEmitter(context), a, b);

        private static Operand FPFmzZeroFactor(OpEmitter emit, Operand a, Operand b)
        {
            return emit.Emit(Instruction.BitwiseOr,
                emit.Emit(Instruction.FP32 | Instruction.CompareEqual, a, ConstF(0)),
                emit.Emit(Instruction.FP32 | Instruction.CompareEqual, b, ConstF(0)));
        }

        public static Operand FPApplyFmz(EmitterContext context, bool fmz, Operand a, Operand b, Operand res, Operand zeroProduct) =>
            FPApplyFmz(new OpEmitter(context), fmz, a, b, res, zeroProduct);

        private static Operand FPApplyFmz(OpEmitter emit, bool fmz, Operand a, Operand b, Operand res, Operand zeroProduct)
        {
            return fmz ? emit.Emit(Instruction.ConditionalSelect, FPFmzZeroFactor(emit, a, b), zeroProduct, res) : res;
        }

        // Directed rounding of FADD, FMUL and FFMA (.RM, .RP, .RZ; RoundMode 1, 2, 3). Metal only rounds to nearest, so the instruction is computed to nearest (r), the exact error of r is
        // computed with the operations below, and r is moved one ULP (an integer step on its bits) where the error lies on the side the mode excludes. Only the instructions with a directed
        // mode get the extra code. The error's
        // operations are marked precise: spirv-cross writes them as spvFAdd / spvFSub / spvFMul, [[clang::optnone]] functions, so fast math cannot fold the TwoSum (b - ((a + b) - a) is 0 to
        // it; unmarked, FADD and FFMA kept their nearest result on the Orin test's lanes). The error is exact while nothing in it is a denormal, and Metal flushes those anyway
        private static Operand FPPrecise(Operand v)
        {
            if (v.AsgOp is Operation op)
            {
                op.ForcePrecise = true;
            }

            return v;
        }

        // a + b - s, exactly, for s = a + b rounded to nearest (Knuth's TwoSum)
        private static Operand FPAddError(EmitterContext context, Operand a, Operand b, Operand s)
        {
            Operand bv = FPPrecise(context.FPSubtract(s, a));
            Operand av = FPPrecise(context.FPSubtract(s, bv));

            return FPPrecise(context.FPAdd(FPPrecise(context.FPSubtract(a, av)), FPPrecise(context.FPSubtract(b, bv))));
        }

        // FADD with a directed mode: a + b, rounded per mode. Two operands below 2^-63 are scaled by 2^100 first, or the residual could be a denormal.
        public static Operand FPAddRounded(EmitterContext context, RoundMode mode, Operand a, Operand b)
        {
            Operand r = context.FPAdd(a, b);

            if (mode == RoundMode.Rn)
            {
                return r;
            }

            Operand small = context.ICompareLessUnsigned(context.BitwiseAnd(context.BitwiseOr(a, b), Const(0x7fffffff)), Const(0x20000000));
            Operand k = context.ConditionalSelect(small, ConstF(BitConverter.Int32BitsToSingle(0x71800000)), ConstF(1f));
            Operand a2 = context.FPMultiply(a, k), b2 = context.FPMultiply(b, k);
            Operand s2 = FPPrecise(context.FPAdd(a2, b2));

            // FastTwoSum subtracts the larger-magnitude addend from the rounded sum.
            // Subtracting the smaller one can overflow even when the sum is finite.
            Operand aLarger = context.ICompareGreaterOrEqualUnsigned(
                context.BitwiseAnd(a, Const(0x7fffffff)), context.BitwiseAnd(b, Const(0x7fffffff)));
            Operand large = context.ConditionalSelect(aLarger, a2, b2);
            Operand smallAddend = context.ConditionalSelect(aLarger, b2, a2);
            Operand err = FPPrecise(context.FPSubtract(smallAddend, FPPrecise(context.FPSubtract(s2, large))));

            // An exact zero sum of addends that are not both +0 is -0 when rounding down
            Operand negZero = mode == RoundMode.Rm ? context.BitwiseAnd(FPIsZero(context, s2), context.ICompareNotEqual(context.BitwiseOr(a, b), Const(0))) : null;

            OpEmitter emit = new(context);
            return FPRoundDirected(emit, mode, r, err, FPAllFinite(emit, a, b), negZero);
        }

        // FMUL with a directed mode: a * b times scale (a power of two, null for none), rounded per mode. Scaling is exact, and so is giving both factors the exponent 0: the error of the
        // product of the two significands has the sign of the product's error, and it is never a denormal
        public static Operand FPMultiplyRounded(EmitterContext context, RoundMode mode, Operand a, Operand b, Operand scale) =>
            FPMultiplyRounded(new OpEmitter(context), mode, a, b, scale);

        private static Operand FPMultiplyRounded(OpEmitter emit, RoundMode mode, Operand a, Operand b, Operand scale)
        {
            Operand scaledA = a, scaledB = b;

            if (scale != null)
            {
                // Apply a downscale to the larger operand and an upscale to the smaller.
                // This avoids losing range in an intermediate when the scaled product is normal.
                Operand aLarger = emit.Emit(Instruction.CompareGreaterOrEqualU32,
                    emit.Emit(Instruction.BitwiseAnd, a, Const(0x7fffffff)),
                    emit.Emit(Instruction.BitwiseAnd, b, Const(0x7fffffff)));
                bool downscale = scale.AsFloat() < 1f;
                scaledA = emit.Emit(Instruction.FP32 | Instruction.Multiply,
                    emit.Emit(Instruction.ConditionalSelect, aLarger, downscale ? a : b, downscale ? b : a), scale);
                scaledB = emit.Emit(Instruction.ConditionalSelect, aLarger, downscale ? b : a, downscale ? a : b);
            }

            Operand r = emit.Emit(Instruction.FP32 | Instruction.Multiply, scaledA, scaledB);
            Operand a1 = FPSignificand(emit, a), b1 = FPSignificand(emit, b);
            Operand prod1 = emit.Emit(Instruction.FP32 | Instruction.Multiply, a1, b1);
            Operand err = emit.Emit(Instruction.FP32 | Instruction.FusedMultiplyAdd, a1, b1, emit.Emit(Instruction.FP32 | Instruction.Negate, prod1));

            return FPRoundDirected(emit, mode, r, err, FPAllFinite(emit, a, b), null);
        }

        // Expand a deferred unscaled f32 FMUL.RZ in SSA using the shared directed-rounding path.
        public static void ExpandDeferredFmulRz(LinkedListNode<INode> node, Operation op, bool ftz, bool fmz)
        {
            OpEmitter emit = new(node);
            Operand fa = FPFlushSigned(emit, op.GetSource(0), ftz);
            Operand fb = FPFlushSigned(emit, op.GetSource(1), ftz);
            Operand res = FPMultiplyRounded(emit, RoundMode.Rz, fa, fb, null);
            res = FPApplyFmz(emit, fmz, fa, fb, res, ConstF(0));
            res = FPFlushSigned(emit, res, ftz);
            op.TurnIntoCopy(res);
        }

        // Preserve .FMZ when a deferred FMUL.RZ drops software .RZ emulation in SSA.
        public static void ExpandDeferredFmulFmz(LinkedListNode<INode> node, Operation op)
        {
            OpEmitter emit = new(node);
            Operand fa = op.GetSource(0);
            Operand fb = op.GetSource(1);
            Operand r = emit.Emit(Instruction.FP32 | Instruction.Multiply, fa, fb);
            op.TurnIntoCopy(FPApplyFmz(emit, true, fa, fb, r, ConstF(0)));
        }

        // FFMA with a directed mode: a * b + c, rounded per mode. The error is Boldo and Muller's ErrFma (2011): the product split into its rounded value and its error, then two TwoSums;
        // its result has the sign of the exact error. It is computed on a copy scaled by a power of two that brings the larger of a * b and c to [1, 4) (a with the exponent 0, b and c
        // with their exponents shifted), so that no step is a denormal; a term below 2^-70 there is far below an ULP of the other, and it keeps only its sign and significand at 2^-70
        public static Operand FPFusedMultiplyAddRounded(EmitterContext context, RoundMode mode, Operand a, Operand b, Operand c)
        {
            Operand r = context.FPFusedMultiplyAdd(a, b, c);

            if (mode == RoundMode.Rn)
            {
                return r;
            }

            Operand ea = FPExponent(context, a), eb = FPExponent(context, b), ec = FPExponent(context, c);
            Operand pZero = context.BitwiseOr(context.ICompareEqual(ea, Const(0)), context.ICompareEqual(eb, Const(0)));
            Operand cZero = context.ICompareEqual(ec, Const(0));

            // Biased exponents: the product's (ea + eb - 127) and the larger term's (M)
            Operand pe = context.ISubtract(context.IAdd(ea, eb), Const(127));
            Operand m = context.IMaximumS32(context.ConditionalSelect(pZero, Const(-1000), pe), context.ConditionalSelect(cZero, Const(-1000), ec));

            OpEmitter emit = new(context);
            Operand a1 = FPSignificand(emit, a);
            Operand b1 = context.ConditionalSelect(pZero, Const(0), FPWithExponent(context, b, context.IMaximumS32(context.ISubtract(context.IAdd(ea, eb), m), Const(57))));
            Operand c1 = context.ConditionalSelect(cZero, Const(0), FPWithExponent(context, c, context.IMaximumS32(context.IAdd(context.ISubtract(ec, m), Const(127)), Const(57))));

            Operand r1 = context.FPFusedMultiplyAdd(a1, b1, c1);
            Operand u1 = FPPrecise(context.FPMultiply(a1, b1));
            Operand u2 = context.FPFusedMultiplyAdd(a1, b1, context.FPNegate(u1));
            Operand alpha1 = FPPrecise(context.FPAdd(c1, u2));
            Operand z = FPAddError(context, c1, u2, alpha1);
            Operand beta1 = FPPrecise(context.FPAdd(u1, alpha1));
            Operand beta2 = FPAddError(context, u1, alpha1, beta1);
            Operand gamma = FPPrecise(context.FPAdd(FPPrecise(context.FPSubtract(beta1, r1)), beta2));
            Operand err = FPPrecise(context.FPAdd(gamma, z));

            Operand negZero = null;

            if (mode == RoundMode.Rm)
            {
                // An exact zero sum is -0 unless the product and c are both +0; the product is +0 when a factor is zero and the signs agree
                Operand pNotPosZero = context.BitwiseOr(
                    context.BitwiseAnd(context.ICompareNotEqual(ea, Const(0)), context.ICompareNotEqual(eb, Const(0))),
                    context.ICompareLess(context.BitwiseExclusiveOr(a, b), Const(0)));
                negZero = context.BitwiseAnd(FPIsZero(context, r1), context.BitwiseOr(pNotPosZero, context.ICompareNotEqual(c, Const(0))));
            }

            return FPRoundDirected(emit, mode, r, err, FPAllFinite(emit, a, b, c), negZero);
        }

        private static Operand FPExponent(EmitterContext context, Operand v)
        {
            return context.BitwiseAnd(context.ShiftRightU32(v, Const(23)), Const(0xff));
        }

        // v with the biased exponent e (sign and significand kept)
        private static Operand FPWithExponent(EmitterContext context, Operand v, Operand e)
        {
            return context.BitwiseOr(context.BitwiseAnd(v, Const(unchecked((int)0x807fffff))), context.ShiftLeft(e, Const(23)));
        }

        // v's sign and significand, in [1, 2)
        private static Operand FPSignificand(OpEmitter emit, Operand v)
        {
            return emit.Emit(Instruction.BitwiseOr, emit.Emit(Instruction.BitwiseAnd, v, Const(unchecked((int)0x807fffff))), Const(0x3f800000));
        }

        private static Operand FPIsZero(EmitterContext context, Operand v)
        {
            return context.ICompareEqual(context.BitwiseAnd(v, Const(0x7fffffff)), Const(0));
        }

        // Directed arithmetic tests raw input/result bits, so its FTZ must preserve the sign
        // before the residual is computed and after the integer correction.
        public static Operand FPFlushSigned(EmitterContext context, Operand value, bool ftz) =>
            FPFlushSigned(new OpEmitter(context), value, ftz);

        private static Operand FPFlushSigned(OpEmitter emit, Operand value, bool ftz)
        {
            if (!ftz)
            {
                return value;
            }

            Operand abs = emit.Emit(Instruction.BitwiseAnd, value, Const(0x7fffffff));
            Operand sub = emit.Emit(Instruction.CompareLessU32, abs, Const(0x00800000));
            Operand sign = emit.Emit(Instruction.BitwiseAnd, value, Const(int.MinValue));
            return emit.Emit(Instruction.ConditionalSelect, sub, sign, value);
        }

        private static Operand FPAllFinite(OpEmitter emit, params Operand[] values)
        {
            Operand res = null;

            foreach (Operand v in values)
            {
                Operand finite = emit.Emit(Instruction.CompareNotEqual, emit.Emit(Instruction.BitwiseAnd, v, Const(0x7f800000)), Const(0x7f800000));
                res = res == null ? finite : emit.Emit(Instruction.BitwiseAnd, res, finite);
            }

            return res;
        }

        // r rounded to nearest, err the exact value minus r (only its sign counts; nothing is corrected when it is zero, Inf or NaN). A finite r moves one ULP toward zero (bits - 1)
        // or away from it (bits + 1). An Inf r from finite operands is an overflow, whose exact value lies toward zero: RZ gives the largest float of its sign, RM gives +max and -Inf,
        // RP +Inf and -max. negZero (RM only): the result is an exact zero that is -0
        private static Operand FPRoundDirected(OpEmitter emit, RoundMode mode, Operand r, Operand err, Operand allFinite, Operand negZero)
        {
            Operand rAbs = emit.Emit(Instruction.BitwiseAnd, r, Const(0x7fffffff));
            Operand errAbs = emit.Emit(Instruction.BitwiseAnd, err, Const(0x7fffffff));

            // r and err finite and not zero
            Operand ok = emit.Emit(Instruction.BitwiseAnd,
                emit.Emit(Instruction.CompareLessU32, emit.Emit(Instruction.Subtract, rAbs, Const(1)), Const(0x7f7fffff)),
                emit.Emit(Instruction.CompareLessU32, emit.Emit(Instruction.Subtract, errAbs, Const(1)), Const(0x7f7fffff)));

            Operand xor = emit.Emit(Instruction.BitwiseExclusiveOr, r, err);
            Operand differ = emit.Emit(Instruction.CompareLess, xor, Const(0));
            Operand overflow = emit.Emit(Instruction.BitwiseAnd, emit.Emit(Instruction.CompareEqual, rAbs, Const(0x7f800000)), allFinite);

            // The exact value lies toward zero from r, or away from zero
            Operand toZero = emit.Emit(Instruction.BitwiseOr, emit.Emit(Instruction.BitwiseAnd, ok, differ), overflow);
            Operand down = emit.Emit(Instruction.Subtract, r, Const(1));

            Operand res;
            if (mode == RoundMode.Rz)
            {
                res = emit.Emit(Instruction.ConditionalSelect, toZero, down, r);
            }
            else
            {
                Operand away = emit.Emit(Instruction.BitwiseAnd, ok, emit.Emit(Instruction.CompareGreaterOrEqual, xor, Const(0)));
                Operand neg = emit.Emit(Instruction.CompareLess, r, Const(0));
                Operand pos = emit.Emit(Instruction.CompareGreaterOrEqual, r, Const(0));
                Operand up = emit.Emit(Instruction.Add, r, Const(1));

                res = mode == RoundMode.Rm
                    ? emit.Emit(Instruction.ConditionalSelect, emit.Emit(Instruction.BitwiseAnd, neg, away), up,
                        emit.Emit(Instruction.ConditionalSelect, emit.Emit(Instruction.BitwiseAnd, pos, toZero), down, r))
                    : emit.Emit(Instruction.ConditionalSelect, emit.Emit(Instruction.BitwiseAnd, pos, away), up,
                        emit.Emit(Instruction.ConditionalSelect, emit.Emit(Instruction.BitwiseAnd, neg, toZero), down, r));
            }

            if (negZero != null)
            {
                res = emit.Emit(Instruction.ConditionalSelect,
                    emit.Emit(Instruction.BitwiseAnd, emit.Emit(Instruction.CompareEqual, r, Const(0)), negZero),
                    Const(int.MinValue), res);
            }

            return res;
        }

        public static long GetIntMin(IDstFmt type)
        {
            return type switch
            {
                IDstFmt.U16 => ushort.MinValue,
                IDstFmt.S16 => short.MinValue,
                IDstFmt.U32 => uint.MinValue,
                IDstFmt.S32 => int.MinValue,
                _ => throw new ArgumentException($"The type \"{type}\" is not a supported integer type."),
            };
        }

        public static long GetIntMax(IDstFmt type)
        {
            return type switch
            {
                IDstFmt.U16 => ushort.MaxValue,
                IDstFmt.S16 => short.MaxValue,
                IDstFmt.U32 => uint.MaxValue,
                IDstFmt.S32 => int.MaxValue,
                _ => throw new ArgumentException($"The type \"{type}\" is not a supported integer type."),
            };
        }

        public static long GetIntMin(ISrcDstFmt type)
        {
            return type switch
            {
                ISrcDstFmt.U8 => byte.MinValue,
                ISrcDstFmt.S8 => sbyte.MinValue,
                ISrcDstFmt.U16 => ushort.MinValue,
                ISrcDstFmt.S16 => short.MinValue,
                ISrcDstFmt.U32 => uint.MinValue,
                ISrcDstFmt.S32 => int.MinValue,
                _ => throw new ArgumentException($"The type \"{type}\" is not a supported integer type."),
            };
        }

        public static long GetIntMax(ISrcDstFmt type)
        {
            return type switch
            {
                ISrcDstFmt.U8 => byte.MaxValue,
                ISrcDstFmt.S8 => sbyte.MaxValue,
                ISrcDstFmt.U16 => ushort.MaxValue,
                ISrcDstFmt.S16 => short.MaxValue,
                ISrcDstFmt.U32 => uint.MaxValue,
                ISrcDstFmt.S32 => int.MaxValue,
                _ => throw new ArgumentException($"The type \"{type}\" is not a supported integer type."),
            };
        }

        public static Operand GetPredLogicalOp(EmitterContext context, BoolOp logicOp, Operand input, Operand pred)
        {
            return logicOp switch
            {
                BoolOp.And => context.BitwiseAnd(input, pred),
                BoolOp.Or => context.BitwiseOr(input, pred),
                BoolOp.Xor => context.BitwiseExclusiveOr(input, pred),
                _ => input,
            };
        }

        public static Operand Extend(EmitterContext context, Operand src, VectorSelect type)
        {
            return type switch
            {
                VectorSelect.U8B0 => ZeroExtendTo32(context, context.ShiftRightU32(src, Const(0)), 8),
                VectorSelect.U8B1 => ZeroExtendTo32(context, context.ShiftRightU32(src, Const(8)), 8),
                VectorSelect.U8B2 => ZeroExtendTo32(context, context.ShiftRightU32(src, Const(16)), 8),
                VectorSelect.U8B3 => ZeroExtendTo32(context, context.ShiftRightU32(src, Const(24)), 8),
                VectorSelect.U16H0 => ZeroExtendTo32(context, context.ShiftRightU32(src, Const(0)), 16),
                VectorSelect.U16H1 => ZeroExtendTo32(context, context.ShiftRightU32(src, Const(16)), 16),
                VectorSelect.S8B0 => SignExtendTo32(context, context.ShiftRightU32(src, Const(0)), 8),
                VectorSelect.S8B1 => SignExtendTo32(context, context.ShiftRightU32(src, Const(8)), 8),
                VectorSelect.S8B2 => SignExtendTo32(context, context.ShiftRightU32(src, Const(16)), 8),
                VectorSelect.S8B3 => SignExtendTo32(context, context.ShiftRightU32(src, Const(24)), 8),
                VectorSelect.S16H0 => SignExtendTo32(context, context.ShiftRightU32(src, Const(0)), 16),
                VectorSelect.S16H1 => SignExtendTo32(context, context.ShiftRightU32(src, Const(16)), 16),
                _ => src,
            };
        }

        public static void SetZnFlags(EmitterContext context, Operand dest, bool setCC, bool extended = false)
        {
            if (!setCC)
            {
                return;
            }

            if (extended)
            {
                // When the operation is extended, it means we are doing
                // the operation on a long word with any number of bits,
                // so we need to AND the zero flag from result with the
                // previous result when extended is specified, to ensure
                // we have ZF set only if all words are zero, and not just
                // the last one.
                Operand oldZF = GetZF();

                Operand res = context.BitwiseAnd(context.ICompareEqual(dest, Const(0)), oldZF);

                context.Copy(GetZF(), res);
            }
            else
            {
                context.Copy(GetZF(), context.ICompareEqual(dest, Const(0)));
            }

            context.Copy(GetNF(), context.ICompareLess(dest, Const(0)));
        }

        public static void SetFPZnFlags(EmitterContext context, Operand dest, bool setCC, Instruction fpType = Instruction.FP32)
        {
            if (setCC)
            {
                Operand zero = ConstF(0);

                if (fpType == Instruction.FP64)
                {
                    zero = context.FP32ConvertToFP64(zero);
                }

                context.Copy(GetZF(), context.FPCompareEqual(dest, zero, fpType));
                context.Copy(GetNF(), context.FPCompareLess(dest, zero, fpType));
            }
        }

        public static (Operand, Operand) NegateLong(EmitterContext context, Operand low, Operand high)
        {
            low = context.BitwiseNot(low);
            high = context.BitwiseNot(high);
            low = AddWithCarry(context, low, Const(1), out Operand carryOut);
            high = context.IAdd(high, carryOut);
            return (low, high);
        }

        public static Operand AddWithCarry(EmitterContext context, Operand lhs, Operand rhs, out Operand carryOut)
        {
            Operand result = context.IAdd(lhs, rhs);

            // C = Rd < Rn
            carryOut = context.INegate(context.ICompareLessUnsigned(result, lhs));

            return result;
        }
    }
}
