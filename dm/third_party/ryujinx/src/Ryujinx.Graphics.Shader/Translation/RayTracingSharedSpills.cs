using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using Ryujinx.Graphics.Shader.Translation.Optimizations;
using System.Collections.Generic;
using System.Linq;

namespace Ryujinx.Graphics.Shader.Translation
{
    // RTCore spills a closest hit's registers, the AS root and instance index among them, to per-thread shared-memory
    // slots (warp * 0x800 + lane * 4 + slot * 0x80 in Indiana Jones and the Great Circle) and reloads them. The current-hit
    // analysis cannot follow a value through memory, so forward each reload from its one dominating spill first. Only
    // when every shared access in the function is the same base plus a distinct constant: those slots cannot overlap.
    static class RayTracingSharedSpills
    {
        private readonly record struct Form(Operand Base, long Constant);

        private static Operand Root(Operand value)
        {
            while (value.Type == OperandType.LocalVariable && value.AsgOp is Operation { Inst: Instruction.Copy, SourcesCount: 1 } copy)
                value = copy.GetSource(0);
            return value;
        }

        // word offset = (base + constant) >> 2, as EmitLoad / EmitStore build it for 32-bit shared accesses
        private static Form? Address(Operand offset)
        {
            offset = Root(offset);
            if (offset.AsgOp is not Operation { Inst: Instruction.ShiftRightU32, SourcesCount: 2 } shift ||
                shift.GetSource(1) is not { Type: OperandType.Constant, Value: 2 }) return null;
            Operand sum = Root(shift.GetSource(0));
            long constant = 0;
            if (sum.AsgOp is Operation { Inst: Instruction.Add, SourcesCount: 2 } add)
            {
                Operand a = Root(add.GetSource(0)), b = Root(add.GetSource(1));
                if (b.Type == OperandType.Constant) { constant = b.Value; sum = a; }
                else if (a.Type == OperandType.Constant) { constant = a.Value; sum = b; }
            }
            if (sum.Type != OperandType.LocalVariable || (constant & 3) != 0) return null;
            return new Form(sum, constant);
        }

        private static bool Dominates(BasicBlock a, LinkedListNode<INode> an, BasicBlock b, LinkedListNode<INode> bn)
        {
            if (a == b)
            {
                for (var node = an.Next; node != null; node = node.Next) if (node == bn) return true;
                return false;
            }
            for (BasicBlock block = b.ImmediateDominator; block != null; block = block.ImmediateDominator)
            {
                if (block == a) return true;
                if (block.ImmediateDominator == block) break;
            }
            return false;
        }

        public static int Forward(BasicBlock[] blocks)
        {
            var accesses = new List<(BasicBlock Block, LinkedListNode<INode> Node, Operation Op, Form Form)>();
            foreach (BasicBlock block in blocks)
            {
                for (var node = block.Operations.First; node != null; node = node.Next)
                {
                    if (node.Value is not Operation op) continue;
                    if (op.StorageKind is StorageKind.SharedMemory8 or StorageKind.SharedMemory16 ||
                        (op.StorageKind == StorageKind.SharedMemory && (op.Inst.IsAtomic() || op.Inst is not (Instruction.Load or Instruction.Store)))) return 0;
                    if (op.StorageKind != StorageKind.SharedMemory) continue;
                    int offsetIndex = 1;
                    if (op.SourcesCount < 2 || Address(op.GetSource(offsetIndex)) is not Form form) return 0;
                    accesses.Add((block, node, op, form));
                }
            }
            if (accesses.Count == 0 || accesses.Select(a => a.Form.Base).Distinct().Count() != 1) return 0;
            var stores = accesses.Where(a => a.Op.Inst == Instruction.Store).GroupBy(a => a.Form.Constant).ToDictionary(g => g.Key, g => g.ToList());
            int forwarded = 0;
            HashSet<long> kept = new();
            foreach (var load in accesses.Where(a => a.Op.Inst == Instruction.Load))
            {
                if (!stores.TryGetValue(load.Form.Constant, out var list) || list.Count != 1 || load.Op.Dest == null ||
                    !Dominates(list[0].Block, list[0].Node, load.Block, load.Node)) { kept.Add(load.Form.Constant); continue; }
                Operation old = load.Op;
                foreach (Operand source in Enumerable.Range(0, old.SourcesCount).Select(old.GetSource))
                    if (source.Type == OperandType.LocalVariable) source.UseOps.Remove(old);
                load.Node.Value = new Operation(Instruction.Copy, old.Dest, list[0].Op.GetSource(2));
                forwarded++;
            }
            // A spill none of whose reloads remain is dead: the slot is this thread's alone
            foreach (var (constant, list) in stores)
                if (!kept.Contains(constant) && list.Count == 1) Optimizer.RemoveNode(list[0].Block, list[0].Node);
            return forwarded;
        }
    }
}
