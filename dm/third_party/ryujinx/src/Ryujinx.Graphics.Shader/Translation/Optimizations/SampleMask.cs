using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using System.Collections.Generic;
using static Ryujinx.Graphics.Shader.IntermediateRepresentation.OperandHelper;

namespace Ryujinx.Graphics.Shader.Translation.Optimizations
{
    static class SampleMask
    {
        private const int Uniform = -1;
        private const int QuadShuffle = 0x1c03;

        // GLSLC uses SAM/RAM to synthesize a quad for cube comparison with explicit gradients.
        // With zero gradients the compare is the same in each lane, so take LOD zero and use the
        // local result. On Metal the shuffle back from lane zero can read a lane that never ran.
        public static void RunPass(BasicBlock[] blocks, IGpuAccessor gpuAccessor)
        {
            const string Unhandled = "Shader SAM/RAM region is not a zero-gradient cube comparison.";
            foreach (BasicBlock block in blocks)
            {
                LinkedListNode<INode> start = null;
                for (LinkedListNode<INode> node = block.Operations.First; node != null;)
                {
                    LinkedListNode<INode> next = node.Next;
                    if (node.Value is Operation { Inst: Instruction.Sam })
                    {
                        if (start != null)
                        {
                            gpuAccessor.Log(Unhandled);
                            block.Operations.Remove(start);
                        }
                        start = node;
                    }
                    else if (node.Value is Operation { Inst: Instruction.Ram })
                    {
                        if (start == null || !LowerComparison(start.Next, node)) gpuAccessor.Log(Unhandled);
                        if (start != null) block.Operations.Remove(start);
                        block.Operations.Remove(node);
                        start = null;
                    }
                    node = next;
                }
                if (start != null)
                {
                    gpuAccessor.Log(Unhandled);
                    block.Operations.Remove(start);
                }
            }
        }

        private static bool LowerComparison(LinkedListNode<INode> node, LinkedListNode<INode> end)
        {
            TextureOperation sample = null;
            Operation resultShuffle = null;
            for (; node != end; node = node.Next)
            {
                if (node.Value is TextureOperation texture)
                {
                    if (sample != null || texture.Inst != Instruction.TextureSample ||
                        texture.Type != (SamplerType.TextureCube | SamplerType.Shadow) ||
                        texture.Flags is not (TextureFlags.Bindless or TextureFlags.None) || texture.DestsCount != 1)
                    {
                        return false;
                    }
                    sample = texture;
                }
                else if (node.Value is Operation operation && operation.Inst != Instruction.Comment)
                {
                    if (sample == null)
                    {
                        if (operation.Inst != Instruction.Shuffle && !IsPointwise(operation)) return false;
                    }
                    else
                    {
                        if (resultShuffle != null || QuadIndex(operation) != 0 || operation.GetSource(0) != sample.Dest ||
                            (operation.DestsCount > 1 && operation.GetDest(1)?.UseOps.Count > 0))
                        {
                            return false;
                        }
                        resultShuffle = operation;
                    }
                }
            }
            if (sample == null) return false;

            // LOD depends on the cube coordinates. The handle and reference need to agree across
            // the quad only when replacing an explicit broadcast of the comparison result.
            int first = resultShuffle == null && sample.Flags == TextureFlags.Bindless ? 1 : 0;
            int endSource = resultShuffle == null ? first + 3 : sample.SourcesCount;
            int? lane = Uniform;
            Dictionary<Operand, int?> laneOf = new();
            for (int i = first; i < endSource; i++)
            {
                lane = CommonLane(lane, SourceLane(sample.GetSource(i), laneOf, 20));
                if (!lane.HasValue) return false;
            }

            sample.AppendSources([ConstF(0)]);
            sample.SetLodLevelFlag();
            if (resultShuffle != null)
            {
                if (resultShuffle.DestsCount > 1) resultShuffle.SetDest(1, null);
                resultShuffle.TurnIntoCopy(sample.Dest);
            }
            return true;
        }

        private static bool IsPointwise(Operation op) => op.Inst is Instruction.SwizzleAdd or Instruction.BitwiseOr or Instruction.BitwiseAnd or
            Instruction.ShiftLeft or Instruction.CompareEqual or Instruction.ConditionalSelect or
            (Instruction.FP32 | Instruction.Add) or (Instruction.FP32 | Instruction.FusedMultiplyAdd) or
            (Instruction.FP32 | Instruction.Absolute) or (Instruction.FP32 | Instruction.Minimum) or (Instruction.FP32 | Instruction.Maximum) or
            (Instruction.FP32 | Instruction.Multiply) or (Instruction.FP32 | Instruction.Divide) or (Instruction.FP32 | Instruction.Negate);

        private static int? SourceLane(Operand value, Dictionary<Operand, int?> laneOf, int depth)
        {
            if (value.Type is OperandType.Constant or OperandType.ConstantBuffer) return Uniform;
            if (depth == 0 || value.AsgOp is not Operation op || op.Dest != value) return null;
            if (op.Inst == Instruction.Shuffle) return QuadIndex(op);
            if (!IsPointwise(op)) return null;
            if (laneOf.TryGetValue(value, out int? knownLane)) return knownLane;
            if (op.Inst == Instruction.SwizzleAdd)
            {
                // These two masks add the X or Y delta on two lanes and copy the base on the other two.
                if (op.GetSource(0) is not { Type: OperandType.Constant, Value: 0 } ||
                    op.GetSource(2) is not { Type: OperandType.Constant, Value: 0xcc or 0xf0 }) return null;
                return SourceLane(op.GetSource(1), laneOf, depth - 1);
            }
            int? lane = Uniform;
            for (int i = 0; i < op.SourcesCount && lane.HasValue; i++) lane = CommonLane(lane, SourceLane(op.GetSource(i), laneOf, depth - 1));
            laneOf.Add(value, lane);
            return lane;
        }

        private static int? QuadIndex(Operation op) => op.Inst == Instruction.Shuffle && op.SourcesCount == 3 &&
            op.GetSource(1) is { Type: OperandType.Constant, Value: >= 0 and < 4 } lane &&
            op.GetSource(2) is { Type: OperandType.Constant, Value: QuadShuffle } ? lane.Value : null;

        private static int? CommonLane(int? a, int? b) => a == Uniform ? b : b == Uniform || a == b ? a : null;

    }
}
