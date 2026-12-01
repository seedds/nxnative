using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using System;

namespace Ryujinx.Graphics.Shader.Translation.Optimizations
{
    static class BranchElimination
    {
        public static bool RunPass(BasicBlock block)
        {
            if (block.HasBranch && IsRedundantBranch((Operation)block.GetLastOp(), Next(block)) &&
                SamePhiSources(block.Branch, block, Next(block)))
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
            // We are in SSA form: a phi in the target takes one value per predecessor. Without the branch,
            // the current block falls through to the next block, and the phi's value for the current block
            // is overwritten by the one for the next block. So the branch is only redundant if every phi
            // gets the same value from both (a conditional "if (p) x = 1.0;" would otherwise always set x).

            foreach (INode node in target.Operations)
            {
                if (node is not PhiNode phi)
                {
                    continue;
                }

                Operand fromCurrent = null;
                Operand fromNext = null;

                for (int index = 0; index < phi.SourcesCount; index++)
                {
                    if (phi.GetBlock(index) == current)
                    {
                        fromCurrent = phi.GetSource(index);
                    }
                    else if (phi.GetBlock(index) == nextBlock)
                    {
                        fromNext = phi.GetSource(index);
                    }
                }

                // A phi with no source for the current block is not this pass's business: removing the branch
                // does not change what it receives from its other predecessors. A phi with a source for the
                // current block but none for the next block keeps the branch (IsSameValue(x, null) is false).
                if (fromCurrent != null && !IsSameValue(fromCurrent, fromNext))
                {
                    return false;
                }
            }

            return true;
        }

        private static bool IsSameValue(Operand x, Operand y)
        {
            return x == y || (y != null && x.Type == OperandType.Constant && y.Type == OperandType.Constant && x.Value == y.Value);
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
