using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using System.Collections.Generic;
using static Ryujinx.Graphics.Shader.IntermediateRepresentation.OperandHelper;

namespace Ryujinx.Graphics.Shader.Translation.Optimizations
{
    // nxnative: NVN2's fragment shader interlock, which GLSLC writes inline into Ampere pixel shaders: the last lane of a warp takes SR_ORDERING_TICKET, waits (LD.U16)
    // until its counter in a driver buffer at c[0][0x650] comes up, and adds to it after the critical section (RED.ADD); a per-warp live-lane mask (LD / ST) lets a
    // diverged warp release once. Metal orders the fragments via raster order groups (FSIBegin -> SPIRV-Cross [[raster_order_group(0)]]), so this SSA pass runs before
    // GlobalToStorage on fragment shaders that read SR_ORDERING_TICKET (FeatureFlags.OrderingTicket):
    //   - global loads / atomics with a dest whose address comes from c[0][0x650] become 0 (SR_ORDERING_TICKET reads 0 too, so the wait loop folds away);
    //   - global stores / void atomics whose address comes from c[0][0x650] are deleted;
    //   - any remaining c[0][0x650] / c[0][0x654] constant operands become 0 so the shader never reads an unfillable driver slot;
    //   - FSIBegin is inserted at the start of main without FSIEnd: SPIRV-Cross's InterlockedResourceAccessHandler leaves call_stack_is_interlocked false when
    //     control_flow_interlock is set in main, emitting zero raster_order_group(0) attributes whenever Begin/End lies in a branch. In MSL, OpBegin/End emit no body
    //     instructions and only select which SSBOs/storage images receive raster_order_group(0).
    static class AmpereInterlock
    {
        private const int CounterLowWord = 0x650 >> 2;
        private const int CounterHighWord = 0x654 >> 2;

        public static bool RunPass(BasicBlock[] blocks, bool isMain)
        {
            bool found = false;

            foreach (BasicBlock block in blocks)
            {
                for (LinkedListNode<INode> node = block.Operations.First; node != null;)
                {
                    LinkedListNode<INode> next = node.Next;

                    if (node.Value is Operation operation &&
                        IsGlobalMemory(operation.StorageKind) &&
                        operation.SourcesCount >= 2 &&
                        ReachesCounterLow(operation.GetSource(0), []))
                    {
                        found = true;

                        if (operation.Dest != null)
                        {
                            // Plain Copy node with StorageKind.None so GlobalToStorage does not see a global access again.
                            Operand dest = operation.Dest;

                            for (int srcIndex = 0; srcIndex < operation.SourcesCount; srcIndex++)
                            {
                                operation.SetSource(srcIndex, null);
                            }

                            operation.Dest = null;
                            node.Value = new Operation(Instruction.Copy, dest, Const(0));
                        }
                        else
                        {
                            Utils.DeleteNode(node, operation);
                        }
                    }

                    node = next;
                }
            }

            if (!found)
            {
                return false;
            }

            foreach (BasicBlock block in blocks)
            {
                foreach (INode node in block.Operations)
                {
                    for (int srcIndex = 0; srcIndex < node.SourcesCount; srcIndex++)
                    {
                        if (IsCounterAddress(node.GetSource(srcIndex)))
                        {
                            node.SetSource(srcIndex, Const(0));
                        }
                    }
                }
            }

            if (isMain && blocks.Length > 0)
            {
                LinkedListNode<INode> first = blocks[0].Operations.First;

                while (first != null && first.Value is PhiNode)
                {
                    first = first.Next;
                }

                Operation fsiBegin = new(Instruction.FSIBegin, (Operand)null);

                if (first != null)
                {
                    blocks[0].Operations.AddBefore(first, fsiBegin);
                }
                else
                {
                    blocks[0].Operations.AddLast(fsiBegin);
                }
            }

            return true;
        }

        private static bool IsGlobalMemory(StorageKind storageKind)
        {
            return storageKind is StorageKind.GlobalMemory or
                   StorageKind.GlobalMemoryS8 or
                   StorageKind.GlobalMemoryS16 or
                   StorageKind.GlobalMemoryU8 or
                   StorageKind.GlobalMemoryU16;
        }

        private static bool IsCounterLow(Operand operand)
        {
            return operand is { Type: OperandType.ConstantBuffer } &&
                   operand.GetCbufSlot() == 0 &&
                   operand.GetCbufOffset() == CounterLowWord;
        }

        private static bool IsCounterAddress(Operand operand)
        {
            return operand is { Type: OperandType.ConstantBuffer } &&
                   operand.GetCbufSlot() == 0 &&
                   operand.GetCbufOffset() is CounterLowWord or CounterHighWord;
        }

        // Whether an address low word is computed from c[0][0x650] through integer address ops, copies, selects or phis.
        private static bool ReachesCounterLow(Operand operand, HashSet<INode> visited)
        {
            if (IsCounterLow(operand))
            {
                return true;
            }

            if (operand == null || operand.Type != OperandType.LocalVariable || operand.AsgOp == null || !visited.Add(operand.AsgOp))
            {
                return false;
            }

            if (operand.AsgOp is PhiNode phi)
            {
                for (int index = 0; index < phi.SourcesCount; index++)
                {
                    if (ReachesCounterLow(phi.GetSource(index), visited))
                    {
                        return true;
                    }
                }

                return false;
            }

            if (operand.AsgOp is not Operation operation)
            {
                return false;
            }

            switch (operation.Inst)
            {
                case Instruction.Copy:
                    return operation.SourcesCount >= 1 && ReachesCounterLow(operation.GetSource(0), visited);

                case Instruction.Add:
                case Instruction.Subtract:
                case Instruction.BitwiseOr:
                case Instruction.BitwiseAnd:
                    return operation.SourcesCount >= 2 &&
                        (ReachesCounterLow(operation.GetSource(0), visited) || ReachesCounterLow(operation.GetSource(1), visited));

                case Instruction.ConditionalSelect:
                    return operation.SourcesCount >= 3 &&
                        (ReachesCounterLow(operation.GetSource(1), visited) || ReachesCounterLow(operation.GetSource(2), visited));

                default:
                    return false;
            }
        }
    }
}
