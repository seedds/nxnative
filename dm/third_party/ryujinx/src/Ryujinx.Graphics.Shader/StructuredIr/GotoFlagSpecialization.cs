using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using System.Collections.Generic;
using System.Linq;

using static Ryujinx.Graphics.Shader.StructuredIr.AstHelper;

namespace Ryujinx.Graphics.Shader.StructuredIr
{
    // nxnative (T-179): goto-elimination flags inside a loop, specialized away.
    //
    // GotoElimination turns forward branches it cannot nest into bool temps ("goto flags") that steer later code through sequential ifs; an emulated BRX
    // (one jump through a constant-buffer table, ABrx) makes two of them per dispatch. The temps live for the whole function and are reset only inside
    // branches, so inside a loop their value is carried from one iteration to the next. Apple's Metal compiler cannot then prove the jump's cases exclusive:
    // it keeps every case's values live through every other case, and the shader spills (Ocarina of Time's light loop: 47 of the 51 spilling hot shaders,
    // 5,232 B of spill). Resetting the temps at the loop top does not help (the compiler threads the jumps by duplicating code, +47 % instructions).
    //
    // This pass rewrites the region of a block that reads and writes a set of goto flags, walking it in order with the flags' values known:
    //   an if whose condition the known flags decide folds to the branch it takes;
    //   an if whose condition is unknown and whose branches write a flag splits, the rest of the region copied into both branches (path specialization);
    //   a flag read elsewhere becomes its known value; a flag write with a known value is dropped and written again at the end of the path.
    // Each jump target ends up in a branch of its own, so its values are live only there (spill 5,232 → 592 B on those 47, offline, bit-exact without FMA
    // contraction). The result is exact: statements are only copied onto the paths that run them, and flag reads replaced by the values they hold there.
    //
    // The flags are assumed false on entry to the region. That is checked, not taken from the elimination's invariant: every reference to a flag lies in the
    // region except the function's leading reset (false on entry the first time), the region has no loop, break or continue (it is left only through its end,
    // or a return that does not come back), and every path through it ends with each flag known false. By induction the flags are false whenever
    // the region is entered. A region that fails a check, sits outside any loop, or would grow past 5/4 of its statements, is left as it was.
    static class GotoFlagSpecialization
    {
        private abstract class Node
        {
        }

        private sealed class Stmt : Node
        {
            public IAstNode Ast;
        }

        private sealed class If : Node
        {
            public IAstNode Cond;
            public List<Node> Then;
            public List<Node> Else;
        }

        private sealed class Bail : System.Exception
        {
            public string Why;

            public Bail(string why = "")
            {
                Why = why;
            }
        }

        private static readonly string DebugFile = System.Environment.GetEnvironmentVariable("DMSH_GFS_DEBUG");

        private static void Debug(string line)
        {
            if (DebugFile != null)
            {
                System.IO.File.AppendAllText(DebugFile, line + "\n");
            }
        }

        public static void Apply(StructuredProgramContext context)
        {
            AstBlock main = context.CurrentFunction.MainBlock;
            HashSet<AstOperand> temps = context.GotoTemps.ToHashSet();

            if (temps.Count == 0)
            {
                return;
            }

            Debug($"function {context.CurrentFunction.Name}: {temps.Count} goto temps");

            // The function's leading resets: `temp = false` at the very start of the main block (StructuredProgramContext.AddGotoTempReset)
            HashSet<IAstNode> leading = [];
            HashSet<AstOperand> resetAtStart = [];

            for (IAstNode node = main.First; node is AstAssignment { Destination: AstOperand t, Source: AstOperand { Type: OperandType.Constant, Value: IrConsts.False } } asg && temps.Contains(t); node = Next(node))
            {
                leading.Add(asg);
                resetAtStart.Add(t);
            }

            Debug($"  leading resets {resetAtStart.Count}; main's first node {main.First?.GetType().Name}");

            // Every node referencing each temp, other than its leading reset
            Dictionary<AstOperand, List<IAstNode>> refs = temps.Where(resetAtStart.Contains).ToDictionary(t => t, t => new List<IAstNode>());

            foreach ((AstBlock block, IAstNode stmt) in Statements(main))
            {
                if (leading.Contains(stmt))
                {
                    continue;
                }

                foreach (AstOperand t in Referenced(stmt, refs))
                {
                    refs[t].Add(stmt);
                }
            }

            // Group the flags by the block that holds all their references (their lowest common ancestor); a flag's region starts at the first child of that
            // block holding one. Flags whose regions share a block are specialized together
            Dictionary<AstBlock, (HashSet<AstOperand> flags, IAstNode first)> regions = [];

            foreach ((AstOperand t, List<IAstNode> nodes) in refs)
            {
                if (nodes.Count == 0)
                {
                    continue;
                }

                AstBlock lca = nodes.Select(n => n.Parent).Aggregate(CommonAncestor);
                IAstNode first = nodes.Select(n => ChildOf(lca, n)).OrderBy(n => Position(lca, n)).First();

                if (regions.TryGetValue(lca, out var r))
                {
                    r.flags.Add(t);

                    if (Position(lca, first) < Position(lca, r.first))
                    {
                        r.first = first;
                    }

                    regions[lca] = r;
                }
                else
                {
                    regions[lca] = ([t], first);
                }
            }

            // Innermost first: each flag set is its own region (the flags of an enclosing block, such as a loop's exit flag, are other temps, copied as statements)
            foreach ((AstBlock block, (HashSet<AstOperand> flags, IAstNode first)) in regions.OrderByDescending(r => Depth(r.Key)))
            {
                Debug($"  region: {flags.Count} flags, block {block.Type}, depth {Depth(block)}, inside loop {InsideLoop(block)}");

                if (!InsideLoop(block) || first.Parent != block)
                {
                    continue;   // not loop-carried, or its first node is gone
                }

                TrySpecialize(block, first, flags);
            }
        }

        private static void TrySpecialize(AstBlock block, IAstNode first, HashSet<AstOperand> flags)
        {
            List<IAstNode> region = [];

            for (IAstNode node = first; node != null; node = Next(node))
            {
                region.Add(node);
            }

            List<Node> tree;
            List<Node> result;

            try
            {
                tree = Parse(region);

                Dictionary<AstOperand, bool?> entry = flags.ToDictionary(f => f, f => (bool?)false);

                result = Specialize(tree, entry, flags, true);
            }
            catch (Bail b)
            {
                Debug($"  bail: {b.Why}");
                return;
            }

            Debug($"  statements {CountStatements(tree)} -> {CountStatements(result)}");

            if (CountStatements(result) * 4 > CountStatements(tree) * 5 + 16)
            {
                Debug("  too large: left as it was");
                return;
            }

            // Replace the region: unlink the old nodes, then add the new ones
            foreach (IAstNode node in region)
            {
                Unlink(node);
                block.Remove(node);
            }

            Emit(block, result);
        }

        // ---- the region as a tree of statements and ifs

        private static List<Node> Parse(List<IAstNode> nodes)
        {
            List<Node> output = [];

            for (int index = 0; index < nodes.Count; index++)
            {
                IAstNode node = nodes[index];

                if (node is AstBlock block)
                {
                    if (block.Type != AstBlockType.If)
                    {
                        throw new Bail($"block {block.Type} in the region");   // a loop, or an else / else-if without its if
                    }

                    If branch = new() { Cond = block.Condition, Then = Parse(block.ToList()) };
                    If tail = branch;

                    while (index + 1 < nodes.Count && nodes[index + 1] is AstBlock { Type: AstBlockType.ElseIf or AstBlockType.Else } next)
                    {
                        index++;

                        if (next.Type == AstBlockType.Else)
                        {
                            tail.Else = Parse(next.ToList());
                            break;
                        }

                        If elseIf = new() { Cond = next.Condition, Then = Parse(next.ToList()) };
                        tail.Else = [elseIf];
                        tail = elseIf;
                    }

                    output.Add(branch);
                }
                else
                {
                    if (node is AstOperation { Inst: Instruction.LoopBreak or Instruction.LoopContinue })
                    {
                        throw new Bail("break / continue in the region");   // would leave the region with the flags' values unchecked
                    }

                    output.Add(new Stmt { Ast = node });
                }
            }

            return output;
        }

        // ---- path specialization

        private static List<Node> Specialize(List<Node> nodes, Dictionary<AstOperand, bool?> env, HashSet<AstOperand> flags, bool tail)
        {
            List<Node> output = [];

            for (int index = 0; index < nodes.Count; index++)
            {
                List<Node> rest = nodes.GetRange(index + 1, nodes.Count - index - 1);

                if (nodes[index] is Stmt stmt)
                {
                    if (stmt.Ast is AstAssignment { Destination: AstOperand dest } asg && flags.Contains(dest))
                    {
                        bool? value = Eval(asg.Source, env);
                        env = new Dictionary<AstOperand, bool?>(env) { [dest] = value };

                        if (value == null)
                        {
                            output.Add(new Stmt { Ast = Assign(dest, Fold(asg.Source, env)) });
                        }

                        continue;   // a known value is written at the path's end
                    }

                    if (stmt.Ast is AstOperation { Inst: Instruction.Return })
                    {
                        output.Add(new Stmt { Ast = Copy(stmt.Ast, env) });

                        return output;   // the path ends here and does not come back: nothing after it runs, no flag check needed (a discard is an ordinary statement)
                    }

                    output.Add(new Stmt { Ast = Copy(stmt.Ast, env) });

                    continue;
                }

                If branch = (If)nodes[index];
                bool? cond = Eval(branch.Cond, env);

                if (cond != null)   // decided by the flags: fold
                {
                    List<Node> taken = cond.Value ? branch.Then : (branch.Else ?? []);
                    output.AddRange(Specialize([.. taken, .. rest], env, flags, tail));

                    return output;
                }

                (Dictionary<AstOperand, bool?> envThen, Dictionary<AstOperand, bool?> envElse) = Refine(branch.Cond, env, flags);

                if (Writes(branch.Then, flags) || (branch.Else != null && Writes(branch.Else, flags)))   // split: the rest follows each branch
                {
                    output.Add(new If
                    {
                        Cond = Fold(branch.Cond, env),
                        Then = Specialize([.. branch.Then, .. rest], envThen, flags, tail),
                        Else = Specialize([.. (branch.Else ?? []), .. rest], envElse, flags, tail),
                    });

                    return output;
                }

                output.Add(new If
                {
                    Cond = Fold(branch.Cond, env),
                    Then = Specialize(branch.Then, envThen, flags, false),
                    Else = branch.Else == null ? null : Specialize(branch.Else, envElse, flags, false),
                });
            }

            if (tail)
            {
                foreach (AstOperand flag in flags)
                {
                    if (env[flag] != false)
                    {
                        throw new Bail($"path end with a flag {env[flag]}");   // a path that leaves the region with a flag set or unknown: the entry assumption would not hold
                    }

                    output.Add(new Stmt { Ast = Assign(flag, Const(IrConsts.False)) });
                }
            }

            return output;
        }

        // A condition that is a flag, or its negation, tells each branch that flag's value
        private static (Dictionary<AstOperand, bool?>, Dictionary<AstOperand, bool?>) Refine(IAstNode cond, Dictionary<AstOperand, bool?> env, HashSet<AstOperand> flags)
        {
            Dictionary<AstOperand, bool?> envThen = new(env);
            Dictionary<AstOperand, bool?> envElse = new(env);

            if (cond is AstOperand f && flags.Contains(f))
            {
                envThen[f] = true;
                envElse[f] = false;
            }
            else if (cond is AstOperation { Inst: Instruction.LogicalNot } not && not.GetSource(0) is AstOperand g && flags.Contains(g))
            {
                envThen[g] = false;
                envElse[g] = true;
            }

            return (envThen, envElse);
        }

        private static bool? Eval(IAstNode node, Dictionary<AstOperand, bool?> env)
        {
            switch (node)
            {
                case AstOperand { Type: OperandType.Constant } c:
                    return c.Value != IrConsts.False;
                case AstOperand o when env.TryGetValue(o, out bool? v):
                    return v;
                case AstOperation { Inst: Instruction.LogicalNot } op:
                    return !Eval(op.GetSource(0), env);
                case AstOperation { Inst: Instruction.LogicalAnd } op:
                    {
                        bool? a = Eval(op.GetSource(0), env), b = Eval(op.GetSource(1), env);
                        return a == false || b == false ? false : (a == true && b == true ? true : null);
                    }
                case AstOperation { Inst: Instruction.LogicalOr } op:
                    {
                        bool? a = Eval(op.GetSource(0), env), b = Eval(op.GetSource(1), env);
                        return a == true || b == true ? true : (a == false && b == false ? false : null);
                    }
                default:
                    return null;
            }
        }

        // The expression with known flags replaced by constants and the logic folded (a copy: the original is unlinked)
        private static IAstNode Fold(IAstNode node, Dictionary<AstOperand, bool?> env)
        {
            bool? value = Eval(node, env);

            if (value != null && (node is not AstOperand { Type: OperandType.Constant }))
            {
                return Const(value.Value ? IrConsts.True : IrConsts.False);
            }

            if (node is AstOperation { Inst: Instruction.LogicalAnd or Instruction.LogicalOr } op)
            {
                bool and = op.Inst == Instruction.LogicalAnd;
                bool? a = Eval(op.GetSource(0), env), b = Eval(op.GetSource(1), env);

                if (a == and)
                {
                    return Fold(op.GetSource(1), env);   // true && x, false || x
                }

                if (b == and)
                {
                    return Fold(op.GetSource(0), env);
                }
            }

            return Copy(node, env);
        }

        private static IAstNode Copy(IAstNode node, Dictionary<AstOperand, bool?> env)
        {
            switch (node)
            {
                case AstOperand o when env.TryGetValue(o, out bool? v) && v != null:
                    return Const(v.Value ? IrConsts.True : IrConsts.False);
                case AstOperand:
                    return node;
                case AstAssignment asg:
                    return Assign(asg.Destination, Copy(asg.Source, env));
                case AstOperation op:
                    return op.Clone(source => Copy(source, env));
                case AstComment comment:
                    return new AstComment(comment.Comment);
                default:
                    throw new Bail($"copy of {node.GetType().Name}");
            }
        }

        private static bool Writes(List<Node> nodes, HashSet<AstOperand> flags)
        {
            foreach (Node node in nodes)
            {
                if (node is Stmt { Ast: AstAssignment { Destination: AstOperand d } } && flags.Contains(d))
                {
                    return true;
                }

                if (node is If branch && (Writes(branch.Then, flags) || (branch.Else != null && Writes(branch.Else, flags))))
                {
                    return true;
                }
            }

            return false;
        }

        private static int CountStatements(List<Node> nodes)
        {
            return nodes.Sum(n => n is If b ? 1 + CountStatements(b.Then) + (b.Else == null ? 0 : CountStatements(b.Else)) : 1);
        }

        // ---- back to the AST

        private static void Emit(AstBlock block, List<Node> nodes)
        {
            foreach (Node node in nodes)
            {
                if (node is Stmt stmt)
                {
                    block.Add(stmt.Ast);
                    continue;
                }

                If branch = (If)node;
                bool hasThen = branch.Then.Count != 0;
                bool hasElse = branch.Else != null && branch.Else.Count != 0;

                if (!hasThen && !hasElse)
                {
                    continue;
                }

                AstBlock ifBlock = new(AstBlockType.If, hasThen ? branch.Cond : InverseCond(branch.Cond));
                block.Add(ifBlock);
                Emit(ifBlock, hasThen ? branch.Then : branch.Else);

                if (hasThen && hasElse)
                {
                    AstBlock elseBlock = new(AstBlockType.Else);
                    block.Add(elseBlock);
                    Emit(elseBlock, branch.Else);
                }
            }
        }

        // Drops a removed node's def / use registrations, so the operands' Defs and Uses name only live nodes
        private static void Unlink(IAstNode node)
        {
            switch (node)
            {
                case AstBlock block:
                    RemoveUse(block.Condition, block);
                    UnlinkExpression(block.Condition);
                    foreach (IAstNode child in block.ToList())
                    {
                        Unlink(child);
                    }
                    break;
                case AstAssignment asg:
                    RemoveDef(asg.Destination, asg);
                    RemoveUse(asg.Source, asg);
                    UnlinkExpression(asg.Source);
                    break;
                case AstOperation op:
                    UnlinkExpression(op);
                    break;
            }
        }

        private static void UnlinkExpression(IAstNode node)
        {
            if (node is AstOperation op)
            {
                for (int index = 0; index < op.SourcesCount; index++)
                {
                    IAstNode source = op.GetSource(index);

                    if (index < op.UseCount)
                    {
                        RemoveUse(source, op);
                    }
                    else
                    {
                        RemoveDef(source, op);
                    }

                    UnlinkExpression(source);
                }
            }
        }

        // ---- tree helpers

        private static IEnumerable<(AstBlock, IAstNode)> Statements(AstBlock block)
        {
            foreach (IAstNode node in block)
            {
                yield return (block, node);

                if (node is AstBlock child)
                {
                    foreach ((AstBlock, IAstNode) inner in Statements(child))
                    {
                        yield return inner;
                    }
                }
            }
        }

        // The temps a statement references itself (a block: its condition)
        private static IEnumerable<AstOperand> Referenced(IAstNode stmt, Dictionary<AstOperand, List<IAstNode>> refs)
        {
            HashSet<AstOperand> found = [];

            void Walk(IAstNode node)
            {
                switch (node)
                {
                    case AstOperand o when refs.ContainsKey(o):
                        found.Add(o);
                        break;
                    case AstAssignment asg:
                        Walk(asg.Destination);
                        Walk(asg.Source);
                        break;
                    case AstOperation op:
                        for (int index = 0; index < op.SourcesCount; index++)
                        {
                            Walk(op.GetSource(index));
                        }
                        break;
                }
            }

            if (stmt is AstBlock block)
            {
                Walk(block.Condition);
            }
            else
            {
                Walk(stmt);
            }

            return found;
        }

        private static AstBlock CommonAncestor(AstBlock a, AstBlock b)
        {
            HashSet<AstBlock> chain = [];

            for (AstBlock x = a; x != null; x = x.Parent)
            {
                chain.Add(x);
            }

            for (AstBlock y = b; y != null; y = y.Parent)
            {
                if (chain.Contains(y))
                {
                    return y;
                }
            }

            throw new System.InvalidOperationException("Blocks without a common ancestor.");
        }

        // The child of block that is node or holds it (a referencing block's own condition counts as inside it, so the block itself)
        private static IAstNode ChildOf(AstBlock block, IAstNode node)
        {
            while (node.Parent != block)
            {
                node = node.Parent;
            }

            return node;
        }

        private static int Position(AstBlock block, IAstNode child)
        {
            int index = 0;

            foreach (IAstNode node in block)
            {
                if (node == child)
                {
                    return index;
                }

                index++;
            }

            return int.MaxValue;
        }

        private static bool InsideLoop(AstBlock block)
        {
            for (AstBlock x = block; x != null; x = x.Parent)
            {
                if (x.Type is AstBlockType.DoWhile or AstBlockType.While)
                {
                    return true;
                }
            }

            return false;
        }

        private static int Depth(AstBlock block)
        {
            int depth = 0;

            for (AstBlock x = block; x != null; x = x.Parent)
            {
                depth++;
            }

            return depth;
        }
    }
}
