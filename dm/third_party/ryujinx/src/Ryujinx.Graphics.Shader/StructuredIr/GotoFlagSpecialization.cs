using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using Ryujinx.Graphics.Shader.Translation;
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
    //
    // Guarded entry conditions (GotoElimination.GuardEntryCondition, which this pass leaves as it is): a goto moved into an if, or into its else, can skip the
    // definition of the if's own condition C, so the elimination evaluates C only on the original entry path, into a fresh bool temp r:
    //   either (into the then): r = E; if (!r) { r = C; } if (r) {...}        r = E || C
    //   else   (into the else): r = E; if (r)  { r = C; } if (r) {...} else {...}   r = E && C   (E is the goto condition, inverted)
    // r is not a goto flag, so on its own the pass learns nothing from r and a path that skips the goto target ends with its flag unknown. Such a triple, with
    // E made only of flags and constants, C reading no flag and no r, and r referenced nowhere else in the function, is specialized as one unit with
    // v = E's value on the path: when v alone decides r (true for either, false for else) the final if folds to the branch it takes and neither C nor r is
    // emitted; otherwise r = C, and the final if becomes `if (C)` at the same place. Unknown v keeps the triple, and the final if's branch on which r tells E's
    // value learns it when E is a single flag or its negation. C is so read only on paths where E's known value made the original evaluate it, which are
    // paths where C is defined: nothing reads an undefined value. DMSH_NO_R2=1 (TranslationFlags.NoGotoFlagSpecialization) turns the whole pass off.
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
            public (AstOperand Flag, bool Value)? ThenKnows;   // a flag value Cond implies on a branch beyond Refine's (a guard's final if)
            public (AstOperand Flag, bool Value)? ElseKnows;
        }

        // A guarded entry condition: Temp = E; if (Either ? !Temp : Temp) { Temp = C; } then Final, whose condition is Temp
        private sealed class Guard : Node
        {
            public AstOperand Temp;
            public IAstNode E;
            public IAstNode C;
            public bool Either;
            public If Final;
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
            Apply(context.CurrentFunction.MainBlock, context.GotoTemps, context.CurrentFunction.Name);
        }

        internal static void Apply(AstBlock main, IEnumerable<AstOperand> gotoTemps, string name)
        {
            HashSet<AstOperand> temps = gotoTemps.ToHashSet();

            if (temps.Count == 0)
            {
                return;
            }

            Debug($"function {name}: {temps.Count} goto temps");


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

                // How often each local appears in the function now (an inner region's rewrite may have copied statements): a guard temp must appear only in its triple
                Dictionary<AstOperand, int> uses = [];

                foreach ((AstBlock _, IAstNode stmt) in Statements(main))
                {
                    CountLocals(stmt is AstBlock b ? b.Condition : stmt, uses);
                }

                TrySpecialize(block, first, flags, uses);
            }
        }

        private static void TrySpecialize(AstBlock block, IAstNode first, HashSet<AstOperand> flags, Dictionary<AstOperand, int> uses)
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
                tree = Parse(region, flags, uses);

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

        private static List<Node> Parse(List<IAstNode> nodes, HashSet<AstOperand> flags, Dictionary<AstOperand, int> uses)
        {
            List<Node> output = [];

            for (int index = 0; index < nodes.Count; index++)
            {
                IAstNode node = nodes[index];

                if (AsGuard(nodes, index, flags, uses) is Guard guard)
                {
                    index += 2;
                    guard.Final = ParseIf(nodes, ref index, flags, uses);
                    output.Add(guard);

                    Debug($"    guard {(guard.Either ? "either" : "else")}");
                    continue;
                }

                if (node is AstBlock block)
                {
                    if (block.Type != AstBlockType.If)
                    {
                        throw new Bail($"block {block.Type} in the region");   // a loop, or an else / else-if without its if
                    }

                    output.Add(ParseIf(nodes, ref index, flags, uses));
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

        // The if at nodes[index] with its else-ifs and else; index ends on the last of them
        private static If ParseIf(List<IAstNode> nodes, ref int index, HashSet<AstOperand> flags, Dictionary<AstOperand, int> uses)
        {
            AstBlock block = (AstBlock)nodes[index];
            If branch = new() { Cond = block.Condition, Then = Parse(block.ToList(), flags, uses) };
            If tail = branch;

            while (index + 1 < nodes.Count && nodes[index + 1] is AstBlock { Type: AstBlockType.ElseIf or AstBlockType.Else } next)
            {
                index++;

                if (next.Type == AstBlockType.Else)
                {
                    tail.Else = Parse(next.ToList(), flags, uses);
                    break;
                }

                If elseIf = new() { Cond = next.Condition, Then = Parse(next.ToList(), flags, uses) };
                tail.Else = [elseIf];
                tail = elseIf;
            }

            return branch;
        }

        // A guarded entry condition starting at nodes[index] (its final if not parsed yet), or null. Only the exact shape GuardEntryCondition emits, three
        // adjacent statements of one block, with r referenced nowhere else in the function (4 references: two writes, the inner and the final condition)
        private static Guard AsGuard(List<IAstNode> nodes, int index, HashSet<AstOperand> flags, Dictionary<AstOperand, int> uses)
        {
            if (index + 2 >= nodes.Count ||
                nodes[index] is not AstAssignment { Destination: AstOperand { Type: OperandType.LocalVariable, VarType: AggregateType.Bool } r, Source: IAstNode e } ||
                flags.Contains(r) || !uses.TryGetValue(r, out int count) || count != 4 ||
                nodes[index + 1] is not AstBlock { Type: AstBlockType.If } inner ||
                nodes[index + 2] is not AstBlock { Type: AstBlockType.If } final || final.Condition != r ||
                inner.First is not AstAssignment { Destination: AstOperand innerDest, Source: IAstNode c } || innerDest != r || Next(inner.First) != null)
            {
                return null;
            }

            bool either;

            if (inner.Condition is AstOperation { Inst: Instruction.LogicalNot } not && not.GetSource(0) == r)
            {
                either = true;
            }
            else if (inner.Condition == r)
            {
                either = false;
            }
            else
            {
                return null;
            }

            if (!OnlyFlags(e, flags) || Reads(c, r, flags))
            {
                Debug($"    guard-shaped, left: E {(OnlyFlags(e, flags) ? "flags" : "reads a value")}, C {(Reads(c, r, flags) ? "reads a flag or r" : "ok")}");
                return null;
            }

            return new Guard { Temp = r, E = e, C = c, Either = either };
        }

        // An expression of flags and constants only (Eval decides it whenever its flags are known)
        private static bool OnlyFlags(IAstNode node, HashSet<AstOperand> flags)
        {
            return node switch
            {
                AstOperand { Type: OperandType.Constant } => true,
                AstOperand o => flags.Contains(o),
                AstOperation { Inst: Instruction.LogicalNot or Instruction.LogicalAnd or Instruction.LogicalOr } op =>
                    Enumerable.Range(0, op.SourcesCount).All(i => OnlyFlags(op.GetSource(i), flags)),
                _ => false,
            };
        }

        private static bool Reads(IAstNode node, AstOperand r, HashSet<AstOperand> flags)
        {
            return node switch
            {
                AstOperand o => o == r || flags.Contains(o),
                AstOperation op => Enumerable.Range(0, op.SourcesCount).Any(i => Reads(op.GetSource(i), r, flags)),
                _ => true,   // anything else: not provably flag-free
            };
        }

        private static void CountLocals(IAstNode node, Dictionary<AstOperand, int> uses)
        {
            switch (node)
            {
                case AstOperand { Type: OperandType.LocalVariable } o:
                    uses[o] = uses.GetValueOrDefault(o) + 1;
                    break;
                case AstAssignment asg:
                    CountLocals(asg.Destination, uses);
                    CountLocals(asg.Source, uses);
                    break;
                case AstOperation op:
                    for (int index = 0; index < op.SourcesCount; index++)
                    {
                        CountLocals(op.GetSource(index), uses);
                    }
                    break;
            }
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

                if (nodes[index] is Guard guard)
                {
                    output.AddRange(SpecializeGuard(guard, rest, env, flags, tail));

                    return output;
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

                if (branch.ThenKnows is (AstOperand thenFlag, bool thenValue))
                {
                    envThen[thenFlag] = thenValue;
                }

                if (branch.ElseKnows is (AstOperand elseFlag, bool elseValue))
                {
                    envElse[elseFlag] = elseValue;
                }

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

        // A guarded entry condition and the rest of its list. v = E's value on this path:
        //   v decides r (either: true, r = E || C; else: false, r = E && C): the final if folds to the branch r takes; C and r are not emitted
        //   v is the other value: r = C, so the final if tests C itself, at the triple's place (C reads no flag: no Eval, no Refine)
        //   v unknown: the triple is copied with known flags folded; on the branch where r gives E's value (either: else, E false; else: then, E true),
        //   a single-flag E tells that flag
        private static List<Node> SpecializeGuard(Guard guard, List<Node> rest, Dictionary<AstOperand, bool?> env, HashSet<AstOperand> flags, bool tail)
        {
            bool? v = Eval(guard.E, env);
            If final = guard.Final;

            if (v == guard.Either)
            {
                Debug($"    guard {(guard.Either ? "either" : "else")}: E {v}, folded to the {(guard.Either ? "then" : "else")}");

                return Specialize([.. guard.Either ? final.Then : (final.Else ?? []), .. rest], env, flags, tail);
            }

            if (v != null)
            {
                Debug($"    guard {(guard.Either ? "either" : "else")}: E {v}, if (C)");

                return Specialize([new If { Cond = guard.C, Then = final.Then, Else = final.Else }, .. rest], env, flags, tail);
            }

            Debug($"    guard {(guard.Either ? "either" : "else")}: E unknown, kept");

            (AstOperand Flag, bool Value)? knows = guard.E switch
            {
                AstOperand f when flags.Contains(f) => (f, !guard.Either),
                AstOperation { Inst: Instruction.LogicalNot } not when not.GetSource(0) is AstOperand g && flags.Contains(g) => (g, guard.Either),
                _ => null,
            };

            List<Node> output =
            [
                new Stmt { Ast = Assign(guard.Temp, Fold(guard.E, env)) },
                new If { Cond = guard.Either ? InverseCond(guard.Temp) : guard.Temp, Then = [new Stmt { Ast = Assign(guard.Temp, Copy(guard.C, env)) }] },
            ];

            If kept = new()
            {
                Cond = guard.Temp,
                Then = final.Then,
                Else = final.Else,
                ThenKnows = guard.Either ? null : knows,
                ElseKnows = guard.Either ? knows : null,
            };

            output.AddRange(Specialize([kept, .. rest], env, flags, tail));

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

                if (node is Guard guard && Writes([guard.Final], flags))
                {
                    return true;
                }
            }

            return false;
        }

        private static int CountStatements(List<Node> nodes)
        {
            return nodes.Sum(n => n switch
            {
                If b => 1 + CountStatements(b.Then) + (b.Else == null ? 0 : CountStatements(b.Else)),
                Guard g => 3 + CountStatements(g.Final.Then) + (g.Final.Else == null ? 0 : CountStatements(g.Final.Else)),
                _ => 1,
            });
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
