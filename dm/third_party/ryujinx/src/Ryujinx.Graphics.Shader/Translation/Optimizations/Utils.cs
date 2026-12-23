using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using System.Collections.Generic;

namespace Ryujinx.Graphics.Shader.Translation.Optimizations
{
    static class Utils
    {
        public static bool IsInputLoad(INode node)
        {
            return (node is Operation operation) &&
                   operation.Inst == Instruction.Load &&
                   operation.StorageKind == StorageKind.Input;
        }

        public static bool IsInputLoad(INode node, IoVariable ioVariable, int elemIndex)
        {
            if (node is not Operation operation ||
                operation.Inst != Instruction.Load ||
                operation.StorageKind != StorageKind.Input ||
                operation.SourcesCount != 2)
            {
                return false;
            }

            Operand ioVariableSrc = operation.GetSource(0);

            if (ioVariableSrc.Type != OperandType.Constant || (IoVariable)ioVariableSrc.Value != ioVariable)
            {
                return false;
            }

            Operand elemIndexSrc = operation.GetSource(1);

            return elemIndexSrc.Type == OperandType.Constant && elemIndexSrc.Value == elemIndex;
        }

        public static bool IsSameOperand(Operand x, Operand y)
        {
            if (x.Type != y.Type || x.Value != y.Value)
            {
                return false;
            }

            // TODO: Handle Load operations with the same storage and the same constant parameters.
            return x == y || x.Type == OperandType.Constant || x.Type == OperandType.ConstantBuffer;
        }

        private static bool AreAllSourcesEqual(Operation node, Operation otherNode)
        {
            if (node.SourcesCount != otherNode.SourcesCount)
            {
                return false;
            }

            for (int index = 0; index < node.SourcesCount; index++)
            {
                if (!IsSameOperand(node.GetSource(index), otherNode.GetSource(index)))
                {
                    return false;
                }
            }

            return true;
        }

        public static bool AreAllSourcesTheSameOperand(INode node)
        {
            Operand firstSrc = node.GetSource(0);

            for (int index = 1; index < node.SourcesCount; index++)
            {
                if (!IsSameOperand(firstSrc, node.GetSource(index)))
                {
                    return false;
                }
            }

            return true;
        }

        // nxnative: extract the canonical guard (branch block, condition, expected truth value) for a single-predecessor block
        // entered via a conditional branch, handling both taken (Branch) and fallthrough (Next) edges and unwrapping Copy/LogicalNot.
        private static bool TryGetBlockCondition(BasicBlock block, out BasicBlock branchBlock, out Operand condition, out bool expectedTrue)
        {
            branchBlock = null;
            condition = null;
            expectedTrue = false;

            if (block == null || block.Predecessors.Count != 1)
            {
                return false;
            }

            BasicBlock sourceBlock = block.Predecessors[0];
            if (sourceBlock.Next == sourceBlock.Branch ||
                sourceBlock.GetLastOp() is not Operation lastOp ||
                !IsConditionalBranch(lastOp.Inst))
            {
                return false;
            }

            bool isBranchEdge = sourceBlock.Branch == block;
            if (!isBranchEdge && sourceBlock.Next != block)
            {
                return false;
            }

            branchBlock = sourceBlock;
            expectedTrue = (lastOp.Inst == Instruction.BranchIfTrue) == isBranchEdge;
            condition = lastOp.GetSource(0);

            HashSet<INode> visited = null;
            while (condition.AsgOp is Operation op)
            {
                if (op.Inst == Instruction.Copy && op.StorageKind == StorageKind.None)
                {
                    visited ??= new();
                    if (!visited.Add(op))
                    {
                        break;
                    }

                    condition = op.GetSource(0);
                }
                else if (op.Inst is Instruction.LogicalNot or Instruction.BitwiseNot)
                {
                    visited ??= new();
                    if (!visited.Add(op))
                    {
                        break;
                    }

                    condition = op.GetSource(0);
                    expectedTrue = !expectedTrue;
                }
                else
                {
                    break;
                }
            }

            return true;
        }

        private static bool IsConditionalBranch(Instruction inst)
        {
            return inst is Instruction.BranchIfFalse or Instruction.BranchIfTrue;
        }

        private static bool IsSameCondition(Operand currentCondition, Operand queryCondition)
        {
            if (currentCondition == queryCondition)
            {
                return true;
            }

            return currentCondition.AsgOp is Operation currentOperation &&
                queryCondition.AsgOp is Operation queryOperation &&
                currentOperation.Inst == queryOperation.Inst &&
                AreAllSourcesEqual(currentOperation, queryOperation);
        }

        private static bool ConditionsMatch(Operand currentCondition, bool currentExpected, Operand queryCondition, bool queryExpected)
        {
            if (currentExpected == queryExpected)
            {
                return IsSameCondition(currentCondition, queryCondition);
            }

            // Exact integer equality/inequality complements (FP comparisons carry FP32/FP64 flags so they are excluded).
            return currentCondition.AsgOp is Operation currentOp &&
                queryCondition.AsgOp is Operation queryOp &&
                ((currentOp.Inst == Instruction.CompareEqual && queryOp.Inst == Instruction.CompareNotEqual) ||
                 (currentOp.Inst == Instruction.CompareNotEqual && queryOp.Inst == Instruction.CompareEqual)) &&
                AreAllSourcesEqual(currentOp, queryOp);
        }

        private static bool StrictlyDominates(BasicBlock candidate, BasicBlock block)
        {
            if (candidate == null || block == null || candidate == block)
            {
                return false;
            }

            for (BasicBlock dom = block.ImmediateDominator; dom != null; dom = dom.ImmediateDominator == dom ? null : dom.ImmediateDominator)
            {
                if (dom == candidate)
                {
                    return true;
                }
            }

            return false;
        }

        internal static bool Dominates(BasicBlock candidate, BasicBlock block)
        {
            return candidate != null && (candidate == block || StrictlyDominates(candidate, block));
        }

        private static bool HasCompetingReachableSource(PhiNode phiNode, BasicBlock phiMergeBlock, BasicBlock queryBranchBlock, BasicBlock queryBlock, Operand querySource)
        {
            HashSet<BasicBlock> competing = null;

            for (int j = 0; j < phiNode.SourcesCount; j++)
            {
                BasicBlock otherBlock = phiNode.GetBlock(j);
                if (otherBlock == queryBlock || IsSameOperand(phiNode.GetSource(j), querySource))
                {
                    continue;
                }

                // A competing source dominated by phiMergeBlock is a loop back-edge into this phi,
                // so a later iteration can overwrite querySource even when queryBranchBlock's guard still holds.
                if (Dominates(phiMergeBlock, otherBlock))
                {
                    return true;
                }

                competing ??= new();
                competing.Add(otherBlock);
            }

            if (competing == null)
            {
                return false;
            }

            // Walk forward from queryBlock without crossing phiMergeBlock or re-entering queryBranchBlock:
            // if any competing phi source block is reachable first (e.g. a nested override inside queryBlock),
            // taking queryBlock does not guarantee phiNode receives querySource.
            HashSet<BasicBlock> seen = new() { queryBlock, phiMergeBlock, queryBranchBlock };
            Stack<BasicBlock> stack = new();
            stack.Push(queryBlock);

            while (stack.Count > 0)
            {
                BasicBlock cur = stack.Pop();
                for (int edge = 0; edge < 2; edge++)
                {
                    BasicBlock succ = edge == 0 ? cur.Next : cur.Branch;
                    if (succ == null || succ == phiMergeBlock || succ == queryBranchBlock)
                    {
                        continue;
                    }

                    if (competing.Contains(succ))
                    {
                        return true;
                    }

                    if (seen.Add(succ))
                    {
                        stack.Push(succ);
                    }
                }
            }

            return false;
        }

        private static bool BlockConditionsMatch(BasicBlock currentBlock, PhiNode phiNode, BasicBlock queryBlock, Operand querySource)
        {
            // Check if queryBlock's direct guard is implied by a guard dominating currentBlock.
            // Because Ssa.InsertPhi stores each operand's defining block (def.Block), queryBlock can be an
            // enclosing block that dominates phiMergeBlock and currentBlock (e.g. a default value later
            // overridden by an inner branch): require queryBranchBlock to strictly dominate phiMergeBlock
            // and currentBlock, queryBlock to dominate neither, and no competing phi source to be reachable
            // from queryBlock before phiMergeBlock (or via a loop back-edge into phiMergeBlock).
            if (!TryGetBlockCondition(queryBlock, out BasicBlock queryBranchBlock, out Operand queryCondition, out bool queryExpected))
            {
                return false;
            }

            BasicBlock phiMergeBlock = phiNode.Block;
            if (phiMergeBlock == null ||
                !StrictlyDominates(queryBranchBlock, phiMergeBlock) ||
                !StrictlyDominates(queryBranchBlock, currentBlock) ||
                Dominates(queryBlock, phiMergeBlock) ||
                Dominates(queryBlock, currentBlock))
            {
                return false;
            }

            bool matched = false;
            for (BasicBlock dom = currentBlock; dom != null; dom = dom.ImmediateDominator == dom ? null : dom.ImmediateDominator)
            {
                if (TryGetBlockCondition(dom, out _, out Operand currentCondition, out bool currentExpected) &&
                    ConditionsMatch(currentCondition, currentExpected, queryCondition, queryExpected))
                {
                    matched = true;
                    break;
                }
            }

            return matched && !HasCompetingReachableSource(phiNode, phiMergeBlock, queryBranchBlock, queryBlock, querySource);
        }

        public static Operand FindLastOperation(Operand source, BasicBlock block, bool recurse = true)
        {
            return FindLastOperation(source, block, recurse, visited: null);
        }

        private static Operand FindLastOperation(Operand source, BasicBlock block, bool recurse, HashSet<PhiNode> visited)
        {
            if (source.AsgOp is PhiNode phiNode)
            {
                if (visited != null && !visited.Add(phiNode))
                {
                    return source;
                }

                try
                {
                    // This source can have a different value depending on a previous branch.
                    // Ensure that conditions met for that branch are also met for the current one.
                    // Prefer the latest sources for the phi node.

                    int undefCount = 0;

                    for (int i = phiNode.SourcesCount - 1; i >= 0; i--)
                    {
                        BasicBlock phiBlock = phiNode.GetBlock(i);
                        Operand phiSource = phiNode.GetSource(i);

                        if (BlockConditionsMatch(block, phiNode, phiBlock, phiSource))
                        {
                            // nxnative: continue through chained phis guarded by the same condition (e.g. a predicated handle build followed by a predicated copy).
                            if (phiSource.AsgOp is PhiNode)
                            {
                                visited ??= new() { phiNode };
                                return FindLastOperation(phiSource, block, recurse, visited);
                            }

                            return phiSource;
                        }
                        else if (recurse && phiSource.AsgOp is PhiNode)
                        {
                            // Phi source is another phi.
                            // Let's check if that phi has a block that matches our condition.

                            visited ??= new() { phiNode };
                            Operand match = FindLastOperation(phiSource, block, false, visited);

                            if (match != phiSource)
                            {
                                return match;
                            }
                        }
                        else if (phiSource.Type == OperandType.Undefined)
                        {
                            undefCount++;
                        }
                    }

                    // If all sources but one are undefined, we can assume that the one
                    // that is not undefined is the right one.
                    // nxnative: of this phi alone, not of a phi that merges it with something else: phi(phi(undefined, texture word), texture word | sampler word), a handle built under a
                    // guard in a register with no earlier value, gave the texture word alone, with no sampler. The other sources' phis are seen through instead

                    if (recurse && undefCount == phiNode.SourcesCount - 1)
                    {
                        for (int i = phiNode.SourcesCount - 1; i >= 0; i--)
                        {
                            Operand phiSource = phiNode.GetSource(i);

                            if (phiSource.Type != OperandType.Undefined)
                            {
                                if (phiSource.AsgOp is PhiNode)
                                {
                                    visited ??= new() { phiNode };
                                    return FindLastOperation(phiSource, block, true, visited);
                                }

                                return phiSource;
                            }
                        }
                    }
                }
                finally
                {
                    visited?.Remove(phiNode);
                }
            }

            return source;
        }

        public static void DeleteNode(LinkedListNode<INode> node, Operation operation)
        {
            node.List.Remove(node);

            for (int srcIndex = 0; srcIndex < operation.SourcesCount; srcIndex++)
            {
                operation.SetSource(srcIndex, null);
            }

            operation.Dest = null;
        }
    }
}
