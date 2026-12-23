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

            // nxnative: constant-lane quad SHFL lowering. When segmask=0x1C and clamp&3==3,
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

            // nxnative: constant-mask SHFL specialization.
            // Lowers IDX / BFLY / UP / DOWN with constant `c` directly to 2-arg SPIR-V
            // OpGroupNonUniformShuffle* ops (Metal simd_shuffle*), avoiding helper function
            // overhead and runtime mask decoding.
            if (context.ConstShfl &&
                context.TargetLanguage == TargetLanguage.Spirv &&
                context.GpuAccessor.QueryHostSubgroupSize() <= 32 &&
                mask.Type == OperandType.Constant)
            {
                LinkedListNode<INode> lowered = TryLowerConstMask(node, operation, result, valid, value, index, mask.Value);
                if (lowered != null)
                {
                    return lowered;
                }
            }

            int functionId = context.Hfm.GetOrCreateShuffleFunctionId(functionName, context.GpuAccessor.QueryHostSubgroupSize());

            operation.Dest = null;

            Operand[] callArgs = [Const(functionId), value, index, mask, valid];

            LinkedListNode<INode> newNode = node.List.AddBefore(node, new Operation(Instruction.Call, 0, result, callArgs));

            Utils.DeleteNode(node, operation);

            return newNode;
        }

        private static bool IsBflyAlwaysInBounds(int segMask, int clamp, int delta)
        {
            int d = delta & 0x1f;
            int s = segMask & 0x1f;
            int cl = clamp & 0x1f;
            return (d & s) == 0 && (cl & (~s & 0x1f)) == (~s & 0x1f);
        }

        private static LinkedListNode<INode> TryLowerConstMask(
            LinkedListNode<INode> node,
            Operation operation,
            Operand result,
            Operand valid,
            Operand value,
            Operand index,
            int c)
        {
            int clamp = c & 0x1f;
            int segMask = (c >> 8) & 0x1f;
            bool constIndex = index.Type == OperandType.Constant;
            int delta = constIndex ? (index.Value & 0x1f) : 0;

            static LinkedListNode<INode> Finish(
                LinkedListNode<INode> node,
                Operation operation,
                LinkedListNode<INode> last,
                Operand valid,
                Operand validValue)
            {
                if (valid.UseOps.Count != 0)
                {
                    last = node.List.AddBefore(node, new Operation(Instruction.Copy, valid, validValue));
                }

                Utils.DeleteNode(node, operation);
                return last;
            }

            if (operation.Inst == Instruction.ShuffleXor)
            {
                bool fullWarp = segMask == 0 && clamp == 0x1f;
                if (fullWarp || (constIndex && IsBflyAlwaysInBounds(segMask, clamp, delta)))
                {
                    operation.Dest = null;
                    LinkedListNode<INode> last;
                    if (constIndex && delta == 0)
                    {
                        last = node.List.AddBefore(node, new Operation(Instruction.Copy, result, value));
                    }
                    else
                    {
                        Operand laneMask;
                        if (constIndex)
                        {
                            laneMask = Const(delta);
                        }
                        else
                        {
                            laneMask = Local();
                            node.List.AddBefore(node, new Operation(Instruction.BitwiseAnd, laneMask, index, Const(0x1f)));
                        }

                        last = node.List.AddBefore(node, new Operation(Instruction.ShuffleXor, result, value, laneMask));
                    }

                    return Finish(node, operation, last, valid, Const(IrConsts.True));
                }
            }
            else if (operation.Inst == Instruction.Shuffle)
            {
                if (segMask == 0 && clamp == 0x1f)
                {
                    operation.Dest = null;
                    Operand laneIdx;
                    if (constIndex)
                    {
                        laneIdx = Const(delta);
                    }
                    else
                    {
                        laneIdx = Local();
                        node.List.AddBefore(node, new Operation(Instruction.BitwiseAnd, laneIdx, index, Const(0x1f)));
                    }

                    LinkedListNode<INode> last = node.List.AddBefore(node, new Operation(Instruction.Shuffle, result, value, laneIdx));
                    return Finish(node, operation, last, valid, Const(IrConsts.True));
                }
            }
            else if (operation.Inst == Instruction.ShuffleUp)
            {
                // Matches HelperFunctionManager.GenerateShuffleUp (minThreadId = laneId & segMask) and PTX when clamp == 0.
                if (segMask == 0 && clamp == 0)
                {
                    operation.Dest = null;
                    if (constIndex && delta == 0)
                    {
                        LinkedListNode<INode> last = node.List.AddBefore(node, new Operation(Instruction.Copy, result, value));
                        return Finish(node, operation, last, valid, Const(IrConsts.True));
                    }

                    Operand laneId = Local();
                    node.List.AddBefore(node, new Operation(Instruction.Load, StorageKind.Input, laneId, Const((int)IoVariable.SubgroupLaneId)));

                    Operand deltaOp;
                    if (constIndex)
                    {
                        deltaOp = Const(delta);
                    }
                    else
                    {
                        deltaOp = Local();
                        node.List.AddBefore(node, new Operation(Instruction.BitwiseAnd, deltaOp, index, Const(0x1f)));
                    }

                    Operand ok = Local();
                    node.List.AddBefore(node, new Operation(Instruction.CompareGreaterOrEqualU32, ok, laneId, deltaOp));

                    Operand upVal = Local();
                    node.List.AddBefore(node, new Operation(Instruction.ShuffleUp, upVal, value, deltaOp));

                    LinkedListNode<INode> lastOp = node.List.AddBefore(node, new Operation(Instruction.ConditionalSelect, result, ok, upVal, value));
                    return Finish(node, operation, lastOp, valid, ok);
                }
            }
            else if (operation.Inst == Instruction.ShuffleDown)
            {
                if (segMask == 0 && (constIndex || clamp == 0x1f))
                {
                    operation.Dest = null;
                    if (constIndex && delta == 0 && clamp == 0x1f)
                    {
                        LinkedListNode<INode> last = node.List.AddBefore(node, new Operation(Instruction.Copy, result, value));
                        return Finish(node, operation, last, valid, Const(IrConsts.True));
                    }

                    if (constIndex && delta > clamp)
                    {
                        LinkedListNode<INode> last = node.List.AddBefore(node, new Operation(Instruction.Copy, result, value));
                        return Finish(node, operation, last, valid, Const(IrConsts.False));
                    }

                    Operand laneId = Local();
                    node.List.AddBefore(node, new Operation(Instruction.Load, StorageKind.Input, laneId, Const((int)IoVariable.SubgroupLaneId)));

                    if (constIndex && delta == 0)
                    {
                        Operand okZero = Local();
                        node.List.AddBefore(node, new Operation(Instruction.CompareLessOrEqualU32, okZero, laneId, Const(clamp)));
                        LinkedListNode<INode> last = node.List.AddBefore(node, new Operation(Instruction.Copy, result, value));
                        return Finish(node, operation, last, valid, okZero);
                    }

                    Operand deltaOp;
                    Operand ok = Local();
                    if (constIndex)
                    {
                        deltaOp = Const(delta);
                        node.List.AddBefore(node, new Operation(Instruction.CompareLessOrEqualU32, ok, laneId, Const(clamp - delta)));
                    }
                    else
                    {
                        deltaOp = Local();
                        node.List.AddBefore(node, new Operation(Instruction.BitwiseAnd, deltaOp, index, Const(0x1f)));
                        Operand sum = Local();
                        node.List.AddBefore(node, new Operation(Instruction.Add, sum, laneId, deltaOp));
                        node.List.AddBefore(node, new Operation(Instruction.CompareLessOrEqualU32, ok, sum, Const(0x1f)));
                    }

                    Operand downVal = Local();
                    node.List.AddBefore(node, new Operation(Instruction.ShuffleDown, downVal, value, deltaOp));

                    LinkedListNode<INode> lastOp = node.List.AddBefore(node, new Operation(Instruction.ConditionalSelect, result, ok, downVal, value));
                    return Finish(node, operation, lastOp, valid, ok);
                }
            }

            return null;
        }
    }
}
