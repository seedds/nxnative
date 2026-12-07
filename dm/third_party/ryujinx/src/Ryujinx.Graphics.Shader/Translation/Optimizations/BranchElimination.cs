using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using System;

namespace Ryujinx.Graphics.Shader.Translation.Optimizations
{
    static class BranchElimination
    {
        public static bool RunPass(BasicBlock block)
        {
            if (!block.HasBranch)
            {
                return false;
            }

            BasicBlock nextBlock = Next(block);

            if (IsRedundantBranch((Operation)block.GetLastOp(), nextBlock) &&
                SamePhiSources(block.Branch, block, nextBlock))
            {
                block.Branch = null;

                return true;
            }

            return false;
        }

        private static bool IsRedundantBranch(Operation current, BasicBlock nextBlock)
        {
            // Here we check that:
            // - The current block ends with a branch.
            // - The next block only contains a branch.
            // - The branch on the next block is unconditional.
            // - Both branches are jumping to the same location.
            // In this case, the branch on the current block can be removed,
            // as the next block is going to jump to the same place anyway.

            if (nextBlock?.Operations.First?.Value is not Operation next)
            {
                return false;
            }

            if (next.Inst != Instruction.Branch)
            {
                return false;
            }

            return current.Dest == next.Dest;
        }

        private static bool SamePhiSources(BasicBlock target, BasicBlock current, BasicBlock nextBlock)
        {
            // nxnative: we are in SSA form before PhiFunctions.Remove appends a copy to each phi's source block.
            // Removing the branch makes `current` fall through `current.Next .. nextBlock` into `target`.
            // Any block on that fallthrough path that appears in a target phi will execute its phi copy
            // unconditionally, overwriting whatever value the direct edge `current -> target` carried.
            // Ssa.InsertPhi records the defining dominator (not always `current` itself), so resolve
            // `current`'s incoming operand along its immediate-dominator chain.

            foreach (INode node in target.Operations)
            {
                if (node is not PhiNode phi)
                {
                    continue;
                }

                Operand fromCurrent = null;
                bool resolvedCurrent = false;

                for (int index = 0; index < phi.SourcesCount; index++)
                {
                    if (!IsOnFallthroughPath(phi.GetBlock(index), current.Next, nextBlock))
                    {
                        continue;
                    }

                    if (!resolvedCurrent)
                    {
                        fromCurrent = FindIncomingPhiSource(phi, current);
                        resolvedCurrent = true;
                    }

                    Operand fromPath = phi.GetSource(index);

                    if (fromCurrent == null || fromPath == null || !Utils.IsSameOperand(fromCurrent, fromPath))
                    {
                        return false;
                    }
                }
            }

            return true;
        }

        private static bool IsOnFallthroughPath(BasicBlock candidate, BasicBlock first, BasicBlock last)
        {
            for (BasicBlock p = first; p != null; p = p.Next)
            {
                if (p == candidate)
                {
                    return true;
                }

                if (p == last)
                {
                    break;
                }
            }

            return false;
        }

        private static Operand FindIncomingPhiSource(PhiNode phi, BasicBlock current)
        {
            for (BasicBlock dom = current; dom != null; dom = dom.ImmediateDominator == dom ? null : dom.ImmediateDominator)
            {
                for (int index = 0; index < phi.SourcesCount; index++)
                {
                    if (phi.GetBlock(index) == dom)
                    {
                        return phi.GetSource(index);
                    }
                }
            }

            return null;
        }

        private static BasicBlock Next(BasicBlock block)
        {
            block = block.Next;

            while (block != null && block.Operations.Count == 0)
            {
                if (block.HasBranch)
                {
                    throw new InvalidOperationException("Found a bogus empty block that \"ends with a branch\".");
                }

                block = block.Next;
            }

            return block;
        }
    }
}
