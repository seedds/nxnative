// GotoFlagSpecialization (T-179 R2) through GotoElimination.GuardEntryCondition's temps: each case is a loop body with a goto flag f and a guarded entry
// condition (r = E; if (!r) / if (r) { r = C; } if (r) ...), C defined only on the path the goto does not take. The AST is run before and after the pass
// on every input with an interpreter that fails on a read of an undefined local, and must give the same outputs; folded cases must change, refused ones not.
using System;
using System.Collections.Generic;
using System.Linq;
using System.Text;
using Ryujinx.Graphics.Shader;
using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using Ryujinx.Graphics.Shader.Translation;
using Ryujinx.Graphics.Shader.StructuredIr;
using static Ryujinx.Graphics.Shader.StructuredIr.AstHelper;

static class Program
{
    static int checks;

    sealed class Case
    {
        public AstBlock Main = new(AstBlockType.Main);
        public AstBlock Body = new(AstBlockType.DoWhile, Const(IrConsts.False));
        public List<AstOperand> Flags = [], Inputs = [], Outputs = [];
        public AstOperand Flag() { AstOperand f = Local(AggregateType.Bool); Flags.Add(f); Main.Add(Assign(f, Const(IrConsts.False))); return f; }
        public AstOperand Input() { AstOperand x = Local(AggregateType.Bool); Inputs.Add(x); return x; }
        public AstOperand Output() { AstOperand o = Local(AggregateType.S32); Outputs.Add(o); return o; }
    }

    static IAstNode Not(IAstNode a) => new AstOperation(Instruction.LogicalNot, a);
    static IAstNode Or(IAstNode a, IAstNode b) => new AstOperation(Instruction.LogicalOr, a, b);
    static IAstNode And(IAstNode a, IAstNode b) => new AstOperation(Instruction.LogicalAnd, a, b);
    static AstBlock If(IAstNode cond, params IAstNode[] body) { AstBlock b = new(AstBlockType.If, cond); foreach (IAstNode n in body) b.Add(n); return b; }
    static AstBlock Else(params IAstNode[] body) { AstBlock b = new(AstBlockType.Else); foreach (IAstNode n in body) b.Add(n); return b; }
    static AstAssignment Set(AstOperand o, int v) => Assign(o, Const(v));
    static AstOperand B() => Local(AggregateType.Bool);

    static void Add(AstBlock block, params IAstNode[] nodes) { foreach (IAstNode n in nodes) block.Add(n); }

    // Interpreter: eager logic, a read of a local not yet written fails
    static Dictionary<AstOperand, int> Run(AstBlock main, Dictionary<AstOperand, int> inputs)
    {
        Dictionary<AstOperand, int> locals = new(inputs);
        int Eval(IAstNode node)
        {
            if (node is AstOperand o)
            {
                if (o.Type == OperandType.Constant) return o.Value;
                return locals.TryGetValue(o, out int v) ? v : throw new InvalidOperationException("read of an undefined local");
            }
            AstOperation op = (AstOperation)node;
            int[] s = Enumerable.Range(0, op.SourcesCount).Select(i => Eval(op.GetSource(i))).ToArray();
            return op.Inst switch
            {
                Instruction.LogicalNot => s[0] == 0 ? -1 : 0,
                Instruction.LogicalAnd => s[0] != 0 && s[1] != 0 ? -1 : 0,
                Instruction.LogicalOr => s[0] != 0 || s[1] != 0 ? -1 : 0,
                _ => throw new InvalidOperationException("fixture op " + op.Inst),
            };
        }
        void Block(AstBlock block)
        {
            bool taken = false;
            foreach (IAstNode node in block)
            {
                if (node is AstAssignment a) { locals[(AstOperand)a.Destination] = Eval(a.Source); continue; }
                AstBlock b = (AstBlock)node;
                switch (b.Type)
                {
                    case AstBlockType.If: taken = Eval(b.Condition) != 0; if (taken) Block(b); break;
                    case AstBlockType.Else: if (!taken) Block(b); break;
                    case AstBlockType.DoWhile: do { Block(b); } while (Eval(b.Condition) != 0); break;
                    default: throw new InvalidOperationException("fixture block " + b.Type);
                }
            }
        }
        Block(main);
        return locals;
    }

    static string Print(IAstNode node, int depth = 0)
    {
        string Expr(IAstNode n) => n switch
        {
            AstOperand { Type: OperandType.Constant } c => c.Value.ToString(),
            AstOperand o => "v" + o.GetHashCode().ToString("x"),
            AstOperation op => op.Inst + "(" + string.Join(",", Enumerable.Range(0, op.SourcesCount).Select(i => Expr(op.GetSource(i)))) + ")",
            _ => "?",
        };
        StringBuilder sb = new();
        string pad = new(' ', depth * 2);
        if (node is AstAssignment a) return pad + Expr(a.Destination) + " = " + Expr(a.Source) + "\n";
        AstBlock b = (AstBlock)node;
        sb.Append(pad + b.Type + (b.Condition != null ? " " + Expr(b.Condition) : "") + "\n");
        foreach (IAstNode child in b) sb.Append(Print(child, depth + 1));
        return sb.ToString();
    }

    static void Check(string name, Func<Case> build, bool folds)
    {
        Case c = build();
        c.Main.Add(c.Body);
        string before = Print(c.Main);
        Case reference = build();
        reference.Main.Add(reference.Body);
        GotoFlagSpecialization.Apply(c.Main, c.Flags, name);
        string after = Print(c.Main);
        if ((before != after) != folds) throw new InvalidOperationException($"{name}: expected the pass to {(folds ? "fold" : "leave")} it\n{after}");
        for (int bits = 0; bits < 1 << c.Inputs.Count; bits++)
        {
            Dictionary<AstOperand, int> In(Case k) => k.Inputs.Select((x, i) => (x, i)).ToDictionary(p => p.x, p => (bits >> p.i & 1) != 0 ? -1 : 0);
            Dictionary<AstOperand, int> want = Run(reference.Main, In(reference)), got = Run(c.Main, In(c));
            for (int i = 0; i < c.Outputs.Count; i++)
            {
                int w = want.GetValueOrDefault(reference.Outputs[i], -123), g = got.GetValueOrDefault(c.Outputs[i], -123);
                if (w != g) throw new InvalidOperationException($"{name}: inputs {bits}: output {i} {g}, want {w}\n{after}");
                checks++;
            }
        }
        Console.WriteLine($"{name}: {(folds ? "folded" : "left")}, same outputs");
    }

    // f = x set by a "goto"; C (c) is defined only where the goto is not taken
    static Case Either(Func<Case, AstOperand, AstOperand, AstOperand, AstOperand, IAstNode[]> triple, bool split = true, bool twoFlags = false)
    {
        Case k = new();
        AstOperand f = k.Flag(), x = k.Input(), y = k.Input(), c = B(), o = k.Output();
        AstOperand g = twoFlags ? k.Flag() : null;
        if (split) Add(k.Body, If(x, Assign(f, Const(IrConsts.True))), Else(Assign(c, y)));   // f known on each path: the guard decides
        else Add(k.Body, Assign(f, x), If(Not(f), Assign(c, y)));                              // f unknown: the guard is kept
        if (g != null) Add(k.Body, Assign(g, Const(IrConsts.False)));
        Add(k.Body, triple(k, f, c, o, g));
        return k;
    }

    static IAstNode[] G1(Case k, AstOperand f, AstOperand c, AstOperand o, IAstNode e, params IAstNode[] after)
    {
        AstOperand r = B();
        return [Assign(r, e), If(Not(r), Assign(r, c)), If(r, Assign(f, Const(IrConsts.False)), Set(o, 1)), Else(Set(o, 2)), .. after];
    }

    static int Main()
    {
        try
        {
            // G1 (goto into the then): decided both ways, and kept with f unknown (the else learns f false)
            Check("g1-decided", () => Either((k, f, c, o, _) => G1(k, f, c, o, f)), true);
            Check("g1-unknown", () => Either((k, f, c, o, _) => G1(k, f, c, o, f), split: false), true);
            // G2 (goto into the else): r = !f; if (r) { r = C; } if (r) {...} else { f = false; ... }
            Func<Case, AstOperand, AstOperand, AstOperand, AstOperand, IAstNode[]> g2 = (k, f, c, o, _) =>
            {
                AstOperand r = B();
                return [Assign(r, Not(f)), If(r, Assign(r, c)), If(r, Set(o, 1)), Else(Assign(f, Const(IrConsts.False)), Set(o, 2))];
            };
            Check("g2-decided", () => Either(g2), true);
            Check("g2-unknown", () => Either(g2, split: false), true);
            // G1 inside G2's else, same flag; the inner C (d) also defined only off the goto path
            Check("g1-in-g2", () =>
            {
                Case k = new();
                AstOperand f = k.Flag(), x = k.Input(), y = k.Input(), w = k.Input(), c = B(), d = B(), o = k.Output(), r1 = B(), r2 = B();
                Add(k.Body, If(x, Assign(f, Const(IrConsts.True))), Else(Assign(c, y), Assign(d, w)),
                    Assign(r1, Not(f)), If(r1, Assign(r1, c)), If(r1, Set(o, 1)),
                    Else(Assign(r2, f), If(Not(r2), Assign(r2, d)), If(r2, Assign(f, Const(IrConsts.False)), Set(o, 2)), Else(Set(o, 3))));
                return k;
            }, true);
            // v2.1, C reads a flag: folded with the flags known at r = C (E false there): to true (then), to false (if (E)), unknown (kept, C folded)
            Check("c-flag-true", () => Either((k, f, c, o, _) => { AstOperand r = B();
                return [Assign(r, f), If(Not(r), Assign(r, Or(c, Not(f)))), If(r, Assign(f, Const(IrConsts.False)), Set(o, 1)), Else(Set(o, 2))]; }, split: false), true);
            Check("c-flag-false", () => Either((k, f, c, o, _) => { AstOperand r = B();
                return [Assign(r, f), If(Not(r), Assign(r, And(c, f))), If(r, Assign(f, Const(IrConsts.False)), Set(o, 1)), Else(Set(o, 2))]; }, split: false), true);
            Check("c-reads-flag", () => Either((k, f, c, o, _) => { AstOperand r = B();
                return [Assign(r, f), If(Not(r), Assign(r, Or(c, f))), If(r, Assign(f, Const(IrConsts.False)), Set(o, 1)), Else(Set(o, 2))]; }, split: false), true);
            // v2.2, E = p (the goto's predicate x, f = x on the goto path): C folds to true (then), to false (if (p)); G2 with C unknown kept; mixed E (f || y)
            Check("p-c-true", () => Either((k, f, c, o, _) => { AstOperand r = B();
                return [Assign(r, k.Inputs[0]), If(Not(r), Assign(r, Or(c, f))), If(r, Assign(f, Const(IrConsts.False)), Set(o, 1)), Else(Set(o, 2))]; }), true);
            Check("p-c-false", () => Either((k, f, c, o, _) => { AstOperand r = B();
                return [Assign(r, k.Inputs[0]), If(Not(r), Assign(r, And(c, Not(f)))), If(r, Assign(f, Const(IrConsts.False)), Set(o, 1)), Else(Assign(f, Const(IrConsts.False)), Set(o, 2))]; }), true);
            Check("g2-p-kept", () => Either((k, f, c, o, _) => { AstOperand r = B();
                return [Assign(r, Not(k.Inputs[0])), If(r, Assign(r, Or(c, f))), If(r, Assign(f, Const(IrConsts.False)), Set(o, 1)), Else(Assign(f, Const(IrConsts.False)), Set(o, 2))]; }), true);
            Check("e-mixed", () => Either((k, f, c, o, _) => G1(k, f, c, o, Or(f, k.Inputs[1])), split: false), true);
            Check("e-two-flags-unknown", () => Either((k, f, c, o, g) => G1(k, f, c, o, Or(f, g)), split: false, twoFlags: true), true);
            // Left alone (the region then bails as before): r read again, a statement inside the triple, the triple split across blocks,
            // E = p and C unknown with f unknown (r false does not tell f)
            Check("r-read-outside", () => Either((k, f, c, o, _) => { AstOperand o2 = k.Output(); AstOperand r = B();
                return [Assign(r, f), If(Not(r), Assign(r, c)), If(r, Assign(f, Const(IrConsts.False)), Set(o, 1)), Else(Set(o, 2)), Assign(o2, r)]; }, split: false), false);
            Check("statement-between", () => Either((k, f, c, o, _) => { AstOperand r = B(), o2 = k.Output();
                return [Assign(r, f), Set(o2, 5), If(Not(r), Assign(r, c)), If(r, Assign(f, Const(IrConsts.False)), Set(o, 1)), Else(Set(o, 2))]; }, split: false), false);
            Check("split-across-blocks", () => Either((k, f, c, o, _) => { AstOperand r = B();
                return [Assign(r, f), If(Const(IrConsts.True), If(Not(r), Assign(r, c)), If(r, Assign(f, Const(IrConsts.False)), Set(o, 1)), Else(Set(o, 2)))]; }, split: false), false);
            Check("p-unknown-flag", () => Either((k, f, c, o, _) => G1(k, f, c, o, k.Inputs[0]), split: false), false);
            Console.WriteLine($"Goto-flag guard: {checks} output checks passed; no undefined reads.");
            return 0;
        }
        catch (Exception error) { Console.Error.WriteLine(error); return 1; }
    }
}
