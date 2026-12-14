using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using Ryujinx.Graphics.Shader.Translation.Optimizations;
using System.Collections.Generic;
using static Ryujinx.Graphics.Shader.IntermediateRepresentation.OperandHelper;

namespace Ryujinx.Graphics.Shader.Translation.Transforms
{
    class ShufflePass : ITransformPass
    {
        public static bool IsEnabled(IGpuAccessor gpuAccessor, ShaderStage stage, TargetLanguage targetLanguage, FeatureFlags usedFeatures)
        {
            return usedFeatures.HasFlag(FeatureFlags.Shuffle);
        }

        public static LinkedListNode<INode> RunPass(TransformContext context, LinkedListNode<INode> node)
        {
            Operation operation = (Operation)node.Value;

            HelperFunctionName functionName = operation.Inst switch
            {
                Instruction.Shuffle => HelperFunctionName.Shuffle,
                Instruction.ShuffleDown => HelperFunctionName.ShuffleDown,
                Instruction.ShuffleUp => HelperFunctionName.ShuffleUp,
                Instruction.ShuffleXor => HelperFunctionName.ShuffleXor,
                _ => HelperFunctionName.Invalid,
            };

            if (functionName == HelperFunctionName.Invalid || operation.SourcesCount != 3 || operation.DestsCount != 2)
            {
                return node;
            }

            Operand result = operation.GetDest(0);
            Operand valid = operation.GetDest(1);
            Operand value = operation.GetSource(0);
            Operand index = operation.GetSource(1);
            Operand mask = operation.GetSource(2);

            // nxnative: T-352 constant-lane quad SHFL lowering. When segmask=0x1C and clamp&3==3,
            // maxLane = (lane & 0x1C) | 3, so IDX with lane in 0..3 is QuadBroadcast(value, lane)
            // and BFLY with lane in 1..3 is QuadSwap(value, lane - 1), with valid=true for every lane.
            // Metal allows quad functions only in fragment and compute kernels (not VTG or task/mesh).
            if (context.TargetLanguage == TargetLanguage.Spirv &&
                (context.Stage == ShaderStage.Fragment || context.Stage == ShaderStage.Compute) &&
                context.GpuAccessor.QueryAmpereStageMemory() == null &&
                index.Type == OperandType.Constant &&
                mask.Type == OperandType.Constant)
            {
                int c = mask.Value;
                int lane = index.Value;

                if (((c >> 8) & 0x1f) == 0x1c && (c & 3) == 3)
                {
                    Instruction? quadInst = null;
                    int quadArg = 0;

                    if (operation.Inst == Instruction.Shuffle && lane >= 0 && lane <= 3)
                    {
                        quadInst = Instruction.QuadBroadcast;
                        quadArg = lane;
                    }
                    else if (operation.Inst == Instruction.ShuffleXor && lane >= 1 && lane <= 3)
                    {
                        quadInst = Instruction.QuadSwap;
                        quadArg = lane - 1;
                    }

                    if (quadInst.HasValue)
                    {
                        operation.Dest = null;

                        LinkedListNode<INode> quadNode = node.List.AddBefore(node, new Operation(quadInst.Value, result, value, Const(quadArg)));

                        if (valid.UseOps.Count != 0)
                        {
                            quadNode = node.List.AddBefore(node, new Operation(Instruction.Copy, valid, Const(IrConsts.True)));
                        }

                        Utils.DeleteNode(node, operation);

                        return quadNode;
                    }
                }
            }

            int functionId = context.Hfm.GetOrCreateShuffleFunctionId(functionName, context.GpuAccessor.QueryHostSubgroupSize());

            operation.Dest = null;

            Operand[] callArgs = [Const(functionId), value, index, mask, valid];

            LinkedListNode<INode> newNode = node.List.AddBefore(node, new Operation(Instruction.Call, 0, result, callArgs));

            Utils.DeleteNode(node, operation);

            return newNode;
        }
    }
}
