using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using System;
using System.Collections.Generic;
using System.Linq;
using static Ryujinx.Graphics.Shader.IntermediateRepresentation.OperandHelper;

namespace Ryujinx.Graphics.Shader.Translation.Optimizations
{
    static partial class GlobalToStorage
    {
        // nxnative: a loop-invariant base pointer (baseLo, baseHi) pre-resolved once in a loop preheader (HoistBlock) for strided-array fast paths.
        private sealed class LoopInvBase
        {
            public readonly Operand BaseLo;
            public readonly Operand BaseHi;
            public readonly BasicBlock HoistBlock;
            public readonly bool ReconstructBindlessBase;

            public Operand PoolLoLo;
            public Operand PoolLoHi;
            public Operand PoolHiLo;
            public Operand PoolHiHi;
            public Operand DeltaLo;
            public Operand DeltaHi;
            public Operand MapIdx;

            public bool Emitted => PoolLoLo != null;

            public LoopInvBase(Operand baseLo, Operand baseHi, BasicBlock hoistBlock, bool reconstructBindlessBase = false)
            {
                BaseLo = baseLo;
                BaseHi = baseHi;
                HoistBlock = hoistBlock;
                ReconstructBindlessBase = reconstructBindlessBase;
            }

            public void CopyTo(Operand[] dst, ref int pos, bool includeMapIdx)
            {
                dst[pos++] = PoolLoLo;
                dst[pos++] = PoolLoHi;
                dst[pos++] = PoolHiLo;
                dst[pos++] = PoolHiHi;
                dst[pos++] = DeltaLo;
                dst[pos++] = DeltaHi;
                if (includeMapIdx)
                {
                    dst[pos++] = MapIdx;
                }
            }
        }

        // nxnative: Unified 2-level (1 MiB L1 / 4 KiB L2) header embedded in g_gmem_buf right after the entry array (dmsh_abi.h DMSH_GMEM_HDR_WORD).
        // 10 active uint32 words: [0..1]=zero_bank GPU addr, [2..3]=l1_base, [4..5]=l1_span, [6]=l1_word_off, [7..8]=l2_gpu_addr, [9]=radix_word_off (0 on <=1 TiB L1/L2 path).
        private const int GmemHdrWord = (1 << GmemMapLog2) * GmemMapEntryWords;
        private const int UnifiedHdrWordCount = 10;

        private static Operand LoadMapWord(EmitterContext context, int mapBinding, Operand wordIndex)
        {
            return context.Load(StorageKind.StorageBuffer, mapBinding, Const(0), wordIndex);
        }

        private readonly struct UnifiedHdr
        {
            public readonly Operand[] Words;

            public Operand ZbLo => Words[0];
            public Operand ZbHi => Words[1];
            public Operand L1BaseLo => Words[2];
            public Operand L1BaseHi => Words[3];
            public Operand L1SpanLo => Words[4];
            public Operand L1SpanHi => Words[5];
            public Operand L1Off => Words[6];
            public Operand L2GpuLo => Words[7];
            public Operand L2GpuHi => Words[8];
            public Operand RadixOff => Words[9];

            public UnifiedHdr(Operand[] words)
            {
                Words = words;
            }

            public void CopyTo(Operand[] dst, ref int pos)
            {
                for (int i = 0; i < UnifiedHdrWordCount; i++)
                {
                    dst[pos++] = Words[i];
                }
            }
        }

        private static UnifiedHdr LoadUnifiedHdr(EmitterContext context, int mapBinding)
        {
            Operand[] words = new Operand[UnifiedHdrWordCount];
            for (int i = 0; i < UnifiedHdrWordCount; i++)
            {
                words[i] = LoadMapWord(context, mapBinding, Const(GmemHdrWord + i));
            }
            return new UnifiedHdr(words);
        }

        private static UnifiedHdr UnifiedHdrFromArgs(int startArg)
        {
            Operand[] words = new Operand[UnifiedHdrWordCount];
            for (int i = 0; i < UnifiedHdrWordCount; i++)
            {
                words[i] = Argument(startArg + i);
            }
            return new UnifiedHdr(words);
        }

        private static (Operand Lo, Operand Hi) EmitAdd64(EmitterContext context, Operand aLo, Operand aHi, Operand bLo, Operand bHi = null)
        {
            Operand sumLo = context.IAdd(aLo, bLo);
            Operand carry = context.ConditionalSelect(context.ICompareLessUnsigned(sumLo, aLo), Const(1), Const(0));
            Operand sumHi = bHi == null ? context.IAdd(aHi, carry) : context.IAdd(context.IAdd(aHi, bHi), carry);
            return (sumLo, sumHi);
        }

        private static (Operand Lo, Operand Hi) EmitSub64(EmitterContext context, Operand aLo, Operand aHi, Operand bLo, Operand bHi, out Operand borrow)
        {
            Operand diffLo = context.ISubtract(aLo, bLo);
            borrow = context.ConditionalSelect(context.ICompareLessUnsigned(aLo, bLo), Const(1), Const(0));
            Operand diffHi = bHi == null ? context.ISubtract(aHi, borrow) : context.ISubtract(context.ISubtract(aHi, bHi), borrow);
            return (diffLo, diffHi);
        }

        private static Operand EmitClampedRem32(EmitterContext context, Operand hiLo, Operand hiHi, Operand addrLo, Operand addrHi)
        {
            var (remLo, remHi) = EmitSub64(context, hiLo, hiHi, addrLo, addrHi, out _);
            return context.ConditionalSelect(context.ICompareNotEqual(remHi, Const(0)), Const(-1), remLo);
        }

        private static Operand EmitCmpLt64(EmitterContext context, Operand aLo, Operand aHi, Operand bLo, Operand bHi)
        {
            return context.BitwiseOr(
                context.ICompareLessUnsigned(aHi, bHi),
                context.BitwiseAnd(context.ICompareEqual(aHi, bHi), context.ICompareLessUnsigned(aLo, bLo)));
        }

        private static Operand EmitCmpGe64(EmitterContext context, Operand aLo, Operand aHi, Operand bLo, Operand bHi)
        {
            return context.BitwiseOr(
                context.ICompareGreaterUnsigned(aHi, bHi),
                context.BitwiseAnd(context.ICompareEqual(aHi, bHi), context.ICompareGreaterOrEqualUnsigned(aLo, bLo)));
        }

        private static (Operand Lo, Operand Hi) EmitReconstructBindlessBase(Action<Operation> emit, Operand baseLo, Operand baseHi)
        {
            Operand shlLo = Local();
            Operand shrLo = Local();
            emit(new Operation(Instruction.ShiftLeft, shlLo, baseLo, Const(4)));
            emit(new Operation(Instruction.ShiftRightU32, shrLo, baseLo, Const(28)));
            Operand hiBits;
            if (baseHi is { Type: OperandType.Constant, Value: 0 })
            {
                hiBits = shrLo;
            }
            else
            {
                Operand shlHi = Local();
                hiBits = Local();
                emit(new Operation(Instruction.ShiftLeft, shlHi, baseHi, Const(4)));
                emit(new Operation(Instruction.BitwiseOr, hiBits, shlHi, shrLo));
            }
            Operand maskedHi = Local();
            emit(new Operation(Instruction.BitwiseAnd, maskedHi, hiBits, Const(0x1ffff)));
            return (shlLo, maskedHi);
        }

        private static void StoreRawBaseMem(EmitterContext context, int[] baseMem, Operand v0, Operand v1, Operand v2, Operand v3, Operand v4, Operand v5)
        {
            context.Store(StorageKind.LocalMemory, baseMem[0], v0);
            context.Store(StorageKind.LocalMemory, baseMem[1], v1);
            context.Store(StorageKind.LocalMemory, baseMem[2], v2);
            context.Store(StorageKind.LocalMemory, baseMem[3], v3);
            context.Store(StorageKind.LocalMemory, baseMem[4], v4);
            if (v5 != null)
            {
                context.Store(StorageKind.LocalMemory, baseMem[5], v5);
            }
        }

        private static (Operand V0, Operand V1, Operand V2, Operand V3, Operand V4, Operand V5) LoadRawBaseMem(Action<Operation> emit, int[] baseMem, bool loadSixth = true)
        {
            Operand v0 = Local();
            Operand v1 = Local();
            Operand v2 = Local();
            Operand v3 = Local();
            Operand v4 = Local();
            Operand v5 = loadSixth ? Local() : null;
            emit(new Operation(Instruction.Load, StorageKind.LocalMemory, v0, Const(baseMem[0])));
            emit(new Operation(Instruction.Load, StorageKind.LocalMemory, v1, Const(baseMem[1])));
            emit(new Operation(Instruction.Load, StorageKind.LocalMemory, v2, Const(baseMem[2])));
            emit(new Operation(Instruction.Load, StorageKind.LocalMemory, v3, Const(baseMem[3])));
            emit(new Operation(Instruction.Load, StorageKind.LocalMemory, v4, Const(baseMem[4])));
            if (loadSixth)
            {
                emit(new Operation(Instruction.Load, StorageKind.LocalMemory, v5, Const(baseMem[5])));
            }
            return (v0, v1, v2, v3, v4, v5);
        }

        // Bit-exact check that [addr, addr + accessBytes) lies within [0, hi).
        // When accessBytes > 1, reuses hiLo < addrLo as both the low-word underflow check and the 64-bit subtraction borrow
        // (remGeSpan already rejects addr == hi), eliminating a duplicate 64-bit comparison.
        private static Operand EmitAddrInUpperBound(EmitterContext context, Operand addrLo, Operand addrHi, Operand hiLo, Operand hiHi, int accessBytes)
        {
            if (accessBytes <= 1)
            {
                return EmitCmpLt64(context, addrLo, addrHi, hiLo, hiHi);
            }

            Operand hiLtLo = context.ICompareLessUnsigned(hiLo, addrLo);
            Operand remBorrow = context.ConditionalSelect(hiLtLo, Const(1), Const(0));
            Operand remLo = context.ISubtract(hiLo, addrLo);
            Operand remHi = context.ISubtract(context.ISubtract(hiHi, addrHi), remBorrow);
            Operand hiGeAddr = context.BitwiseOr(
                context.ICompareLessUnsigned(addrHi, hiHi),
                context.BitwiseAnd(context.ICompareEqual(addrHi, hiHi), context.ICompareEqual(remBorrow, Const(0))));
            Operand remGeSpan = context.BitwiseOr(
                context.ICompareNotEqual(remHi, Const(0)),
                context.ICompareGreaterOrEqualUnsigned(remLo, Const(accessBytes)));
            return context.BitwiseAnd(hiGeAddr, remGeSpan);
        }

        // nxnative: unified 2-level (1 MiB L1 / 4 KiB L2) lookup in g_gmem_buf with a cold wide-VA (>1 TiB) 4-level radix fallback.
        // Fast path (hdr.RadixOff == 0, warp-uniform for all <=1 TiB tables): 1 L1 load + 1 16-byte-aligned 128-bit vector leaf load directly into SSA locals (zero gmem_vec).
        // Wide-VA fallback (hdr.RadixOff != 0): walks the 4-level (9+9+9+9) radix directory via dmsh_raw_find so all 48-bit addresses (0..256 TiB) stay sound.
        private static (Operand Ok, Operand HostLo, Operand HostHi, Operand MapIdx, Operand ZbLo, Operand ZbHi, Operand HiLo, Operand HiHi, Operand DeltaLo, Operand DeltaHi)
            EmitUnifiedLookup(GtsContext gtsContext, EmitterContext context, int mapBinding, UnifiedHdr hdr, Operand addrLo, Operand addrHi, int accessBytes)
        {
            Operand okInt = Local();
            Operand deltaLo = Local();
            Operand deltaHi = Local();
            Operand hiLo = Local();
            Operand hiHi = Local();
            Operand mapIdx = Local();

            Operand lblWideVa = Label();
            Operand lblMerge = Label();
            context.BranchIfTrue(lblWideVa, context.ICompareNotEqual(hdr.RadixOff, Const(0)));

            // Fast 2-level L1/L2 path (0 divergent branches)
            {
                var (relLo, relHi) = EmitSub64(context, addrLo, addrHi, hdr.L1BaseLo, hdr.L1BaseHi, out _);
                Operand inSpan = EmitCmpLt64(context, relLo, relHi, hdr.L1SpanLo, hdr.L1SpanHi);

                Operand l1Idx = context.BitwiseOr(context.ShiftLeft(relHi, Const(12)), context.ShiftRightU32(relLo, Const(20)));
                Operand safeL1Idx = context.ConditionalSelect(inSpan, l1Idx, Const(0));
                Operand l2Blk = context.ConditionalSelect(inSpan, LoadMapWord(context, mapBinding, context.IAdd(hdr.L1Off, safeL1Idx)), Const(0));

                Operand l2Idx = context.BitwiseAnd(context.ShiftRightU32(addrLo, Const(12)), Const(255));
                Operand leafIdx = context.BitwiseOr(context.ShiftLeft(l2Blk, Const(8)), l2Idx);
                Operand leafByteOff = context.ShiftLeft(leafIdx, Const(4));

                Operand fDeltaLo = Local();
                Operand fDeltaHi = Local();
                Operand fHiLo = Local();
                Operand fHiHiK = Local();
                Operation leafLoad = new(Instruction.Load, StorageKind.GlobalMemoryVector, fDeltaLo, hdr.L2GpuLo, hdr.L2GpuHi, Const(4), Const(-1), leafByteOff);
                leafLoad.AppendDests([fDeltaHi, fHiLo, fHiHiK]);
                context.Add(leafLoad);

                Operand fHiHi = context.BitwiseAnd(fHiHiK, Const(0xffff));
                Operand fMapIdx = context.ShiftRightU32(fHiHiK, Const(16));
                Operand fOk = EmitAddrInUpperBound(context, addrLo, addrHi, fHiLo, fHiHi, accessBytes);

                context.Copy(okInt, context.ConditionalSelect(fOk, Const(1), Const(0)));
                context.Copy(deltaLo, fDeltaLo);
                context.Copy(deltaHi, fDeltaHi);
                context.Copy(hiLo, fHiLo);
                context.Copy(hiHi, fHiHi);
                context.Copy(mapIdx, fMapIdx);
                context.Branch(lblMerge);
            }

            // Cold wide-VA (>1 TiB) 4-level radix fallback
            context.MarkLabel(lblWideVa);
            {
                Operand lblWideMiss = Label();
                Operand sel = context.Call(GetRawFindFunction(gtsContext, mapBinding), true, addrLo, addrHi, hdr.RadixOff);
                context.BranchIfFalse(lblWideMiss, context.ICompareNotEqual(sel, Const(0)));

                Operand found = context.IMultiply(sel, Const(GmemMapEntryWords));
                Operand wHiLo = LoadMapWord(context, mapBinding, context.IAdd(found, Const(2)));
                Operand wHiHi = LoadMapWord(context, mapBinding, context.IAdd(found, Const(3)));
                Operand wDeltaLo = LoadMapWord(context, mapBinding, context.IAdd(found, Const(4)));
                Operand wDeltaHi = LoadMapWord(context, mapBinding, context.IAdd(found, Const(5)));
                Operand wOk = EmitAddrInUpperBound(context, addrLo, addrHi, wHiLo, wHiHi, accessBytes);

                context.Copy(okInt, context.ConditionalSelect(wOk, Const(1), Const(0)));
                context.Copy(deltaLo, wDeltaLo);
                context.Copy(deltaHi, wDeltaHi);
                context.Copy(hiLo, wHiLo);
                context.Copy(hiHi, wHiHi);
                context.Copy(mapIdx, sel);
                context.Branch(lblMerge);

                context.MarkLabel(lblWideMiss);
                context.Copy(okInt, Const(0));
                context.Copy(deltaLo, Const(0));
                context.Copy(deltaHi, Const(0));
                context.Copy(hiLo, Const(0));
                context.Copy(hiHi, Const(0));
                context.Copy(mapIdx, Const(0));
            }

            context.MarkLabel(lblMerge);
            Operand ok = context.ICompareNotEqual(okInt, Const(0));
            var (hostLo, hostHi) = EmitAdd64(context, addrLo, addrHi, deltaLo, deltaHi);
            return (ok, hostLo, hostHi, mapIdx, hdr.ZbLo, hdr.ZbHi, hiLo, hiHi, deltaLo, deltaHi);
        }

        private static void EmitSingleSpanRawBaseHit(EmitterContext context, int[] baseMem, Operand hostLo, Operand hostHi)
        {
            StoreRawBaseMem(context, baseMem, hostLo, hostHi, hostLo, hostHi, Const(4096), null);
            context.Return(Const(4096));
        }

        // Detect natural loops via back-edges u -> h where Dominates(h, u).
        private static Dictionary<BasicBlock, HashSet<BasicBlock>> FindNaturalLoops(BasicBlock[] blocks)
        {
            Dictionary<BasicBlock, HashSet<BasicBlock>> loopBodies = [];
            foreach (BasicBlock h in blocks)
            {
                foreach (BasicBlock u in h.Predecessors)
                {
                    if (!Dominates(h, u, true))
                    {
                        continue;
                    }

                    if (!loopBodies.TryGetValue(h, out HashSet<BasicBlock> body))
                    {
                        body = [h];
                        loopBodies[h] = body;
                    }

                    if (body.Add(u))
                    {
                        Stack<BasicBlock> stack = new();
                        stack.Push(u);
                        while (stack.Count > 0)
                        {
                            BasicBlock cur = stack.Pop();
                            foreach (BasicBlock pred in cur.Predecessors)
                            {
                                if (body.Add(pred))
                                {
                                    stack.Push(pred);
                                }
                            }
                        }
                    }
                }
            }
            return loopBodies;
        }

        private static (BasicBlock BestPre, List<BasicBlock> LiftedLoops) FindOutermostHoistPreheader(
            List<BasicBlock> enc,
            int startIdx,
            Func<BasicBlock, bool> gateFn,
            Dictionary<Operand, BasicBlock> defBlock,
            bool hasDom,
            params Operand[] ops)
        {
            BasicBlock bestPre = null;
            List<BasicBlock> liftedLoops = [];
            for (int li = startIdx; li < enc.Count; li++)
            {
                BasicBlock h = enc[li];
                BasicBlock pre = h.ImmediateDominator;
                if (pre == null || pre == h || !gateFn(h))
                {
                    break;
                }
                bool allDom = true;
                foreach (Operand op in ops)
                {
                    if (!OperandDominates(op, pre, defBlock, hasDom))
                    {
                        allDom = false;
                        break;
                    }
                }
                if (allDom)
                {
                    bestPre = pre;
                    liftedLoops.Add(h);
                }
                else
                {
                    break;
                }
            }
            return (bestPre, liftedLoops);
        }

        private static bool IsHoistablePureAlu(Instruction inst)
        {
            return inst is Instruction.Copy
                or Instruction.Add
                or Instruction.Subtract
                or Instruction.Multiply
                or Instruction.ShiftLeft
                or Instruction.ShiftRightU32
                or Instruction.ShiftRightS32
                or Instruction.BitwiseAnd
                or Instruction.BitwiseOr
                or Instruction.BitwiseExclusiveOr
                or Instruction.BitwiseNot
                or Instruction.BitfieldExtractU32
                or Instruction.BitfieldExtractS32
                or Instruction.BitfieldInsert
                or Instruction.CompareEqual
                or Instruction.CompareNotEqual
                or Instruction.CompareLess
                or Instruction.CompareLessU32
                or Instruction.CompareLessOrEqual
                or Instruction.CompareLessOrEqualU32
                or Instruction.CompareGreater
                or Instruction.CompareGreaterU32
                or Instruction.CompareGreaterOrEqual
                or Instruction.CompareGreaterOrEqualU32
                or Instruction.ConditionalSelect
                or Instruction.Negate
                or Instruction.LogicalAnd
                or Instruction.LogicalOr
                or Instruction.LogicalNot;
        }

        // nxnative: structural value numberer for read-only SSBO/CB loads, pure integer ALU, and uniform-input Phis.
        // Allows raw load coalescing and intra-region base sharing to match pointers and offsets recomputed or reloaded
        // across unrolled branches (e.g. spilled SSBO pointer reloads merged through Phi nodes).
        private sealed class ExprValueNumberer
        {
            private enum KeyKind : byte
            {
                Const = 1,
                Cbuf = 2,
                CbLoad = 3,
                RoSbufLoad = 4,
                Alu = 5,
            }

            private readonly struct Key : IEquatable<Key>
            {
                public readonly KeyKind Kind;
                public readonly int A;
                public readonly int B;
                public readonly int C;
                public readonly int D;

                public Key(KeyKind kind, int a, int b = 0, int c = 0, int d = 0)
                {
                    Kind = kind;
                    A = a;
                    B = b;
                    C = c;
                    D = d;
                }

                public bool Equals(Key other) => Kind == other.Kind && A == other.A && B == other.B && C == other.C && D == other.D;
                public override bool Equals(object obj) => obj is Key other && Equals(other);
                public override int GetHashCode() => HashCode.Combine((int)Kind, A, B, C, D);
            }

            private readonly GtsContext _gtsContext;
            private readonly Dictionary<Operand, BasicBlock> _defBlock;
            private readonly bool _shaderHasMemWrite;
            private readonly Dictionary<Operand, int> _ids = [];
            private readonly Dictionary<Key, int> _table = [];
            private readonly HashSet<Operand> _visiting = [];
            private int _nextId = 1;

            public ExprValueNumberer(GtsContext gtsContext, Dictionary<Operand, BasicBlock> defBlock, bool shaderHasMemWrite)
            {
                _gtsContext = gtsContext;
                _defBlock = defBlock;
                _shaderHasMemWrite = shaderHasMemWrite;
            }

            public int GetId(Operand op) => GetId(op, 0);

            private int Intern(Key key)
            {
                if (!_table.TryGetValue(key, out int id))
                {
                    id = _nextId++;
                    _table[key] = id;
                }
                return id;
            }

            private static bool IsCommutative(Instruction inst) => inst is
                Instruction.Add
                or Instruction.Multiply
                or Instruction.BitwiseAnd
                or Instruction.BitwiseOr
                or Instruction.BitwiseExclusiveOr
                or Instruction.CompareEqual
                or Instruction.CompareNotEqual
                or Instruction.LogicalAnd
                or Instruction.LogicalOr;

            private int GetId(Operand op, int depth)
            {
                if (op == null)
                {
                    return -1;
                }

                op = PeelZeroAdd(op);
                if (op.Type == OperandType.Constant)
                {
                    return Intern(new Key(KeyKind.Const, op.Value));
                }
                if (op.Type == OperandType.ConstantBuffer)
                {
                    return Intern(new Key(KeyKind.Cbuf, op.Value));
                }
                if (op.Type != OperandType.LocalVariable)
                {
                    if (!_ids.TryGetValue(op, out int otherId))
                    {
                        otherId = _nextId++;
                        _ids[op] = otherId;
                    }
                    return otherId;
                }
                if (_ids.TryGetValue(op, out int cached))
                {
                    return cached;
                }
                if (depth > 8 || !_visiting.Add(op))
                {
                    // Cycle or depth cap: return a fresh non-matching id without poisoning _ids for shallower calls.
                    return _nextId++;
                }

                int id = -1;
                if (op.AsgOp is PhiNode phi)
                {
                    int common = -1;
                    bool ok = true;
                    for (int i = 0; i < phi.SourcesCount; i++)
                    {
                        Operand src = PeelZeroAdd(phi.GetSource(i));
                        if (ReferenceEquals(src, op))
                        {
                            continue;
                        }
                        if (_visiting.Contains(src))
                        {
                            ok = false;
                            break;
                        }
                        int sid = GetId(src, depth + 1);
                        if (common < 0)
                        {
                            common = sid;
                        }
                        else if (common != sid)
                        {
                            ok = false;
                            break;
                        }
                    }
                    if (ok && common >= 0)
                    {
                        id = common;
                    }
                }
                else if (op.AsgOp is Operation defOp)
                {
                    if (defOp.Inst == Instruction.Load && defOp.StorageKind == StorageKind.ConstantBuffer && defOp.SourcesCount <= 3)
                    {
                        int s0 = defOp.SourcesCount > 0 ? GetId(defOp.GetSource(0), depth + 1) : -1;
                        int s1 = defOp.SourcesCount > 1 ? GetId(defOp.GetSource(1), depth + 1) : -1;
                        int s2 = defOp.SourcesCount > 2 ? GetId(defOp.GetSource(2), depth + 1) : -1;
                        id = Intern(new Key(KeyKind.CbLoad, s0, s1, s2));
                    }
                    else if (defOp.Inst == Instruction.Load &&
                             IsGlobalMemory(defOp.StorageKind) &&
                             !_shaderHasMemWrite &&
                             !defOp.GlobalCoherent &&
                             _defBlock != null &&
                             _defBlock.TryGetValue(op, out BasicBlock db))
                    {
                        SearchResult sr = FindUniqueBaseAddressCb(_gtsContext, db, defOp.GetSource(0), needsOffset: true, defOp.GetSource(1));
                        if (sr.Found)
                        {
                            Operand normOff = sr.Offset;
                            int totalConst = sr.ConstOffset;
                            if (normOff != null && TryExtractAddConst(normOff, out Operand innerOff, out int k))
                            {
                                normOff = innerOff;
                                totalConst += k;
                            }
                            int cbPacked = (sr.SbCbSlot << 16) | (sr.SbCbOffset & 0x7fff) | (sr.Handle ? 0x8000 : 0);
                            id = Intern(new Key(KeyKind.RoSbufLoad, (int)defOp.StorageKind, cbPacked, GetId(normOff, depth + 1), totalConst));
                        }
                    }
                    else if (defOp.StorageKind == StorageKind.None && IsHoistablePureAlu(defOp.Inst) && defOp.SourcesCount <= 3)
                    {
                        int s0 = defOp.SourcesCount > 0 ? GetId(defOp.GetSource(0), depth + 1) : -1;
                        int s1 = defOp.SourcesCount > 1 ? GetId(defOp.GetSource(1), depth + 1) : -1;
                        int s2 = defOp.SourcesCount > 2 ? GetId(defOp.GetSource(2), depth + 1) : -1;
                        if (defOp.SourcesCount == 2 && IsCommutative(defOp.Inst) && s0 > s1)
                        {
                            (s0, s1) = (s1, s0);
                        }
                        id = Intern(new Key(KeyKind.Alu, (int)defOp.Inst, s0, s1, s2));
                    }
                }

                _visiting.Remove(op);
                if (id < 0)
                {
                    id = _nextId++;
                }
                _ids[op] = id;
                return id;
            }
        }

        // Collect a small pure + read-only SSBO/CB expression DAG allowed by `allowCloneBlock` so a base pointer loaded
        // from a known storage buffer can be hoisted to `pre` (loop preheader or intra-region LCD) for dmsh_raw_inv_base.
        private static bool TryCollectHoistableExpr(
            GtsContext gtsContext,
            Operand op,
            BasicBlock pre,
            Func<BasicBlock, bool> allowCloneBlock,
            bool readOnly,
            Dictionary<Operand, BasicBlock> defBlock,
            bool hasDom,
            List<Operation> toClone,
            HashSet<Operation> visited,
            HashSet<Operation> visiting,
            ref int memLoads,
            int depth)
        {
            if (op == null || OperandDominates(op, pre, defBlock, hasDom))
            {
                return true;
            }
            if (depth > 10 || toClone.Count >= 32 || op.Type != OperandType.LocalVariable || op.AsgOp is not Operation defOp)
            {
                return false;
            }
            if (visited.Contains(defOp))
            {
                return true;
            }
            if (!defBlock.TryGetValue(op, out BasicBlock db) || !allowCloneBlock(db) || !visiting.Add(defOp))
            {
                return false;
            }

            bool ok = false;
            if (defOp.Inst == Instruction.Load && defOp.StorageKind == StorageKind.ConstantBuffer)
            {
                ok = true;
            }
            else if (defOp.Inst == Instruction.Load && defOp.StorageKind == StorageKind.GlobalMemory)
            {
                if (readOnly && !defOp.GlobalCoherent && memLoads < 2 &&
                    FindUniqueBaseAddressCb(gtsContext, db, defOp.GetSource(0), needsOffset: false, defOp.GetSource(1)).Found)
                {
                    memLoads++;
                    ok = true;
                }
            }
            else if (defOp.StorageKind == StorageKind.None && IsHoistablePureAlu(defOp.Inst))
            {
                ok = true;
            }

            if (ok)
            {
                for (int i = 0; i < defOp.SourcesCount; i++)
                {
                    if (!TryCollectHoistableExpr(gtsContext, defOp.GetSource(i), pre, allowCloneBlock, readOnly, defBlock, hasDom, toClone, visited, visiting, ref memLoads, depth + 1))
                    {
                        ok = false;
                        break;
                    }
                }
            }

            visiting.Remove(defOp);
            if (!ok)
            {
                return false;
            }
            visited.Add(defOp);
            toClone.Add(defOp);
            return true;
        }

        private static bool TryCollectHoistableBasePair(
            GtsContext gtsContext,
            Operand bLo,
            Operand bHi,
            BasicBlock pre,
            Func<BasicBlock, bool> allowCloneBlock,
            bool readOnly,
            Dictionary<Operand, BasicBlock> defBlock,
            bool hasDom,
            out List<Operation> toClone)
        {
            toClone = [];
            HashSet<Operation> visited = [];
            HashSet<Operation> visiting = [];
            int memLoads = 0;
            if (!TryCollectHoistableExpr(gtsContext, bLo, pre, allowCloneBlock, readOnly, defBlock, hasDom, toClone, visited, visiting, ref memLoads, 0) ||
                !TryCollectHoistableExpr(gtsContext, bHi, pre, allowCloneBlock, readOnly, defBlock, hasDom, toClone, visited, visiting, ref memLoads, 0))
            {
                toClone = null;
                return false;
            }
            return true;
        }

        private static (Operand Lo, Operand Hi) CloneHoistExprToPreheader(
            List<Operation> toClone,
            Operand bLo,
            Operand bHi,
            BasicBlock pre,
            Dictionary<Operand, BasicBlock> defBlock)
        {
            if (toClone == null || toClone.Count == 0)
            {
                return (bLo, bHi);
            }
            Dictionary<Operand, Operand> map = [];
            foreach (Operation orig in toClone)
            {
                Operand[] srcs = new Operand[orig.SourcesCount];
                for (int i = 0; i < orig.SourcesCount; i++)
                {
                    Operand s = orig.GetSource(i);
                    srcs[i] = map.TryGetValue(s, out Operand mapped) ? mapped : s;
                }
                Operand dest = Local();
                Operation cloned = new(orig.Inst, orig.StorageKind, dest, srcs);
                pre.Append(cloned);
                defBlock[dest] = pre;
                map[orig.Dest] = dest;
            }
            Operand outLo = map.TryGetValue(bLo, out Operand mLo) ? mLo : bLo;
            Operand outHi = map.TryGetValue(bHi, out Operand mHi) ? mHi : bHi;
            return (outLo, outHi);
        }

        // nxnative: natural-loop LICM for coalesced dmsh_raw_base groups + base-invariant (inv_base + varying_idx)
        // pre-resolution for compact strided-array loops (<= 64 raw ops, <= 128 blocks, <= 3 hoisted bases) +
        // intra-region same-base sharing (Step 3) at the LCD of >= 3 distinct sites within the same loop/region
        // without hoisting across giant loop backedges.
        private static void OptimizeLoopRawHoisting(
            GtsContext gtsContext,
            BasicBlock[] blocks,
            Dictionary<Operand, BasicBlock> defBlock,
            bool hasDom,
            ExprValueNumberer vn,
            bool shaderHasMemWrite)
        {
            const int MaxHoistedBasesPerLoop = 3;
            const int MaxLoopRawOpsForHoist = 64;
            const int MaxLoopBlocksForHoist = 128;
            const int MaxIntraRegionInvBases = 2;

            if (!hasDom || defBlock == null || blocks.Length < 2)
            {
                return;
            }

            Dictionary<BasicBlock, HashSet<BasicBlock>> loopBodies = FindNaturalLoops(blocks);

            List<BasicBlock> GetEnclosingLoops(BasicBlock b)
            {
                List<BasicBlock> headers = [];
                foreach ((BasicBlock h, HashSet<BasicBlock> body) in loopBodies)
                {
                    if (body.Contains(b))
                    {
                        headers.Add(h);
                    }
                }
                // Order innermost to outermost: if outer dominates inner, inner comes first.
                headers.Sort((a, c) =>
                {
                    if (a == c) return 0;
                    return Dominates(c, a, hasDom) ? -1 : 1;
                });
                return headers;
            }

            BasicBlock GetInnermostLoop(BasicBlock b)
            {
                List<BasicBlock> enc = GetEnclosingLoops(b);
                return enc.Count > 0 ? enc[0] : null;
            }

            // Count raw global ops and detect memory writes/barriers per loop.
            Dictionary<BasicBlock, int> rawOpsPerLoop = [];
            HashSet<BasicBlock> loopsWithMemWrite = [];
            if (loopBodies.Count > 0)
            {
                foreach (BasicBlock block in blocks)
                {
                    List<BasicBlock> enc = GetEnclosingLoops(block);
                    if (enc.Count == 0)
                    {
                        continue;
                    }
                    int blockRawOps = 0;
                    bool blockHasWrite = false;
                    for (LinkedListNode<INode> node = block.Operations.First; node != null; node = node.Next)
                    {
                        if (node.Value is Operation op)
                        {
                            if (IsGlobalMemory(op.StorageKind))
                            {
                                blockRawOps++;
                                if (op.Inst != Instruction.Load)
                                {
                                    blockHasWrite = true;
                                }
                            }
                            else if ((op.StorageKind == StorageKind.StorageBuffer && op.Inst != Instruction.Load) ||
                                     op.Inst is Instruction.Barrier or Instruction.MemoryBarrier or Instruction.Call)
                            {
                                blockHasWrite = true;
                            }
                        }
                    }
                    if (blockRawOps > 0)
                    {
                        foreach (BasicBlock h in enc)
                        {
                            rawOpsPerLoop[h] = rawOpsPerLoop.GetValueOrDefault(h) + blockRawOps;
                        }
                    }
                    if (blockHasWrite)
                    {
                        foreach (BasicBlock h in enc)
                        {
                            loopsWithMemWrite.Add(h);
                        }
                    }
                }
            }

            Dictionary<BasicBlock, int> hoistedPerLoop = [];

            // Collect unique RawCoalesceGroups once for Steps 1, 2, and 3.
            HashSet<RawCoalesceGroup> uniqueGroups = [];
            foreach (RawCoalesceMember m in gtsContext.RawCoalesced.Values)
            {
                uniqueGroups.Add(m.Group);
            }
            List<RawCoalesceGroup> sortedGroups = [.. uniqueGroups];
            sortedGroups.Sort((a, b) => b.MemberCount.CompareTo(a.MemberCount));

            bool LoopRawOpsOk(BasicBlock h) =>
                rawOpsPerLoop.GetValueOrDefault(h) <= MaxLoopRawOpsForHoist &&
                loopBodies[h].Count <= MaxLoopBlocksForHoist;

            if (loopBodies.Count > 0)
            {
                // 1. Full-VA LICM: lift RawCoalesceGroup.HoistBlock to h.ImmediateDominator when all base operands are loop-invariant.
                foreach (RawCoalesceGroup g in sortedGroups)
                {
                    if (g.MemberCount > MaxLoopRawOpsForHoist)
                    {
                        continue;
                    }

                    BasicBlock curBlock = g.HoistBlock ?? g.AnchorBlock;
                    if (curBlock == null)
                    {
                        continue;
                    }

                    List<BasicBlock> enc = GetEnclosingLoops(curBlock);
                    if (enc.Count == 0)
                    {
                        continue;
                    }

                    var (bestPre, liftedLoops) = FindOutermostHoistPreheader(
                        enc, 0,
                        h => hoistedPerLoop.GetValueOrDefault(h) < MaxHoistedBasesPerLoop && LoopRawOpsOk(h),
                        defBlock, hasDom,
                        g.BaseLo, g.BaseHi, g.DynOff);

                    if (bestPre != null)
                    {
                        g.HoistBlock = bestPre;
                        foreach (BasicBlock h in liftedLoops)
                        {
                            hoistedPerLoop[h] = hoistedPerLoop.GetValueOrDefault(h) + 1;
                        }
                    }
                }

                // 2. Base-invariant (inv_base + varying_idx) pre-resolution for strided arrays in compact loops.
                var invCandidates = new Dictionary<(Operand BaseLo, Operand BaseHi, BasicBlock Pre, bool Bindless), (List<BasicBlock> Loops, int Weight, List<RawCoalesceGroup> Groups, List<Operation> Ops, List<Operation> CloneOps)>();

                void AddInvCandidate(Operand bLo, Operand bHi, BasicBlock pre, bool bindless, List<BasicBlock> loops, int weight, RawCoalesceGroup grp, Operation op, List<Operation> cloneOps = null)
                {
                    var k = (bLo, bHi, pre, bindless);
                    if (!invCandidates.TryGetValue(k, out var entry))
                    {
                        entry = ([.. loops], 0, [], [], cloneOps);
                    }
                    entry.Weight += weight;
                    if (grp != null) entry.Groups.Add(grp);
                    if (op != null) entry.Ops.Add(op);
                    invCandidates[k] = entry;
                }

                (BasicBlock BestPre, List<BasicBlock> LiftedLoops, List<Operation> CloneOps) FindOutermostInvBasePreheader(
                    List<BasicBlock> enc,
                    int startIdx,
                    Operand bLo,
                    Operand bHi,
                    bool allowClone)
                {
                    BasicBlock bestPre = null;
                    List<BasicBlock> liftedLoops = [];
                    List<Operation> bestClone = null;
                    for (int li = startIdx; li < enc.Count; li++)
                    {
                        BasicBlock h = enc[li];
                        BasicBlock pre = h.ImmediateDominator;
                        if (pre == null || pre == h || !LoopRawOpsOk(h))
                        {
                            break;
                        }
                        if (OperandDominates(bLo, pre, defBlock, hasDom) && OperandDominates(bHi, pre, defBlock, hasDom))
                        {
                            bestPre = pre;
                            liftedLoops.Add(h);
                            bestClone = null;
                        }
                        else if (allowClone &&
                                 TryCollectHoistableBasePair(gtsContext, bLo, bHi, pre, db => loopBodies[h].Contains(db), !loopsWithMemWrite.Contains(h), defBlock, hasDom, out List<Operation> cloneOps))
                        {
                            bestPre = pre;
                            liftedLoops.Add(h);
                            bestClone = cloneOps;
                        }
                        else
                        {
                            break;
                        }
                    }
                    return (bestPre, liftedLoops, bestClone);
                }

                // 2a. In-loop RawCoalesceGroups whose DynOff is loop-varying but (BaseLo, BaseHi) is loop-invariant
                // (directly dominating the preheader or loaded from a read-only SSBO/CB with loop-invariant offset).
                foreach (RawCoalesceGroup g in sortedGroups)
                {
                    if (g.MemberCount > MaxLoopRawOpsForHoist || g.DynOff == null || g.BaseLo.Type != OperandType.LocalVariable)
                    {
                        continue;
                    }
                    BasicBlock curBlock = g.HoistBlock ?? g.AnchorBlock;
                    if (curBlock == null)
                    {
                        continue;
                    }
                    List<BasicBlock> enc = GetEnclosingLoops(curBlock);
                    if (enc.Count == 0)
                    {
                        continue;
                    }

                    var (bestPre, liftedLoops, cloneOps) = FindOutermostInvBasePreheader(enc, 0, g.BaseLo, g.BaseHi, allowClone: !g.ReconstructBindlessBase);
                    if (bestPre != null)
                    {
                        AddInvCandidate(g.BaseLo, g.BaseHi, bestPre, g.ReconstructBindlessBase, liftedLoops, g.MemberCount, g, null, cloneOps);
                    }
                }

                // 2b. In-loop uncoalesced raw ops whose address decomposes to inv_base + varying_idx (or pure inv_base).
                foreach (BasicBlock block in blocks)
                {
                    List<BasicBlock> enc = GetEnclosingLoops(block);
                    if (enc.Count == 0)
                    {
                        continue;
                    }

                    HashSet<int> vecHeads = [];
                    for (LinkedListNode<INode> node = block.Operations.First; node != null; node = node.Next)
                    {
                        if (node.Value is not Operation op || !IsGlobalMemory(op.StorageKind))
                        {
                            continue;
                        }
                        if (gtsContext.RawCoalesced.ContainsKey(op))
                        {
                            continue;
                        }
                        if (op.Inst is Instruction.Load or Instruction.Store && op.StorageKind == StorageKind.GlobalMemory && op.GlobalVectorCount > 1)
                        {
                            if (op.GlobalVectorWord == 0)
                            {
                                vecHeads.Add(op.GlobalVectorGroup);
                            }
                            else if (vecHeads.Contains(op.GlobalVectorGroup))
                            {
                                continue;
                            }
                        }
                        if (FindUniqueBaseAddressCb(gtsContext, block, op.GetSource(0), needsOffset: false, op.GetSource(1)).Found)
                        {
                            continue;
                        }

                        BasicBlock innerH = enc[0];
                        BasicBlock innerPre = innerH.ImmediateDominator;
                        if (innerPre == null || innerPre == innerH || !LoopRawOpsOk(innerH))
                        {
                            continue;
                        }

                        Operand addrLo = PeelCopy(op.GetSource(0));
                        Operand addrHi = PeelZeroCarry(op.GetSource(1), addrLo);
                        if (TryExtractAddConst(addrLo, out Operand peeledLo, out int peeledK) &&
                            TryMatchHiCarry(addrHi, addrLo, peeledLo, Const(peeledK), out Operand peeledHi))
                        {
                            addrLo = peeledLo;
                            addrHi = peeledHi;
                        }

                        Operand invLo = null;
                        Operand invHi = null;
                        BasicBlock bestPre = null;
                        List<BasicBlock> liftedLoops = null;
                        List<Operation> cloneOps = null;

                        if (addrLo.Type == OperandType.LocalVariable)
                        {
                            var r = FindOutermostInvBasePreheader(enc, 0, addrLo, addrHi, allowClone: true);
                            if (r.BestPre != null)
                            {
                                invLo = addrLo;
                                invHi = addrHi;
                                bestPre = r.BestPre;
                                liftedLoops = r.LiftedLoops;
                                cloneOps = r.CloneOps;
                            }
                        }

                        if (invLo == null && addrLo is { Type: OperandType.LocalVariable, AsgOp: Operation { Inst: Instruction.Add } loAdd })
                        {
                            Operand a = PeelCopy(loAdd.GetSource(0));
                            Operand bOp = PeelCopy(loAdd.GetSource(1));
                            if (TryMatchHiCarry(addrHi, addrLo, a, bOp, out Operand baseHi))
                            {
                                if (a.Type == OperandType.LocalVariable)
                                {
                                    var r = FindOutermostInvBasePreheader(enc, 0, a, baseHi, allowClone: true);
                                    if (r.BestPre != null)
                                    {
                                        invLo = a;
                                        invHi = baseHi;
                                        bestPre = r.BestPre;
                                        liftedLoops = r.LiftedLoops;
                                        cloneOps = r.CloneOps;
                                    }
                                }
                                if (invLo == null && bOp.Type == OperandType.LocalVariable)
                                {
                                    var r = FindOutermostInvBasePreheader(enc, 0, bOp, baseHi, allowClone: true);
                                    if (r.BestPre != null)
                                    {
                                        invLo = bOp;
                                        invHi = baseHi;
                                        bestPre = r.BestPre;
                                        liftedLoops = r.LiftedLoops;
                                        cloneOps = r.CloneOps;
                                    }
                                }
                            }
                        }

                        if (invLo == null)
                        {
                            continue;
                        }

                        AddInvCandidate(invLo, invHi, bestPre, false, liftedLoops, 1, null, op, cloneOps);
                    }
                }

                if (invCandidates.Count > 0)
                {
                    var ranked = invCandidates.ToList();
                    ranked.Sort((a, b) => b.Value.Weight.CompareTo(a.Value.Weight));

                    foreach (var kv in ranked)
                    {
                        bool fits = true;
                        foreach (BasicBlock h in kv.Value.Loops)
                        {
                            if (hoistedPerLoop.GetValueOrDefault(h) >= MaxHoistedBasesPerLoop)
                            {
                                fits = false;
                                break;
                            }
                        }
                        if (!fits)
                        {
                            continue;
                        }

                        var (hoistedLo, hoistedHi) = CloneHoistExprToPreheader(kv.Value.CloneOps, kv.Key.BaseLo, kv.Key.BaseHi, kv.Key.Pre, defBlock);
                        LoopInvBase invBase = new(hoistedLo, hoistedHi, kv.Key.Pre, kv.Key.Bindless);
                        foreach (RawCoalesceGroup g in kv.Value.Groups)
                        {
                            g.InvBase = invBase;
                        }
                        foreach (Operation op in kv.Value.Ops)
                        {
                            gtsContext.RawInvBaseByOp[op] = invBase;
                        }
                        foreach (BasicBlock h in kv.Value.Loops)
                        {
                            hoistedPerLoop[h] = hoistedPerLoop.GetValueOrDefault(h) + 1;
                        }
                    }
                }
            }

            // 3. Intra-region same-base sharing: when >= 3 distinct guarded blocks in the same innermost loop (or top-level
            // function) share one structurally identical base pointer (e.g. unrolled corner/probe lookups inside a giant loop),
            // pre-resolve it once at their Lowest Common Dominator inside that same region (never lifting across a loop backedge).
            var regionBuckets = new Dictionary<(int BaseLoId, int BaseHiId, BasicBlock RegionLoop), List<(BasicBlock SiteBlock, Operand BaseLo, Operand BaseHi, int Weight, RawCoalesceGroup Group, Operation Op)>>();

            void AddRegionSite(BasicBlock siteBlock, Operand bLo, Operand bHi, int weight, RawCoalesceGroup grp, Operation op)
            {
                if (siteBlock == null || bLo == null || bLo.Type != OperandType.LocalVariable)
                {
                    return;
                }
                BasicBlock regionLoop = GetInnermostLoop(siteBlock);
                var key = (vn.GetId(bLo), vn.GetId(bHi), regionLoop);
                if (!regionBuckets.TryGetValue(key, out var list))
                {
                    list = [];
                    regionBuckets[key] = list;
                }
                list.Add((siteBlock, bLo, bHi, weight, grp, op));
            }

            foreach (RawCoalesceGroup g in sortedGroups)
            {
                if (g.InvBase != null || g.DynOff == null || g.ReconstructBindlessBase)
                {
                    continue;
                }
                AddRegionSite(g.HoistBlock ?? g.AnchorBlock, g.BaseLo, g.BaseHi, g.MemberCount, g, null);
            }

            foreach (BasicBlock block in blocks)
            {
                HashSet<int> vecHeads = [];
                for (LinkedListNode<INode> node = block.Operations.First; node != null; node = node.Next)
                {
                    if (node.Value is not Operation op || !IsGlobalMemory(op.StorageKind))
                    {
                        continue;
                    }
                    if (gtsContext.RawCoalesced.ContainsKey(op) || gtsContext.RawInvBaseByOp.ContainsKey(op))
                    {
                        continue;
                    }
                    if (op.Inst is Instruction.Load or Instruction.Store && op.StorageKind == StorageKind.GlobalMemory && op.GlobalVectorCount > 1)
                    {
                        if (op.GlobalVectorWord == 0)
                        {
                            vecHeads.Add(op.GlobalVectorGroup);
                        }
                        else if (vecHeads.Contains(op.GlobalVectorGroup))
                        {
                            continue;
                        }
                    }
                    if (FindUniqueBaseAddressCb(gtsContext, block, op.GetSource(0), needsOffset: false, op.GetSource(1)).Found)
                    {
                        continue;
                    }

                    Operand addrLo = PeelCopy(op.GetSource(0));
                    Operand addrHi = PeelZeroCarry(op.GetSource(1), addrLo);
                    if (TryExtractAddConst(addrLo, out Operand peeledLo, out int peeledK) &&
                        TryMatchHiCarry(addrHi, addrLo, peeledLo, Const(peeledK), out Operand peeledHi))
                    {
                        addrLo = peeledLo;
                        addrHi = peeledHi;
                    }

                    if (addrLo is { Type: OperandType.LocalVariable, AsgOp: Operation { Inst: Instruction.Add } loAdd })
                    {
                        Operand a = PeelCopy(loAdd.GetSource(0));
                        Operand bOp = PeelCopy(loAdd.GetSource(1));
                        if (TryMatchHiCarry(addrHi, addrLo, a, bOp, out Operand baseHi))
                        {
                            if (a.Type == OperandType.LocalVariable)
                            {
                                AddRegionSite(block, a, baseHi, 1, null, op);
                            }
                            if (bOp.Type == OperandType.LocalVariable)
                            {
                                AddRegionSite(block, bOp, baseHi, 1, null, op);
                            }
                        }
                    }
                }
            }

            if (regionBuckets.Count == 0)
            {
                return;
            }

            var rankedRegion = new List<(BasicBlock RegionLoop, BasicBlock Lcd, Operand RepLo, Operand RepHi, List<Operation> CloneOps, int Weight, List<RawCoalesceGroup> Groups, List<(Operation Op, BasicBlock Block)> Ops)>();
            foreach (var kv in regionBuckets)
            {
                BasicBlock regionLoop = kv.Key.RegionLoop;
                var sites = kv.Value;
                if (sites.Count < 3)
                {
                    continue;
                }

                BasicBlock lcd = null;
                foreach (var s in sites)
                {
                    lcd = lcd == null ? s.SiteBlock : LowestCommonDominator(lcd, s.SiteBlock);
                }
                if (lcd == null || GetInnermostLoop(lcd) != regionLoop)
                {
                    continue;
                }

                // Require strict dominance (siteBlock != lcd) for >= 3 distinct blocks so lcd.Append always precedes every use.
                HashSet<BasicBlock> distinctBlocks = [];
                List<RawCoalesceGroup> groups = [];
                List<(Operation Op, BasicBlock Block)> ops = [];
                int totalWeight = 0;
                foreach (var s in sites)
                {
                    if (s.SiteBlock == lcd)
                    {
                        continue;
                    }
                    distinctBlocks.Add(s.SiteBlock);
                    totalWeight += s.Weight;
                    if (s.Group != null) groups.Add(s.Group);
                    if (s.Op != null) ops.Add((s.Op, s.SiteBlock));
                }
                if (distinctBlocks.Count < 3)
                {
                    continue;
                }

                bool regionReadOnly = !shaderHasMemWrite || (regionLoop != null && !loopsWithMemWrite.Contains(regionLoop));
                Operand repLo = null;
                Operand repHi = null;
                List<Operation> cloneOps = null;
                foreach (var s in sites)
                {
                    if (OperandDominates(s.BaseLo, lcd, defBlock, hasDom) && OperandDominates(s.BaseHi, lcd, defBlock, hasDom))
                    {
                        repLo = s.BaseLo;
                        repHi = s.BaseHi;
                        cloneOps = null;
                        break;
                    }
                    if (TryCollectHoistableBasePair(gtsContext, s.BaseLo, s.BaseHi, lcd, db => Dominates(lcd, db, hasDom), regionReadOnly, defBlock, hasDom, out List<Operation> cOps))
                    {
                        repLo = s.BaseLo;
                        repHi = s.BaseHi;
                        cloneOps = cOps;
                        break;
                    }
                }
                if (repLo == null)
                {
                    continue;
                }

                rankedRegion.Add((regionLoop, lcd, repLo, repHi, cloneOps, totalWeight, groups, ops));
            }

            rankedRegion.Sort((a, b) => b.Weight.CompareTo(a.Weight));
            Dictionary<BasicBlock, int> sharedPerRegion = [];
            int sharedTopLevel = 0;

            foreach (var cand in rankedRegion)
            {
                if (cand.RegionLoop != null)
                {
                    if (sharedPerRegion.GetValueOrDefault(cand.RegionLoop) >= MaxIntraRegionInvBases)
                    {
                        continue;
                    }
                }
                else if (sharedTopLevel >= MaxIntraRegionInvBases)
                {
                    continue;
                }

                // Filter out any group/op already assigned an InvBase by a higher-weight candidate.
                List<RawCoalesceGroup> activeGroups = [];
                List<Operation> activeOps = [];
                HashSet<BasicBlock> activeBlocks = [];
                foreach (RawCoalesceGroup g in cand.Groups)
                {
                    if (g.InvBase == null)
                    {
                        activeGroups.Add(g);
                        activeBlocks.Add(g.HoistBlock ?? g.AnchorBlock);
                    }
                }
                foreach (var (op, ob) in cand.Ops)
                {
                    if (!gtsContext.RawInvBaseByOp.ContainsKey(op))
                    {
                        activeOps.Add(op);
                        activeBlocks.Add(ob);
                    }
                }
                if (activeBlocks.Count < 3)
                {
                    continue;
                }

                var (hoistedLo, hoistedHi) = CloneHoistExprToPreheader(cand.CloneOps, cand.RepLo, cand.RepHi, cand.Lcd, defBlock);
                LoopInvBase invBase = new(hoistedLo, hoistedHi, cand.Lcd, reconstructBindlessBase: false);
                foreach (RawCoalesceGroup g in activeGroups)
                {
                    g.InvBase = invBase;
                }
                foreach (Operation op in activeOps)
                {
                    gtsContext.RawInvBaseByOp[op] = invBase;
                }

                if (cand.RegionLoop != null)
                {
                    sharedPerRegion[cand.RegionLoop] = sharedPerRegion.GetValueOrDefault(cand.RegionLoop) + 1;
                }
                else
                {
                    sharedTopLevel++;
                }
            }
        }

        // Compute the Lowest Common Dominator (LCD) of all raw global op blocks + hoisted setup blocks,
        // lifted out of any enclosing natural loop, so UnifiedHdr is loaded once outside loops without
        // pinning live VGPRs in EntryBlock across earlier texture/lighting phases.
        private static void ComputeUnifiedHdrBlock(GtsContext gtsContext, BasicBlock[] blocks)
        {
            if (blocks.Length == 0 || blocks[0].ImmediateDominator == null)
            {
                gtsContext.UnifiedHdrBlock = gtsContext.EntryBlock;
                return;
            }

            BasicBlock lcd = null;
            void AddSite(BasicBlock b)
            {
                if (b == null) return;
                lcd = lcd == null ? b : LowestCommonDominator(lcd, b);
            }

            foreach (RawCoalesceMember m in gtsContext.RawCoalesced.Values)
            {
                AddSite(m.Group.HoistBlock ?? m.Group.AnchorBlock);
                if (m.Group.InvBase != null)
                {
                    AddSite(m.Group.InvBase.HoistBlock);
                }
            }

            foreach (LoopInvBase ib in gtsContext.RawInvBaseByOp.Values)
            {
                AddSite(ib.HoistBlock);
            }

            foreach (BasicBlock block in blocks)
            {
                for (LinkedListNode<INode> node = block.Operations.First; node != null; node = node.Next)
                {
                    if (node.Value is not Operation op || !IsGlobalMemory(op.StorageKind))
                    {
                        continue;
                    }
                    if (gtsContext.RawCoalesced.ContainsKey(op))
                    {
                        AddSite(block);
                        break;
                    }
                    if (!FindUniqueBaseAddressCb(gtsContext, block, op.GetSource(0), needsOffset: false, op.GetSource(1)).Found)
                    {
                        AddSite(block);
                        break;
                    }
                }
            }

            if (lcd == null)
            {
                gtsContext.UnifiedHdrBlock = gtsContext.EntryBlock;
                return;
            }

            Dictionary<BasicBlock, HashSet<BasicBlock>> loopBodies = FindNaturalLoops(blocks);

            bool lifted = true;
            while (lifted && lcd != null)
            {
                lifted = false;
                foreach ((BasicBlock h, HashSet<BasicBlock> body) in loopBodies)
                {
                    if (body.Contains(lcd) && h.ImmediateDominator != null && h.ImmediateDominator != h)
                    {
                        lcd = h.ImmediateDominator;
                        lifted = true;
                        break;
                    }
                }
            }

            gtsContext.UnifiedHdrBlock = lcd ?? gtsContext.EntryBlock;
        }

        // Pre-resolve a loop-invariant base address (baseLo, baseHi) once in the loop preheader for strided-array fast paths.
        // Returns mapIdx and stores (poolLoLo, poolLoHi, poolHiLo, poolHiHi, deltaLo, deltaHi) into baseMem[0..5].
        private static int GetRawInvBaseFunction(GtsContext gtsContext, ResourceManager resourceManager, int mapBinding)
        {
            if (gtsContext.RawInvBaseFunction >= 0)
            {
                return gtsContext.RawInvBaseFunction;
            }

            EmitterContext context = new();
            Operand baseLo = Argument(0);
            Operand baseHi = Argument(1);
            UnifiedHdr hdr = UnifiedHdrFromArgs(2);

            int[] baseMem = resourceManager.GetRawBaseMemory();
            var r = EmitUnifiedLookup(gtsContext, context, mapBinding, hdr, baseLo, baseHi, 1);
            // Load true poolLo from gmem_map[r.MapIdx * 8 + {0, 1}] once in the preheader so [poolLo, poolHi) covers
            // the entire pool (including negative offsets / interior pointers) at zero in-loop cost.
            Operand entryOff = context.IMultiply(r.MapIdx, Const(GmemMapEntryWords));
            Operand poolLoLo = LoadMapWord(context, mapBinding, entryOff);
            Operand poolLoHi = LoadMapWord(context, mapBinding, context.IAdd(entryOff, Const(1)));
            Operand poolHiLo = context.ConditionalSelect(r.Ok, r.HiLo, Const(0));
            Operand poolHiHi = context.ConditionalSelect(r.Ok, r.HiHi, Const(0));

            StoreRawBaseMem(context, baseMem, poolLoLo, poolLoHi, poolHiLo, poolHiHi, r.DeltaLo, r.DeltaHi);
            context.Return(r.MapIdx);

            Function function = new(ControlFlowGraph.Create(context.GetOperations()).Blocks, "dmsh_raw_inv_base", true, 2 + UnifiedHdrWordCount, 0);
            return gtsContext.RawInvBaseFunction = gtsContext.AddRawHelperFunction(function);
        }

        private static void EnsureLoopInvBaseEmitted(
            GtsContext gtsContext,
            ResourceManager resourceManager,
            int mapBinding,
            LoopInvBase invBase,
            LinkedListNode<INode> fallbackNode)
        {
            if (invBase.Emitted)
            {
                return;
            }

            UnifiedHdr hdr = EnsureHoistedUnifiedHdr(gtsContext, mapBinding, fallbackNode);
            Operand bLo = invBase.BaseLo;
            Operand bHi = invBase.BaseHi;

            if (invBase.ReconstructBindlessBase)
            {
                (bLo, bHi) = EmitReconstructBindlessBase(op => invBase.HoistBlock.Append(op), bLo, bHi);
            }

            int invFn = GetRawInvBaseFunction(gtsContext, resourceManager, mapBinding);
            int[] baseMem = resourceManager.GetRawBaseMemory();
            Operand mapIdx = Local();
            Operand[] callArgs = new Operand[3 + UnifiedHdrWordCount];
            callArgs[0] = Const(invFn);
            callArgs[1] = bLo;
            callArgs[2] = bHi;
            int pos = 3;
            hdr.CopyTo(callArgs, ref pos);

            invBase.HoistBlock.Append(new Operation(Instruction.Call, mapIdx, callArgs));
            var (pLoLo, pLoHi, pHiLo, pHiHi, dLo, dHi) = LoadRawBaseMem(op => invBase.HoistBlock.Append(op), baseMem);

            invBase.PoolLoLo = pLoLo;
            invBase.PoolLoHi = pLoHi;
            invBase.PoolHiLo = pHiLo;
            invBase.PoolHiHi = pHiHi;
            invBase.DeltaLo = dLo;
            invBase.DeltaHi = dHi;
            invBase.MapIdx = mapIdx;
        }

        private static UnifiedHdr EnsureHoistedUnifiedHdr(GtsContext gtsContext, int mapBinding, LinkedListNode<INode> fallbackNode)
        {
            if (gtsContext.HoistedUnifiedHdr.HasValue)
            {
                return gtsContext.HoistedUnifiedHdr.Value;
            }

            Operand[] words = new Operand[UnifiedHdrWordCount];
            Operation[] loads = new Operation[UnifiedHdrWordCount];
            for (int i = 0; i < UnifiedHdrWordCount; i++)
            {
                words[i] = Local();
                loads[i] = new(Instruction.Load, StorageKind.StorageBuffer, words[i], Const(mapBinding), Const(0), Const(GmemHdrWord + i));
            }

            BasicBlock entry = gtsContext.UnifiedHdrBlock ?? gtsContext.EntryBlock;
            if (entry != null)
            {
                LinkedListNode<INode> insertPos = entry.Operations.First;
                while (insertPos != null && insertPos.Value is PhiNode)
                {
                    insertPos = insertPos.Next;
                }
                if (insertPos != null)
                {
                    foreach (Operation load in loads)
                    {
                        entry.Operations.AddBefore(insertPos, load);
                    }
                }
                else
                {
                    foreach (Operation load in loads)
                    {
                        entry.Append(load);
                    }
                }
            }
            else
            {
                foreach (Operation load in loads)
                {
                    fallbackNode.List.AddBefore(fallbackNode, load);
                }
            }

            UnifiedHdr hdr = new(words);
            gtsContext.HoistedUnifiedHdr = hdr;
            gtsContext.HoistedZbLo = hdr.ZbLo;
            gtsContext.HoistedZbHi = hdr.ZbHi;
            return hdr;
        }

        private static void EnsureHoistedZb(GtsContext gtsContext, int mapBinding, LinkedListNode<INode> fallbackNode)
        {
            if (gtsContext.HoistedZbLo == null)
            {
                EnsureHoistedUnifiedHdr(gtsContext, mapBinding, fallbackNode);
            }
        }
    }
}
