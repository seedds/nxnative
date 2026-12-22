using Ryujinx.Graphics.Shader.Instructions;
using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using System;
using System.Collections.Generic;

using static Ryujinx.Graphics.Shader.Instructions.InstEmitAluHelper;
using static Ryujinx.Graphics.Shader.IntermediateRepresentation.OperandHelper;

namespace Ryujinx.Graphics.Shader.Translation.Optimizations
{
    static class Simplification
    {
        private const int AllOnes = ~0;

        public static bool RunPass(BasicBlock block, LinkedListNode<INode> node, Operation operation, bool fmnmxFtz = false, bool foldFmnmx = false)
        {
            switch (operation.Inst)
            {
                case Instruction.Add:
                    TryEliminateBinaryOpCommutative(operation, 0);
                    break;

                case Instruction.BitwiseAnd:
                    TryEliminateBitwiseAnd(operation);
                    break;

                case Instruction.BitwiseExclusiveOr:
                    if (!TryEliminateXorSwap(operation))
                    {
                        TryEliminateBinaryOpCommutative(operation, 0);
                    }

                    break;

                case Instruction.BitwiseNot:
                    TryEliminateDoubleBitwiseNot(operation);
                    break;

                case Instruction.BitwiseOr:
                    TryEliminateBitwiseOr(operation);
                    break;

                case Instruction.CompareNotEqual:
                    TryEliminateCompareNotEqual(operation);
                    break;

                case Instruction.FP32 | Instruction.CompareEqual:
                case Instruction.FP32 | Instruction.CompareLessOrEqual:
                case Instruction.FP32 | Instruction.CompareGreaterOrEqual:
                case Instruction.FP32 | Instruction.CompareNotEqual:
                case Instruction.FP32 | Instruction.CompareLess:
                case Instruction.FP32 | Instruction.CompareGreater:
                    bool strippedFtz = fmnmxFtz && TryStripRedundantFtzCompare(operation);
                    return TrySimplifySelfFloatCompare(block, node, operation) || strippedFtz;

                case Instruction.FP64 | Instruction.CompareEqual:
                case Instruction.FP64 | Instruction.CompareLessOrEqual:
                case Instruction.FP64 | Instruction.CompareGreaterOrEqual:
                case Instruction.FP64 | Instruction.CompareNotEqual:
                case Instruction.FP64 | Instruction.CompareLess:
                case Instruction.FP64 | Instruction.CompareGreater:
                    return TrySimplifySelfFloatCompare(block, node, operation);

                case Instruction.ConditionalSelect:
                    return TryEliminateConditionalSelect(operation, foldFmnmx);

                case Instruction.Divide:
                    TryEliminateBinaryOpY(operation, 1);
                    break;

                case Instruction.Multiply:
                    TryEliminateBinaryOpCommutative(operation, 1);
                    break;

                case Instruction.ShiftLeft:
                case Instruction.ShiftRightS32:
                case Instruction.ShiftRightU32:
                case Instruction.Subtract:
                    TryEliminateBinaryOpY(operation, 0);
                    break;
            }

            return false;
        }

        private static void TryEliminateBitwiseAnd(Operation operation)
        {
            // Try to recognize and optimize those 3 patterns (in order):
            //  x & 0xFFFFFFFF == x,          0xFFFFFFFF & y == y,
            //  x & 0x00000000 == 0x00000000, 0x00000000 & y == 0x00000000

            Operand x = operation.GetSource(0);
            Operand y = operation.GetSource(1);

            if (IsConstEqual(x, AllOnes))
            {
                operation.TurnIntoCopy(y);
            }
            else if (IsConstEqual(y, AllOnes))
            {
                operation.TurnIntoCopy(x);
            }
            else if (IsConstEqual(x, 0) || IsConstEqual(y, 0))
            {
                operation.TurnIntoCopy(Const(0));
            }
        }

        private static bool TryEliminateXorSwap(Operation xCopyOp)
        {
            // Try to recognize XOR swap pattern:
            //  x = x ^ y
            //  y = x ^ y
            //  x = x ^ y
            // Or, in SSA:
            //  x2 = x ^ y
            //  y2 = x2 ^ y
            //  x3 = x2 ^ y2
            // Transform it into something more sane:
            //  temp = y
            //  y = x
            //  x = temp

            // Note that because XOR is commutative, there are actually
            // multiple possible combinations of this pattern, for
            // simplicity this only catches one of them.

            Operand x = xCopyOp.GetSource(0);
            Operand y = xCopyOp.GetSource(1);

            if (x.AsgOp is not Operation tCopyOp || tCopyOp.Inst != Instruction.BitwiseExclusiveOr ||
                y.AsgOp is not Operation yCopyOp || yCopyOp.Inst != Instruction.BitwiseExclusiveOr)
            {
                return false;
            }

            if (tCopyOp == yCopyOp)
            {
                return false;
            }

            if (yCopyOp.GetSource(0) != x ||
                yCopyOp.GetSource(1) != tCopyOp.GetSource(1) ||
                x.UseOps.Count != 2)
            {
                return false;
            }

            x = tCopyOp.GetSource(0);
            y = tCopyOp.GetSource(1);

            tCopyOp.TurnIntoCopy(y); // Temp = Y
            yCopyOp.TurnIntoCopy(x); // Y = X
            xCopyOp.TurnIntoCopy(tCopyOp.Dest); // X = Temp

            return true;
        }

        private static void TryEliminateBitwiseOr(Operation operation)
        {
            // Try to recognize and optimize those 3 patterns (in order):
            //  x | 0x00000000 == x,          0x00000000 | y == y,
            //  x | 0xFFFFFFFF == 0xFFFFFFFF, 0xFFFFFFFF | y == 0xFFFFFFFF

            Operand x = operation.GetSource(0);
            Operand y = operation.GetSource(1);

            if (IsConstEqual(x, 0))
            {
                operation.TurnIntoCopy(y);
            }
            else if (IsConstEqual(y, 0))
            {
                operation.TurnIntoCopy(x);
            }
            else if (IsConstEqual(x, AllOnes) || IsConstEqual(y, AllOnes))
            {
                operation.TurnIntoCopy(Const(AllOnes));
            }
        }

        private static void TryEliminateBinaryOpY(Operation operation, int comparand)
        {
            Operand x = operation.GetSource(0);
            Operand y = operation.GetSource(1);

            if (IsConstEqual(y, comparand))
            {
                operation.TurnIntoCopy(x);
            }
        }

        private static void TryEliminateBinaryOpCommutative(Operation operation, int comparand)
        {
            Operand x = operation.GetSource(0);
            Operand y = operation.GetSource(1);

            if (IsConstEqual(x, comparand))
            {
                operation.TurnIntoCopy(y);
            }
            else if (IsConstEqual(y, comparand))
            {
                operation.TurnIntoCopy(x);
            }
        }

        private static void TryEliminateCompareNotEqual(Operation operation)
        {
            // Comparison instruction returns 0 if the result is false, and -1 if true.
            // Doing a not equal zero comparison on the result is redundant, so we can just copy the first result in this case.

            Operand lhs = operation.GetSource(0);
            Operand rhs = operation.GetSource(1);

            if (lhs.Type == OperandType.Constant)
            {
                (lhs, rhs) = (rhs, lhs);
            }

            if (rhs.Type != OperandType.Constant || rhs.Value != 0)
            {
                return;
            }

            if (lhs.AsgOp is not Operation compareOp || !compareOp.Inst.IsComparison())
            {
                return;
            }

            operation.TurnIntoCopy(lhs);
        }

        private static bool TryStripRedundantFtzCompare(Operation operation)
        {
            // Bit-exact for all 2^32 IEEE-754 FP32 bit patterns: every subnormal compares identically to 0.0f
            // against any normal non-zero constant or ±Inf (|c| >= FLT_MIN). Never strips against 0.0f or subnormals.
            Operand lhs = operation.GetSource(0);
            Operand rhs = operation.GetSource(1);
            bool changed = false;

            if (rhs.Type == OperandType.Constant && MathF.Abs(rhs.AsFloat()) >= 1.17549435e-38f &&
                TryUnwrapFlushDenormal(lhs, out Operand innerLhs))
            {
                operation.SetSource(0, innerLhs);
                changed = true;
            }

            if (lhs.Type == OperandType.Constant && MathF.Abs(lhs.AsFloat()) >= 1.17549435e-38f &&
                TryUnwrapFlushDenormal(rhs, out Operand innerRhs))
            {
                operation.SetSource(1, innerRhs);
                changed = true;
            }

            return changed;
        }

        private static bool TryEliminateConditionalSelect(Operation operation, bool foldFmnmx)
        {
            Operand cond = operation.GetSource(0);

            if (cond.Type == OperandType.Constant)
            {
                int srcIndex = cond.Value != 0 ? 1 : 2;
                operation.TurnIntoCopy(operation.GetSource(srcIndex));
                return true;
            }

            if (!foldFmnmx || operation.ForcePrecise || cond.AsgOp is not Operation cmpOp)
            {
                return false;
            }

            bool isEq = cmpOp.Inst == Instruction.CompareEqual;
            if (!isEq && cmpOp.Inst != Instruction.CompareNotEqual)
            {
                return false;
            }

            Operand shSrc = IsConstEqual(cmpOp.GetSource(1), 0) ? cmpOp.GetSource(0)
                : IsConstEqual(cmpOp.GetSource(0), 0) ? cmpOp.GetSource(1) : null;
            if (shSrc?.AsgOp is not Operation shOp || shOp.Inst != Instruction.ShiftLeft || !IsConstEqual(shOp.GetSource(1), 1))
            {
                return false;
            }

            Operand zeroArm = operation.GetSource(isEq ? 1 : 2);
            Operand mmArm = operation.GetSource(isEq ? 2 : 1);
            if (mmArm.AsgOp is not Operation mmOp || mmOp.ForcePrecise ||
                (mmOp.Inst != (Instruction.FP32 | Instruction.Minimum) && mmOp.Inst != (Instruction.FP32 | Instruction.Maximum)))
            {
                return false;
            }

            Operand a = mmOp.GetSource(0), b = mmOp.GetSource(1), baseOp = shOp.GetSource(0);
            bool isMin = mmOp.Inst == (Instruction.FP32 | Instruction.Minimum);
            bool match = IsBitwisePair(baseOp, Instruction.BitwiseOr, a, b) &&
                IsBitwisePair(zeroArm, isMin ? Instruction.BitwiseOr : Instruction.BitwiseAnd, a, b);

            if (!match && (IsConstEqual(a, 0) || IsConstEqual(b, 0)))
            {
                Operand x = IsConstEqual(a, 0) ? b : a;
                match = baseOp == x && (isMin
                    ? zeroArm == x || IsBitwisePair(zeroArm, Instruction.BitwiseOr, x, Const(unchecked((int)0x80000000)))
                    : IsConstEqual(zeroArm, 0) || IsBitwisePair(zeroArm, Instruction.BitwiseAnd, x, Const(unchecked((int)0x80000000))));
            }

            if (!match)
            {
                return false;
            }

            operation.TurnIntoCopy(mmArm);
            return true;
        }

        private static bool IsBitwisePair(Operand op, Instruction inst, Operand a, Operand b)
        {
            if (op.AsgOp is not Operation bin || bin.Inst != inst)
            {
                return false;
            }

            Operand x = bin.GetSource(0), y = bin.GetSource(1);
            return (Utils.IsSameOperand(x, a) && Utils.IsSameOperand(y, b)) ||
                   (Utils.IsSameOperand(x, b) && Utils.IsSameOperand(y, a));
        }

        private static void TryEliminateDoubleBitwiseNot(Operation operation)
        {
            Operand src = operation.GetSource(0);

            if (src.AsgOp is Operation inner && inner.Inst == Instruction.BitwiseNot)
            {
                operation.TurnIntoCopy(inner.GetSource(0));
            }
        }

        // nxnative: fold SSA float self-comparisons (e.g. after copy propagation of MOV R15, R14; FSETP.NEU R14, R15)
        // to !IsNan(x) / false so Metal -fmetal-math-mode=relaxed never emits fcmp nsz arcp afn ord/uno on a single value.
        private static bool TrySimplifySelfFloatCompare(BasicBlock block, LinkedListNode<INode> node, Operation operation)
        {
            Operand lhs = operation.GetSource(0);
            Operand rhs = operation.GetSource(1);

            if (!IsSameFloatOperand(lhs, rhs))
            {
                return false;
            }

            Instruction baseInst = operation.Inst & Instruction.Mask;

            if (baseInst is Instruction.CompareNotEqual or Instruction.CompareLess or Instruction.CompareGreater)
            {
                operation.TurnIntoCopy(Const(0));
                return true;
            }

            Instruction fpType = operation.Inst & ~Instruction.Mask;
            Operand value = UnwrapForIsNan(lhs);
            Operand isNan = Local();

            block.Operations.AddBefore(node, new Operation(fpType | Instruction.IsNan, isNan, value));
            operation.TurnInto(Instruction.BitwiseNot, isNan);
            return true;
        }

        private static bool IsConstEqual(Operand operand, int comparand)
        {
            if (operand.Type != OperandType.Constant)
            {
                return false;
            }

            return operand.Value == comparand;
        }
    }
}
