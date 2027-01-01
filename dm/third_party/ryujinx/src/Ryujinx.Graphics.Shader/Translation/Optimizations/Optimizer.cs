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
        public static void RunPass(ref TransformContext context, bool hasGlobalWrite, bool isMain = false)
        {
            NarrowDirectedFmulRz(context.Blocks, context.Stage);

            for (int blkIndex = 0; blkIndex < context.Blocks.Length; blkIndex++)
            {
                XmadOptimizer.RunPass(context.Blocks[blkIndex]);
            }

            RunOptimizationPasses(ref context.Blocks, context.ResourceManager);

            if (context.UsedFeatures.HasFlag(FeatureFlags.SampleMask))
            {
                SampleMask.RunPass(context.Blocks, context.GpuAccessor);
                RunOptimizationPasses(ref context.Blocks, context.ResourceManager);
            }

            // nxnative: a hull shader's stores into the stage's circular buffer become its outputs, once the header words are constants and the addresses are folded
            if (context.UsedFeatures.HasFlag(FeatureFlags.DirectCbe))
            {
                if (DirectCbeWrites.AnswerHeader(context.Blocks, context.Definitions))
                {
                    RunOptimizationPasses(ref context.Blocks, context.ResourceManager);
                }

                DirectCbeWrites.RunPass(context.Blocks, context.Definitions, context.GpuAccessor);
                RunOptimizationPasses(ref context.Blocks, context.ResourceManager);
            }

            // nxnative: NVN2 inline Ampere fragment shader interlock (SR_ORDERING_TICKET + c[0][0x650] counter buffer -> FSIBegin / raster_order_group)
            if (context.Ampere && context.Stage == ShaderStage.Fragment && context.UsedFeatures.HasFlag(FeatureFlags.OrderingTicket))
            {
                if (AmpereInterlock.RunPass(context.Blocks, isMain))
                {
                    RunOptimizationPasses(ref context.Blocks, context.ResourceManager);
                }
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
            RunOptimizationPasses(ref context.Blocks, context.ResourceManager);
        }

        private static void RunOptimizationPasses(ref BasicBlock[] blocks, ResourceManager resourceManager)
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
                        if (Simplification.RunPass(block, node, operation))
                        {
                            modified = true;
                        }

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

                if (OptimizeFloatPatterns(blocks))
                {
                    modified = true;
                }

                if (FoldConstantBranches(ref blocks))
                {
                    modified = true;
                }
            }
            while (modified);
        }

        private static bool IsFP32Comparison(Instruction inst)
        {
            return (inst & ~Instruction.Mask) == Instruction.FP32 &&
                   (inst & Instruction.Mask) is Instruction.CompareEqual or Instruction.CompareNotEqual
                       or Instruction.CompareLess or Instruction.CompareLessOrEqual
                       or Instruction.CompareGreater or Instruction.CompareGreaterOrEqual;
        }

        private static bool AllUsesAreFP32Comparison(Operand dest)
        {
            if (dest.UseOps.Count == 0)
            {
                return false;
            }

            foreach (INode use in dest.UseOps)
            {
                if (use is not Operation useOp || !IsFP32Comparison(useOp.Inst))
                {
                    return false;
                }
            }

            return true;
        }

        private static bool MatchesPair(Operand a, Operand b, Operand x, Operand y)
        {
            return (InstEmitAluHelper.IsSameFloatOperand(a, x) && InstEmitAluHelper.IsSameFloatOperand(b, y)) ||
                   (InstEmitAluHelper.IsSameFloatOperand(a, y) && InstEmitAluHelper.IsSameFloatOperand(b, x));
        }

        private static bool IsPosZeroConst(Operand v) =>
            InstEmitAluHelper.TryGetConstF32Bits(v, out int bits) && bits == 0;

        private static bool TrySimplifyMinMaxBothZero(Operation sel)
        {
            // Match InstEmitAluHelper.FPMinMax signed-zero tie-break:
            //   Form A (two non-zero-const operands):
            //     or = BitwiseOr(a, b); bothZero = ICompareEqual(ShiftLeft(or, 1), 0);
            //     sel = ConditionalSelect(bothZero, or, FPMinimum(a, b))
            //     or ConditionalSelect(bothZero, BitwiseAnd(a, b), FPMaximum(a, b))
            //   Form B (one operand is +0.0, so Simplification folded BitwiseOr(0, x) -> x and BitwiseAnd(0, x) -> 0):
            //     bothZero = ICompareEqual(ShiftLeft(x, 1), 0);
            //     sel = ConditionalSelect(bothZero, x, FPMinimum(x, +0.0) or FPMinimum(+0.0, x))
            //     or ConditionalSelect(bothZero, 0, FPMaximum(x, +0.0) or FPMaximum(+0.0, x))
            if (sel.GetSource(0).AsgOp is not Operation eq ||
                eq.Inst != Instruction.CompareEqual ||
                eq.GetSource(1).Type != OperandType.Constant || eq.GetSource(1).Value != 0 ||
                eq.GetSource(0).AsgOp is not Operation shl ||
                shl.Inst != Instruction.ShiftLeft ||
                shl.GetSource(1).Type != OperandType.Constant || shl.GetSource(1).Value != 1)
            {
                return false;
            }

            Operand trueVal = sel.GetSource(1);
            Operand falseVal = sel.GetSource(2);
            if (falseVal.AsgOp is not Operation mmOp)
            {
                return false;
            }

            Operand shlSrc = shl.GetSource(0);
            Operand a, b;
            bool matched = false;

            if (shlSrc.AsgOp is Operation orOp && orOp.Inst == Instruction.BitwiseOr)
            {
                a = orOp.GetSource(0);
                b = orOp.GetSource(1);
                if (mmOp.Inst == (Instruction.FP32 | Instruction.Minimum) &&
                    trueVal == orOp.Dest &&
                    MatchesPair(a, b, mmOp.GetSource(0), mmOp.GetSource(1)))
                {
                    matched = true;
                }
                else if (mmOp.Inst == (Instruction.FP32 | Instruction.Maximum) &&
                         trueVal.AsgOp is Operation andOp &&
                         andOp.Inst == Instruction.BitwiseAnd &&
                         MatchesPair(a, b, andOp.GetSource(0), andOp.GetSource(1)) &&
                         MatchesPair(a, b, mmOp.GetSource(0), mmOp.GetSource(1)))
                {
                    matched = true;
                }
            }
            else
            {
                // Form B: +0.0 simplified away BitwiseOr/BitwiseAnd.
                a = shlSrc;
                b = null;
                Operand m0 = mmOp.GetSource(0);
                Operand m1 = mmOp.GetSource(1);
                bool hasZero = (IsPosZeroConst(m0) && InstEmitAluHelper.IsSameFloatOperand(m1, a)) ||
                               (IsPosZeroConst(m1) && InstEmitAluHelper.IsSameFloatOperand(m0, a));
                if (hasZero)
                {
                    if (mmOp.Inst == (Instruction.FP32 | Instruction.Minimum) &&
                        InstEmitAluHelper.IsSameFloatOperand(trueVal, a))
                    {
                        matched = true;
                    }
                    else if (mmOp.Inst == (Instruction.FP32 | Instruction.Maximum) &&
                             IsPosZeroConst(trueVal))
                    {
                        matched = true;
                    }
                }
            }

            if (!matched)
            {
                return false;
            }

            if (b == null)
            {
                if (InstEmitAluHelper.IsNonZeroConstF32(a) || InstEmitAluHelper.CannotBeNegZeroF32(a))
                {
                    sel.TurnIntoCopy(falseVal);
                    return true;
                }
            }
            else if (InstEmitAluHelper.IsNonZeroConstF32(a) ||
                     InstEmitAluHelper.IsNonZeroConstF32(b) ||
                     (InstEmitAluHelper.CannotBeNegZeroF32(a) && InstEmitAluHelper.CannotBeNegZeroF32(b)))
            {
                sel.TurnIntoCopy(falseVal);
                return true;
            }

            return false;
        }

        private readonly struct FlushKey : IEquatable<FlushKey>
        {
            private readonly OperandType _type;
            private readonly int _value;
            private readonly Operand _ref;

            public FlushKey(Operand operand)
            {
                _type = operand.Type;
                if (operand.Type is OperandType.ConstantBuffer or OperandType.Constant)
                {
                    _value = operand.Value;
                    _ref = null;
                }
                else
                {
                    _value = 0;
                    _ref = operand;
                }
            }

            public bool Equals(FlushKey other) =>
                _type == other._type && _value == other._value && ReferenceEquals(_ref, other._ref);

            public override bool Equals(object obj) => obj is FlushKey other && Equals(other);

            public override int GetHashCode() => HashCode.Combine((int)_type, _value, _ref);
        }

        // nxnative: SSA float pattern cleanup after copy propagation & constant folding:
        // 1. Elide FlushDenormal(x) when x is provably non-subnormal (or compared against a normal non-zero constant).
        // 2. Deduplicate identical FlushDenormal(x) operations along dominating blocks (dominator-tree CSE).
        // 3. Elide FPMinMax signed-zero tie-break when either operand is a non-zero constant or neither can be -0.0.
        private static bool OptimizeFloatPatterns(BasicBlock[] blocks)
        {
            if (blocks.Length == 0)
            {
                return false;
            }

            bool modified = false;

            // Step 1: Elide provably non-subnormal FTZ flushes, post-folding normal-constant compare flushes, and unreachable FPMinMax bothZero guards.
            for (int blkIndex = 0; blkIndex < blocks.Length; blkIndex++)
            {
                BasicBlock block = blocks[blkIndex];
                for (LinkedListNode<INode> node = block.Operations.First; node != null; node = node.Next)
                {
                    if (node.Value is not Operation op || op.Inst != Instruction.ConditionalSelect || op.Dest == null)
                    {
                        continue;
                    }

                    if (InstEmitAluHelper.TryUnwrapFlushDenormal(op.Dest, out Operand inner))
                    {
                        if (AllUsesAreFP32Comparison(op.Dest))
                        {
                            if (InstEmitAluHelper.IsProvablyNonSubnormalF32(inner))
                            {
                                op.TurnIntoCopy(inner);
                                modified = true;
                                continue;
                            }

                            // If any individual FP32 comparison compares this flushed value against a normal non-zero constant, unwrap directly there.
                            INode[] uses = op.Dest.UseOps.ToArray();
                            foreach (INode useNode in uses)
                            {
                                if (useNode is Operation cmp && IsFP32Comparison(cmp.Inst) && cmp.SourcesCount == 2)
                                {
                                    Operand s0 = cmp.GetSource(0);
                                    Operand s1 = cmp.GetSource(1);
                                    if (s0 == op.Dest && InstEmitAluHelper.IsNormalNonZeroConstF32(s1))
                                    {
                                        cmp.SetSource(0, inner);
                                        modified = true;
                                    }
                                    else if (s1 == op.Dest && InstEmitAluHelper.IsNormalNonZeroConstF32(s0))
                                    {
                                        cmp.SetSource(1, inner);
                                        modified = true;
                                    }
                                }
                            }
                        }
                    }
                    else if (TrySimplifyMinMaxBothZero(op))
                    {
                        modified = true;
                    }
                }
            }

            // Step 2: Dominator-tree CSE for identical FlushDenormal(x) on the same SSA operand x.
            bool hasDom = blocks[0].ImmediateDominator != null;
            Dictionary<BasicBlock, List<BasicBlock>> domChildren = null;
            HashSet<BasicBlock> visited = null;
            if (hasDom)
            {
                domChildren = new Dictionary<BasicBlock, List<BasicBlock>>(blocks.Length);
                visited = new HashSet<BasicBlock>();
                for (int i = 0; i < blocks.Length; i++)
                {
                    BasicBlock b = blocks[i];
                    BasicBlock idom = b.ImmediateDominator;
                    if (idom != null && idom != b)
                    {
                        if (!domChildren.TryGetValue(idom, out List<BasicBlock> list))
                        {
                            list = [];
                            domChildren[idom] = list;
                        }
                        list.Add(b);
                    }
                }
            }

            Dictionary<FlushKey, Operand> activeFlushes = new();

            List<FlushKey> ProcessBlock(BasicBlock block)
            {
                List<FlushKey> added = null;

                for (LinkedListNode<INode> node = block.Operations.First; node != null; node = node.Next)
                {
                    if (node.Value is Operation op &&
                        op.Inst == Instruction.ConditionalSelect &&
                        op.Dest != null &&
                        InstEmitAluHelper.TryUnwrapFlushDenormal(op.Dest, out Operand inner))
                    {
                        FlushKey key = new(inner);
                        if (activeFlushes.TryGetValue(key, out Operand existing))
                        {
                            op.TurnIntoCopy(existing);
                            modified = true;
                        }
                        else
                        {
                            activeFlushes[key] = op.Dest;
                            added ??= [];
                            added.Add(key);
                        }
                    }
                }

                return added;
            }

            if (hasDom)
            {
                // Iterative dominator-tree DFS avoids call-stack overflow on deep shader CFGs.
                Stack<(BasicBlock Block, List<FlushKey> ExitAdded)> stack = new();

                void VisitSubtree(BasicBlock root)
                {
                    stack.Push((root, null));

                    while (stack.Count > 0)
                    {
                        var (block, exitAdded) = stack.Pop();

                        if (block == null)
                        {
                            for (int i = 0; i < exitAdded.Count; i++)
                            {
                                activeFlushes.Remove(exitAdded[i]);
                            }
                            continue;
                        }

                        if (!visited.Add(block))
                        {
                            continue;
                        }

                        List<FlushKey> added = ProcessBlock(block);

                        if (domChildren.TryGetValue(block, out List<BasicBlock> children) && children.Count > 0)
                        {
                            if (added != null)
                            {
                                stack.Push((null, added));
                            }

                            for (int i = children.Count - 1; i >= 0; i--)
                            {
                                stack.Push((children[i], null));
                            }
                        }
                        else if (added != null)
                        {
                            for (int i = 0; i < added.Count; i++)
                            {
                                activeFlushes.Remove(added[i]);
                            }
                        }
                    }
                }

                VisitSubtree(blocks[0]);
                // Any block not reached from entry via ImmediateDominator still gets local per-block CSE.
                for (int i = 1; i < blocks.Length; i++)
                {
                    if (!visited.Contains(blocks[i]))
                    {
                        activeFlushes.Clear();
                        VisitSubtree(blocks[i]);
                    }
                }
            }
            else
            {
                for (int i = 0; i < blocks.Length; i++)
                {
                    activeFlushes.Clear();
                    ProcessBlock(blocks[i]);
                }
            }

            return modified;
        }

        // nxnative: fold constant-condition branches (such as AGuardCull 0x80d setting Pd = false before @Pd EXIT)
        // into unconditional jumps or fallthroughs, prune unreachable blocks and dead phi entries, refresh dominators,
        // and turn trivial jumps to the immediately following block into fallthroughs.
        private static bool FoldConstantBranches(ref BasicBlock[] blocks)
        {
            if (blocks.Length == 0)
            {
                return false;
            }

            bool cfgChanged = false;

            for (int blkIndex = 0; blkIndex < blocks.Length; blkIndex++)
            {
                BasicBlock block = blocks[blkIndex];

                if (block.GetLastOp() is not Operation branchOp ||
                    branchOp.Inst is not (Instruction.BranchIfTrue or Instruction.BranchIfFalse) ||
                    branchOp.GetSource(0).Type != OperandType.Constant)
                {
                    continue;
                }

                bool condTrue = branchOp.GetSource(0).Value != 0;
                bool taken = (branchOp.Inst == Instruction.BranchIfTrue) == condTrue;

                if (!taken)
                {
                    RemoveNode(block, block.Operations.Last);
                    block.Branch = null;
                    cfgChanged = true;
                }
                else if (block.Branch != null)
                {
                    Operand targetLabel = branchOp.Dest;
                    RemoveNode(block, block.Operations.Last);
                    block.Operations.AddLast(new Operation(Instruction.Branch, targetLabel));
                    block.Next = null;
                    cfgChanged = true;
                }
            }

            if (!cfgChanged)
            {
                return false;
            }

            bool[] reachable = new bool[blocks.Length];
            Stack<BasicBlock> worklist = new();

            reachable[blocks[0].Index] = true;
            worklist.Push(blocks[0]);

            while (worklist.TryPop(out BasicBlock block))
            {
                if (block.Next != null && !reachable[block.Next.Index])
                {
                    reachable[block.Next.Index] = true;
                    worklist.Push(block.Next);
                }

                if (block.Branch != null && !reachable[block.Branch.Index])
                {
                    reachable[block.Branch.Index] = true;
                    worklist.Push(block.Branch);
                }
            }

            int liveCount = 0;

            for (int blkIndex = 0; blkIndex < blocks.Length; blkIndex++)
            {
                BasicBlock block = blocks[blkIndex];

                if (reachable[blkIndex])
                {
                    liveCount++;
                    continue;
                }

                for (LinkedListNode<INode> node = block.Operations.First; node != null; node = node.Next)
                {
                    INode value = node.Value;

                    for (int index = 0; index < value.SourcesCount; index++)
                    {
                        Operand src = value.GetSource(index);

                        if (src.Type == OperandType.LocalVariable)
                        {
                            src.UseOps.Remove(value);
                        }
                    }
                }

                block.Operations.Clear();
                block.Next = null;
                block.Branch = null;
            }

            // Prune dead PhiNode sources using pre-pruning ImmediateDominator links (every old dominator
            // of a still-reachable predecessor is guaranteed to still be reachable).
            HashSet<BasicBlock> livePhiBlocks = [];

            for (int blkIndex = 0; blkIndex < blocks.Length; blkIndex++)
            {
                if (!reachable[blkIndex])
                {
                    continue;
                }

                BasicBlock block = blocks[blkIndex];
                LinkedListNode<INode> node = block.Operations.First;

                while (node != null && node.Value is PhiNode phi)
                {
                    LinkedListNode<INode> nextNode = node.Next;

                    if (block.Predecessors.Count == 0)
                    {
                        Operand undef = OperandHelper.Undef();
                        INode[] uses = phi.Dest.UseOps.ToArray();

                        foreach (INode useNode in uses)
                        {
                            for (int index = 0; index < useNode.SourcesCount; index++)
                            {
                                if (useNode.GetSource(index) == phi.Dest)
                                {
                                    useNode.SetSource(index, undef);
                                }
                            }
                        }

                        RemoveNode(block, node);
                    }
                    else
                    {
                        livePhiBlocks.Clear();

                        foreach (BasicBlock pred in block.Predecessors)
                        {
                            for (BasicBlock dom = pred; dom != null; dom = dom.ImmediateDominator == dom ? null : dom.ImmediateDominator)
                            {
                                if (phi.ContainsBlock(dom))
                                {
                                    livePhiBlocks.Add(dom);
                                    break;
                                }
                            }
                        }

                        if (livePhiBlocks.Count > 0)
                        {
                            phi.RetainBlocks(livePhiBlocks);
                        }
                    }

                    node = nextNode;
                }
            }

            if (liveCount < blocks.Length)
            {
                BasicBlock[] compacted = new BasicBlock[liveCount];
                int dst = 0;

                for (int blkIndex = 0; blkIndex < blocks.Length; blkIndex++)
                {
                    if (reachable[blkIndex])
                    {
                        blocks[blkIndex].Index = dst;
                        compacted[dst++] = blocks[blkIndex];
                    }
                }

                blocks = compacted;
            }

            for (int blkIndex = 0; blkIndex < blocks.Length; blkIndex++)
            {
                blocks[blkIndex].ImmediateDominator = null;
            }

            Dominance.FindDominators(new ControlFlowGraph(blocks));

            for (int blkIndex = 0; blkIndex < blocks.Length - 1; blkIndex++)
            {
                BasicBlock block = blocks[blkIndex];

                if (block.Next == null &&
                    block.Branch == blocks[blkIndex + 1] &&
                    block.GetLastOp() is Operation { Inst: Instruction.Branch })
                {
                    block.Operations.RemoveLast();
                    block.Branch = null;
                    block.Next = blocks[blkIndex + 1];
                }
            }

            return true;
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
            //  v = y * (1.0 / gl_FragCoord.w)   (in either operand order)
            // Then we transform it into:
            //  v = x
            // This pattern is common on fragment shaders due to the way how perspective correction is done.

            if (operation.Inst != (Instruction.FP32 | Instruction.Multiply))
            {
                return;
            }

            Operand lhs = operation.GetSource(0);
            Operand rhs = operation.GetSource(1);

            if (TryMatchMultiplyByFragmentCoordW(lhs, rhs, out Operand attr) ||
                TryMatchMultiplyByFragmentCoordW(rhs, lhs, out attr))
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
        // for the IPA perspective divide, (attr * gl_FragCoord.w) * (1.0 / gl_FragCoord.w) in fragment shaders
        // (centre or exact EmitIpa pixel-offset form). All other live FMUL.RZ sites expand via InstEmitAluHelper's
        // shared directed .RZ rounding path, including the 1/(2pi) pre-multiply before MUFU.SIN/COS: games draw
        // the same geometry with several shaders and rely on bit-identical results (OoT's debris draws a depth
        // pre-pass and an EQUAL colour pass, and hashes float bits into per-vertex noise), so a site must round the
        // same way in every shader. Whether the trig narrowing matched depended on the SSA use list at this point,
        // which still holds dead copies that later passes remove, so the same instruction could round to nearest
        // in one shader and toward zero in another.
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

                    bool skipRz = stage == ShaderStage.Fragment && IsIpaPerspectiveDivide(lhs, rhs);

                    if (skipRz)
                    {
                        if ((flags & FmulRzFlags.Fmz) != 0)
                        {
                            InstEmitAluHelper.ExpandDeferredFmulFmz(node, op);
                        }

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
