using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using Ryujinx.Graphics.Shader.Translation.Optimizations;
using System;
using System.Collections.Generic;
using System.Linq;
using static Ryujinx.Graphics.Shader.IntermediateRepresentation.OperandHelper;

namespace Ryujinx.Graphics.Shader.Translation
{
    // Recognize native current-hit accessors from their SSA provenance. Native
    // AS storage is opaque: no GPU address, address range, shader name or code
    // offset selects an intrinsic. The caller owns the CFGs for this operation.
    static class RayTracingHitContext
    {
        // Native current-instance accessors use B=root+0x180+64*index,
        // B+8 for ID, B+c for a relative64-byte inverse-record index, and
        // inverse-record+0x10 for three rows of four float components.
        private const ulong InstanceIdAddress = 0x180 + 8;
        private const ulong InverseIndexAddress = 0x180 + 12;
        private const ulong InverseMatrixAddress = 0x180 + 16;
        private const int InstanceRecordBytes = 64;
        private const int HitIdWord = 5, HitInverseMatrixWord = 9, HitObjectToWorldWord = 22;

        public readonly record struct ClosestEntrySeed(int RootLowSlot, int RootHighSlot, int InstanceIndexSlot);
        public sealed record FunctionCfg(int Id, BasicBlock[] Blocks);

        // The caller supplies every possible resumed entry and the complete
        // direct-call target map. Missing targets cannot establish dead state.
        public sealed record CompleteSuccessorSet(
            IReadOnlyList<FunctionCfg> Entries,
            IReadOnlyDictionary<int, FunctionCfg> Functions,
            int FaultMemoryId = -1);

        public readonly record struct Result(int InstanceIdLoads, int MatrixLoads, int[] RemovedBoundarySlots);

        private static InvalidOperationException Unsupported(string reason) =>
            new("Unsupported native current-hit access: " + reason);

        private sealed class Graph
        {
            public readonly BasicBlock[] Blocks;
            public readonly List<(BasicBlock Block, LinkedListNode<INode> Node)> Nodes = new();
            public readonly Dictionary<Operand, INode> Definitions = new();
            public readonly Dictionary<int, Operand> Imports = new();
            private readonly HashSet<INode> _terminalFaultFlushes = new();
            private readonly List<(INode Value, Instruction Inst, Operand[] Sources, Operand[] Dests)> _snapshot = new();
            private readonly Dictionary<BasicBlock, LinkedListNode<INode>[]> _blockOrder = new();

            public Graph(BasicBlock[] blocks, int stateMemory, int faultMemory)
            {
                if (blocks == null || blocks.Length == 0) throw Unsupported("missing SSA CFG");
                Blocks = blocks;
                HashSet<INode> owned = new();
                bool prefix = true;
                foreach (BasicBlock block in blocks)
                {
                    if (block == null || _blockOrder.ContainsKey(block)) throw Unsupported("missing or repeated basic block");
                    List<LinkedListNode<INode>> order = new();
                    for (var node = block.Operations.First; node != null; node = node.Next)
                    {
                        order.Add(node);
                        INode value = node.Value;
                        if (!owned.Add(value)) throw Unsupported("a node has multiple owners");
                        Nodes.Add((block, node));
                        Operand[] sources = Sources(value), dests = Dests(value);
                        if (value is Operation { StorageKind: StorageKind.LocalMemory } memory &&
                            sources.Length > 0 && IsConstant(sources[0], stateMemory) &&
                            (memory.Inst is not (Instruction.Load or Instruction.Store) ||
                             sources.Length != (memory.Inst == Instruction.Load ? 2 : 3) ||
                             sources[1].Type != OperandType.Constant || (uint)sources[1].Value >= NativeFunctionState.Words))
                            throw Unsupported("architectural bank access is not a constant slot load/store");
                        foreach (Operand dest in dests)
                        {
                            if (dest.Type == OperandType.Label && value is Operation branch &&
                                branch.Inst is Instruction.Branch or Instruction.BranchIfTrue or Instruction.BranchIfFalse) continue;
                            if (dest.Type != OperandType.LocalVariable || dest.AsgOp != value ||
                                !Definitions.TryAdd(dest, value)) throw Unsupported("CFG is not ordinary renamed SSA");
                        }
                        _snapshot.Add((value, value is Operation op ? op.Inst : 0, sources, dests));
                        if (prefix && value is Operation { Inst: Instruction.Load, StorageKind: StorageKind.LocalMemory } load &&
                            sources.Length == 2 && IsConstant(sources[0], stateMemory) &&
                            sources[1].Type == OperandType.Constant && (uint)sources[1].Value < NativeFunctionState.Words && dests.Length == 1)
                        {
                            if (!Imports.TryAdd(sources[1].Value, dests[0])) throw Unsupported("duplicate entry import");
                        }
                        else prefix = false;
                    }
                    _blockOrder.Add(block, order.ToArray());
                    // Checked native memory and formatted stores fault-return
                    // before the driver can resume any shader. Only the exact
                    // private-bank flush tail is unobservable on that path;
                    // retain all real stores and runtime fault/exit guards.
                    if (faultMemory >= 0 && block.GetLastOp() is Operation { Inst: Instruction.Return, SourcesCount: 0, DestsCount: 0 })
                    {
                        List<(INode Node, int Slot, Operand Value)> flushes = new();
                        var prior = block.Operations.Last.Previous;
                        while (prior?.Value is Operation { Inst: Instruction.Store, StorageKind: StorageKind.LocalMemory } store &&
                               TryStateSlot(store, stateMemory, out int fslot))
                        {
                            flushes.Add((prior.Value, fslot, store.GetSource(2))); prior = prior.Previous;
                        }
                        if (prior?.Value is Operation { Inst: Instruction.Store, StorageKind: StorageKind.LocalMemory, SourcesCount: 3 } fault &&
                            IsConstant(fault.GetSource(0), faultMemory) && IsConstant(fault.GetSource(1), 0) &&
                            fault.GetSource(2).Type == OperandType.Constant && fault.GetSource(2).Value != 0)
                        {
                            foreach (var f in flushes) _terminalFaultFlushes.Add(f.Node);
                        }
                        else if (flushes.Any(f => f.Slot == 21 && TryEvalConst(f.Value, out int action) && action == -7))
                        {
                            // Terminal RayGen completion (R21 = -7): the driver returns immediately
                            // and never reads any other architectural register slot after this return.
                            foreach (var f in flushes) if (f.Slot != 21) _terminalFaultFlushes.Add(f.Node);
                        }
                    }
                }
                foreach (var (_, node) in Nodes)
                {
                    foreach (Operand source in Sources(node.Value))
                    {
                        if (source.Type == OperandType.LocalVariable && !Definitions.ContainsKey(source))
                            throw Unsupported("SSA source belongs to another function or has no definition");
                    }
                }
            }

            public void ValidateUnchanged()
            {
                foreach (var (block, order) in _blockOrder)
                {
                    var current = block.Operations.First;
                    foreach (var expected in order)
                    {
                        if (current != expected) throw Unsupported("SSA operation order changed during analysis");
                        current = current.Next;
                    }
                    if (current != null) throw Unsupported("SSA operation inserted during analysis");
                }
                for (int i = 0; i < Nodes.Count; i++)
                {
                    var (block, node) = Nodes[i];
                    var (value, inst, sources, dests) = _snapshot[i];
                    if (node.List != block.Operations || node.Value != value ||
                        (node.Value is Operation op ? op.Inst : 0) != inst ||
                        !Sources(node.Value).SequenceEqual(sources) || !Dests(node.Value).SequenceEqual(dests))
                        throw Unsupported("SSA graph changed during analysis");
                }
            }

            public HashSet<Operand> Needed(HashSet<INode> deleted = null, HashSet<INode> replaced = null, bool ignoreTerminalFaultFlushes = false)
            {
                HashSet<Operand> needed = new();
                Stack<Operand> work = new();
                foreach (var (_, node) in Nodes)
                {
                    if (deleted?.Contains(node.Value) != true && (!ignoreTerminalFaultFlushes || !_terminalFaultFlushes.Contains(node.Value)) && IsObservable(node.Value))
                        foreach (Operand source in Sources(node.Value)) work.Push(source);
                }
                while (work.TryPop(out Operand value))
                {
                    if (!needed.Add(value) || !Definitions.TryGetValue(value, out INode definition) ||
                        deleted?.Contains(definition) == true || replaced?.Contains(definition) == true) continue;
                    foreach (Operand source in Sources(definition)) work.Push(source);
                }
                return needed;
            }

            public HashSet<int> LiveInputs(int stateMemory)
            {
                if (Imports.Count != NativeFunctionState.Words) throw Unsupported("incomplete native entry import bank");
                HashSet<Operand> needed = Needed(ignoreTerminalFaultFlushes: true);
                foreach (var (block, node) in Nodes)
                {
                    if (node.Value is not Operation { Inst: Instruction.Call }) continue;
                    HashSet<int> flushed = new();
                    for (var prior = node.Previous; prior != null; prior = prior.Previous)
                    {
                        if (prior.Value is not Operation { Inst: Instruction.Store, StorageKind: StorageKind.LocalMemory } store) break;
                        if (TryStateSlot(store, stateMemory, out int slot)) flushed.Add(slot);
                    }
                    // A call both consumes and preserves shared state. Even a
                    // callee which never reads a slot may leave it for its
                    // caller's reimport. All unflushed slots remain live here.
                    foreach (var (slot, value) in Imports) if (!flushed.Contains(slot)) needed.Add(value);
                }
                return Imports.Where(x => needed.Contains(x.Value)).Select(x => x.Key).ToHashSet();
            }
        }

        private static Operand[] Sources(INode node) => Enumerable.Range(0, node.SourcesCount).Select(node.GetSource).ToArray();
        private static Operand[] Dests(INode node) => Enumerable.Range(0, node.DestsCount).Select(node.GetDest).Where(x => x != null).ToArray();
        private static bool IsConstant(Operand operand, int value) => operand.Type == OperandType.Constant && operand.Value == value;
        private static bool TryEvalConst(Operand operand, out int value, int depth = 0)
        {
            value = 0;
            if (depth > 8 || operand == null) return false;
            if (operand.Type == OperandType.Constant) { value = operand.Value; return true; }
            if (operand.Type == OperandType.LocalVariable && operand.AsgOp is Operation op)
            {
                if (op.Inst == Instruction.Copy) return TryEvalConst(op.GetSource(0), out value, depth + 1);
                if (op.Inst == Instruction.Add && TryEvalConst(op.GetSource(0), out int a, depth + 1) && TryEvalConst(op.GetSource(1), out int b, depth + 1)) { value = unchecked(a + b); return true; }
                if (op.Inst == Instruction.Multiply && TryEvalConst(op.GetSource(0), out int ma, depth + 1) && TryEvalConst(op.GetSource(1), out int mb, depth + 1)) { value = unchecked(ma * mb); return true; }
                if (op.Inst == Instruction.BitwiseOr && TryEvalConst(op.GetSource(0), out int oa, depth + 1) && TryEvalConst(op.GetSource(1), out int ob, depth + 1)) { value = oa | ob; return true; }
            }
            return false;
        }
        private static bool IsObservable(INode node) => node.DestsCount == 0 || node is Operation op &&
            (op.Inst & Instruction.Mask) is Instruction.Branch or Instruction.BranchIfTrue or Instruction.BranchIfFalse or
            Instruction.Return or Instruction.Discard or Instruction.Call or Instruction.ImageAtomic or
            Instruction.AtomicAdd or Instruction.AtomicAnd or Instruction.AtomicCompareAndSwap or
            Instruction.AtomicMaxS32 or Instruction.AtomicMaxU32 or Instruction.AtomicMinS32 or
            Instruction.AtomicMinU32 or Instruction.AtomicOr or Instruction.AtomicSwap or Instruction.AtomicXor;

        private static bool IsGlobal(StorageKind storage) => storage is StorageKind.GlobalMemory or
            StorageKind.GlobalMemoryS8 or StorageKind.GlobalMemoryS16 or StorageKind.GlobalMemoryU8 or
            StorageKind.GlobalMemoryU16 or StorageKind.GlobalMemoryVector;

        private static bool TryStateSlot(Operation operation, int stateMemory, out int slot)
        {
            slot = -1;
            if (operation.SourcesCount != 3 || !IsConstant(operation.GetSource(0), stateMemory) ||
                operation.GetSource(1).Type != OperandType.Constant) return false;
            slot = operation.GetSource(1).Value;
            return (uint)slot < NativeFunctionState.Words;
        }

        private enum ExprKind { Constant, Value, Add, Multiply, Carry, PredicateCarry, Truth01, Compare, HighMultiply, Phi, Cycle, And, Or }
        private sealed record Expr(ExprKind Kind, uint Value, int[] Args);

        // Interned bit-vector expressions keep equality structural and avoid
        // exponential expression trees. Addition and carry are modulo32; a
        // recognized pair explicitly proves the corresponding modulo64 value.
        private sealed class Expressions
        {
            private readonly Dictionary<(ExprKind, uint, string), int> _intern = new();
            private readonly Dictionary<Operand, int> _memo = new(), _ids = new();
            private readonly Dictionary<Operand, Operand> _aliases = new();
            private readonly HashSet<Operand> _busy = new();
            private readonly List<Expr> _expressions = new();
            public Expr this[int index] => _expressions[index];
            public void AddAlias(Operand loadDest, Operand storedValue) => _aliases[loadDest] = storedValue;
            public (int Base, uint Offset) SplitBaseOffset(int exprId)
            {
                Expr expr = this[exprId];
                if (expr.Kind == ExprKind.Add)
                {
                    uint constant = 0;
                    List<int> rest = new();
                    foreach (int term in expr.Args)
                    {
                        if (ConstantValue(term) is uint c) constant = unchecked(constant + c);
                        else rest.Add(term);
                    }
                    int b = rest.Count == 0 ? Constant(0) : rest.Count == 1 ? rest[0] : Intern(ExprKind.Add, 0, rest.ToArray());
                    return (b, constant);
                }
                return (exprId, 0);
            }
            private int Id(Operand value)
            {
                if (!_ids.TryGetValue(value, out int id)) _ids.Add(value, id = _ids.Count);
                return id;
            }
            public int Intern(ExprKind kind, uint value, params int[] args)
            {
                var key = (kind, value, string.Join(',', args));
                if (!_intern.TryGetValue(key, out int id))
                {
                    _intern.Add(key, id = _expressions.Count);
                    _expressions.Add(new Expr(kind, value, args));
                }
                return id;
            }
            public int Constant(uint value) => Intern(ExprKind.Constant, value);
            public uint? ConstantValue(int expression) => this[expression].Kind == ExprKind.Constant ? this[expression].Value : null;
            public int Add(params int[] values)
            {
                List<int> terms = new(); uint constant = 0;
                foreach (int value in values)
                {
                    foreach (int term in this[value].Kind == ExprKind.Add ? this[value].Args : [value])
                    {
                        if (ConstantValue(term) is uint c) constant = unchecked(constant + c);
                        else terms.Add(term);
                    }
                }
                if (constant != 0) terms.Add(Constant(constant));
                if (terms.Count == 0) return Constant(0);
                if (terms.Count == 1) return terms[0];
                terms.Sort(); return Intern(ExprKind.Add, 0, terms.ToArray());
            }
            public int Carry(int a, int b)
            {
                uint? ca = ConstantValue(a), cb = ConstantValue(b);
                if (ca == 0 || cb == 0) return Constant(0);
                if (ca.HasValue && cb.HasValue) return Constant((uint)(((ulong)ca.Value + cb.Value) >> 32));
                return Intern(ExprKind.Carry, 0, Math.Min(a, b), Math.Max(a, b));
            }
            private int? Remainder(int total, int part)
            {
                List<int> a = new(this[total].Kind == ExprKind.Add ? this[total].Args : [total]);
                int[] b = this[part].Kind == ExprKind.Add ? this[part].Args : [part];
                uint constant = 0;
                foreach (int term in a) if (ConstantValue(term) is uint c) constant = unchecked(constant + c);
                a.RemoveAll(x => ConstantValue(x).HasValue);
                foreach (int term in b)
                {
                    if (ConstantValue(term) is uint c) constant = unchecked(constant - c);
                    else if (!a.Remove(term)) return null;
                }
                a.Add(Constant(constant)); return Add(a.ToArray());
            }
            private int Predicate(int expression)
            {
                if (ConstantValue(expression) is uint value) return Constant(value != 0 ? uint.MaxValue : 0);
                if (this[expression].Kind is ExprKind.PredicateCarry or ExprKind.Compare) return expression;
                if (this[expression].Kind == ExprKind.Truth01) return Predicate(this[expression].Args[0]);
                if (this[expression].Kind == ExprKind.Carry) return Intern(ExprKind.PredicateCarry, 0, expression);
                return Intern(ExprKind.Compare, (uint)Instruction.CompareNotEqual, expression, Constant(0));
            }
            private int Truth01(int predicate)
            {
                if (ConstantValue(predicate) is uint value) return Constant(value != 0 ? 1u : 0u);
                if (this[predicate].Kind == ExprKind.PredicateCarry) return this[predicate].Args[0];
                if (this[predicate].Kind is ExprKind.Carry or ExprKind.Truth01) return predicate;
                return Intern(ExprKind.Truth01, 0, Predicate(predicate));
            }

            public int Get(Operand value)
            {
                if (_memo.TryGetValue(value, out int cached)) return cached;
                if (!_busy.Add(value)) return Intern(ExprKind.Cycle, (uint)Id(value));
                int result;
                if (_aliases.TryGetValue(value, out Operand aliased)) result = Get(aliased);
                else if (value.Type == OperandType.Constant) result = Constant(unchecked((uint)value.Value));
                else if (value.AsgOp is PhiNode phi)
                {
                    int[] sources = Sources(phi).Select(Get).ToArray();
                    result = sources.Length > 0 && sources.All(x => x == sources[0]) ? sources[0] : Intern(ExprKind.Phi, (uint)Id(value));
                }
                else if (value.AsgOp is Operation op)
                {
                    // Loads are opaque scalar values. In particular, a custom
                    // ID used for an SSBO address does not become an AS pointer.
                    int[] s = op.Inst is Instruction.Copy or Instruction.Add or Instruction.Multiply or
                        Instruction.MultiplyHighS32 or Instruction.MultiplyHighU32 or Instruction.BitwiseNot or
                        Instruction.BitwiseAnd or Instruction.BitwiseOr or Instruction.CompareLessU32 or
                        Instruction.CompareNotEqual or Instruction.ConditionalSelect ? Sources(op).Select(Get).ToArray() : [];
                    uint? a = s.Length > 0 ? ConstantValue(s[0]) : null;
                    uint? b = s.Length > 1 ? ConstantValue(s[1]) : null;
                    result = Intern(ExprKind.Value, (uint)Id(value));
                    switch (op.Inst)
                    {
                        case Instruction.Copy: result = s[0]; break;
                        case Instruction.Add: result = Add(s); break;
                        case Instruction.Multiply:
                            result = a == 0 || b == 0 ? Constant(0) : a == 1 ? s[1] : b == 1 ? s[0] :
                                a.HasValue && b.HasValue ? Constant(unchecked(a.Value * b.Value)) :
                                Intern(ExprKind.Multiply, 0, Math.Min(s[0], s[1]), Math.Max(s[0], s[1])); break;
                        case Instruction.MultiplyHighS32:
                        case Instruction.MultiplyHighU32:
                            result = Intern(ExprKind.HighMultiply, (uint)op.Inst, s); break;
                        case Instruction.BitwiseNot when a.HasValue: result = Constant(~a.Value); break;
                        case Instruction.BitwiseAnd:
                        case Instruction.BitwiseOr:
                            result = a.HasValue && b.HasValue ? Constant(op.Inst == Instruction.BitwiseAnd ? a.Value & b.Value : a.Value | b.Value) :
                                op.Inst == Instruction.BitwiseOr && a == 0 ? s[1] : op.Inst == Instruction.BitwiseOr && b == 0 ? s[0] :
                                op.Inst == Instruction.BitwiseAnd && a == uint.MaxValue ? s[1] : op.Inst == Instruction.BitwiseAnd && b == uint.MaxValue ? s[0] :
                                Intern(op.Inst == Instruction.BitwiseAnd ? ExprKind.And : ExprKind.Or, 0, Math.Min(s[0], s[1]), Math.Max(s[0], s[1])); break;
                        case Instruction.CompareLessU32:
                            result = s[0] == s[1] ? Constant(0) : a.HasValue && b.HasValue ? Constant(a.Value < b.Value ? uint.MaxValue : 0) :
                                Remainder(s[0], s[1]) is int rest ? Predicate(Carry(s[1], rest)) : Intern(ExprKind.Compare, (uint)op.Inst, s); break;
                        case Instruction.CompareNotEqual when b == 0 &&
                            this[s[0]].Kind is ExprKind.Carry or ExprKind.Truth01 or ExprKind.PredicateCarry or ExprKind.Compare:
                            result = Predicate(s[0]); break;
                        // IR bool->integer reinterpretation uses 0xffffffff,
                        // whereas an address carry is exactly0/1. Do not erase
                        // the explicit select which establishes that contract.
                        case Instruction.ConditionalSelect when ConstantValue(s[1]) == 1 && ConstantValue(s[2]) == 0:
                            result = Truth01(s[0]); break;
                        case Instruction.ConditionalSelect when a.HasValue: result = a.Value != 0 ? s[1] : s[2]; break;
                    }
                }
                else result = Intern(ExprKind.Value, (uint)Id(value));
                _busy.Remove(value); _memo.Add(value, result); return result;
            }
        }

        private readonly record struct Wide(int Root, int Instance, Operation Delta, int DeltaScale, ulong Constant)
        {
            public bool TryAdd(Wide other, out Wide result)
            {
                result = default;
                if (Delta != null && other.Delta != null && Delta != other.Delta) return false;
                long root = (long)Root + other.Root;
                long instance = (long)Instance + other.Instance, deltaScale = (long)DeltaScale + other.DeltaScale;
                if (root is < 0 or > 1 || instance is < int.MinValue or > int.MaxValue ||
                    deltaScale is < int.MinValue or > int.MaxValue) return false;
                result = new Wide((int)root, (int)instance, Delta ?? other.Delta,
                    (int)deltaScale, unchecked(Constant + other.Constant));
                return true;
            }
        }

        private sealed class Analysis
        {
            private readonly Graph _graph;
            private readonly Expressions _expressions = new();
            private readonly Dictionary<(int, int), Wide> _pairs = new();
            private readonly Dictionary<int, List<(int High, Wide Value)>> _byLow = new();
            private readonly Dictionary<int, Operation> _deltas = new();
            private readonly HashSet<int> _seedCarries = new();
            private readonly Dictionary<INode, (int MemId, int AddrExpr)> _sharedSpillStores = new();
            private readonly Dictionary<INode, (int MemId, int AddrExpr, BasicBlock StoreBlock, Operand Value)> _sharedSpillLoads = new();
            private readonly Operand _rootLow, _rootHigh;
            private readonly int _instance;
            private bool _changed;
            public readonly Dictionary<INode, int> Replacements = new();
            public readonly HashSet<INode> Deleted = new(), DeadCone = new(), Kept = new();
            public readonly SortedSet<int> RemovedSlots = new();

            public Analysis(Graph graph, ClosestEntrySeed seed)
            {
                _graph = graph;
                if (!graph.Imports.TryGetValue(seed.RootLowSlot, out _rootLow) ||
                    !graph.Imports.TryGetValue(seed.RootHighSlot, out _rootHigh) ||
                    !graph.Imports.TryGetValue(seed.InstanceIndexSlot, out Operand instance) ||
                    new[] { seed.RootLowSlot, seed.RootHighSlot, seed.InstanceIndexSlot }.Distinct().Count() != 3)
                    throw Unsupported("missing or aliased closest entry seeds");
                IndexSharedSpills();
                _instance = _expressions.Get(instance);
                Put(_expressions.Get(_rootLow), _expressions.Get(_rootHigh), new Wide(1, 0, null, 0, 0));
            }
            // NVIDIA's compiler can spill R18/R19/R40 to thread-private shared memory
            // (STS/LDS at [base + constOffset]). When a function has no workgroup
            // barrier and all shared stores target distinct constant offsets from one
            // base expression, forward each unique slot store to matching loads.
            private static (Operand Base, uint Offset) SplitSharedWordAddr(Operand addr)
            {
                // InstEmitMemory lowers STS/LDS [base + imm] to word index:
                // ShiftRightU32(Add(base, imm), 2) or ShiftRightU32(base, 2).
                if (addr.AsgOp is Operation { Inst: Instruction.Copy } cp) return SplitSharedWordAddr(cp.GetSource(0));
                if (addr.AsgOp is Operation { Inst: Instruction.ShiftRightU32 } shr &&
                    shr.GetSource(1).Type == OperandType.Constant && shr.GetSource(1).Value == 2)
                {
                    Operand byteAddr = shr.GetSource(0);
                    if (byteAddr.AsgOp is Operation { Inst: Instruction.Add } add)
                    {
                        if (add.GetSource(1).Type == OperandType.Constant)
                            return (add.GetSource(0), unchecked((uint)add.GetSource(1).Value));
                        if (add.GetSource(0).Type == OperandType.Constant)
                            return (add.GetSource(1), unchecked((uint)add.GetSource(0).Value));
                    }
                    return (byteAddr, 0);
                }
                return (addr, 0);
            }
            private void IndexSharedSpills()
            {
                if (_graph.Nodes.Any(x => x.Node.Value is Operation { Inst: Instruction.Barrier })) return;
                Dictionary<(int MemId, int BaseExpr, uint Off), (BasicBlock Block, Operation Store, int BaseId)> stores = new();
                Dictionary<int, int> baseByMem = new();
                foreach (var (block, node) in _graph.Nodes)
                {
                    if (node.Value is not Operation { StorageKind: StorageKind.SharedMemory } op) continue;
                    if (op.Inst == Instruction.Store)
                    {
                        if (op.SourcesCount != 3 || op.GetSource(0).Type != OperandType.Constant) return;
                        int memId = op.GetSource(0).Value;
                        var (baseOp, off) = SplitSharedWordAddr(op.GetSource(1));
                        int baseExpr = _expressions.Get(baseOp);
                        if (off == 0)
                        {
                            var split = _expressions.SplitBaseOffset(baseExpr);
                            baseExpr = split.Base; off = split.Offset;
                        }
                        if (baseByMem.TryGetValue(memId, out int existingBase) && existingBase != baseExpr) return;
                        baseByMem[memId] = baseExpr;
                        if (!stores.TryAdd((memId, baseExpr, off), (block, op, baseExpr))) return;
                    }
                    else if (op.Inst != Instruction.Load) return;
                }
                if (stores.Count == 0) return;
                foreach (var ((memId, baseExpr, off), (_, store, _)) in stores)
                    _sharedSpillStores[store] = (memId, (int)off);
                foreach (var (_, node) in _graph.Nodes)
                {
                    if (node.Value is Operation { Inst: Instruction.Load, StorageKind: StorageKind.SharedMemory } load &&
                        load.SourcesCount == 2 && load.GetSource(0).Type == OperandType.Constant && load.Dest != null)
                    {
                        int memId = load.GetSource(0).Value;
                        var (baseOp, off) = SplitSharedWordAddr(load.GetSource(1));
                        int baseExpr = _expressions.Get(baseOp);
                        if (off == 0)
                        {
                            var split = _expressions.SplitBaseOffset(baseExpr);
                            baseExpr = split.Base; off = split.Offset;
                        }
                        if (stores.TryGetValue((memId, baseExpr, off), out var entry))
                        {
                            Operand stored = entry.Store.GetSource(2);
                            _expressions.AddAlias(load.Dest, stored);
                            _sharedSpillLoads[load] = (memId, (int)off, entry.Block, stored);
                        }
                    }
                }
            }
            private void Put(int low, int high, Wide value)
            {
                if (_pairs.TryGetValue((low, high), out Wide old))
                {
                    if (old != value) throw Unsupported("ambiguous typed pointer pair");
                    return;
                }
                _pairs.Add((low, high), value);
                if (!_byLow.TryGetValue(low, out var list)) _byLow.Add(low, list = new());
                list.Add((high, value)); _changed = true;
            }
            private (int High, Wide Value)[] Options(int low)
            {
                List<(int, Wide)> result = _byLow.TryGetValue(low, out var list) ? new(list) : new();
                if (_expressions.ConstantValue(low) is uint c) result.Add((_expressions.Constant(0), new Wide(0, 0, null, 0, c)));
                return result.ToArray();
            }
            private void Discover()
            {
                Expressions e = _expressions;
                foreach (var (_, node) in _graph.Nodes)
                {
                    if (node.Value is not Operation op || op.Inst is not (Instruction.MultiplyHighS32 or Instruction.MultiplyHighU32)) continue;
                    int a = e.Get(op.GetSource(0)), b = e.Get(op.GetSource(1));
                    foreach (var (scalar, scale) in new[] { (a, b), (b, a) })
                    {
                        if (e.ConstantValue(scale) != InstanceRecordBytes) continue;
                        Wide? value = scalar == _instance && op.Inst == Instruction.MultiplyHighS32 ? new Wide(0, InstanceRecordBytes, null, 0, 0) :
                            _deltas.TryGetValue(scalar, out Operation delta) && op.Inst == Instruction.MultiplyHighU32 ? new Wide(0, 0, delta, InstanceRecordBytes, 0) : null;
                        if (value.HasValue) Put(e.Intern(ExprKind.Multiply, 0, Math.Min(a, b), Math.Max(a, b)), e.Get(op.Dest), value.Value);
                    }
                }
                for (int iteration = 0; iteration <= _graph.Nodes.Count; iteration++)
                {
                    _changed = false;
                    foreach (var (_, node) in _graph.Nodes)
                    {
                        if (node.Value is not Operation { Inst: Instruction.Add } add) continue;
                        int a = e.Get(add.GetSource(0)), b = e.Get(add.GetSource(1));
                        foreach (var (ha, va) in Options(a)) foreach (var (hb, vb) in Options(b))
                            if (va.TryAdd(vb, out Wide result))
                            {
                                int carry = e.Carry(a, b);
                                Put(e.Get(add.Dest), e.Add(ha, hb, carry), result);
                                // Record carries of real AS-offset adds whose inputs come only
                                // from R18, R40 and constants (no loaded delta, single root).
                                if (result.Root == 1 && result.Delta == null && e[carry].Kind == ExprKind.Carry)
                                    _seedCarries.Add(carry);
                            }
                    }
                    if (!_changed) return;
                }
                throw Unsupported("pointer analysis did not converge");
            }
            // A 0/1 carry or its predicate from an actual AS-offset Add discovered above.
            private bool IsSeedCarry(Operand value)
            {
                int id = _expressions.Get(value);
                if (_expressions[id].Kind == ExprKind.PredicateCarry) id = _expressions[id].Args[0];
                return _seedCarries.Contains(id);
            }
            private Wide? Address(Operation operation) => operation.SourcesCount >= 2 &&
                _pairs.TryGetValue((_expressions.Get(operation.GetSource(0)), _expressions.Get(operation.GetSource(1))), out Wide value) ? value : null;

            public void Run(int stateMemory, HashSet<int> liveSuccessorInputs)
            {
                // Native calls use the shared bank implicitly. Propagating an
                // AS pointer through another callable body requires an explicit
                // interprocedural pointer contract, not an assumed C ABI.
                if (_graph.Nodes.Any(x => x.Node.Value is Operation { Inst: Instruction.Call }))
                    throw Unsupported("closest body transfers through a native call");
                Discover();
                foreach (var (_, node) in _graph.Nodes)
                {
                    if (node.Value is Operation { Inst: Instruction.Load, StorageKind: StorageKind.GlobalMemory } load &&
                        Address(load) is Wide { Root: 1, Instance: InstanceRecordBytes, Delta: null, Constant: InverseIndexAddress })
                        _deltas.Add(_expressions.Get(load.Dest), load);
                }
                Discover();
                foreach (var (_, node) in _graph.Nodes)
                {
                    if (node.Value is not Operation { Inst: Instruction.Load, StorageKind: StorageKind.GlobalMemory } load || Address(load) is not Wide address) continue;
                    if (address is { Root: 1, Instance: InstanceRecordBytes, Delta: null, Constant: InstanceIdAddress }) Replacements.Add(load, HitIdWord);
                    else if (address is { Root: 1, Instance: InstanceRecordBytes, Delta: null } &&
                        address.Constant >= InverseMatrixAddress && address.Constant < InverseMatrixAddress + 48 && (address.Constant & 3) == 0)
                        Replacements.Add(load, HitObjectToWorldWord + (int)((address.Constant - InverseMatrixAddress) / 4));
                    else if (address is { Root: 1, Instance: InstanceRecordBytes, DeltaScale: InstanceRecordBytes } && address.Delta != null &&
                        address.Constant >= InverseMatrixAddress && address.Constant < InverseMatrixAddress + 48 && (address.Constant & 3) == 0)
                        Replacements.Add(load, HitInverseMatrixWord + (int)((address.Constant - InverseMatrixAddress) / 4));
                }
                // Canonicalize a branch condition operand to (exprId, inverted).
                // Also unwraps DeferredAmpereWrites guard-flag phis: Phi(C ? nonZero : 0) != 0 <=> C.
                Dictionary<Operand, (int CondExpr, Operand WhenTrue, Operand WhenFalse)> diamondPhis = new();
                (int ExprId, bool Inverted) CanonicalCond(Operand cond)
                {
                    bool inv = false;
                    for (int d = 0; d < 12; d++)
                    {
                        if (cond.AsgOp is Operation { Inst: Instruction.Copy } cp) { cond = cp.GetSource(0); continue; }
                        if (cond.AsgOp is Operation { Inst: Instruction.BitwiseNot or Instruction.LogicalNot } bn) { cond = bn.GetSource(0); inv = !inv; continue; }
                        if (cond.AsgOp is Operation { Inst: Instruction.CompareNotEqual } ne && ne.GetSource(1).Type == OperandType.Constant && ne.GetSource(1).Value == 0)
                        { cond = ne.GetSource(0); continue; }
                        if (cond.AsgOp is Operation { Inst: Instruction.CompareEqual } eq && eq.GetSource(1).Type == OperandType.Constant && eq.GetSource(1).Value == 0)
                        { cond = eq.GetSource(0); inv = !inv; continue; }
                        if (cond.AsgOp is Operation { Inst: Instruction.ConditionalSelect } sel &&
                            sel.GetSource(1).Type == OperandType.Constant && sel.GetSource(2).Type == OperandType.Constant &&
                            (sel.GetSource(1).Value == 0) != (sel.GetSource(2).Value == 0))
                        {
                            if (sel.GetSource(1).Value == 0) inv = !inv;
                            cond = sel.GetSource(0);
                            continue;
                        }
                        if (diamondPhis.TryGetValue(cond, out var gphi) &&
                            gphi.WhenTrue.Type == OperandType.Constant && gphi.WhenFalse.Type == OperandType.Constant &&
                            (gphi.WhenTrue.Value == 0) != (gphi.WhenFalse.Value == 0))
                        {
                            if (gphi.WhenTrue.Value == 0) inv = !inv;
                            return (gphi.CondExpr, inv);
                        }
                        break;
                    }
                    return (_expressions.Get(cond), inv);
                }
                // Identify single-predicate 1-arm and 2-arm diamond phis and
                // dominator-propagated branch facts so a predicated instruction
                // guarded by P sees only its P-true arm instead of a dead entry
                // register on the !P arm.
                Dictionary<BasicBlock, Dictionary<int, bool>> blockFacts = new();
                BasicBlock[] blocks = _graph.Blocks;
                // Compute immediate dominators via iterative intersection (blocks in RPO).
                Dictionary<BasicBlock, int> blkPos = new();
                for (int i = 0; i < blocks.Length; i++) blkPos[blocks[i]] = i;
                int[] idom = new int[blocks.Length];
                Array.Fill(idom, -1);
                if (blocks.Length > 0) idom[0] = 0;
                int Intersect(int a, int b)
                {
                    while (a != b)
                    {
                        while (a > b) a = idom[a];
                        while (b > a) b = idom[b];
                    }
                    return a;
                }
                bool domChanged = true;
                while (domChanged)
                {
                    domChanged = false;
                    for (int i = 1; i < blocks.Length; i++)
                    {
                        int newIdom = -1;
                        foreach (BasicBlock p in blocks[i].Predecessors)
                        {
                            if (!blkPos.TryGetValue(p, out int pi) || idom[pi] == -1) continue;
                            newIdom = newIdom == -1 ? pi : Intersect(pi, newIdom);
                        }
                        if (newIdom != -1 && idom[i] != newIdom) { idom[i] = newIdom; domChanged = true; }
                    }
                }
                // Detect 1-arm and 2-arm single-predicate diamonds first so
                // CanonicalCond can unwrap guard-flag phis emitted by DeferAmpereWrites.
                bool Dominates(BasicBlock a, BasicBlock b)
                {
                    if (a == b) return true;
                    if (!blkPos.TryGetValue(a, out int ai) || !blkPos.TryGetValue(b, out int bi2)) return false;
                    int cur = bi2;
                    while (cur >= 0 && cur != ai)
                    {
                        if (idom[cur] == cur) return false;
                        cur = idom[cur];
                    }
                    return cur == ai;
                }
                foreach (BasicBlock block in blocks)
                {
                    if (block.Predecessors.Count != 2) continue;
                    int bi = blkPos[block];
                    int hi = idom[bi];
                    if (hi < 0 || hi == bi) continue;
                    BasicBlock header = blocks[hi];
                    if (header.GetLastOp() is not Operation hbr ||
                        hbr.Inst is not (Instruction.BranchIfTrue or Instruction.BranchIfFalse) ||
                        hbr.SourcesCount != 1 || header.Branch == null || header.Next == null || header.Branch == header.Next) continue;
                    BasicBlock ChildOfHeader(BasicBlock p)
                    {
                        if (p == header) return header;
                        if (!blkPos.TryGetValue(p, out int cur) || idom[cur] < 0) return null;
                        while (cur != hi && idom[cur] != hi && idom[cur] >= 0 && idom[cur] != cur) cur = idom[cur];
                        return idom[cur] == hi ? blocks[cur] : null;
                    }
                    BasicBlock p0 = block.Predecessors[0], p1 = block.Predecessors[1];
                    BasicBlock c0 = ChildOfHeader(p0), c1 = ChildOfHeader(p1);
                    if (c0 == null || c1 == null || c0 == c1) continue;
                    bool? p0Taken = c0 == header.Branch ? true : c0 == header.Next ? false :
                                    c0 == header ? (c1 == header.Next ? true : c1 == header.Branch ? false : (bool?)null) : null;
                    bool? p1Taken = c1 == header.Branch ? true : c1 == header.Next ? false :
                                    c1 == header ? (c0 == header.Next ? true : c0 == header.Branch ? false : (bool?)null) : null;
                    if (!p0Taken.HasValue || !p1Taken.HasValue || p0Taken.Value == p1Taken.Value) continue;
                    bool EdgeExclusive(BasicBlock p, BasicBlock c) => c == header || (c.Predecessors.Count == 1 && c.Predecessors[0] == header);
                    if (!EdgeExclusive(p0, c0) || !EdgeExclusive(p1, c1)) continue;
                    var (cExpr, cInv) = CanonicalCond(hbr.GetSource(0));
                    bool p0WhenTrue = (hbr.Inst == Instruction.BranchIfTrue) == p0Taken.Value;
                    if (cInv) p0WhenTrue = !p0WhenTrue;
                    foreach (INode item in block.Operations)
                    {
                        if (item is not PhiNode phi) break;
                        if (phi.SourcesCount == 2 && phi.Dest != null)
                        {
                            BasicBlock b0 = phi.GetBlock(0), b1 = phi.GetBlock(1);
                            Operand v0 = null, v1 = null;
                            if (b0 == p0 || (Dominates(b0, p0) && !Dominates(b0, p1))) { v0 = phi.GetSource(0); v1 = phi.GetSource(1); }
                            else if (b1 == p0 || (Dominates(b1, p0) && !Dominates(b1, p1))) { v0 = phi.GetSource(1); v1 = phi.GetSource(0); }
                            else if (b0 == p1 || (Dominates(b0, p1) && !Dominates(b0, p0))) { v1 = phi.GetSource(0); v0 = phi.GetSource(1); }
                            else if (b1 == p1 || (Dominates(b1, p1) && !Dominates(b1, p0))) { v1 = phi.GetSource(1); v0 = phi.GetSource(0); }
                            if (v0 != null && v1 != null)
                                diamondPhis[phi.Dest] = p0WhenTrue ? (cExpr, v0, v1) : (cExpr, v1, v0);
                        }
                    }
                }
                // Propagate dominating branch facts down the dominator tree.
                Dictionary<int, bool> GetBlockFacts(int idx)
                {
                    if (blockFacts.TryGetValue(blocks[idx], out var cached)) return cached;
                    Dictionary<int, bool> facts = idx > 0 && idom[idx] >= 0 && idom[idx] != idx
                        ? new(GetBlockFacts(idom[idx]))
                        : new();
                    BasicBlock b = blocks[idx];
                    if (b.Predecessors.Count == 1)
                    {
                        BasicBlock pred = b.Predecessors[0];
                        if (pred.GetLastOp() is Operation br &&
                            br.Inst is Instruction.BranchIfTrue or Instruction.BranchIfFalse &&
                            br.SourcesCount == 1)
                        {
                            bool isBranchTaken = pred.Branch == b && pred.Next != b;
                            bool isFallthrough = pred.Next == b && pred.Branch != b;
                            if (isBranchTaken || isFallthrough)
                            {
                                bool truth = br.Inst == Instruction.BranchIfTrue ? isBranchTaken : isFallthrough;
                                var (cExpr, cInv) = CanonicalCond(br.GetSource(0));
                                facts[cExpr] = cInv ? !truth : truth;
                            }
                        }
                    }
                    blockFacts[b] = facts;
                    return facts;
                }
                for (int i = 0; i < blocks.Length; i++) GetBlockFacts(i);
                Operand ResolveWithFacts(BasicBlock block, Operand value, int extraCond = -1, bool extraTruth = false)
                {
                    blockFacts.TryGetValue(block, out var facts);
                    if ((facts == null || facts.Count == 0) && extraCond < 0) return value;
                    for (int depth = 0; depth < 8 && diamondPhis.TryGetValue(value, out var dp); depth++)
                    {
                        bool truth;
                        if (dp.CondExpr == extraCond) truth = extraTruth;
                        else if (facts != null && facts.TryGetValue(dp.CondExpr, out bool bt)) truth = bt;
                        else break;
                        value = truth ? dp.WhenTrue : dp.WhenFalse;
                    }
                    return value;
                }
                Operand ResolveInBlock(BasicBlock block, Operand value) => ResolveWithFacts(block, value);
                HashSet<Operand> taint = new() { _rootLow, _rootHigh };
                bool changed;
                do
                {
                    changed = false;
                    foreach (var (block, node) in _graph.Nodes)
                    {
                        if (Replacements.ContainsKey(node.Value)) continue;
                        bool tainted = false;
                        if (_sharedSpillLoads.TryGetValue(node.Value, out var spillLoad))
                        {
                            tainted = taint.Contains(ResolveInBlock(spillLoad.StoreBlock, spillLoad.Value));
                        }
                        else if (node.Value is PhiNode phi)
                        {
                            if (phi.Dest != null && diamondPhis.TryGetValue(phi.Dest, out var dp))
                            {
                                Operand rt = ResolveWithFacts(block, dp.WhenTrue, dp.CondExpr, true);
                                Operand rf = ResolveWithFacts(block, dp.WhenFalse, dp.CondExpr, false);
                                tainted = taint.Contains(rt) || taint.Contains(rf);
                            }
                            else
                            {
                                for (int i = 0; i < phi.SourcesCount; i++)
                                {
                                    if (taint.Contains(ResolveInBlock(phi.GetBlock(i), phi.GetSource(i)))) { tainted = true; break; }
                                }
                            }
                        }
                        else
                        {
                            foreach (Operand src in Sources(node.Value))
                            {
                                if (taint.Contains(ResolveInBlock(block, src))) { tainted = true; break; }
                            }
                        }
                        if (!tainted) continue;
                        foreach (Operand dest in Dests(node.Value)) changed |= taint.Add(dest);
                    }
                } while (changed);
                foreach (var (_, node) in _graph.Nodes)
                {
                    if (node.Value is Operation { Inst: Instruction.Store, StorageKind: StorageKind.LocalMemory } store &&
                        store.SourcesCount == 3 && taint.Contains(store.GetSource(2)) && TryStateSlot(store, stateMemory, out int slot))
                    {
                        if (!liveSuccessorInputs.Contains(slot)) { Deleted.Add(store); RemovedSlots.Add(slot); continue; }
                        // The driver enters a closest hit with R18:R19 equal to the traced AS
                        // address and R40 the instance's index in the game's own record order,
                        // so the carry out of an AS-offset add computes the console's bit.
                        // It stays as written; an address itself never reaches a successor.
                        if (!IsSeedCarry(store.GetSource(2))) throw Unsupported($"AS-derived boundary slot {slot} is live in a successor");
                        Kept.Add(store);
                    }
                }
                // Drop dead shared-memory register spills of AS-derived values once all
                // real loads using them have been replaced by HitMemory reads.
                foreach (var (storeNode, (memId, addrExpr)) in _sharedSpillStores)
                {
                    Operation st = (Operation)storeNode;
                    if (taint.Contains(st.GetSource(2))) Deleted.Add(storeNode);
                }
                HashSet<Operand> needed = _graph.Needed(Deleted, Replacements.Keys.ToHashSet());
                foreach (var (storeNode, (memId, addrExpr)) in _sharedSpillStores)
                {
                    if (!Deleted.Contains(storeNode)) continue;
                    // If any needed load still reads this shared spill slot, do not delete the store!
                    if (_sharedSpillLoads.Any(kv => kv.Value.MemId == memId && kv.Value.AddrExpr == addrExpr &&
                                                    Dests(kv.Key).Any(needed.Contains)))
                    {
                        Deleted.Remove(storeNode);
                    }
                }
                needed = _graph.Needed(Deleted, Replacements.Keys.ToHashSet());
                foreach (var (block, node) in _graph.Nodes)
                {
                    INode value = node.Value;
                    if (Replacements.ContainsKey(value) || Deleted.Contains(value) || Kept.Contains(value)) continue;
                    bool tainted = _sharedSpillLoads.TryGetValue(value, out var sl)
                        ? taint.Contains(sl.Value)
                        : Sources(value).Any(s => taint.Contains(ResolveInBlock(block, s)));
                    if (!tainted) continue;
                    if (IsObservable(value) || value is Operation { Inst: Instruction.Load } load &&
                        IsGlobal(load.StorageKind) && Dests(value).Any(needed.Contains))
                        throw Unsupported("unrecognized AS-derived observable operation");
                    if (Dests(value).All(x => !needed.Contains(x))) DeadCone.Add(value);
                }
            }
        }

        public static Result Lower(BasicBlock[] closest, int stateMemoryId, int hitMemoryId,
            ClosestEntrySeed seed, CompleteSuccessorSet successors)
        {
            // CFG exits have already been validated by NativeFunctionState;
            // all graphs are renamed SSA from the same ResourceManager. The
            // hit memory is the caller's private U32[22] query-result context.
            if (stateMemoryId < 0 || hitMemoryId < 0 || stateMemoryId == hitMemoryId ||
                successors?.Entries == null || successors.Functions == null || successors.Entries.Count == 0 ||
                successors.FaultMemoryId >= 0 && (successors.FaultMemoryId == stateMemoryId || successors.FaultMemoryId == hitMemoryId))
                throw Unsupported("missing state, hit context or complete successor set");
            Dictionary<BasicBlock[], Graph> graphs = new();
            Dictionary<INode, Graph> owners = new();
            Graph GetGraph(BasicBlock[] blocks)
            {
                if (blocks == null) throw Unsupported("missing function CFG");
                if (graphs.TryGetValue(blocks, out Graph known)) return known;
                Graph graph = new(blocks, stateMemoryId, successors.FaultMemoryId);
                foreach (var (_, node) in graph.Nodes)
                    if (!owners.TryAdd(node.Value, graph)) throw Unsupported("SSA nodes shared by different functions");
                graphs.Add(blocks, graph); return graph;
            }
            HashSet<int> visited = new();
            void ValidateClosure(FunctionCfg function)
            {
                if (function == null || function.Id <= 0 ||
                    !successors.Functions.TryGetValue(function.Id, out FunctionCfg target) || target == null ||
                    target.Id != function.Id || target.Blocks != function.Blocks)
                    throw Unsupported("missing or inconsistent native function target");
                if (!visited.Add(function.Id)) return;
                Graph graph = GetGraph(function.Blocks);
                _ = graph.LiveInputs(stateMemoryId); // Check every reachable helper's import bank too.
                foreach (var (_, node) in graph.Nodes)
                {
                    if (node.Value is Operation transfer && (transfer.Inst == Instruction.Discard ||
                        transfer.Inst == Instruction.Return && (transfer.SourcesCount != 0 || transfer.DestsCount != 0)))
                        throw Unsupported("unsupported native successor transfer");
                    if (node.Value is not Operation { Inst: Instruction.Call } call) continue;
                    if (call.DestsCount != 0 || call.SourcesCount != 1 || call.GetSource(0).Type != OperandType.Constant ||
                        !successors.Functions.TryGetValue(call.GetSource(0).Value, out FunctionCfg callee) ||
                        callee == null || callee.Id != call.GetSource(0).Value)
                        throw Unsupported("missing or malformed direct native call target");
                    ValidateClosure(callee);
                }
            }
            HashSet<int> live = new();
            foreach (FunctionCfg successor in successors.Entries)
            {
                ValidateClosure(successor);
                live.UnionWith(GetGraph(successor.Blocks).LiveInputs(stateMemoryId));
            }
            Graph entry = GetGraph(closest);
            if (entry.Imports.Count != NativeFunctionState.Words) throw Unsupported("incomplete closest entry import bank");
            Analysis analysis = new(entry, seed);
            analysis.Run(stateMemoryId, live);
            // No mutation before all proofs succeed. The private analysis and
            // node snapshots cannot be applied to a later/different SSA graph.
            foreach (Graph graph in graphs.Values) graph.ValidateUnchanged();
            int ids = analysis.Replacements.Values.Count(x => x == HitIdWord);
            int matrices = analysis.Replacements.Count - ids;
            foreach (var (block, node) in entry.Nodes)
            {
                if (analysis.Deleted.Contains(node.Value)) Optimizer.RemoveNode(block, node);
                else if (analysis.Replacements.TryGetValue(node.Value, out int word))
                {
                    Operation old = (Operation)node.Value;
                    foreach (Operand source in Sources(old)) if (source.Type == OperandType.LocalVariable) source.UseOps.Remove(old);
                    node.Value = new Operation(Instruction.Load, StorageKind.LocalMemory, old.Dest, Const(hitMemoryId), Const(word));
                }
            }
            // Remove only the proved-dead AS address cone, including cycles of
            // pure phis. In particular B+c has no synthetic numeric replacement.
            foreach (var (block, node) in entry.Nodes)
            {
                if (node.List == block.Operations && analysis.DeadCone.Contains(node.Value)) Optimizer.RemoveNode(block, node);
            }
            return new Result(ids, matrices, analysis.RemovedSlots.ToArray());
        }
    }
}
