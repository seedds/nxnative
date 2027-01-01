using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using System.Collections.Generic;
using static Ryujinx.Graphics.Shader.IntermediateRepresentation.OperandHelper;

namespace Ryujinx.Graphics.Shader.Translation.Optimizations
{
    // nxnative: NVN2's fragment shader interlock, which GLSLC writes inline into Ampere pixel shaders: the last lane of a warp takes SR_ORDERING_TICKET, waits (LD.U16)
    // until its counter in a driver buffer at c[0][0x650] comes up, and adds to it after the critical section (RED.ADD); a per-warp live-lane mask (LD / ST) lets a
    // diverged warp release once. Metal orders the fragments via raster order groups (FSIBegin -> SPIRV-Cross [[raster_order_group(0)]]), so this SSA pass runs before
    // GlobalToStorage on fragment shaders that read SR_ORDERING_TICKET (FeatureFlags.OrderingTicket):
    //   - global loads / atomics with a dest whose feasible addresses all come from c[0][0x650] become 0 (SR_ORDERING_TICKET reads 0 too, so the wait loop folds away);
    //   - global stores / void atomics whose feasible addresses all come from c[0][0x650] are deleted;
    //   - any remaining c[0][0x650] / c[0][0x654] constant operands become 0 so the shader never reads an unfillable driver slot;
    //   - FSIBegin is inserted at the start of main without FSIEnd: SPIRV-Cross's InterlockedResourceAccessHandler leaves call_stack_is_interlocked false when
    //     control_flow_interlock is set in main, emitting zero raster_order_group(0) attributes whenever Begin/End lies in a branch. In MSL, OpBegin/End emit no body
    //     instructions and only select which SSBOs/storage images receive raster_order_group(0).
    static class AmpereInterlock
    {
        private const int CounterLowWord = 0x650 >> 2;
        private const int CounterHighWord = 0x654 >> 2;
        private const int MaxCondDepth = 16;

        private enum CounterState
        {
            NotCounter = 0,
            Undefined = 1,
            Cycle = 2,
            Counter = 3,
        }

        public static bool RunPass(BasicBlock[] blocks, bool isMain)
        {
            bool found = false;
            bool hasDom = blocks.Length > 0 && blocks[0].ImmediateDominator != null;
            Dictionary<INode, CounterState> memoNoFacts = [];

            foreach (BasicBlock block in blocks)
            {
                Dictionary<Operand, bool> facts = null;
                bool factsComputed = false;
                bool contradictoryFacts = false;
                Dictionary<INode, CounterState> memoWithFacts = null;

                for (LinkedListNode<INode> node = block.Operations.First; node != null;)
                {
                    LinkedListNode<INode> next = node.Next;

                    if (node.Value is Operation operation &&
                        IsGlobalMemory(operation.StorageKind) &&
                        operation.SourcesCount >= 2)
                    {
                        if (!factsComputed)
                        {
                            factsComputed = true;

                            if (hasDom)
                            {
                                facts = CollectDominatingFacts(block, out contradictoryFacts);
                                if (facts != null)
                                {
                                    memoWithFacts = [];
                                }
                            }
                        }

                        if (!contradictoryFacts &&
                            IsGuaranteedCounterLow(operation.GetSource(0), block, facts, memoWithFacts, memoNoFacts, hasDom))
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

        // A constant mask that keeps the address's upper bits (e.g. pointer alignment `& ~3`),
        // rejecting low-bit extraction (`& 3`) and dynamic branchless-select masks (`& dynMask`).
        private static bool IsAlignmentMask(Operand operand)
        {
            return operand is { Type: OperandType.Constant } && (operand.Value & ~0xFFF) != 0;
        }

        private static bool Dominates(BasicBlock dom, BasicBlock block)
        {
            for (BasicBlock cur = block; cur != null;)
            {
                if (cur == dom)
                {
                    return true;
                }

                if (cur.ImmediateDominator == cur)
                {
                    break;
                }

                cur = cur.ImmediateDominator;
            }

            return false;
        }

        private static bool TryGetEdgeCondition(BasicBlock pred, BasicBlock succ, out Operand cond, out bool truth)
        {
            if (pred != succ &&
                pred.Branch != pred.Next &&
                pred.GetLastOp() is Operation br &&
                br.Inst is Instruction.BranchIfTrue or Instruction.BranchIfFalse &&
                br.SourcesCount == 1)
            {
                if (pred.Branch == succ)
                {
                    cond = br.GetSource(0);
                    truth = br.Inst == Instruction.BranchIfTrue;
                    return true;
                }

                if (pred.Next == succ)
                {
                    cond = br.GetSource(0);
                    truth = br.Inst == Instruction.BranchIfFalse;
                    return true;
                }
            }

            cond = null;
            truth = false;
            return false;
        }

        private static Dictionary<Operand, bool> CollectDominatingFacts(BasicBlock block, out bool contradictory)
        {
            contradictory = false;
            Dictionary<Operand, bool> facts = null;
            HashSet<BasicBlock> seen = [];

            for (BasicBlock cur = block; cur != null && seen.Add(cur);)
            {
                if (cur.Predecessors.Count == 1 &&
                    TryGetEdgeCondition(cur.Predecessors[0], cur, out Operand cond, out bool truth))
                {
                    facts ??= [];
                    if (!RecordFact(facts, cond, truth, 0))
                    {
                        contradictory = true;
                        return null;
                    }
                }

                if (cur.ImmediateDominator == cur)
                {
                    break;
                }

                cur = cur.ImmediateDominator;
            }

            return facts;
        }

        private static bool IsBooleanValue(Operand operand, int depth = 0)
        {
            if (operand == null || depth > MaxCondDepth)
            {
                return false;
            }

            if (operand.Type == OperandType.Constant)
            {
                return operand.Value == 0 || operand.Value == -1;
            }

            if (operand.Type != OperandType.LocalVariable || operand.AsgOp is not Operation op)
            {
                return false;
            }

            Instruction baseInst = op.Inst & Instruction.Mask;

            switch (baseInst)
            {
                case Instruction.CompareEqual:
                case Instruction.CompareNotEqual:
                case Instruction.CompareLess:
                case Instruction.CompareLessOrEqual:
                case Instruction.CompareGreater:
                case Instruction.CompareGreaterOrEqual:
                case Instruction.CompareLessU32:
                case Instruction.CompareLessOrEqualU32:
                case Instruction.CompareGreaterU32:
                case Instruction.CompareGreaterOrEqualU32:
                case Instruction.LogicalNot:
                    return true;

                case Instruction.Copy:
                case Instruction.BitwiseNot:
                    return op.SourcesCount >= 1 && IsBooleanValue(op.GetSource(0), depth + 1);

                case Instruction.BitwiseAnd:
                case Instruction.BitwiseOr:
                case Instruction.BitwiseExclusiveOr:
                    return op.SourcesCount >= 2 &&
                           IsBooleanValue(op.GetSource(0), depth + 1) &&
                           IsBooleanValue(op.GetSource(1), depth + 1);

                case Instruction.ConditionalSelect:
                    return op.SourcesCount >= 3 &&
                           IsBooleanValue(op.GetSource(1), depth + 1) &&
                           IsBooleanValue(op.GetSource(2), depth + 1);

                default:
                    return false;
            }
        }

        private static bool TryGetZeroCompareTarget(Operation op, out Operand target)
        {
            if (op.SourcesCount == 2)
            {
                Operand s0 = op.GetSource(0);
                Operand s1 = op.GetSource(1);

                if (s1 is { Type: OperandType.Constant, Value: 0 })
                {
                    target = s0;
                    return true;
                }

                if (s0 is { Type: OperandType.Constant, Value: 0 })
                {
                    target = s1;
                    return true;
                }
            }

            target = null;
            return false;
        }

        private static bool RecordFact(Dictionary<Operand, bool> facts, Operand cond, bool truth, int depth)
        {
            if (cond == null || depth > MaxCondDepth)
            {
                return true;
            }

            if (cond.Type == OperandType.Constant)
            {
                return (cond.Value != 0) == truth;
            }

            if (cond.Type != OperandType.LocalVariable)
            {
                return true;
            }

            if (facts.TryGetValue(cond, out bool existing))
            {
                return existing == truth;
            }

            facts[cond] = truth;

            if (cond.AsgOp is not Operation op)
            {
                return true;
            }

            switch (op.Inst)
            {
                case Instruction.Copy:
                    return op.SourcesCount < 1 || RecordFact(facts, op.GetSource(0), truth, depth + 1);

                case Instruction.LogicalNot:
                    return op.SourcesCount < 1 || RecordFact(facts, op.GetSource(0), !truth, depth + 1);

                case Instruction.BitwiseNot:
                    if (op.SourcesCount >= 1)
                    {
                        Operand inner = op.GetSource(0);
                        if (!truth)
                        {
                            return RecordFact(facts, inner, true, depth + 1);
                        }

                        if (IsBooleanValue(inner))
                        {
                            return RecordFact(facts, inner, false, depth + 1);
                        }
                    }
                    return true;

                case Instruction.CompareNotEqual:
                    return !TryGetZeroCompareTarget(op, out Operand neTarget) || RecordFact(facts, neTarget, truth, depth + 1);

                case Instruction.CompareEqual:
                    return !TryGetZeroCompareTarget(op, out Operand eqTarget) || RecordFact(facts, eqTarget, !truth, depth + 1);

                case Instruction.BitwiseAnd:
                    if (truth && op.SourcesCount >= 2)
                    {
                        return RecordFact(facts, op.GetSource(0), true, depth + 1) &&
                               RecordFact(facts, op.GetSource(1), true, depth + 1);
                    }
                    return true;

                case Instruction.BitwiseOr:
                    if (!truth && op.SourcesCount >= 2)
                    {
                        return RecordFact(facts, op.GetSource(0), false, depth + 1) &&
                               RecordFact(facts, op.GetSource(1), false, depth + 1);
                    }
                    return true;

                case Instruction.ConditionalSelect:
                    if (op.SourcesCount >= 3 &&
                        op.GetSource(1) is { Type: OperandType.Constant } t &&
                        op.GetSource(2) is { Type: OperandType.Constant } f &&
                        (t.Value != 0) != (f.Value != 0))
                    {
                        return RecordFact(facts, op.GetSource(0), (t.Value != 0) == truth, depth + 1);
                    }
                    return true;

                default:
                    return true;
            }
        }

        private static bool TryEvalCondition(Operand cond, Dictionary<Operand, bool> facts, out bool value, int depth = 0)
        {
            value = false;

            if (cond == null || depth > MaxCondDepth)
            {
                return false;
            }

            if (cond.Type == OperandType.Constant)
            {
                value = cond.Value != 0;
                return true;
            }

            if (cond.Type != OperandType.LocalVariable)
            {
                return false;
            }

            if (facts.TryGetValue(cond, out value))
            {
                return true;
            }

            if (cond.AsgOp is not Operation op)
            {
                return false;
            }

            switch (op.Inst)
            {
                case Instruction.Copy:
                    return op.SourcesCount >= 1 && TryEvalCondition(op.GetSource(0), facts, out value, depth + 1);

                case Instruction.LogicalNot:
                    if (op.SourcesCount >= 1 && TryEvalCondition(op.GetSource(0), facts, out bool notVal, depth + 1))
                    {
                        value = !notVal;
                        return true;
                    }
                    return false;

                case Instruction.BitwiseNot:
                    if (op.SourcesCount >= 1 && TryEvalCondition(op.GetSource(0), facts, out bool bnotVal, depth + 1))
                    {
                        if (!bnotVal)
                        {
                            value = true;
                            return true;
                        }

                        if (IsBooleanValue(op.GetSource(0)))
                        {
                            value = false;
                            return true;
                        }
                    }
                    return false;

                case Instruction.CompareNotEqual:
                    return TryGetZeroCompareTarget(op, out Operand neTarget) &&
                           TryEvalCondition(neTarget, facts, out value, depth + 1);

                case Instruction.CompareEqual:
                    if (TryGetZeroCompareTarget(op, out Operand eqTarget) &&
                        TryEvalCondition(eqTarget, facts, out bool eqVal, depth + 1))
                    {
                        value = !eqVal;
                        return true;
                    }
                    return false;

                case Instruction.BitwiseAnd:
                    if (op.SourcesCount >= 2)
                    {
                        Operand s0 = op.GetSource(0);
                        Operand s1 = op.GetSource(1);
                        bool has0 = TryEvalCondition(s0, facts, out bool v0, depth + 1);
                        bool has1 = TryEvalCondition(s1, facts, out bool v1, depth + 1);

                        if ((has0 && !v0) || (has1 && !v1))
                        {
                            value = false;
                            return true;
                        }

                        if (has0 && v0 && has1 && v1 && IsBooleanValue(s0) && IsBooleanValue(s1))
                        {
                            value = true;
                            return true;
                        }
                    }
                    return false;

                case Instruction.BitwiseOr:
                    if (op.SourcesCount >= 2)
                    {
                        bool has0 = TryEvalCondition(op.GetSource(0), facts, out bool v0, depth + 1);
                        bool has1 = TryEvalCondition(op.GetSource(1), facts, out bool v1, depth + 1);

                        if ((has0 && v0) || (has1 && v1))
                        {
                            value = true;
                            return true;
                        }

                        if (has0 && !v0 && has1 && !v1)
                        {
                            value = false;
                            return true;
                        }
                    }
                    return false;

                case Instruction.ConditionalSelect:
                    if (op.SourcesCount >= 3 &&
                        op.GetSource(1) is { Type: OperandType.Constant } t &&
                        op.GetSource(2) is { Type: OperandType.Constant } f &&
                        (t.Value != 0) != (f.Value != 0) &&
                        TryEvalCondition(op.GetSource(0), facts, out bool selVal, depth + 1))
                    {
                        value = selVal ? (t.Value != 0) : (f.Value != 0);
                        return true;
                    }
                    return false;

                default:
                    return false;
            }
        }

        private static Dictionary<Operand, bool> CollectEdgeFacts(
            BasicBlock pred,
            BasicBlock phiBlock,
            Dictionary<Operand, bool> baseFacts,
            out bool contradictory)
        {
            contradictory = false;
            Dictionary<Operand, bool> facts = baseFacts;
            bool cloned = false;

            bool AddEdgeFact(Operand cond, bool truth)
            {
                if (facts != null && TryEvalCondition(cond, facts, out bool known))
                {
                    return known == truth;
                }

                if (!cloned)
                {
                    facts = baseFacts != null ? new Dictionary<Operand, bool>(baseFacts) : [];
                    cloned = true;
                }

                return RecordFact(facts, cond, truth, 0);
            }

            if (TryGetEdgeCondition(pred, phiBlock, out Operand edgeCond, out bool edgeTruth) &&
                !AddEdgeFact(edgeCond, edgeTruth))
            {
                contradictory = true;
                return null;
            }

            BasicBlock stop = phiBlock.ImmediateDominator;
            HashSet<BasicBlock> seen = [];

            for (BasicBlock cur = pred; cur != null && cur != stop && seen.Add(cur);)
            {
                if (cur.Predecessors.Count == 1 &&
                    TryGetEdgeCondition(cur.Predecessors[0], cur, out Operand cond, out bool truth) &&
                    !AddEdgeFact(cond, truth))
                {
                    contradictory = true;
                    return null;
                }

                if (cur.ImmediateDominator == cur)
                {
                    break;
                }

                cur = cur.ImmediateDominator;
            }

            return facts;
        }

        private static bool TryGetPhiSource(PhiNode phi, BasicBlock pred, out Operand source)
        {
            for (BasicBlock dom = pred; dom != null;)
            {
                if (phi.ContainsBlock(dom))
                {
                    for (int index = 0; index < phi.SourcesCount; index++)
                    {
                        if (phi.GetBlock(index) == dom)
                        {
                            source = phi.GetSource(index);
                            return true;
                        }
                    }

                    break;
                }

                if (dom.ImmediateDominator == dom)
                {
                    break;
                }

                dom = dom.ImmediateDominator;
            }

            source = null;
            return false;
        }

        // Whether every feasible address low word reaching `useBlock` is provably computed from c[0][0x650].
        private static bool IsGuaranteedCounterLow(
            Operand operand,
            BasicBlock useBlock,
            Dictionary<Operand, bool> facts,
            Dictionary<INode, CounterState> memoWithFacts,
            Dictionary<INode, CounterState> memoNoFacts,
            bool hasDom)
        {
            HashSet<INode> active = [];
            return EvalCounterLow(operand, useBlock, facts, active, memoWithFacts, memoNoFacts, hasDom, out _) == CounterState.Counter;
        }

        private static CounterState EvalCounterLow(
            Operand operand,
            BasicBlock useBlock,
            Dictionary<Operand, bool> facts,
            HashSet<INode> active,
            Dictionary<INode, CounterState> memoWithFacts,
            Dictionary<INode, CounterState> memoNoFacts,
            bool hasDom,
            out bool sawCycle)
        {
            sawCycle = false;

            if (IsCounterLow(operand))
            {
                return CounterState.Counter;
            }

            if (operand is { Type: OperandType.Undefined })
            {
                return CounterState.Undefined;
            }

            if (operand == null || operand.Type != OperandType.LocalVariable || operand.AsgOp == null)
            {
                return CounterState.NotCounter;
            }

            INode def = operand.AsgOp;

            if (active.Contains(def))
            {
                sawCycle = true;
                return CounterState.Cycle;
            }

            Dictionary<INode, CounterState> memo = facts != null ? memoWithFacts : memoNoFacts;
            if (memo != null && memo.TryGetValue(def, out CounterState cached))
            {
                return cached;
            }

            active.Add(def);
            CounterState result = EvalDefCounterLow(def, useBlock, facts, active, memoWithFacts, memoNoFacts, hasDom, out sawCycle);
            active.Remove(def);

            if (memo != null && (result == CounterState.NotCounter || (!sawCycle && result != CounterState.Cycle)))
            {
                memo[def] = result;
            }

            return result;
        }

        private static CounterState EvalDefCounterLow(
            INode def,
            BasicBlock useBlock,
            Dictionary<Operand, bool> facts,
            HashSet<INode> active,
            Dictionary<INode, CounterState> memoWithFacts,
            Dictionary<INode, CounterState> memoNoFacts,
            bool hasDom,
            out bool sawCycle)
        {
            sawCycle = false;

            if (def is PhiNode phi)
            {
                Dictionary<Operand, bool> phiFacts = facts != null && hasDom && Dominates(phi.Block, useBlock) ? facts : null;
                bool anyFeasible = false;
                bool anyCounter = false;
                bool anyCycle = false;
                bool anyUndefined = false;

                if (hasDom && phi.Block.Predecessors.Count > 0)
                {
                    foreach (BasicBlock pred in phi.Block.Predecessors)
                    {
                        bool isBackedge = Dominates(phi.Block, pred);
                        Dictionary<Operand, bool> edgeFacts = null;

                        if (!isBackedge)
                        {
                            edgeFacts = CollectEdgeFacts(pred, phi.Block, phiFacts, out bool contradictory);
                            if (contradictory)
                            {
                                continue;
                            }
                        }

                        if (!TryGetPhiSource(phi, pred, out Operand src))
                        {
                            return CounterState.NotCounter;
                        }

                        anyFeasible = true;
                        Dictionary<INode, CounterState> edgeMemo = ReferenceEquals(edgeFacts, phiFacts) ? memoWithFacts : null;

                        CounterState branchState = EvalCounterLow(
                            src,
                            useBlock,
                            edgeFacts,
                            active,
                            edgeMemo,
                            memoNoFacts,
                            hasDom,
                            out bool branchSawCycle);
                        sawCycle |= branchSawCycle;

                        if (branchState == CounterState.NotCounter)
                        {
                            return CounterState.NotCounter;
                        }

                        if (branchState == CounterState.Counter)
                        {
                            anyCounter = true;
                        }
                        else if (branchState == CounterState.Cycle)
                        {
                            anyCycle = true;
                        }
                        else
                        {
                            anyUndefined = true;
                        }
                    }
                }
                else
                {
                    for (int index = 0; index < phi.SourcesCount; index++)
                    {
                        anyFeasible = true;
                        CounterState branchState = EvalCounterLow(phi.GetSource(index), useBlock, null, active, null, memoNoFacts, hasDom, out bool branchSawCycle);
                        sawCycle |= branchSawCycle;

                        if (branchState == CounterState.NotCounter)
                        {
                            return CounterState.NotCounter;
                        }

                        if (branchState == CounterState.Counter)
                        {
                            anyCounter = true;
                        }
                        else if (branchState == CounterState.Cycle)
                        {
                            anyCycle = true;
                        }
                        else
                        {
                            anyUndefined = true;
                        }
                    }
                }

                if (!anyFeasible)
                {
                    return CounterState.NotCounter;
                }

                return anyCounter ? CounterState.Counter : anyCycle ? CounterState.Cycle : anyUndefined ? CounterState.Undefined : CounterState.NotCounter;
            }

            if (def is not Operation operation)
            {
                return CounterState.NotCounter;
            }

            switch (operation.Inst)
            {
                case Instruction.Copy:
                    return operation.SourcesCount >= 1
                        ? EvalCounterLow(operation.GetSource(0), useBlock, facts, active, memoWithFacts, memoNoFacts, hasDom, out sawCycle)
                        : CounterState.NotCounter;

                case Instruction.Add:
                case Instruction.BitwiseOr:
                    if (operation.SourcesCount < 2)
                    {
                        return CounterState.NotCounter;
                    }

                    CounterState s0 = EvalCounterLow(operation.GetSource(0), useBlock, facts, active, memoWithFacts, memoNoFacts, hasDom, out bool sc0);
                    if (s0 == CounterState.Undefined)
                    {
                        s0 = CounterState.NotCounter;
                    }
                    if (s0 == CounterState.Counter && !sc0)
                    {
                        return CounterState.Counter;
                    }

                    CounterState s1 = EvalCounterLow(operation.GetSource(1), useBlock, facts, active, memoWithFacts, memoNoFacts, hasDom, out bool sc1);
                    if (s1 == CounterState.Undefined)
                    {
                        s1 = CounterState.NotCounter;
                    }
                    if (s1 == CounterState.Counter && !sc1)
                    {
                        return CounterState.Counter;
                    }

                    sawCycle = sc0 || sc1;
                    return s0 >= s1 ? s0 : s1;

                case Instruction.Subtract:
                    if (operation.SourcesCount < 2)
                    {
                        return CounterState.NotCounter;
                    }

                    CounterState sub = EvalCounterLow(operation.GetSource(0), useBlock, facts, active, memoWithFacts, memoNoFacts, hasDom, out sawCycle);
                    return sub == CounterState.Undefined ? CounterState.NotCounter : sub;

                case Instruction.BitwiseAnd:
                    if (operation.SourcesCount >= 2)
                    {
                        Operand a = operation.GetSource(0);
                        Operand b = operation.GetSource(1);

                        if (IsAlignmentMask(b))
                        {
                            CounterState st = EvalCounterLow(a, useBlock, facts, active, memoWithFacts, memoNoFacts, hasDom, out sawCycle);
                            return st == CounterState.Undefined ? CounterState.NotCounter : st;
                        }

                        if (IsAlignmentMask(a))
                        {
                            CounterState st = EvalCounterLow(b, useBlock, facts, active, memoWithFacts, memoNoFacts, hasDom, out sawCycle);
                            return st == CounterState.Undefined ? CounterState.NotCounter : st;
                        }
                    }
                    return CounterState.NotCounter;

                case Instruction.ConditionalSelect:
                    if (operation.SourcesCount < 3)
                    {
                        return CounterState.NotCounter;
                    }

                    if (facts != null && TryEvalCondition(operation.GetSource(0), facts, out bool condTruth))
                    {
                        return EvalCounterLow(
                            operation.GetSource(condTruth ? 1 : 2),
                            useBlock,
                            facts,
                            active,
                            memoWithFacts,
                            memoNoFacts,
                            hasDom,
                            out sawCycle);
                    }

                    bool selAnyCounter = false;
                    bool selAnyCycle = false;
                    bool selAnyUndefined = false;

                    for (int srcIndex = 1; srcIndex <= 2; srcIndex++)
                    {
                        CounterState armState = EvalCounterLow(operation.GetSource(srcIndex), useBlock, facts, active, memoWithFacts, memoNoFacts, hasDom, out bool armSawCycle);
                        sawCycle |= armSawCycle;

                        if (armState == CounterState.NotCounter)
                        {
                            return CounterState.NotCounter;
                        }

                        if (armState == CounterState.Counter)
                        {
                            selAnyCounter = true;
                        }
                        else if (armState == CounterState.Cycle)
                        {
                            selAnyCycle = true;
                        }
                        else
                        {
                            selAnyUndefined = true;
                        }
                    }

                    return selAnyCounter ? CounterState.Counter : selAnyCycle ? CounterState.Cycle : selAnyUndefined ? CounterState.Undefined : CounterState.NotCounter;

                default:
                    return CounterState.NotCounter;
            }
        }
    }
}
