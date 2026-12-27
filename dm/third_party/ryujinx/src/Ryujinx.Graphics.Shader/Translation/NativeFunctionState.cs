using Ryujinx.Graphics.Shader.Decoders;
using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using Ryujinx.Graphics.Shader.StructuredIr;
using System;
using System.Collections.Generic;
using static Ryujinx.Graphics.Shader.IntermediateRepresentation.OperandHelper;

namespace Ryujinx.Graphics.Shader.Translation
{
    // Callable machine-code regions share architectural state, rather than an
    // inferred C function ABI. Keep ordinary register SSA inside each region;
    // publish its direct writes at calls/returns and import every callee effect.
    static class NativeFunctionState
    {
        public const int Words = 336; // R0..254, P0..6, CC0..3, UR0..62, UP0..6.

        public static int Allocate(ResourceManager resources)
        {
            return resources.Properties.AddLocalMemory(new MemoryDefinition(
                "native_registers", AggregateType.Array | AggregateType.U32, Words));
        }

        private static int Slot(Register register)
        {
            return register.Type switch
            {
                RegisterType.Gpr when (uint)register.Index < 255 => register.Index,
                RegisterType.Predicate when (uint)register.Index < 7 => 255 + register.Index,
                RegisterType.Flag when (uint)register.Index < 4 => 262 + register.Index,
                RegisterType.Uniform when (uint)register.Index < 63 => 266 + register.Index,
                RegisterType.UniformPredicate when (uint)register.Index < 7 => 329 + register.Index,
                // Emitter temporaries are function-local. Zero/true pseudo
                // registers have already become constants in OperandHelper.
                RegisterType.Shadow => -1,
                _ => throw new InvalidOperationException($"Unsupported native register {register.Type}:{register.Index}."),
            };
        }

        private static Register FromSlot(int slot)
        {
            return slot < 255 ? new(slot, RegisterType.Gpr) :
                   slot < 262 ? new(slot - 255, RegisterType.Predicate) :
                   slot < 266 ? new(slot - 262, RegisterType.Flag) :
                   slot < 329 ? new(slot - 266, RegisterType.Uniform) :
                                new(slot - 329, RegisterType.UniformPredicate);
        }

        // Local load/store emission has already expanded vector/subword access
        // into its word operations. A positive, word-aligned logical bias keeps
        // a downward-growing native stack from wrapping into a valid array index.
        // Check each actual word before touching the private arena. Fault exits
        // are explicit returns, so Lower publishes all preceding native effects.
        public static Operation[] CheckLocalMemory(Operation[] code, int localMemory, int faultMemory, int biasBytes, int lengthBytes)
        {
            if (localMemory < 0 || faultMemory < 0 || localMemory == faultMemory ||
                biasBytes <= 0 || lengthBytes <= 0 || ((biasBytes | lengthBytes) & 3) != 0 ||
                (long)biasBytes + lengthBytes > uint.MaxValue)
            {
                throw new ArgumentException("Native local memory needs a distinct fault word and a bounded, positively biased arena.");
            }
            EmitterContext result = new();
            foreach (Operation operation in code)
            {
                if (operation.StorageKind == StorageKind.LocalMemory &&
                    operation.GetSource(0) is Operand { Type: OperandType.Constant } memory && memory.Value == localMemory)
                {
                    if (operation.Inst is not (Instruction.Load or Instruction.Store) ||
                        operation.SourcesCount != (operation.Inst == Instruction.Load ? 2 : 3))
                    {
                        throw new InvalidOperationException("Unsupported native local-memory operation.");
                    }
                    Operand relative = result.IAdd(operation.GetSource(1), Const(-(biasBytes / 4)));
                    Operand valid = Label();
                    result.BranchIfTrue(valid, result.ICompareLessUnsigned(relative, Const(lengthBytes / 4)));
                    result.Store(StorageKind.LocalMemory, faultMemory, Const(0), Const(1));
                    result.Return();
                    result.MarkLabel(valid);
                    operation.SetSource(1, relative);
                }
                result.Add(operation);
            }
            return result.GetOperations();
        }

        // What a native function, with everything it calls, may read and may write of the shared bank
        public sealed class Summary
        {
            public readonly HashSet<int> Reads = new(), Writes = new(), Calls = new();
        }

        // Per function, closed over its callees. Function 0 (the driver) is not native and gets no summary.
        public static Summary[] Summarize(IReadOnlyList<Operation[]> functions)
        {
            Summary[] summaries = new Summary[functions.Count];
            for (int i = 1; i < functions.Count; i++)
            {
                Summary summary = summaries[i] = new();
                foreach (Operation operation in functions[i])
                {
                    for (int index = 0; index < operation.SourcesCount; index++)
                    {
                        if (operation.GetSource(index) is Operand { Type: OperandType.Register } source && Slot(source.GetRegister()) is int slot and >= 0)
                            summary.Reads.Add(slot);
                    }
                    for (int index = 0; index < operation.DestsCount; index++)
                    {
                        if (operation.GetDest(index) is Operand { Type: OperandType.Register } destination && Slot(destination.GetRegister()) is int slot and >= 0)
                            summary.Writes.Add(slot);
                    }
                    if (operation.Inst == Instruction.Call && operation.SourcesCount == 1 &&
                        operation.GetSource(0) is Operand { Type: OperandType.Constant } target)
                    {
                        if (target.Value <= 0 || target.Value >= functions.Count)
                            throw new InvalidOperationException("Native calls require a direct void target and shared architectural state.");
                        summary.Calls.Add(target.Value);
                    }
                }
            }
            for (bool changed = true; changed;)
            {
                changed = false;
                for (int i = 1; i < functions.Count; i++)
                {
                    foreach (int callee in summaries[i].Calls)
                    {
                        int before = summaries[i].Reads.Count + summaries[i].Writes.Count;
                        summaries[i].Reads.UnionWith(summaries[callee].Reads);
                        summaries[i].Writes.UnionWith(summaries[callee].Writes);
                        changed |= summaries[i].Reads.Count + summaries[i].Writes.Count != before;
                    }
                }
            }
            return summaries;
        }

        // summaries: a call publishes only the slots its callee may read or write, and imports only those it may write.
        // A callee that writes a slot on some paths flushes its imported value on the others, so may-writes are published too.
        public static Operation[] Lower(Operation[] code, int stateMemory, int faultMemory = -1, Summary[] summaries = null)
        {
            SortedSet<int> written = new();
            foreach (Operation operation in code)
            {
                for (int index = 0; index < operation.SourcesCount; index++)
                {
                    if (operation.GetSource(index).Type == OperandType.Register)
                    {
                        _ = Slot(operation.GetSource(index).GetRegister());
                    }
                }
                for (int index = 0; index < operation.DestsCount; index++)
                {
                    if (operation.GetDest(index) is Operand { Type: OperandType.Register } destination)
                    {
                        int slot = Slot(destination.GetRegister());
                        if (slot >= 0) written.Add(slot);
                    }
                }
            }

            List<Operation> result = new();
            void Import(HashSet<int> only = null)
            {
                for (int slot = 0; slot < Words; slot++)
                {
                    if (only != null && !only.Contains(slot)) continue;
                    result.Add(new Operation(Instruction.Load, StorageKind.LocalMemory,
                        Register(FromSlot(slot)), Const(stateMemory), Const(slot)));
                }
            }
            void Flush(Summary callee = null)
            {
                foreach (int slot in written)
                {
                    if (callee != null && !callee.Reads.Contains(slot) && !callee.Writes.Contains(slot)) continue;
                    result.Add(new Operation(Instruction.Store, StorageKind.LocalMemory,
                        null, Const(stateMemory), Const(slot), Register(FromSlot(slot))));
                }
            }

            // Before the first label: a back edge to native entry must not
            // reload the bank halfway through execution of this function.
            Import();
            foreach (Operation operation in code)
            {
                if (operation.Inst == Instruction.Discard)
                {
                    throw new InvalidOperationException("A callable native function cannot discard its invocation.");
                }
                if (operation.Inst == Instruction.Call)
                {
                    if (operation.DestsCount != 0 || operation.SourcesCount != 1 ||
                        operation.GetSource(0).Type != OperandType.Constant || operation.GetSource(0).Value <= 0)
                    {
                        throw new InvalidOperationException("Native calls require a direct void target and shared architectural state.");
                    }
                    Summary callee = summaries != null && operation.GetSource(0).Value < summaries.Length ? summaries[operation.GetSource(0).Value] : null;
                    Flush(callee);
                    result.Add(operation);
                    Import(callee?.Writes);
                    if (faultMemory >= 0)
                    {
                        Operand fault = Local(), valid = Label();
                        result.Add(new Operation(Instruction.Load, StorageKind.LocalMemory, fault, Const(faultMemory), Const(0)));
                        result.Add(new Operation(Instruction.BranchIfFalse, valid, fault));
                        // A fault aborts the launch (RayTracingDriver): no shader reads the bank after it
                        result.Add(new Operation(Instruction.Return, null));
                        result.Add(new Operation(Instruction.MarkLabel, valid));
                    }
                }
                else if (operation.Inst == Instruction.Return)
                {
                    if (operation.DestsCount != 0 || operation.SourcesCount != 0)
                    {
                        throw new InvalidOperationException("Native returns cannot have C ABI values.");
                    }
                    // Callee-only effects stay in the bank, even for a caller
                    // which writes no architectural registers of its own.
                    // A fault return (CheckLocalMemory: the fault word set just before) aborts the launch, so it publishes nothing.
                    if (!(faultMemory >= 0 && result.Count > 0 && result[^1] is Operation
                        {
                            Inst: Instruction.Store, StorageKind: StorageKind.LocalMemory, SourcesCount: 3,
                        } fault && fault.GetSource(0) is { Type: OperandType.Constant } id && id.Value == faultMemory &&
                        fault.GetSource(2) is { Type: OperandType.Constant } faultCode && faultCode.Value != 0)) Flush();
                    result.Add(operation);
                }
                else
                {
                    result.Add(operation);
                }
            }
            return result.ToArray();
        }

        public static void ValidateExits(ControlFlowGraph cfg)
        {
            foreach (BasicBlock block in cfg.PostOrderBlocks)
            {
                if (block.Next == null && block.Branch == null &&
                    block.GetLastOp() is not Operation { Inst: Instruction.Return })
                {
                    throw new InvalidOperationException("A reachable native function exit has no explicit return.");
                }
            }
        }
    }
}
