using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using System.Collections.Generic;
using System.Linq;

using static Ryujinx.Graphics.Shader.IntermediateRepresentation.OperandHelper;
using Facts = System.Collections.Generic.Dictionary<Ryujinx.Graphics.Shader.IntermediateRepresentation.Operand, long>;

namespace Ryujinx.Graphics.Shader.Translation.Optimizations;

// Real-SSA dead-Phi SCC elimination (2A) and unobserved loop-header / intra-loop diamond Phi pruning (2B).
// Runs on CFG + PhiNodes before StructuredProgram/PhiFunctions.Remove: every BasicBlock ends with
// at most one branch and every SSA Operand is immutable single-assignment.
static class LoopPhiPrunePass
{
    // Facts map Operand -> exact int value (as long), or NonZero for known-true non-exact bools.
    private const long NonZero = long.MaxValue;

    public static void RunPass(TransformContext context)
    {
        BasicBlock[] blocks = context.Blocks;
        if (blocks.Length < 2) return;

        Dictionary<Operation, BasicBlock> opBlocks = new();
        foreach (BasicBlock b in blocks)
        {
            b.ImmediateDominator = null;
            foreach (INode n in b.Operations) if (n is Operation op) opBlocks[op] = b;
        }

        Dominance.FindDominators(new ControlFlowGraph(blocks));
        Dictionary<BasicBlock, HashSet<BasicBlock>> loops = FindNaturalLoops(blocks);

        for (int iter = 0; iter < 8; iter++)
            if (!(PruneDeadPhiSccs(blocks) | PruneUnobservedPhis(blocks, loops, opBlocks))) break;
        PruneDeadPhiSccs(blocks);
    }

    // Algorithm 2A: Dead-Phi SCC elimination via backward BFS from non-PhiNode uses.
    private static bool PruneDeadPhiSccs(BasicBlock[] blocks)
    {
        List<PhiNode> allPhis = [];
        HashSet<PhiNode> live = [];
        Queue<PhiNode> work = new();

        foreach (BasicBlock block in blocks)
            for (LinkedListNode<INode> n = block.Operations.First; n?.Value is PhiNode phi; n = n.Next)
            {
                allPhis.Add(phi);
                if (phi.Dest != null && phi.Dest.UseOps.Any(u => u is not PhiNode) && live.Add(phi)) work.Enqueue(phi);
            }

        while (work.TryDequeue(out PhiNode phi))
            for (int i = 0; i < phi.SourcesCount; i++)
                if (phi.GetSource(i).AsgOp is PhiNode sp && live.Add(sp)) work.Enqueue(sp);

        bool changed = false;
        foreach (PhiNode phi in allPhis)
        {
            if (live.Contains(phi)) continue;
            for (int i = 0; i < phi.SourcesCount; i++) phi.SetSource(i, Const(0));
            phi.Block.Operations.Remove(phi);
            changed = true;
        }
        return changed;
    }

    // Algorithm 2B: Unobserved loop-header Phis and complementary C / !C diamond Phi slots.
    private static bool PruneUnobservedPhis(
        BasicBlock[] blocks, Dictionary<BasicBlock, HashSet<BasicBlock>> loops, Dictionary<Operation, BasicBlock> opBlocks)
    {
        bool changed = false;

        foreach ((BasicBlock header, HashSet<BasicBlock> loopBlocks) in loops)
        {
            for (LinkedListNode<INode> n = header.Operations.First; n?.Value is PhiNode phi; n = n.Next)
            {
                if (!HasNonConstSource(phi) || !UsesAllIntraLoopPhis(phi, loopBlocks)) continue;
                if (IsUnobservedFrom(phi, header, loopBlocks, loops, opBlocks, []))
                {
                    for (int i = 0; i < phi.SourcesCount; i++) phi.SetSource(i, Const(0));
                    changed = true;
                }
            }
        }

        foreach (BasicBlock block in blocks)
        {
            if (loops.ContainsKey(block)) continue;
            for (LinkedListNode<INode> n = block.Operations.First; n?.Value is PhiNode phi; n = n.Next)
            {
                if (phi.SourcesCount < 2 || phi.Dest == null || phi.Dest.UseOps.Count == 0) continue;
                for (int i = 0; i < phi.SourcesCount; i++)
                {
                    Operand oldSrc = phi.GetSource(i);
                    if (oldSrc.Type != OperandType.LocalVariable) continue;
                    Facts start = [];
                    if (!TryApplyPhiEdgeFacts(phi, i, null, start) || IsUnobservedFrom(phi, null, null, loops, opBlocks, start))
                    {
                        phi.SetSource(i, Const(0));
                        changed = true;
                    }
                }
            }
        }
        return changed;
    }

    private static bool IsUnobservedFrom(
        PhiNode root, BasicBlock loopHeader, HashSet<BasicBlock> loopBlocks,
        Dictionary<BasicBlock, HashSet<BasicBlock>> loops, Dictionary<Operation, BasicBlock> opBlocks, Facts startFacts)
    {
        Queue<(PhiNode Phi, Facts Facts)> q = new();
        Dictionary<PhiNode, List<Facts>> seen = new();
        q.Enqueue((root, startFacts));
        int steps = 0;

        while (q.TryDequeue(out (PhiNode cur, Facts facts) item))
        {
            if (++steps > 256) return false;
            if (!seen.TryGetValue(item.cur, out List<Facts> prevList)) seen[item.cur] = prevList = [];
            if (prevList.Exists(prev => IsSubsetOf(prev, item.facts))) continue;
            prevList.Add(item.facts);
            if (item.cur.Dest == null) continue;

            foreach (INode use in item.cur.Dest.UseOps)
            {
                if (use is Operation op)
                {
                    if (!opBlocks.TryGetValue(op, out BasicBlock ub) || (loopBlocks != null && !loopBlocks.Contains(ub)) || !IsBlockContradicted(ub, item.facts))
                        return false;
                    continue;
                }
                if (use is not PhiNode nextPhi || (loopBlocks != null && !loopBlocks.Contains(nextPhi.Block))) return false;
                if (loops.ContainsKey(nextPhi.Block))
                {
                    if (loopHeader == null || (nextPhi.Block == loopHeader && !UsesAllIntraLoopPhis(nextPhi, loopBlocks))) return false;
                    q.Enqueue((nextPhi, [])); // Crossing any loop header clears intra-iteration facts.
                    continue;
                }
                for (int i = 0; i < nextPhi.SourcesCount; i++)
                    if (nextPhi.GetSource(i) == item.cur.Dest)
                    {
                        Facts nf = new(item.facts);
                        if (TryApplyPhiEdgeFacts(nextPhi, i, loopHeader, nf)) q.Enqueue((nextPhi, nf));
                    }
            }
        }
        return true;
    }

    private static bool TryApplyPhiEdgeFacts(PhiNode phi, int slotIdx, BasicBlock loopHeader, Facts facts)
    {
        BasicBlock src = phi.GetBlock(slotIdx), dst = phi.Block;
        HashSet<BasicBlock> avoid = [], fwd = [];
        for (int i = 0; i < phi.SourcesCount; i++) if (i != slotIdx) avoid.Add(phi.GetBlock(i));
        if (!CanReach(src, dst, avoid, null, loopHeader, fwd) || IsBlockContradicted(src, facts)) return false;

        bool EdgeReaches(BasicBlock c, BasicBlock nxt) =>
            nxt != null && !(loopHeader != null && nxt == loopHeader && Utils.Dominates(loopHeader, c)) &&
            (nxt == dst || (!avoid.Contains(nxt) && CanReach(nxt, dst, avoid, null, loopHeader)));

        foreach (BasicBlock b in fwd)
        {
            if (b == dst || b.Next == null || b.Branch == null || b.Next == b.Branch || CanReach(src, dst, avoid, [b], loopHeader)) continue;
            bool nextIn = EdgeReaches(b, b.Next), brIn = EdgeReaches(b, b.Branch);
            if (nextIn != brIn && TryGetEdgeCond(b, nextIn ? b.Next : b.Branch, out Operand cond, out bool wt) && !RecordCondFact(cond, wt, facts))
                return false;
        }

        for (LinkedListNode<INode> n = dst.Operations.First; n?.Value is PhiNode sib; n = n.Next)
        {
            if (sib == phi || sib.Dest == null || !TryFindSiblingValue(sib, src, dst, avoid, loopHeader, fwd, facts, out Operand sv)) continue;
            if (sv.Type == OperandType.Constant) facts[sib.Dest] = sv.Value;
            else if (facts.TryGetValue(sv, out long fv)) facts[sib.Dest] = fv;
        }
        return true;
    }

    private static bool TryFindSiblingValue(
        PhiNode sib, BasicBlock src, BasicBlock dst, HashSet<BasicBlock> avoid, BasicBlock loopHeader,
        HashSet<BasicBlock> fwd, Facts facts, out Operand value)
    {
        value = null;
        HashSet<BasicBlock> cut = null;
        int cutVal = 0;
        bool cutUniform = true;
        for (int i = 0; i < sib.SourcesCount; i++)
        {
            BasicBlock ob = sib.GetBlock(i);
            if (ob == dst || !fwd.Contains(ob) || !CanReach(ob, dst, avoid, null, loopHeader)) continue;
            (cut ??= []).Add(ob);
            if (!TryEvalInt(sib.GetSource(i), facts, out int v) || (cut.Count > 1 && v != cutVal)) { cutUniform = false; break; }
            cutVal = v;
        }
        if (cut != null) { if (cutUniform && !CanReach(src, dst, avoid, cut, loopHeader)) { value = Const(cutVal); return true; } return false; }

        BasicBlock defBlk = null;
        for (BasicBlock dom = src; dom != null && defBlk == null; dom = dom.ImmediateDominator == dom ? null : dom.ImmediateDominator)
            for (int i = 0; i < sib.SourcesCount; i++)
                if (sib.GetBlock(i) == dom) { defBlk = dom; value = sib.GetSource(i); break; }
        if (defBlk == null || defBlk == src) return defBlk != null;

        HashSet<BasicBlock> pre = [src];
        Queue<BasicBlock> q = new([src]);
        while (q.TryDequeue(out BasicBlock cur))
            if (cur != defBlk) foreach (BasicBlock p in cur.Predecessors) if (pre.Add(p)) q.Enqueue(p);
        for (int i = 0; i < sib.SourcesCount; i++) if (sib.GetBlock(i) != defBlk && pre.Contains(sib.GetBlock(i))) return false;
        return true;
    }

    private static bool IsBlockContradicted(BasicBlock block, Facts facts)
    {
        for (BasicBlock cur = block; cur != null && cur.ImmediateDominator != cur; cur = cur.ImmediateDominator)
            if (cur.Predecessors.Count == 1 && cur.Predecessors[0] is BasicBlock p && p.Next != null && p.Branch != null && p.Next != p.Branch &&
                TryGetEdgeCond(p, cur, out Operand cond, out bool wt) && TryEvalBool(cond, facts, out bool actual) && actual != wt)
                return true;
        return false;
    }

    private static bool RecordCondFact(Operand cond, bool wantTrue, Facts facts)
    {
        (Operand norm, bool nt) = NormalizeCond(cond, wantTrue);
        if (TryEvalBool(norm, facts, out bool ex)) return ex == nt;
        facts[norm] = nt ? NonZero : 0;
        return true;
    }

    private static bool TryEvalBool(Operand op, Facts facts, out bool result)
    {
        (op, bool want) = NormalizeCond(op, true);
        if (op.Type == OperandType.Constant) { result = (op.Value != 0) == want; return true; }
        if (facts.TryGetValue(op, out long fv)) { result = (fv != 0) == want; return true; }
        if (op.AsgOp is Operation asg && !asg.Inst.HasFlag(Instruction.FP32) && !asg.Inst.HasFlag(Instruction.FP64))
        {
            if (TryEvalInt(op, facts, out int ei)) { result = (ei != 0) == want; return true; }
            if (asg.Inst is Instruction.LogicalAnd or Instruction.BitwiseAnd or Instruction.LogicalOr or Instruction.BitwiseOr)
            {
                bool absorb = asg.Inst is Instruction.LogicalOr or Instruction.BitwiseOr;
                bool h0 = TryEvalBool(asg.GetSource(0), facts, out bool b0), h1 = TryEvalBool(asg.GetSource(1), facts, out bool b1);
                if ((h0 && b0 == absorb) || (h1 && b1 == absorb)) { result = absorb == want; return true; }
                if (h0 && h1) { result = !absorb == want; return true; }
            }
        }
        result = false;
        return false;
    }

    private static bool TryEvalInt(Operand op, Facts facts, out int val)
    {
        if (op.Type == OperandType.Constant) { val = op.Value; return true; }
        if (facts.TryGetValue(op, out long fv) && fv != NonZero) { val = (int)fv; return true; }
        if (op.AsgOp is Operation asg && !asg.Inst.HasFlag(Instruction.FP32) && !asg.Inst.HasFlag(Instruction.FP64))
        {
            if (asg.Inst == Instruction.Copy) return TryEvalInt(asg.GetSource(0), facts, out val);
            if (asg.Inst == Instruction.BitwiseNot && TryEvalInt(asg.GetSource(0), facts, out int n0)) { val = ~n0; return true; }
            if (asg.SourcesCount == 2 && TryEvalInt(asg.GetSource(0), facts, out int a) && TryEvalInt(asg.GetSource(1), facts, out int b))
            {
                int? r = asg.Inst switch
                {
                    Instruction.BitwiseAnd => a & b, Instruction.BitwiseOr => a | b, Instruction.BitwiseExclusiveOr => a ^ b,
                    Instruction.CompareEqual => a == b ? -1 : 0, Instruction.CompareNotEqual => a != b ? -1 : 0,
                    Instruction.CompareLess => a < b ? -1 : 0, Instruction.CompareLessOrEqual => a <= b ? -1 : 0,
                    Instruction.CompareGreater => a > b ? -1 : 0, Instruction.CompareGreaterOrEqual => a >= b ? -1 : 0,
                    Instruction.CompareLessU32 => (uint)a < (uint)b ? -1 : 0, Instruction.CompareLessOrEqualU32 => (uint)a <= (uint)b ? -1 : 0,
                    Instruction.CompareGreaterU32 => (uint)a > (uint)b ? -1 : 0, Instruction.CompareGreaterOrEqualU32 => (uint)a >= (uint)b ? -1 : 0,
                    _ => null,
                };
                if (r.HasValue) { val = r.Value; return true; }
            }
        }
        val = 0;
        return false;
    }

    private static (Operand Cond, bool IsTrue) NormalizeCond(Operand op, bool isTrue)
    {
        for (int d = 0; d < 8 && op.AsgOp is Operation asg; d++)
        {
            if (asg.Inst == Instruction.Copy) op = asg.GetSource(0);
            else if (asg.Inst == Instruction.LogicalNot || (asg.Inst == Instruction.BitwiseNot && IsBoolMask(asg.GetSource(0))))
                (op, isTrue) = (asg.GetSource(0), !isTrue);
            else if (asg.Inst is Instruction.CompareEqual or Instruction.CompareNotEqual)
            {
                Operand a = asg.GetSource(0), b = asg.GetSource(1);
                Operand other = a.Type == OperandType.Constant && a.Value == 0 ? b : b.Type == OperandType.Constant && b.Value == 0 ? a : null;
                if (other == null) break;
                op = other;
                if (asg.Inst == Instruction.CompareEqual) isTrue = !isTrue;
            }
            else break;
        }
        return (op, isTrue);
    }

    private static bool IsBoolMask(Operand op, int depth = 0) =>
        depth < 4 && op.AsgOp is Operation o && ((o.Inst & Instruction.Mask).IsComparison() ||
            o.Inst is Instruction.LogicalAnd or Instruction.LogicalOr or Instruction.LogicalExclusiveOr or Instruction.LogicalNot or Instruction.IsNan ||
            (o.Inst is Instruction.Copy or Instruction.BitwiseNot && IsBoolMask(o.GetSource(0), depth + 1)) ||
            (o.Inst is Instruction.BitwiseAnd or Instruction.BitwiseOr or Instruction.BitwiseExclusiveOr &&
                IsBoolMask(o.GetSource(0), depth + 1) && IsBoolMask(o.GetSource(1), depth + 1)));

    private static bool TryGetEdgeCond(BasicBlock pred, BasicBlock succ, out Operand cond, out bool wantTrue)
    {
        if (pred.GetLastOp() is Operation br && br.Inst is Instruction.BranchIfTrue or Instruction.BranchIfFalse)
        {
            cond = br.GetSource(0); wantTrue = (br.Inst == Instruction.BranchIfTrue) == (succ == pred.Branch); return true;
        }
        cond = null; wantTrue = false; return false;
    }

    private static Dictionary<BasicBlock, HashSet<BasicBlock>> FindNaturalLoops(BasicBlock[] blocks)
    {
        Dictionary<BasicBlock, HashSet<BasicBlock>> loops = new();
        foreach (BasicBlock b in blocks)
        {
            if (b.ImmediateDominator == null) continue;
            for (int s = 0; s < 2; s++)
            {
                BasicBlock h = s == 0 ? b.Next : b.Branch;
                if (h == null || !Utils.Dominates(h, b)) continue;
                if (!loops.TryGetValue(h, out HashSet<BasicBlock> set)) loops[h] = set = [h];
                if (!set.Add(b)) continue;
                Stack<BasicBlock> st = new([b]);
                while (st.TryPop(out BasicBlock cur))
                    foreach (BasicBlock p in cur.Predecessors) if (p.ImmediateDominator != null && set.Add(p)) st.Push(p);
            }
        }
        return loops;
    }

    private static bool CanReach(
        BasicBlock src, BasicBlock dst, HashSet<BasicBlock> avoid, HashSet<BasicBlock> cut,
        BasicBlock loopHeader, HashSet<BasicBlock> visited = null)
    {
        if (cut != null && cut.Contains(src)) return false;
        HashSet<BasicBlock> seen = visited ?? [];
        seen.Add(src);
        if (src == dst) return true;
        Queue<BasicBlock> q = new([src]);
        while (q.TryDequeue(out BasicBlock cur))
            for (int s = 0; s < 2; s++)
            {
                BasicBlock nxt = s == 0 ? cur.Next : cur.Branch;
                if (nxt == null || (nxt != dst && (avoid?.Contains(nxt) == true || cut?.Contains(nxt) == true))) continue;
                if (loopHeader != null && nxt == loopHeader && Utils.Dominates(loopHeader, cur)) continue;
                if (nxt == dst) { seen.Add(dst); if (visited == null) return true; continue; }
                if (seen.Add(nxt)) q.Enqueue(nxt);
            }
        return seen.Contains(dst);
    }

    private static bool IsSubsetOf(Facts a, Facts b) =>
        a.All(kv => b.TryGetValue(kv.Key, out long ov) && (ov == kv.Value || (kv.Value == NonZero && ov != 0)));

    private static bool HasNonConstSource(PhiNode phi)
    {
        for (int i = 0; i < phi.SourcesCount; i++) if (phi.GetSource(i).Type != OperandType.Constant) return true;
        return false;
    }

    private static bool UsesAllIntraLoopPhis(PhiNode phi, HashSet<BasicBlock> loopBlocks) =>
        phi.Dest != null && phi.Dest.UseOps.Count > 0 && phi.Dest.UseOps.All(u => u is PhiNode up && loopBlocks.Contains(up.Block));
}
