using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using System;
using System.Collections.Generic;

namespace Ryujinx.Graphics.Shader.Translation.Optimizations
{
    static class BindlessLocalMemory
    {
        private readonly record struct Word(int Bank, int Offset);
        private readonly record struct Scan(BasicBlock Block, LinkedListNode<INode> Start, Word Word);
        private readonly record struct Handle(int Word, int? Other);

        // A buffer-texture handle can be spilled to thread-local memory, sometimes more than once.
        // Recover fixed descriptor words before bindless lowering, keeping the original stores and other load uses.
        public static void RunPass(BasicBlock[] blocks)
        {
            Dictionary<Operation, Scan> loads = new();
            List<LinkedListNode<INode>> reads = new();
            foreach (BasicBlock block in blocks)
            {
                for (LinkedListNode<INode> node = block.Operations.First; node != null; node = node.Next)
                {
                    if (node.Value is Operation { Inst: Instruction.Load, StorageKind: StorageKind.LocalMemory, SourcesCount: 2 } load &&
                        load.GetSource(0) is { Type: OperandType.Constant } bank && load.GetSource(1) is { Type: OperandType.Constant } offset)
                    {
                        loads.Add(load, new(block, node.Previous, new(bank.Value, offset.Value)));
                    }
                    else if (node.Value is TextureOperation tex && (tex.Flags & TextureFlags.Bindless) != 0 &&
                        !tex.Inst.IsImage() && (tex.Type & SamplerType.Mask) == SamplerType.TextureBuffer &&
                        tex.GetSource(0).AsgOp is Operation { Inst: Instruction.Load, StorageKind: StorageKind.LocalMemory })
                    {
                        reads.Add(node);
                    }
                }
            }

            Dictionary<Operation, Handle?> resolved = new();
            foreach (LinkedListNode<INode> node in reads)
            {
                TextureOperation tex = (TextureOperation)node.Value;
                Operation load = (Operation)tex.GetSource(0).AsgOp;
                if (!loads.TryGetValue(load, out Scan start)) continue;
                if (!resolved.TryGetValue(load, out Handle? handle))
                {
                    handle = FindHandle(start, loads);
                    resolved.Add(load, handle);
                }
                if (handle is not Handle fixedHandle) continue;

                Operand source = new(OperandType.ConstantBuffer, fixedHandle.Word);
                if (fixedHandle.Other is int other)
                {
                    Operand combined = OperandHelper.Local();
                    node.List.AddBefore(node, new Operation(Instruction.BitwiseOr, combined, source, new Operand(OperandType.ConstantBuffer, other)));
                    source = combined;
                }
                tex.SetSource(0, source);
            }
        }

        private static Handle? FindHandle(Scan start, Dictionary<Operation, Scan> loads)
        {
            Handle? common = null;
            Stack<Scan> pending = new();
            HashSet<Scan> visited = new();
            pending.Push(start);
            while (pending.TryPop(out Scan scan))
            {
                if (!visited.Add(scan)) continue;

                Operand stored = null;
                for (LinkedListNode<INode> node = scan.Start; node != null; node = node.Previous)
                {
                    if (node.Value is not Operation op) continue;
                    if (op.Inst == Instruction.Call) return null; // A callee can change the thread's local memory.
                    if (op.StorageKind != StorageKind.LocalMemory || op.Inst == Instruction.Load) continue;
                    if (op.SourcesCount == 0 || op.GetSource(0).Type != OperandType.Constant) return null;
                    if (op.GetSource(0).Value != scan.Word.Bank) continue;
                    if (op.SourcesCount < 2 || op.GetSource(1).Type != OperandType.Constant) return null;
                    if (op.GetSource(1).Value != scan.Word.Offset) continue;
                    if (op.Inst != Instruction.Store || op.SourcesCount != 3) return null;
                    stored = op.GetSource(2);
                    break;
                }

                if (stored == null)
                {
                    if (scan.Block.Index == 0 || scan.Block.Predecessors.Count == 0) return null;
                    foreach (BasicBlock predecessor in scan.Block.Predecessors)
                    {
                        pending.Push(new(predecessor, predecessor.Operations.Last, scan.Word));
                    }
                }
                else if (stored.AsgOp is Operation reload && loads.TryGetValue(reload, out Scan previous))
                {
                    pending.Push(previous);
                }
                else
                {
                    Handle? handle = ConstantHandle(stored);
                    if (!handle.HasValue || (common.HasValue && common != handle)) return null;
                    common = handle;
                }
            }
            return common;
        }

        private static Handle? ConstantHandle(Operand value)
        {
            if (value.Type == OperandType.ConstantBuffer) return new(value.Value, null);
            if (value.AsgOp is Operation { Inst: Instruction.BitwiseOr } combine &&
                combine.GetSource(0) is { Type: OperandType.ConstantBuffer } left &&
                combine.GetSource(1) is { Type: OperandType.ConstantBuffer } right)
            {
                return new(Math.Min(left.Value, right.Value), Math.Max(left.Value, right.Value));
            }
            return null;
        }
    }
}
