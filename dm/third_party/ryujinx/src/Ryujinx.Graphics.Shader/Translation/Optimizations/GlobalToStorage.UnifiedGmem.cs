using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using System;
using System.Collections.Generic;
using System.Linq;
using static Ryujinx.Graphics.Shader.IntermediateRepresentation.OperandHelper;

namespace Ryujinx.Graphics.Shader.Translation.Optimizations
{
    static partial class GlobalToStorage
    {
        // nxnative: a loop-invariant base pointer (baseLo, baseHi) pre-resolved once in a loop preheader (HoistBlock) for FC=1 strided-array fast paths.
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

        // nxnative: Unified 2-level (1 MiB L1 / 4 KiB L2) header embedded in g_gmem_buf right after the 512-word L0 radix root (dmsh_abi.h DMSH_UMA_HDR_WORD)
        private const int GmemUmaHdrWord = GmemRadixWord + 512;

        // Word offsets relative to GmemUmaHdrWord matching UnifiedHdr.Words[0..15] (note: [8] = word +15 = L2GpuHi).
        private static readonly int[] UmaHdrWordOffsets = [0, 1, 2, 3, 4, 5, 6, 7, 15, 8, 9, 10, 11, 12, 13, 14];

        private static Operand EmitGmemV2Mode(EmitterContext context)
        {
            return context.Add(Instruction.GmemV2Mode, StorageKind.None, Local());
        }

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
            public Operand M1DeltaLo => Words[9];
            public Operand M1DeltaHi => Words[10];
            public Operand M1LoLo => Words[11];
            public Operand M1LoHi => Words[12];
            public Operand M1HiLo => Words[13];
            public Operand M1HiHi => Words[14];
            public Operand M1FlagsK => Words[15];

            public UnifiedHdr(Operand[] words)
            {
                Words = words;
            }

            public void CopyTo(Operand[] dst, ref int pos, int count = 16)
            {
                for (int i = 0; i < count; i++)
                {
                    dst[pos++] = Words[i];
                }
            }
        }

        private static UnifiedHdr LoadUnifiedHdr(EmitterContext context, int mapBinding)
        {
            Operand[] words = new Operand[16];
            for (int i = 0; i < 16; i++)
            {
                words[i] = LoadMapWord(context, mapBinding, Const(GmemUmaHdrWord + UmaHdrWordOffsets[i]));
            }
            return new UnifiedHdr(words);
        }

        private static UnifiedHdr UnifiedHdrFromArgs(int startArg, int count = 16)
        {
            Operand[] words = new Operand[count];
            for (int i = 0; i < count; i++)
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
            context.Store(StorageKind.LocalMemory, baseMem[5], v5);
        }

        private static (Operand V0, Operand V1, Operand V2, Operand V3, Operand V4, Operand V5) LoadRawBaseMem(Action<Operation> emit, int[] baseMem)
        {
            Operand v0 = Local();
            Operand v1 = Local();
            Operand v2 = Local();
            Operand v3 = Local();
            Operand v4 = Local();
            Operand v5 = Local();
            emit(new Operation(Instruction.Load, StorageKind.LocalMemory, v0, Const(baseMem[0])));
            emit(new Operation(Instruction.Load, StorageKind.LocalMemory, v1, Const(baseMem[1])));
            emit(new Operation(Instruction.Load, StorageKind.LocalMemory, v2, Const(baseMem[2])));
            emit(new Operation(Instruction.Load, StorageKind.LocalMemory, v3, Const(baseMem[3])));
            emit(new Operation(Instruction.Load, StorageKind.LocalMemory, v4, Const(baseMem[4])));
            emit(new Operation(Instruction.Load, StorageKind.LocalMemory, v5, Const(baseMem[5])));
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

        // nxnative: branchless Unified 2-level (1 MiB L1 / 4 KiB L2) lookup in g_gmem_buf (FC=1).
        // Loads the 16-byte L2 leaf via a single 128-bit vector load (GlobalMemoryVector v4) from the 16-byte-aligned L2 GPU base.
        // Returns (ok, hostLo, hostHi, mapIdx, zbLo, zbHi, hiLo, hiHi, deltaLo, deltaHi) with zero CFG branches.
        private static (Operand Ok, Operand HostLo, Operand HostHi, Operand MapIdx, Operand ZbLo, Operand ZbHi, Operand HiLo, Operand HiHi, Operand DeltaLo, Operand DeltaHi)
            EmitUnifiedLookup(EmitterContext context, ResourceManager resourceManager, int mapBinding, UnifiedHdr hdr, Operand addrLo, Operand addrHi, int accessBytes)
        {
            var (relLo, relHi) = EmitSub64(context, addrLo, addrHi, hdr.L1BaseLo, hdr.L1BaseHi, out _);
            Operand inSpan = EmitCmpLt64(context, relLo, relHi, hdr.L1SpanLo, hdr.L1SpanHi);

            Operand l1Idx = context.BitwiseOr(context.ShiftLeft(relHi, Const(12)), context.ShiftRightU32(relLo, Const(20)));
            Operand safeL1Idx = context.ConditionalSelect(inSpan, l1Idx, Const(0));
            Operand l2Blk = context.ConditionalSelect(inSpan, LoadMapWord(context, mapBinding, context.IAdd(hdr.L1Off, safeL1Idx)), Const(0));

            Operand l2Idx = context.BitwiseAnd(context.ShiftRightU32(addrLo, Const(12)), Const(255));
            Operand leafIdx = context.BitwiseOr(context.ShiftLeft(l2Blk, Const(8)), l2Idx);
            Operand leafByteOff = context.ShiftLeft(leafIdx, Const(4));

            int vecMem = resourceManager.GetRawVectorMemory();
            Operand deltaLo = context.Add(Instruction.Load, StorageKind.GlobalMemoryVector, Local(), hdr.L2GpuLo, hdr.L2GpuHi, Const(4), Const(vecMem), leafByteOff);
            Operand deltaHi = context.Load(StorageKind.LocalMemory, vecMem, Const(0));
            Operand hiLo = context.Load(StorageKind.LocalMemory, vecMem, Const(1));
            Operand hiHiK = context.Load(StorageKind.LocalMemory, vecMem, Const(2));

            Operand hiHi = context.BitwiseAnd(hiHiK, Const(0xffff));
            Operand mapIdx = context.ShiftRightU32(hiHiK, Const(16));

            Operand ok = EmitAddrInUpperBound(context, addrLo, addrHi, hiLo, hiHi, accessBytes);
            var (hostLo, hostHi) = EmitAdd64(context, addrLo, addrHi, deltaLo, deltaHi);

            return (ok, hostLo, hostHi, mapIdx, hdr.ZbLo, hdr.ZbHi, hiLo, hiHi, deltaLo, deltaHi);
        }

        // nxnative: branchless Mode 1 single-base lookup via hoisted m1_hook in g_gmem_buf (FC=2).
        // Fails closed (ok=false) when m1_hi == 0 (sparse or multi-delta pools).
        private static (Operand Ok, Operand HostLo, Operand HostHi, Operand MapIdx, Operand ZbLo, Operand ZbHi, Operand LoLo, Operand LoHi, Operand HiLo, Operand HiHi)
            EmitMode1Lookup(EmitterContext context, UnifiedHdr hdr, Operand addrLo, Operand addrHi, int accessBytes)
        {
            Operand mapIdx = context.ShiftRightU32(hdr.M1FlagsK, Const(16));
            Operand geLo = EmitCmpGe64(context, addrLo, addrHi, hdr.M1LoLo, hdr.M1LoHi);
            Operand inUpper = EmitAddrInUpperBound(context, addrLo, addrHi, hdr.M1HiLo, hdr.M1HiHi, accessBytes);
            Operand ok = context.BitwiseAnd(geLo, inUpper);
            var (hostLo, hostHi) = EmitAdd64(context, addrLo, addrHi, hdr.M1DeltaLo, hdr.M1DeltaHi);

            return (ok, hostLo, hostHi, mapIdx, hdr.ZbLo, hdr.ZbHi, hdr.M1LoLo, hdr.M1LoHi, hdr.M1HiLo, hdr.M1HiHi);
        }

        private static void EmitUnifiedReadOrWrite(
            EmitterContext context,
            ResourceManager resourceManager,
            int mapBinding,
            UnifiedHdr hdr,
            Operand wordLow,
            Operand addrHigh,
            int accessBytes,
            bool writes,
            Operand hostLow,
            Operand hostHigh,
            Operand selected,
            Operand lblSkip,
            Operand lblEmitOp)
        {
            var r = EmitUnifiedLookup(context, resourceManager, mapBinding, hdr, wordLow, addrHigh, accessBytes);
            if (writes)
            {
                context.BranchIfFalse(lblSkip, r.Ok);
                context.Copy(hostLow, r.HostLo);
                context.Copy(hostHigh, r.HostHi);
                context.Copy(selected, r.MapIdx);
            }
            else
            {
                context.Copy(hostLow, context.ConditionalSelect(r.Ok, r.HostLo, r.ZbLo));
                context.Copy(hostHigh, context.ConditionalSelect(r.Ok, r.HostHi, r.ZbHi));
            }
            context.Branch(lblEmitOp);
        }

        private static void EmitRangeHitBranch(
            EmitterContext context,
            Operand ok,
            Func<(Operand Lo, Operand Hi)> computeHost,
            Operand mapIdx,
            Operand hostLow,
            Operand hostHigh,
            Operand selected,
            bool writes,
            Operand lblEmitOp)
        {
            Operand lblMiss = Label();
            context.BranchIfFalse(lblMiss, ok);
            var (hLo, hHi) = computeHost();
            context.Copy(hostLow, hLo);
            context.Copy(hostHigh, hHi);
            if (writes)
            {
                context.Copy(selected, mapIdx);
            }
            context.Branch(lblEmitOp);
            context.MarkLabel(lblMiss);
        }

        private static void EmitSingleSpanRawBaseHit(EmitterContext context, int[] baseMem, Operand hostLo, Operand hostHi)
        {
            StoreRawBaseMem(context, baseMem, hostLo, hostHi, hostLo, hostHi, Const(4096), Const(0));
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

        // nxnative (T-440): natural-loop LICM for coalesced dmsh_raw_base groups + base-invariant (inv_base + varying_idx)
        // pre-resolution for FC=1 strided-array loops, capped at <= 2 hoisted bases per loop for AGX register-pressure safety.
        private static void OptimizeLoopRawHoisting(
            GtsContext gtsContext,
            BasicBlock[] blocks,
            Dictionary<Operand, BasicBlock> defBlock,
            bool hasDom)
        {
            const int MaxHoistedBasesPerLoop = 2;
            const int MaxLoopRawOpsForHoist = 64;

            if (!hasDom || defBlock == null || blocks.Length < 2)
            {
                return;
            }

            // 1. Detect natural loops via back-edges u -> h where Dominates(h, u).
            Dictionary<BasicBlock, HashSet<BasicBlock>> loopBodies = FindNaturalLoops(blocks);
            if (loopBodies.Count == 0)
            {
                return;
            }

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

            // Count raw global ops per loop to avoid hoisting out of giant (>64) guarded loops.
            Dictionary<BasicBlock, int> rawOpsPerLoop = [];
            foreach (BasicBlock block in blocks)
            {
                List<BasicBlock> enc = GetEnclosingLoops(block);
                if (enc.Count == 0)
                {
                    continue;
                }
                int blockRawOps = 0;
                for (LinkedListNode<INode> node = block.Operations.First; node != null; node = node.Next)
                {
                    if (node.Value is Operation op && IsGlobalMemory(op.StorageKind))
                    {
                        blockRawOps++;
                    }
                }
                if (blockRawOps > 0)
                {
                    foreach (BasicBlock h in enc)
                    {
                        rawOpsPerLoop[h] = rawOpsPerLoop.GetValueOrDefault(h) + blockRawOps;
                    }
                }
            }

            Dictionary<BasicBlock, int> hoistedPerLoop = [];

            // 2. Full-VA LICM: lift RawCoalesceGroup.HoistBlock to h.ImmediateDominator when all base operands are loop-invariant.
            HashSet<RawCoalesceGroup> uniqueGroups = [];
            foreach (RawCoalesceMember m in gtsContext.RawCoalesced.Values)
            {
                uniqueGroups.Add(m.Group);
            }
            List<RawCoalesceGroup> sortedGroups = [.. uniqueGroups];
            sortedGroups.Sort((a, b) => b.MemberCount.CompareTo(a.MemberCount));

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
                    h => hoistedPerLoop.GetValueOrDefault(h) < MaxHoistedBasesPerLoop,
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

            // 3. Base-invariant (inv_base + varying_idx) pre-resolution for FC=1 strided arrays in loops.
            var invCandidates = new Dictionary<(Operand BaseLo, Operand BaseHi, BasicBlock Pre, bool Bindless), (List<BasicBlock> Loops, int Weight, List<RawCoalesceGroup> Groups, List<Operation> Ops)>();

            void AddInvCandidate(Operand bLo, Operand bHi, BasicBlock pre, bool bindless, List<BasicBlock> loops, int weight, RawCoalesceGroup grp, Operation op)
            {
                var k = (bLo, bHi, pre, bindless);
                if (!invCandidates.TryGetValue(k, out var entry))
                {
                    entry = ([.. loops], 0, [], []);
                }
                entry.Weight += weight;
                if (grp != null) entry.Groups.Add(grp);
                if (op != null) entry.Ops.Add(op);
                invCandidates[k] = entry;
            }

            bool LoopRawOpsOk(BasicBlock h) => rawOpsPerLoop.GetValueOrDefault(h) <= MaxLoopRawOpsForHoist;

            // 3a. In-loop RawCoalesceGroups whose DynOff is loop-varying but (BaseLo, BaseHi) is loop-invariant.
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

                var (bestPre, liftedLoops) = FindOutermostHoistPreheader(enc, 0, LoopRawOpsOk, defBlock, hasDom, g.BaseLo, g.BaseHi);
                if (bestPre != null)
                {
                    AddInvCandidate(g.BaseLo, g.BaseHi, bestPre, g.ReconstructBindlessBase, liftedLoops, g.MemberCount, g, null);
                }
            }

            // 3b. In-loop uncoalesced raw ops whose address decomposes to inv_base + varying_idx (or pure inv_base).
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
                    if (op.Inst == Instruction.Load && op.StorageKind == StorageKind.GlobalMemory && op.GlobalVectorCount > 1)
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
                    if (FindUniqueBaseAddressCb(gtsContext, block, op.GetSource(0), needsOffset: false).Found)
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

                    if (addrLo.Type == OperandType.LocalVariable &&
                        OperandDominates(addrLo, innerPre, defBlock, hasDom) &&
                        OperandDominates(addrHi, innerPre, defBlock, hasDom))
                    {
                        invLo = addrLo;
                        invHi = addrHi;
                    }
                    else if (addrLo is { Type: OperandType.LocalVariable, AsgOp: Operation { Inst: Instruction.Add } loAdd })
                    {
                        Operand a = PeelCopy(loAdd.GetSource(0));
                        Operand bOp = PeelCopy(loAdd.GetSource(1));
                        if (TryMatchHiCarry(addrHi, addrLo, a, bOp, out Operand baseHi))
                        {
                            if (a.Type == OperandType.LocalVariable &&
                                OperandDominates(a, innerPre, defBlock, hasDom) &&
                                OperandDominates(baseHi, innerPre, defBlock, hasDom))
                            {
                                invLo = a;
                                invHi = baseHi;
                            }
                            else if (bOp.Type == OperandType.LocalVariable &&
                                     OperandDominates(bOp, innerPre, defBlock, hasDom) &&
                                     OperandDominates(baseHi, innerPre, defBlock, hasDom))
                            {
                                invLo = bOp;
                                invHi = baseHi;
                            }
                        }
                    }

                    if (invLo == null)
                    {
                        continue;
                    }

                    var (outerPre, outerLoops) = FindOutermostHoistPreheader(enc, 1, LoopRawOpsOk, defBlock, hasDom, invLo, invHi);
                    BasicBlock bestPre = outerPre ?? innerPre;
                    List<BasicBlock> liftedLoops = [innerH, .. outerLoops];

                    AddInvCandidate(invLo, invHi, bestPre, false, liftedLoops, 1, null, op);
                }
            }

            if (invCandidates.Count == 0)
            {
                return;
            }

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

                LoopInvBase invBase = new(kv.Key.BaseLo, kv.Key.BaseHi, kv.Key.Pre, kv.Key.Bindless);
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

        // Compute the Lowest Common Dominator (LCD) of all raw global op blocks + hoisted setup blocks,
        // lifted out of any enclosing natural loop, so UnifiedHdr is loaded once outside loops without
        // pinning +9 live VGPRs in EntryBlock across earlier texture/lighting phases.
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
                    if (!FindUniqueBaseAddressCb(gtsContext, block, op.GetSource(0), needsOffset: false).Found)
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

            // If LCD lies inside a natural loop, lift it to the outermost enclosing loop header's ImmediateDominator.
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

        // Pre-resolve a loop-invariant base address (baseLo, baseHi) once in the loop preheader for FC=1 strided-array fast paths.
        // Returns mapIdx and stores (poolLoLo, poolLoHi, poolHiLo, poolHiHi, deltaLo, deltaHi) into baseMem[0..5].
        // In FC=0/FC=2 this is a no-op returning 0s so Metal constant-folding DCEs the pre-resolution completely.
        private static int GetRawInvBaseFunction(GtsContext gtsContext, ResourceManager resourceManager, int mapBinding)
        {
            if (gtsContext.RawInvBaseFunction >= 0)
            {
                return gtsContext.RawInvBaseFunction;
            }

            EmitterContext context = new();
            Operand baseLo = Argument(0);
            Operand baseHi = Argument(1);
            UnifiedHdr hdr = UnifiedHdrFromArgs(2, 9);

            int[] baseMem = resourceManager.GetRawBaseMemory();
            Operand lblNoop = Label();
            Operand gmemMode = EmitGmemV2Mode(context);
            context.BranchIfFalse(lblNoop, context.ICompareEqual(gmemMode, Const(1)));

            var r = EmitUnifiedLookup(context, resourceManager, mapBinding, hdr, baseLo, baseHi, 1);
            // Load true poolLo from gmem_map[r.MapIdx * 8 + {0, 1}] once in the preheader so [poolLo, poolHi) covers
            // the entire pool (including negative offsets / interior pointers) at zero in-loop cost.
            Operand entryOff = context.IMultiply(r.MapIdx, Const(GmemMapEntryWords));
            Operand poolLoLo = LoadMapWord(context, mapBinding, entryOff);
            Operand poolLoHi = LoadMapWord(context, mapBinding, context.IAdd(entryOff, Const(1)));
            Operand poolHiLo = context.ConditionalSelect(r.Ok, r.HiLo, Const(0));
            Operand poolHiHi = context.ConditionalSelect(r.Ok, r.HiHi, Const(0));

            StoreRawBaseMem(context, baseMem, poolLoLo, poolLoHi, poolHiLo, poolHiHi, r.DeltaLo, r.DeltaHi);
            context.Return(r.MapIdx);

            context.MarkLabel(lblNoop);
            StoreRawBaseMem(context, baseMem, Const(0), Const(0), Const(0), Const(0), Const(0), Const(0));
            context.Return(Const(0));

            Function function = new(ControlFlowGraph.Create(context.GetOperations()).Blocks, "dmsh_raw_inv_base", true, 11, 0);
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
            Operand[] callArgs = new Operand[12];
            callArgs[0] = Const(invFn);
            callArgs[1] = bLo;
            callArgs[2] = bHi;
            int pos = 3;
            hdr.CopyTo(callArgs, ref pos, 9);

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

            Operand[] words = new Operand[16];
            Operation[] loads = new Operation[16];
            for (int i = 0; i < 16; i++)
            {
                words[i] = Local();
                loads[i] = new(Instruction.Load, StorageKind.StorageBuffer, words[i], Const(mapBinding), Const(0), Const(GmemUmaHdrWord + UmaHdrWordOffsets[i]));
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
