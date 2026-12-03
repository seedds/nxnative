using Ryujinx.Graphics.Shader.Instructions;
using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;

namespace Ryujinx.Graphics.Shader.Translation.Optimizations
{
    static class Optimizer
    {
        public static void RunPass(TransformContext context, bool hasGlobalWrite)
        {
            NarrowDirectedFmulRz(context.Blocks, context.Stage);

            for (int blkIndex = 0; blkIndex < context.Blocks.Length; blkIndex++)
            {
                XmadOptimizer.RunPass(context.Blocks[blkIndex]);
            }

            RunOptimizationPasses(context.Blocks, context.ResourceManager);

            if (context.UsedFeatures.HasFlag(FeatureFlags.SampleMask))
            {
                SampleMask.RunPass(context.Blocks, context.GpuAccessor);
                RunOptimizationPasses(context.Blocks, context.ResourceManager);
            }

            // nxnative: a hull shader's stores into the stage's circular buffer become its outputs, once the header words are constants and the addresses are folded
            if (context.UsedFeatures.HasFlag(FeatureFlags.DirectCbe))
            {
                if (DirectCbeWrites.AnswerHeader(context.Blocks, context.Definitions))
                {
                    RunOptimizationPasses(context.Blocks, context.ResourceManager);
                }

                DirectCbeWrites.RunPass(context.Blocks, context.Definitions, context.GpuAccessor);
                RunOptimizationPasses(context.Blocks, context.ResourceManager);
            }

            // TODO: Some of those are not optimizations and shouldn't be here.

            if (context.UsedFeatures.HasFlag(FeatureFlags.LocalMemory))
            {
                BindlessLocalMemory.RunPass(context.Blocks);
            }

            GlobalToStorage.RunPass(context.Hfm, context.Blocks, context.ResourceManager, context.GpuAccessor, context.TargetLanguage, context.Ampere, hasGlobalWrite);

            bool hostSupportsShaderFloat64 = context.GpuAccessor.QueryHostSupportsShaderFloat64();

            // Those passes are looking for specific patterns and only needs to run once.
            for (int blkIndex = 0; blkIndex < context.Blocks.Length; blkIndex++)
            {
                if (context.TargetApi == TargetApi.OpenGL)
                {
                    BindlessToArray.RunPassOgl(context.Blocks[blkIndex], context.ResourceManager);
                }
                else
                {
                    BindlessToArray.RunPass(context.Blocks[blkIndex], context.ResourceManager, context.GpuAccessor);
                }

                BindlessElimination.RunPass(context.Blocks[blkIndex], context.ResourceManager, context.GpuAccessor, deferSeveral: true);

                // FragmentCoord only exists on fragment shaders, so we don't need to check other stages.
                if (context.Stage == ShaderStage.Fragment)
                {
                    EliminateMultiplyByFragmentCoordW(context.Blocks[blkIndex]);
                }

                // If the host does not support double operations, we need to turn them into float operations.
                if (!hostSupportsShaderFloat64)
                {
                    DoubleToFloat.RunPass(context.Hfm, context.Blocks[blkIndex]);
                }
            }

            // nxnative: the reads whose handle merges several c[2] handles, once every other read has registered its texture (BindlessElimination.TryTableHandle)
            for (int blkIndex = 0; blkIndex < context.Blocks.Length; blkIndex++)
            {
                BindlessElimination.RunPass(context.Blocks[blkIndex], context.ResourceManager, context.GpuAccessor);
            }

            // Run optimizations one last time to remove any code that is now optimizable after above passes.
            RunOptimizationPasses(context.Blocks, context.ResourceManager);
        }

        private static void RunOptimizationPasses(BasicBlock[] blocks, ResourceManager resourceManager)
        {
            bool modified;

            do
            {
                modified = false;

                for (int blkIndex = 0; blkIndex < blocks.Length; blkIndex++)
                {
                    BasicBlock block = blocks[blkIndex];

                    LinkedListNode<INode> node = block.Operations.First;

                    while (node != null)
                    {
                        LinkedListNode<INode> nextNode = node.Next;

                        bool isUnused = IsUnused(node.Value);

                        if (node.Value is not Operation operation || isUnused)
                        {
                            if (node.Value is PhiNode phi && !isUnused)
                            {
                                isUnused = PropagatePhi(phi);
                            }

                            if (isUnused)
                            {
                                RemoveNode(block, node);

                                modified = true;
                            }

                            node = nextNode;

                            continue;
                        }

                        ConstantFolding.RunPass(resourceManager, operation);
                        Simplification.RunPass(operation);

                        if (DestIsLocalVar(operation))
                        {
                            if (operation.Inst == Instruction.Copy)
                            {
                                PropagateCopy(operation);

                                RemoveNode(block, node);

                                modified = true;
                            }
                            else if ((operation.Inst == Instruction.PackHalf2x16 && PropagatePack(operation)) ||
                                     (operation.Inst == Instruction.ShuffleXor && MatchDdxOrDdy(operation)))
                            {
                                if (DestHasNoUses(operation))
                                {
                                    RemoveNode(block, node);
                                }

                                modified = true;
                            }
                        }

                        node = nextNode;
                    }

                    if (BranchElimination.RunPass(block))
                    {
                        RemoveNode(block, block.Operations.Last);

                        modified = true;
                    }
                }
            }
            while (modified);
        }

        private static void PropagateCopy(Operation copyOp)
        {
            // Propagate copy source operand to all uses of
            // the destination operand.

            Operand dest = copyOp.Dest;
            Operand src = copyOp.GetSource(0);

            INode[] uses = dest.UseOps.ToArray();

            foreach (INode useNode in uses)
            {
                for (int index = 0; index < useNode.SourcesCount; index++)
                {
                    if (useNode.GetSource(index) == dest)
                    {
                        useNode.SetSource(index, src);
                    }
                }
            }
        }

        private static bool PropagatePhi(PhiNode phi)
        {
            // If all phi sources are the same, we can propagate it and remove the phi.

            if (!Utils.AreAllSourcesTheSameOperand(phi))
            {
                return false;
            }

            // All sources are equal, we can propagate the value.

            Operand firstSrc = phi.GetSource(0);
            Operand dest = phi.Dest;

            INode[] uses = dest.UseOps.ToArray();

            foreach (INode useNode in uses)
            {
                for (int index = 0; index < useNode.SourcesCount; index++)
                {
                    if (useNode.GetSource(index) == dest)
                    {
                        useNode.SetSource(index, firstSrc);
                    }
                }
            }

            return true;
        }

        private static bool PropagatePack(Operation packOp)
        {
            // Propagate pack source operands to uses by unpack
            // instruction. The source depends on the unpack instruction.
            bool modified = false;

            Operand dest = packOp.Dest;
            Operand src0 = packOp.GetSource(0);
            Operand src1 = packOp.GetSource(1);

            INode[] uses = dest.UseOps.ToArray();

            foreach (INode useNode in uses)
            {
                if (useNode is not Operation operation || operation.Inst != Instruction.UnpackHalf2x16)
                {
                    continue;
                }

                if (operation.GetSource(0) == dest)
                {
                    operation.TurnIntoCopy(operation.Index == 1 ? src1 : src0);

                    modified = true;
                }
            }

            return modified;
        }

        public static bool MatchDdxOrDdy(Operation operation)
        {
            // It's assumed that "operation.Inst" is ShuffleXor,
            // that should be checked before calling this method.
            Debug.Assert(operation.Inst == Instruction.ShuffleXor);

            bool modified = false;

            Operand src2 = operation.GetSource(1);
            Operand src3 = operation.GetSource(2);

            if (src2.Type != OperandType.Constant || (src2.Value != 1 && src2.Value != 2))
            {
                return false;
            }

            if (src3.Type != OperandType.Constant || src3.Value != 0x1c03)
            {
                return false;
            }

            bool isDdy = src2.Value == 2;
            bool isDdx = !isDdy;

            // We can replace any use by a FSWZADD with DDX/DDY, when
            // the following conditions are true:
            // - The mask should be 0b10100101 for DDY, or 0b10011001 for DDX.
            // - The first source operand must be the shuffle output.
            // - The second source operand must be the shuffle first source operand.
            INode[] uses = operation.Dest.UseOps.ToArray();

            foreach (INode use in uses)
            {
                if (use is not Operation test)
                {
                    continue;
                }

                if (use is not Operation useOp || useOp.Inst != Instruction.SwizzleAdd)
                {
                    continue;
                }

                Operand fswzaddSrc1 = useOp.GetSource(0);
                Operand fswzaddSrc2 = useOp.GetSource(1);
                Operand fswzaddSrc3 = useOp.GetSource(2);

                if (fswzaddSrc1 != operation.Dest)
                {
                    continue;
                }

                if (fswzaddSrc2 != operation.GetSource(0))
                {
                    continue;
                }

                if (fswzaddSrc3.Type != OperandType.Constant)
                {
                    continue;
                }

                int mask = fswzaddSrc3.Value;

                if ((isDdx && mask != 0b10011001) ||
                    (isDdy && mask != 0b10100101))
                {
                    continue;
                }

                useOp.TurnInto(isDdx ? Instruction.Ddx : Instruction.Ddy, fswzaddSrc2);

                modified = true;
            }

            return modified;
        }

        private static void EliminateMultiplyByFragmentCoordW(BasicBlock block)
        {
            foreach (INode node in block.Operations)
            {
                if (node is Operation operation)
                {
                    EliminateMultiplyByFragmentCoordW(operation);
                }
            }
        }

        private static void EliminateMultiplyByFragmentCoordW(Operation operation)
        {
            // We're looking for the pattern:
            //  y = x * gl_FragCoord.w
            //  v = y * (1.0 / gl_FragCoord.w)
            // Then we transform it into:
            //  v = x
            // This pattern is common on fragment shaders due to the way how perspective correction is done.
            // nxnative: only in this operand order, as upstream Ryujinx: the reciprocal-first form was never rewritten, in any game (#3524: matching it too, in
            // e381c5b6, turned Foliage.Product.110's IPA divides into bare input loads, and its foliage drew flat on G16, #3524). A precise multiply (a narrowed
            // FMUL.RZ, InstEmitAluHelper.ExpandDeferredFmulRn) is computed as written.

            if (operation.Inst != (Instruction.FP32 | Instruction.Multiply) || operation.ForcePrecise)
            {
                return;
            }

            Operand lhs = operation.GetSource(0);
            Operand rhs = operation.GetSource(1);

            if (TryMatchMultiplyByFragmentCoordW(lhs, rhs, out Operand attr))
            {
                operation.TurnIntoCopy(attr);
            }
        }

        private static bool TryMatchMultiplyByFragmentCoordW(Operand attrMul, Operand rcp, out Operand attr)
        {
            attr = null;

            if (attrMul.AsgOp is not Operation attrMulOp || attrMulOp.Inst != (Instruction.FP32 | Instruction.Multiply))
            {
                return false;
            }

            Operand attrMulLhs = attrMulOp.GetSource(0);
            Operand attrMulRhs = attrMulOp.GetSource(1);

            if (!Utils.IsInputLoad(attrMulLhs.AsgOp) || !Utils.IsInputLoad(attrMulRhs.AsgOp, IoVariable.FragmentCoord, 3))
            {
                return false;
            }

            if (rcp.AsgOp is not Operation reciprocalOp || reciprocalOp.Inst != (Instruction.FP32 | Instruction.Divide))
            {
                return false;
            }

            Operand reciprocalLhs = reciprocalOp.GetSource(0);
            Operand reciprocalRhs = reciprocalOp.GetSource(1);

            if (reciprocalLhs.Type != OperandType.Constant || reciprocalLhs.AsFloat() != 1.0f ||
                !Utils.IsInputLoad(reciprocalRhs.AsgOp, IoVariable.FragmentCoord, 3))
            {
                return false;
            }

            attr = attrMulLhs;
            return true;
        }

        // Resolve deferred unscaled f32 FMUL.RZ ops in SSA: skip software .RZ emulation (keeping hardware .RN)
        // for two compiler-boilerplate idioms:
        //  1. IPA perspective divide: (attr * gl_FragCoord.w) * (1.0 / gl_FragCoord.w) in fragment shaders
        //     (centre or exact EmitIpa pixel-offset form).
        //  2. MUFU.SIN/COS 1/(2pi) pre-multiply: FMUL.RZ by ±0x3e22f983 whose result feeds only trig ops.
        // All other live FMUL.RZ sites expand via InstEmitAluHelper's shared directed .RZ rounding path.
        private static void NarrowDirectedFmulRz(BasicBlock[] blocks, ShaderStage stage)
        {
            for (int blkIndex = 0; blkIndex < blocks.Length; blkIndex++)
            {
                BasicBlock block = blocks[blkIndex];

                for (LinkedListNode<INode> node = block.Operations.First; node != null; node = node.Next)
                {
                    if (node.Value is not Operation op || op.FmulRzFlags == FmulRzFlags.None)
                    {
                        continue;
                    }

                    FmulRzFlags flags = op.FmulRzFlags;
                    op.FmulRzFlags = FmulRzFlags.None;

                    if (op.Dest == null || op.Dest.UseOps.Count == 0)
                    {
                        continue;
                    }

                    Operand lhs = op.GetSource(0);
                    Operand rhs = op.GetSource(1);

                    bool skipRz = (stage == ShaderStage.Fragment && IsIpaPerspectiveDivide(lhs, rhs)) ||
                                  IsTrigRecipTwoPiPreMul(op, lhs, rhs);

                    if (skipRz)
                    {
                        InstEmitAluHelper.ExpandDeferredFmulRn(node, op, (flags & FmulRzFlags.Ftz) != 0, (flags & FmulRzFlags.Fmz) != 0);
                        continue;
                    }

                    InstEmitAluHelper.ExpandDeferredFmulRz(node, op, (flags & FmulRzFlags.Ftz) != 0, (flags & FmulRzFlags.Fmz) != 0);
                }
            }
        }

        private static Operand UnwrapCopy(Operand op)
        {
            for (int depth = 0; depth < 16 && op is { Type: OperandType.LocalVariable, AsgOp: Operation asg } && asg.Inst == Instruction.Copy; depth++)
            {
                op = asg.GetSource(0);
            }

            return op;
        }

        // Unwrap at most the single Negate/Absolute source modifier emitted by AFmul / EmitFmul.
        private static Operand UnwrapAbsNeg(Operand op)
        {
            op = UnwrapCopy(op);
            if (op.AsgOp is Operation negOp && negOp.Inst == (Instruction.FP32 | Instruction.Negate))
            {
                op = UnwrapCopy(negOp.GetSource(0));
            }

            if (op.AsgOp is Operation absOp && absOp.Inst == (Instruction.FP32 | Instruction.Absolute))
            {
                op = UnwrapCopy(absOp.GetSource(0));
            }

            return op;
        }

        // Match only the exact pixel-offset IPA expansion emitted by InstEmitAttribute.EmitIpa:
        //   base + (ddx(base) * ox + ddy(base) * oy)
        private static bool TryUnwrapIpaOffset(Operand op, out Operand baseVal)
        {
            baseVal = UnwrapCopy(op);
            if (baseVal.AsgOp is not Operation addOp || addOp.Inst != (Instruction.FP32 | Instruction.Add))
            {
                return false;
            }

            Operand center = UnwrapCopy(addOp.GetSource(0));
            Operand delta = UnwrapCopy(addOp.GetSource(1));
            if (delta.AsgOp is not Operation deltaOp || deltaOp.Inst != (Instruction.FP32 | Instruction.Add))
            {
                return false;
            }

            if (IsDerivativeProduct(deltaOp.GetSource(0), Instruction.Ddx, center) &&
                IsDerivativeProduct(deltaOp.GetSource(1), Instruction.Ddy, center))
            {
                baseVal = center;
                return true;
            }

            return false;
        }

        private static bool IsDerivativeProduct(Operand op, Instruction derivInst, Operand target)
        {
            op = UnwrapCopy(op);
            if (op.AsgOp is not Operation mulOp || mulOp.Inst != (Instruction.FP32 | Instruction.Multiply))
            {
                return false;
            }

            Operand deriv = UnwrapCopy(mulOp.GetSource(0));
            return deriv.AsgOp is Operation derivOp &&
                   derivOp.Inst == derivInst &&
                   UnwrapCopy(derivOp.GetSource(0)) == target;
        }

        private static bool IsFragCoordW(Operand op, out bool isOffset)
        {
            isOffset = TryUnwrapIpaOffset(op, out Operand center);
            return Utils.IsInputLoad(center.AsgOp, IoVariable.FragmentCoord, 3);
        }

        private static bool IsRcpFragCoordW(Operand op, out bool isOffset)
        {
            op = UnwrapAbsNeg(op);
            isOffset = false;
            if (op.AsgOp is not Operation divOp || divOp.Inst != (Instruction.FP32 | Instruction.Divide))
            {
                return false;
            }

            Operand num = UnwrapCopy(divOp.GetSource(0));
            return num.Type == OperandType.Constant && num.AsFloat() == 1.0f && IsFragCoordW(divOp.GetSource(1), out isOffset);
        }

        private static bool IsIpaPerspectiveValue(Operand op, out bool isOffset)
        {
            op = UnwrapAbsNeg(op);
            isOffset = TryUnwrapIpaOffset(op, out Operand center);
            if (center.AsgOp is not Operation mulOp || mulOp.Inst != (Instruction.FP32 | Instruction.Multiply))
            {
                return false;
            }

            Operand a = UnwrapCopy(mulOp.GetSource(0));
            Operand b = UnwrapCopy(mulOp.GetSource(1));
            return (Utils.IsInputLoad(a.AsgOp) && Utils.IsInputLoad(b.AsgOp, IoVariable.FragmentCoord, 3)) ||
                   (Utils.IsInputLoad(b.AsgOp) && Utils.IsInputLoad(a.AsgOp, IoVariable.FragmentCoord, 3));
        }

        private static bool IsIpaPerspectiveDivide(Operand lhs, Operand rhs)
        {
            return (IsIpaPerspectiveValue(lhs, out bool attrOffset) && IsRcpFragCoordW(rhs, out bool wOffset) && attrOffset == wOffset) ||
                   (IsIpaPerspectiveValue(rhs, out attrOffset) && IsRcpFragCoordW(lhs, out wOffset) && attrOffset == wOffset);
        }

        private static bool IsRecipTwoPiConst(Operand op)
        {
            return InstEmitAluHelper.TryGetConstF32Bits(op, out int bits) && (bits & 0x7fffffff) == 0x3e22f983;
        }

        private static bool IsTrigRecipTwoPiPreMul(Operation op, Operand lhs, Operand rhs)
        {
            if (!IsRecipTwoPiConst(lhs) && !IsRecipTwoPiConst(rhs))
            {
                return false;
            }

            return FeedsOnlyTrig(op.Dest, 0);
        }

        private static bool FeedsOnlyTrig(Operand val, int depth)
        {
            if (depth > 8 || val.Type != OperandType.LocalVariable || val.UseOps.Count == 0)
            {
                return false;
            }

            foreach (INode use in val.UseOps)
            {
                if (use is not Operation useOp)
                {
                    return false;
                }

                if (useOp.Inst == (Instruction.FP32 | Instruction.Sine) ||
                    useOp.Inst == (Instruction.FP32 | Instruction.Cosine))
                {
                    continue;
                }

                if (useOp.Inst == Instruction.Copy ||
                    useOp.Inst == (Instruction.FP32 | Instruction.Negate) ||
                    useOp.Inst == (Instruction.FP32 | Instruction.Absolute))
                {
                    if (useOp.Dest == null || !FeedsOnlyTrig(useOp.Dest, depth + 1))
                    {
                        return false;
                    }

                    continue;
                }

                if (IsTurnsToRadiansTrigUse(val, useOp))
                {
                    continue;
                }

                return false;
            }

            return true;
        }

        // Ampere AMufu lowers MUFU.SIN/COS(turns) via ATurnsToRadians:
        //   rnd = rint(turns); frac = turns - rnd; rad = frac * (2*pi); sin/cos(rad)
        private static bool IsTurnsToRadiansTrigUse(Operand turns, Operation useOp)
        {
            if (useOp.Inst == (Instruction.FP32 | Instruction.Round))
            {
                if (useOp.Dest == null || useOp.Dest.UseOps.Count == 0)
                {
                    return false;
                }

                foreach (INode rndUse in useOp.Dest.UseOps)
                {
                    if (rndUse is not Operation subOp ||
                        subOp.Inst != (Instruction.FP32 | Instruction.Subtract) ||
                        subOp.GetSource(0) != turns ||
                        subOp.GetSource(1) != useOp.Dest ||
                        !FeedsOnlyTwoPiTrig(subOp.Dest))
                    {
                        return false;
                    }
                }

                return true;
            }

            return useOp.Inst == (Instruction.FP32 | Instruction.Subtract) &&
                   useOp.GetSource(0) == turns &&
                   useOp.GetSource(1).AsgOp is Operation rndOp &&
                   rndOp.Inst == (Instruction.FP32 | Instruction.Round) &&
                   rndOp.GetSource(0) == turns &&
                   FeedsOnlyTwoPiTrig(useOp.Dest);
        }

        private static bool FeedsOnlyTwoPiTrig(Operand fracTurns)
        {
            if (fracTurns == null || fracTurns.Type != OperandType.LocalVariable || fracTurns.UseOps.Count == 0)
            {
                return false;
            }

            int twoPiBits = BitConverter.SingleToInt32Bits(2f * MathF.PI);
            foreach (INode use in fracTurns.UseOps)
            {
                if (use is not Operation mulOp ||
                    mulOp.Inst != (Instruction.FP32 | Instruction.Multiply) ||
                    mulOp.Dest == null ||
                    mulOp.Dest.UseOps.Count == 0)
                {
                    return false;
                }

                Operand other = mulOp.GetSource(0) == fracTurns ? mulOp.GetSource(1) : mulOp.GetSource(0);
                if (!InstEmitAluHelper.TryGetConstF32Bits(other, out int bits) || bits != twoPiBits)
                {
                    return false;
                }

                foreach (INode trigUse in mulOp.Dest.UseOps)
                {
                    if (trigUse is not Operation trigOp ||
                        (trigOp.Inst != (Instruction.FP32 | Instruction.Sine) &&
                         trigOp.Inst != (Instruction.FP32 | Instruction.Cosine)))
                    {
                        return false;
                    }
                }
            }

            return true;
        }

        public static void RemoveNode(BasicBlock block, LinkedListNode<INode> llNode)
        {
            // Remove a node from the nodes list, and also remove itself
            // from all the use lists on the operands that this node uses.
            block.Operations.Remove(llNode);

            Queue<INode> nodes = new();

            nodes.Enqueue(llNode.Value);

            while (nodes.TryDequeue(out INode node))
            {
                for (int index = 0; index < node.SourcesCount; index++)
                {
                    Operand src = node.GetSource(index);

                    if (src.Type != OperandType.LocalVariable)
                    {
                        continue;
                    }

                    if (src.UseOps.Remove(node) && src.UseOps.Count == 0)
                    {
                        Debug.Assert(src.AsgOp != null);

                        // nxnative (from MacNativeGames' translator patch 0002, after Ryujinx_Optime 01a1e37f): follow only into a producer that will be removed
                        // itself. One with side effects (an atomic, a call) stays in the block when its result is unused, so its sources are still live; dropping
                        // their uses here let the next dead-code pass delete the chain that feeds it, and the atomic then read undefined values.
                        // The same holds for a producer with another destination still in use: an image read whose .x is dead but whose .y is not stays, and following it
                        // lost its coordinate (Ocarina of Time's wind solver read a garbage y, and its velocity field oscillated, which made the grass flicker at 10 Hz).
                        if (!HasSideEffects(src.AsgOp) && DestHasNoUses(src.AsgOp))
                        {
                            nodes.Enqueue(src.AsgOp);
                        }
                    }
                }
            }
        }

        private static bool IsUnused(INode node)
        {
            return !HasSideEffects(node) && DestIsLocalVar(node) && DestHasNoUses(node);
        }

        private static bool HasSideEffects(INode node)
        {
            if (node is Operation operation)
            {
                switch (operation.Inst & Instruction.Mask)
                {
                    case Instruction.AtomicAdd:
                    case Instruction.AtomicAnd:
                    case Instruction.AtomicCompareAndSwap:
                    case Instruction.AtomicMaxS32:
                    case Instruction.AtomicMaxU32:
                    case Instruction.AtomicMinS32:
                    case Instruction.AtomicMinU32:
                    case Instruction.AtomicOr:
                    case Instruction.AtomicSwap:
                    case Instruction.AtomicXor:
                    case Instruction.Call:
                    case Instruction.ImageAtomic:
                        return true;
                }
            }

            return false;
        }

        private static bool DestIsLocalVar(INode node)
        {
            if (node.DestsCount == 0)
            {
                return false;
            }

            for (int index = 0; index < node.DestsCount; index++)
            {
                Operand dest = node.GetDest(index);

                if (dest != null && dest.Type != OperandType.LocalVariable)
                {
                    return false;
                }
            }

            return true;
        }

        private static bool DestHasNoUses(INode node)
        {
            for (int index = 0; index < node.DestsCount; index++)
            {
                Operand dest = node.GetDest(index);

                if (dest != null && dest.UseOps.Count != 0)
                {
                    return false;
                }
            }

            return true;
        }
    }
}
