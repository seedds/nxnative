using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using System;
using System.Collections.Generic;
using System.Linq;
using System.Text;
using static Ryujinx.Graphics.Shader.IntermediateRepresentation.OperandHelper;

namespace Ryujinx.Graphics.Shader.Translation.Optimizations
{
    static partial class GlobalToStorage
    {
        private const int DriverReservedCb = 0;
        private const int ShaderConstantsCb = 1;
        private const int PushCb = 24;   // NVN2 push constants (dm/gfx/nvn/dmsh_abi.h DMSH_PUSH_BANK)

        // A constant buffer that holds buffer addresses: the driver's (c0: storage and uniform entries) and NVN2's push constants (c24: the buffer entries a game pushes)
        private static bool IsAddressCb(int slot) => slot == DriverReservedCb || slot == PushCb;

        enum LsMemoryType
        {
            Local,
            Shared,
        }

        private class GtsContext
        {
            private readonly struct Entry
            {
                public readonly int FunctionId;
                public readonly Instruction Inst;
                public readonly StorageKind StorageKind;
                public readonly bool IsMultiTarget;
                public readonly IReadOnlyList<uint> TargetCbs;

                public Entry(
                    int functionId,
                    Instruction inst,
                    StorageKind storageKind,
                    bool isMultiTarget,
                    IReadOnlyList<uint> targetCbs)
                {
                    FunctionId = functionId;
                    Inst = inst;
                    StorageKind = storageKind;
                    IsMultiTarget = isMultiTarget;
                    TargetCbs = targetCbs;
                }
            }

            private readonly struct LsKey : IEquatable<LsKey>
            {
                public readonly Operand BaseOffset;
                public readonly int ConstOffset;
                public readonly LsMemoryType Type;

                public LsKey(Operand baseOffset, int constOffset, LsMemoryType type)
                {
                    BaseOffset = baseOffset;
                    ConstOffset = constOffset;
                    Type = type;
                }

                public override int GetHashCode()
                {
                    return HashCode.Combine(BaseOffset, ConstOffset, Type);
                }

                public override bool Equals(object obj)
                {
                    return obj is LsKey other && Equals(other);
                }

                public bool Equals(LsKey other)
                {
                    return other.BaseOffset == BaseOffset && other.ConstOffset == ConstOffset && other.Type == Type;
                }
            }

            private readonly List<Entry> _entries;
            private readonly Dictionary<LsKey, Dictionary<uint, SearchResult>> _sharedEntries;
            private readonly HelperFunctionManager _hfm;

            // nxnative: Ampere (NVN2) code, the only code with bindless constant buffers (TryUnwrapHandle)
            public readonly bool Ampere;

            public readonly bool RawOnly;
            public readonly bool HasEmbeddedConstants;

            // nxnative: whether the shader contains any global memory store or atomic (needs gmem_idx for gmem_log)
            public readonly bool HasGlobalWrite;

            // nxnative: entry block + LCD hoist block for UnifiedHdr (including zbLo, zbHi) for raw ops & LoadRawOff sites
            public BasicBlock EntryBlock;
            public BasicBlock[] Blocks;
            public BasicBlock UnifiedHdrBlock;
            public UnifiedHdr? HoistedUnifiedHdr;
            public Operand HoistedZbLo;
            public Operand HoistedZbHi;
            private Dictionary<Operand, BasicBlock> _defBlocks;

            public Dictionary<Operand, BasicBlock> GetDefBlocks()
            {
                if (_defBlocks != null)
                {
                    return _defBlocks;
                }

                Dictionary<Operand, BasicBlock> map = [];
                if (Blocks != null)
                {
                    foreach (BasicBlock blk in Blocks)
                    {
                        for (LinkedListNode<INode> node = blk.Operations.First; node != null; node = node.Next)
                        {
                            if (node.Value is Operation op && op.Dest != null)
                            {
                                map[op.Dest] = blk;
                            }
                            else if (node.Value is PhiNode phi && phi.Dest != null)
                            {
                                map[phi.Dest] = blk;
                            }
                        }
                    }
                }

                _defBlocks = map;
                return map;
            }

            public GtsContext(HelperFunctionManager hfm, bool ampere, bool rawOnly, bool hasGlobalWrite, bool hasEmbeddedConstants)
            {
                _entries = [];
                _sharedEntries = new Dictionary<LsKey, Dictionary<uint, SearchResult>>();
                _hfm = hfm;
                RawOnly = rawOnly;
                Ampere = ampere;
                HasGlobalWrite = hasGlobalWrite;
                HasEmbeddedConstants = hasEmbeddedConstants;
            }

            // nxnative: the function that finds a raw access's pool table entry past the last one it chose (GetRawFindFunction), -1 before the first
            public int RawFindFunction = -1;

            public int AddRawFindFunction(Function function) => _hfm.AddFunction(function);

            // nxnative: same-base raw global load coalescing helpers and group table (BuildRawCoalesceGroups)
            public int RawBaseFunction = -1;
            public int RawBaseFastFunction = -1;
            public int RawInvBaseFunction = -1;
            public readonly Dictionary<(StorageKind, int, bool), int> RawOffFunctions = [];
            public readonly Dictionary<Operation, RawCoalesceMember> RawCoalesced = [];
            public readonly Dictionary<Operation, LoopInvBase> RawInvBaseByOp = [];

            public int AddRawHelperFunction(Function function) => _hfm.AddFunction(function);

            // nxnative: hoisted-UnifiedHdr raw helpers (scalar & vector, optional loop-invariant base fast path), kept apart from _entries so multi-target rawFallback never collides
            public readonly Dictionary<(Instruction, StorageKind, int, bool), int> RawHoistedFunctions = [];

            public int AddRawHoistedFunction(Instruction inst, StorageKind kind, int count, bool fastInvBase, Function function)
            {
                int functionId = _hfm.AddFunction(function);

                RawHoistedFunctions[(inst, kind, count, fastInvBase)] = functionId;

                return functionId;
            }

            public int AddFunction(Operation baseOp, bool isMultiTarget, IReadOnlyList<uint> targetCbs, Function function)
            {
                int functionId = _hfm.AddFunction(function);

                _entries.Add(new Entry(functionId, baseOp.Inst, baseOp.StorageKind, isMultiTarget, targetCbs));

                return functionId;
            }

            public bool TryGetFunctionId(Operation baseOp, bool isMultiTarget, List<uint> targetCbs, out int functionId)
            {
                foreach (Entry entry in _entries)
                {
                    if (entry.Inst != baseOp.Inst ||
                        entry.StorageKind != baseOp.StorageKind ||
                        entry.IsMultiTarget != isMultiTarget ||
                        entry.TargetCbs.Count != targetCbs.Count)
                    {
                        continue;
                    }

                    bool allEqual = true;

                    for (int index = 0; index < targetCbs.Count; index++)
                    {
                        if (targetCbs[index] != entry.TargetCbs[index])
                        {
                            allEqual = false;
                            break;
                        }
                    }

                    if (allEqual)
                    {
                        functionId = entry.FunctionId;
                        return true;
                    }
                }

                functionId = -1;
                return false;
            }

            public void AddMemoryTargetCb(LsMemoryType type, Operand baseOffset, int constOffset, uint targetCb, SearchResult result)
            {
                LsKey key = new(baseOffset, constOffset, type);

                if (!_sharedEntries.TryGetValue(key, out Dictionary<uint, SearchResult> targetCbs))
                {
                    // No entry with this base offset, create a new one.

                    targetCbs = new Dictionary<uint, SearchResult>() { { targetCb, result } };

                    _sharedEntries.Add(key, targetCbs);
                }
                else if (targetCbs.TryGetValue(targetCb, out SearchResult existingResult))
                {
                    // If our entry already exists, but does not match the new result,
                    // we set the offset to null to indicate there are multiple possible offsets.
                    // This will be used on the multi-target access that does not need to know the offset.

                    if (existingResult.Offset != null &&
                        (existingResult.Offset != result.Offset ||
                        existingResult.ConstOffset != result.ConstOffset))
                    {
                        targetCbs[targetCb] = new SearchResult(result.SbCbSlot, result.SbCbOffset, result.Handle);
                    }
                }
                else
                {
                    // An entry for this base offset already exists, but not for the specified
                    // constant buffer region where the storage buffer base address and size
                    // comes from.

                    targetCbs.Add(targetCb, result);
                }
            }

            public bool TryGetMemoryTargetCb(LsMemoryType type, Operand baseOffset, int constOffset, out SearchResult result)
            {
                LsKey key = new(baseOffset, constOffset, type);

                if (_sharedEntries.TryGetValue(key, out Dictionary<uint, SearchResult> targetCbs) && targetCbs.Count == 1)
                {
                    SearchResult candidateResult = targetCbs.Values.First();

                    if (candidateResult.Found)
                    {
                        result = candidateResult;

                        return true;
                    }
                }

                result = default;

                return false;
            }
        }

        private readonly struct SearchResult
        {
            public static SearchResult NotFound => new(-1, 0);
            public bool Found => SbCbSlot != -1;
            public int SbCbSlot { get; }
            public int SbCbOffset { get; }
            public Operand Offset { get; }
            public int ConstOffset { get; }
            // nxnative: the constant buffer words hold a bindless constant buffer handle, not an address and size (InstEmitAmpere.cs ABindlessConstant; TryUnwrapHandle)
            public bool Handle { get; }

            public SearchResult(int sbCbSlot, int sbCbOffset, bool handle = false)
            {
                SbCbSlot = sbCbSlot;
                SbCbOffset = sbCbOffset;
                Handle = handle;
            }

            public SearchResult(int sbCbSlot, int sbCbOffset, Operand offset, int constOffset = 0, bool handle = false)
            {
                SbCbSlot = sbCbSlot;
                SbCbOffset = sbCbOffset;
                Offset = offset;
                ConstOffset = constOffset;
                Handle = handle;
            }
        }

        // nxnative: a group of pure raw global loads sharing one base pointer (baseLo, baseHi, optional dynOff & dynMask) with constant byte offsets within 4 KiB.
        // Because every gmem_map entry is 4 KiB page-aligned, a <= 4 KiB window crosses at most one entry boundary (at most two entries).
        // One dmsh_raw_base call at the dominating anchor (or lowest common dominator / loop preheader block) resolves (h0, h1, split) with zero-bank miss pointers;
        // every member load executes inline with zero noinline calls.
        private sealed class RawCoalesceGroup
        {
            public readonly Operand BaseLo;
            public readonly Operand BaseHi;
            public readonly Operand DynOff;
            public readonly int DynMask;
            public readonly int MinOff;
            public readonly int MaxOff;
            public readonly int MaxEnd;
            public readonly Operation Anchor;
            public readonly BasicBlock AnchorBlock;
            public BasicBlock HoistBlock;
            public readonly bool ReconstructBindlessBase;
            public int MemberCount;
            public LoopInvBase InvBase;

            public Operand H0Lo;
            public Operand H0Hi;
            public Operand H1Lo;
            public Operand H1Hi;
            public Operand Split;

            public RawCoalesceGroup(
                Operand baseLo,
                Operand baseHi,
                Operand dynOff,
                int dynMask,
                int minOff,
                int maxOff,
                int maxEnd,
                Operation anchor,
                BasicBlock anchorBlock,
                BasicBlock hoistBlock = null,
                bool reconstructBindlessBase = false)
            {
                BaseLo = baseLo;
                BaseHi = baseHi;
                DynOff = dynOff;
                DynMask = dynMask;
                MinOff = minOff;
                MaxOff = maxOff;
                MaxEnd = maxEnd;
                Anchor = anchor;
                AnchorBlock = anchorBlock;
                HoistBlock = hoistBlock;
                ReconstructBindlessBase = reconstructBindlessBase;
            }
        }

        private readonly struct RawCoalesceMember
        {
            public readonly RawCoalesceGroup Group;
            public readonly int OrigOffset;

            public RawCoalesceMember(RawCoalesceGroup group, int origOffset)
            {
                Group = group;
                OrigOffset = origOffset;
            }

            public int Delta => OrigOffset - Group.MinOff;
        }

        public static bool HasGlobalWrites(ControlFlowGraph[] graphs)
        {
            return graphs.SelectMany(graph => graph.Blocks).SelectMany(block => block.Operations).Any(node =>
                node is Operation operation && IsGlobalMemory(operation.StorageKind) &&
                (operation.Inst == Instruction.Store || operation.Inst.IsAtomic()));
        }

        public static void RunPass(
            HelperFunctionManager hfm,
            BasicBlock[] blocks,
            ResourceManager resourceManager,
            IGpuAccessor gpuAccessor,
            TargetLanguage targetLanguage,
            bool ampere,
            bool hasGlobalWrite)
        {
            GtsContext gtsContext = new(hfm, ampere, gpuAccessor.QueryRawGlobalMemory(), hasGlobalWrite, gpuAccessor.QueryConstantBuffer1Size() != 0)
            {
                EntryBlock = blocks.Length > 0 ? blocks[0] : null,
                Blocks = blocks,
            };

            // Pre-collect SharedMemory/LocalMemory base-address stores so FindUniqueBaseAddressCb has complete visibility during raw coalescing discovery.
            foreach (BasicBlock block in blocks)
            {
                for (LinkedListNode<INode> node = block.Operations.First; node != null; node = node.Next)
                {
                    if (node.Value is Operation operation &&
                        operation.Inst == Instruction.Store &&
                        (operation.StorageKind == StorageKind.SharedMemory ||
                         operation.StorageKind == StorageKind.LocalMemory))
                    {
                        if (TryGetMemoryOffsets(operation, out LsMemoryType type, out Operand baseOffset, out int constOffset))
                        {
                            Operand value = operation.GetSource(operation.SourcesCount - 1);

                            SearchResult result = FindUniqueBaseAddressCb(gtsContext, block, value, needsOffset: false);
                            if (result.Found)
                            {
                                uint targetCb = PackCbSlotAndOffset(result.SbCbSlot, result.SbCbOffset, result.Handle);
                                gtsContext.AddMemoryTargetCb(type, baseOffset, constOffset, targetCb, result);
                            }
                        }
                    }
                }
            }

            // Apple's M1/M2 (G13/G14) mesh backend miscompiles coalesced raw loads (dmsh_raw_base) even with the 1-entry cache
            // and optnone (#3524: Ocarina of Time f85bb2e8d78b864c flat distant trees), while compute/graphics stages stay clean.
            // Skip raw load coalescing on native Ampere task/mesh stages (QueryAmpereStageMemory() != null).
            if (gpuAccessor.QueryAmpereStageMemory() == null)
            {
                BuildRawCoalesceGroups(gtsContext, blocks);
            }
            ComputeUnifiedHdrBlock(gtsContext, blocks);

            foreach (BasicBlock block in blocks)
            {
                for (LinkedListNode<INode> node = block.Operations.First; node != null; node = node.Next)
                {
                    if (node.Value is not Operation operation)
                    {
                        continue;
                    }

                    if (IsGlobalMemory(operation.StorageKind))
                    {
                        LinkedListNode<INode> nextNode = ReplaceGlobalMemoryWithStorage(
                            gtsContext,
                            resourceManager,
                            gpuAccessor,
                            targetLanguage,
                            block,
                            node);

                        if (nextNode == null)
                        {
                            // The returned value being null means that the global memory replacement failed,
                            // so we just make loads read 0 and stores do nothing.

                            gpuAccessor.Log($"Failed to reserve storage buffer for global memory operation \"{operation.Inst}\".");

                            if (operation.Dest != null)
                            {
                                operation.TurnIntoCopy(Const(0));
                            }
                            else
                            {
                                Utils.DeleteNode(node, operation);
                            }
                        }
                        else
                        {
                            node = nextNode;
                        }
                    }
                }
            }
        }

        private static bool IsGlobalMemory(StorageKind storageKind)
        {
            return storageKind is StorageKind.GlobalMemory or
                   StorageKind.GlobalMemoryS8 or
                   StorageKind.GlobalMemoryS16 or
                   StorageKind.GlobalMemoryU8 or
                   StorageKind.GlobalMemoryU16;
        }

        private static bool IsSmallInt(StorageKind storageKind)
        {
            return storageKind is StorageKind.GlobalMemoryS8 or
                   StorageKind.GlobalMemoryS16 or
                   StorageKind.GlobalMemoryU8 or
                   StorageKind.GlobalMemoryU16;
        }

        private static LinkedListNode<INode> ReplaceGlobalMemoryWithStorage(
            GtsContext gtsContext,
            ResourceManager resourceManager,
            IGpuAccessor gpuAccessor,
            TargetLanguage targetLanguage,
            BasicBlock block,
            LinkedListNode<INode> node)
        {
            Operation operation = node.Value as Operation;

            if (gtsContext.RawCoalesced.TryGetValue(operation, out RawCoalesceMember member))
            {
                return GenerateCoalescedRawLoad(gtsContext, resourceManager, gpuAccessor, node, operation, member);
            }

            Operand globalAddress = operation.GetSource(0);
            Operand globalAddressHigh = operation.GetSource(1);
            SearchResult result = FindUniqueBaseAddressCb(gtsContext, block, globalAddress, needsOffset: true, globalAddressHigh);

            if (result.Found)
            {
                // We found the storage buffer that is being accessed.
                // There are two possible paths here, if the operation is simple enough,
                // we just generate the storage access code inline.
                // Otherwise, we generate a function call (and the function if necessary).

                Operand offset = result.Offset;

                bool storageUnaligned = gpuAccessor.QueryHasUnalignedStorageBuffer();

                if (storageUnaligned)
                {
                    Operand baseAddress = Cbuf(result.SbCbSlot, result.SbCbOffset);

                    Operand baseAddressMasked = Local();
                    Operand hostOffset = Local();

                    int alignment = gpuAccessor.QueryHostStorageBufferOffsetAlignment();

                    Operation maskOp = new(Instruction.BitwiseAnd, baseAddressMasked, baseAddress, Const(-alignment));
                    Operation subOp = new(Instruction.Subtract, hostOffset, globalAddress, baseAddressMasked);

                    node.List.AddBefore(node, maskOp);
                    node.List.AddBefore(node, subOp);

                    offset = hostOffset;
                }
                else if (result.ConstOffset != 0)
                {
                    Operand newOffset = Local();

                    Operation addOp = new(Instruction.Add, newOffset, offset, Const(result.ConstOffset));

                    node.List.AddBefore(node, addOp);

                    offset = newOffset;
                }

                if (CanUseInlineStorageOp(operation, targetLanguage))
                {
                    return GenerateInlineStorageOp(resourceManager, node, operation, offset, result);
                }
                else
                {
                    if (!TryGenerateSingleTargetStorageOp(
                        gtsContext,
                        resourceManager,
                        targetLanguage,
                        operation,
                        result,
                        out int functionId))
                    {
                        return null;
                    }

                    return GenerateCallStorageOp(node, operation, offset, functionId);
                }
            }
            else
            {
                // Failed to find the storage buffer directly.
                // Try to walk through Phi chains and find all possible constant buffers where
                // the base address might be stored.
                // Generate a helper function that will check all possible storage buffers and use the right one.

                if (!TryGenerateMultiTargetStorageOp(
                    gtsContext,
                    resourceManager,
                    gpuAccessor,
                    targetLanguage,
                    block,
                    operation,
                    out int functionId,
                    out bool raw))
                {
                    return null;
                }

                if (raw)
                {
                    UnifiedHdr? extraHdr = null;
                    LoopInvBase extraInvBase = null;
                    if (resourceManager.TryGetStorageBufferBinding(GmemMapCbSlot, 0, write: false, out int mapBinding))
                    {
                        extraHdr = EnsureHoistedUnifiedHdr(gtsContext, mapBinding, node);
                        if (gtsContext.RawInvBaseByOp.TryGetValue(operation, out LoopInvBase invBase))
                        {
                            EnsureLoopInvBaseEmitted(gtsContext, resourceManager, mapBinding, invBase, node);
                            extraInvBase = invBase;
                        }
                    }

                    if (operation.Inst == Instruction.Load &&
                        operation.StorageKind == StorageKind.GlobalMemory &&
                        operation.GlobalVectorCount > 1 &&
                        operation.GlobalVectorWord == 0 &&
                        TryGetRawVectorFunction(gtsContext, resourceManager, gpuAccessor, operation, extraInvBase != null, out int vectorFunctionId))
                    {
                        return GenerateRawVectorLoad(resourceManager, node, operation, vectorFunctionId, extraHdr, extraInvBase);
                    }

                    if (operation.Inst == Instruction.Store &&
                        operation.StorageKind == StorageKind.GlobalMemory &&
                        operation.GlobalVectorCount > 1 &&
                        operation.GlobalVectorWord == 0 &&
                        TryFindRawVectorStoreFollowers(node, operation, out LinkedListNode<INode>[] storeFollowers) &&
                        TryGetRawVectorFunction(gtsContext, resourceManager, gpuAccessor, operation, extraInvBase != null, out int vectorStoreFunctionId))
                    {
                        return GenerateRawVectorStore(node, operation, storeFollowers, vectorStoreFunctionId, extraHdr, extraInvBase);
                    }

                    return GenerateCallStorageOp(node, operation, null, functionId, extraHdr, extraInvBase);
                }

                return GenerateCallStorageOp(node, operation, null, functionId);
            }
        }

        // nxnative: the first word of a 64- or 128-bit global load whose address goes through the pool table (Operation.GlobalVectorCount) calls the vector helper, which leaves
        // the other words in the shader's gmem_vec local memory; the loads of those words, which follow in the block, read them from there right after the call. A word whose
        // load is gone (unused) is not read. The scan stops at any other memory access or call, so nothing writes gmem_vec in between, and at a word of another LDG
        // (GlobalVectorGroup): with this load's later words unused and the next LDG's word 0 unused too, that LDG's word would otherwise read this one's gmem_vec
        private static LinkedListNode<INode> GenerateRawVectorLoad(
            ResourceManager resourceManager,
            LinkedListNode<INode> node,
            Operation operation,
            int functionId,
            UnifiedHdr? extraHdr = null,
            LoopInvBase extraInvBase = null)
        {
            node = GenerateCallStorageOp(node, operation, null, functionId, extraHdr, extraInvBase);   // the first word's load, now a copy of the call's result
            ReplaceRawVectorFollowers(resourceManager, node, operation);
            return node;
        }

        private static void ReplaceRawVectorFollowers(ResourceManager resourceManager, LinkedListNode<INode> node, Operation operation)
        {
            int count = operation.GlobalVectorCount;
            int vectorMemoryId = resourceManager.GetRawVectorMemory();

            LinkedListNode<INode> insertAfter = node;

            for (LinkedListNode<INode> next = node.Next; next != null; next = next.Next)
            {
                if (next.Value is not Operation follower)
                {
                    continue;
                }

                if (follower.Inst == Instruction.Load &&
                    follower.StorageKind == StorageKind.GlobalMemory &&
                    follower.GlobalVectorCount == count &&
                    follower.GlobalVectorGroup == operation.GlobalVectorGroup &&
                    follower.GlobalVectorWord > 0)
                {
                    Operand word = Local();
                    Operation load = new(Instruction.Load, StorageKind.LocalMemory, word, Const(vectorMemoryId), Const(follower.GlobalVectorWord - 1));

                    insertAfter = insertAfter.List.AddAfter(insertAfter, load);

                    // A plain copy in its place: TurnIntoCopy keeps the storage kind, and this pass, which reaches the node later, would take it for a global access again
                    Operand dest = follower.Dest;
                    follower.TurnIntoCopy(word);
                    word.UseOps.Remove(follower);
                    follower.Dest = null;
                    next.Value = new Operation(Instruction.Copy, dest, word);

                    if (follower.GlobalVectorWord == count - 1)
                    {
                        break;
                    }

                    continue;
                }

                if (follower.GlobalVectorCount != 0 ||
                    follower.StorageKind != StorageKind.None ||
                    follower.Inst == Instruction.Call ||
                    follower.Inst == Instruction.Barrier ||
                    follower.Inst == Instruction.MemoryBarrier ||
                    follower.Inst.IsAtomic())
                {
                    break;
                }
            }
        }

        // nxnative: collect all follower words (1 .. count - 1) of a 64- or 128-bit raw global store (STG.64 / STG.128) in the same basic block.
        // Stops at any intervening memory access, call, barrier or atomic so store ordering is preserved.
        private static bool TryFindRawVectorStoreFollowers(
            LinkedListNode<INode> node,
            Operation operation,
            out LinkedListNode<INode>[] followers)
        {
            int count = operation.GlobalVectorCount;
            followers = new LinkedListNode<INode>[count - 1];
            int expectedWord = 1;

            for (LinkedListNode<INode> next = node.Next; next != null; next = next.Next)
            {
                if (next.Value is not Operation follower)
                {
                    continue;
                }

                if (follower.Inst == Instruction.Store &&
                    follower.StorageKind == StorageKind.GlobalMemory &&
                    follower.GlobalVectorCount == count &&
                    follower.GlobalVectorGroup == operation.GlobalVectorGroup &&
                    follower.GlobalVectorWord == expectedWord)
                {
                    followers[expectedWord - 1] = next;
                    expectedWord++;

                    if (expectedWord == count)
                    {
                        return true;
                    }

                    continue;
                }

                if (follower.GlobalVectorCount != 0 ||
                    follower.StorageKind != StorageKind.None ||
                    follower.Inst == Instruction.Call ||
                    follower.Inst == Instruction.Barrier ||
                    follower.Inst == Instruction.MemoryBarrier ||
                    follower.Inst.IsAtomic())
                {
                    return false;
                }
            }

            return false;
        }

        private static LinkedListNode<INode> GenerateRawVectorStore(
            LinkedListNode<INode> node,
            Operation operation,
            LinkedListNode<INode>[] followers,
            int functionId,
            UnifiedHdr? extraHdr = null,
            LoopInvBase extraInvBase = null)
        {
            int count = operation.GlobalVectorCount;
            int baseLen = 3 + count;
            int extraLen = (extraHdr.HasValue ? UnifiedHdrWordCount : 0) + (extraInvBase != null ? 7 : 0);
            Operand[] sources = new Operand[baseLen + extraLen];
            sources[0] = Const(functionId);
            sources[1] = operation.GetSource(0);
            sources[2] = operation.GetSource(1);
            sources[3] = operation.GetSource(2);

            for (int k = 0; k < followers.Length; k++)
            {
                sources[4 + k] = ((Operation)followers[k].Value).GetSource(2);
            }

            int pos = baseLen;
            if (extraHdr.HasValue)
            {
                extraHdr.Value.CopyTo(sources, ref pos);
            }
            if (extraInvBase != null)
            {
                extraInvBase.CopyTo(sources, ref pos, includeMapIdx: true);
            }

            Operation callOp = new(Instruction.Call, null, sources);
            LinkedListNode<INode> lastFollower = followers[^1];
            LinkedListNode<INode> callNode = lastFollower.List.AddBefore(lastFollower, callOp);

            Utils.DeleteNode(node, operation);
            foreach (LinkedListNode<INode> followerNode in followers)
            {
                Utils.DeleteNode(followerNode, (Operation)followerNode.Value);
            }

            return callNode;
        }

        private static bool TryGetRawVectorFunction(
            GtsContext gtsContext,
            ResourceManager resourceManager,
            IGpuAccessor gpuAccessor,
            Operation operation,
            bool fastInvBase,
            out int functionId)
        {
            int count = operation.GlobalVectorCount;
            var key = (operation.Inst, operation.StorageKind, count, fastInvBase);

            if (gtsContext.RawHoistedFunctions.TryGetValue(key, out functionId))
            {
                return true;
            }

            return TryGenerateRawStorageOp(gtsContext, resourceManager, gpuAccessor, operation, out functionId, count, hoistedHdr: true, fastInvBase: fastInvBase);
        }

        private static bool CanUseInlineStorageOp(Operation operation, TargetLanguage targetLanguage)
        {
            if (operation.StorageKind != StorageKind.GlobalMemory)
            {
                return false;
            }

            return (operation.Inst != Instruction.AtomicMaxS32 &&
                    operation.Inst != Instruction.AtomicMinS32) || targetLanguage == TargetLanguage.Spirv;
        }

        private static LinkedListNode<INode> GenerateInlineStorageOp(
            ResourceManager resourceManager,
            LinkedListNode<INode> node,
            Operation operation,
            Operand offset,
            SearchResult result)
        {
            bool isStore = operation.Inst == Instruction.Store || operation.Inst.IsAtomic();
            if (!resourceManager.TryGetStorageBufferBinding(result.SbCbSlot, result.SbCbOffset, isStore, out int binding))
            {
                return null;
            }

            if (operation.GlobalCoherent)
            {
                resourceManager.Properties.CoherentStorageBuffers.Add(binding);
            }

            Operand wordOffset = Local();

            Operand[] sources;

            if (operation.Inst == Instruction.AtomicCompareAndSwap)
            {
                sources =
                [
                    Const(binding),
                    Const(0),
                    wordOffset,
                    operation.GetSource(operation.SourcesCount - 2),
                    operation.GetSource(operation.SourcesCount - 1)
                ];
            }
            else if (isStore)
            {
                sources = [Const(binding), Const(0), wordOffset, operation.GetSource(operation.SourcesCount - 1)];
            }
            else
            {
                sources = [Const(binding), Const(0), wordOffset];
            }

            Operation shiftOp = new(Instruction.ShiftRightU32, wordOffset, offset, Const(2));
            Operation storageOp = new(operation.Inst, StorageKind.StorageBuffer, operation.Dest, sources);

            node.List.AddBefore(node, shiftOp);
            LinkedListNode<INode> newNode = node.List.AddBefore(node, storageOp);

            Utils.DeleteNode(node, operation);

            return newNode;
        }

        private static LinkedListNode<INode> GenerateCallStorageOp(
            LinkedListNode<INode> node,
            Operation operation,
            Operand offset,
            int functionId,
            UnifiedHdr? extraHdr = null,
            LoopInvBase extraInvBase = null)
        {
            // Generate call to a helper function that will perform the storage buffer operation.

            int baseLen = operation.SourcesCount - 1 + (offset == null ? 2 : 1);
            int extraLen = (extraHdr.HasValue ? UnifiedHdrWordCount : 0) + (extraInvBase != null ? 7 : 0);
            Operand[] sources = new Operand[baseLen + extraLen];

            sources[0] = Const(functionId);

            if (offset != null)
            {
                // If the offset was supplised, we use that and skip the global address.

                sources[1] = offset;

                for (int srcIndex = 2; srcIndex < operation.SourcesCount; srcIndex++)
                {
                    sources[srcIndex] = operation.GetSource(srcIndex);
                }
            }
            else
            {
                // Use the 64-bit global address which is split in 2 32-bit arguments.

                for (int srcIndex = 0; srcIndex < operation.SourcesCount; srcIndex++)
                {
                    sources[srcIndex + 1] = operation.GetSource(srcIndex);
                }
            }

            int pos = baseLen;
            if (extraHdr.HasValue)
            {
                extraHdr.Value.CopyTo(sources, ref pos);
            }
            if (extraInvBase != null)
            {
                extraInvBase.CopyTo(sources, ref pos, includeMapIdx: true);
            }

            bool returnsValue = operation.Dest != null;
            Operand returnValue = returnsValue ? Local() : null;

            Operation callOp = new(Instruction.Call, returnValue, sources);

            LinkedListNode<INode> newNode = node.List.AddBefore(node, callOp);

            if (returnsValue)
            {
                operation.TurnIntoCopy(returnValue);

                return node;
            }
            else
            {
                Utils.DeleteNode(node, operation);

                return newNode;
            }
        }

        private static bool TryGenerateSingleTargetStorageOp(
            GtsContext gtsContext,
            ResourceManager resourceManager,
            TargetLanguage targetLanguage,
            Operation operation,
            SearchResult result,
            out int functionId)
        {
            List<uint> targetCbs = [PackCbSlotAndOffset(result.SbCbSlot, result.SbCbOffset, result.Handle)];

            if (gtsContext.TryGetFunctionId(operation, isMultiTarget: false, targetCbs, out functionId))
            {
                if (operation.GlobalCoherent)
                {
                    bool isStore = operation.Inst == Instruction.Store || operation.Inst.IsAtomic();
                    if (resourceManager.TryGetStorageBufferBinding(result.SbCbSlot, result.SbCbOffset, isStore, out int coherentBinding))
                    {
                        resourceManager.Properties.CoherentStorageBuffers.Add(coherentBinding);
                    }
                }

                return true;
            }

            int inArgumentsCount = 1;

            if (operation.Inst == Instruction.AtomicCompareAndSwap)
            {
                inArgumentsCount = 3;
            }
            else if (operation.Inst == Instruction.Store || operation.Inst.IsAtomic())
            {
                inArgumentsCount = 2;
            }

            EmitterContext context = new();

            Operand offset = Argument(0);
            Operand compare = null;
            Operand value = null;

            if (inArgumentsCount == 3)
            {
                compare = Argument(1);
                value = Argument(2);
            }
            else if (inArgumentsCount == 2)
            {
                value = Argument(1);
            }

            if (!TryGenerateStorageOp(
                resourceManager,
                targetLanguage,
                context,
                operation.Inst,
                operation.StorageKind,
                offset,
                compare,
                value,
                result,
                out Operand resultValue,
                operation.GlobalCoherent))
            {
                functionId = 0;
                return false;
            }

            bool returnsValue = resultValue != null;

            if (returnsValue)
            {
                context.Return(resultValue);
            }
            else
            {
                context.Return();
            }

            string functionName = GetFunctionName(operation, isMultiTarget: false, targetCbs);

            Function function = new(
                ControlFlowGraph.Create(context.GetOperations()).Blocks,
                functionName,
                returnsValue,
                inArgumentsCount,
                0);

            functionId = gtsContext.AddFunction(operation, isMultiTarget: false, targetCbs, function);

            return true;
        }

        private static bool TryGetDirectEdgeFact(
            BasicBlock pred,
            BasicBlock succ,
            Dictionary<Operand, BasicBlock> defBlock,
            out Operand cond,
            out bool value)
        {
            cond = null;
            value = false;

            if (pred == null || succ == null || pred.Next == pred.Branch)
            {
                return false;
            }

            if (pred.GetLastOp() is not Operation brOp ||
                brOp.Inst is not (Instruction.BranchIfTrue or Instruction.BranchIfFalse))
            {
                return false;
            }

            bool isBranch = succ == pred.Branch;
            bool isNext = succ == pred.Next;
            if (isBranch == isNext)
            {
                return false;
            }

            bool edgeVal = (brOp.Inst == Instruction.BranchIfTrue) ? isBranch : isNext;
            Operand c = brOp.GetSource(0);

            for (int depth = 0; depth < 8 && c.AsgOp is Operation op; depth++)
            {
                if (op.Inst == Instruction.LogicalNot)
                {
                    c = op.GetSource(0);
                    edgeVal = !edgeVal;
                }
                else if (op.Inst == Instruction.CompareEqual)
                {
                    if (op.GetSource(1).Type == OperandType.Constant && op.GetSource(1).Value == 0)
                    {
                        c = op.GetSource(0);
                        edgeVal = !edgeVal;
                    }
                    else if (op.GetSource(0).Type == OperandType.Constant && op.GetSource(0).Value == 0)
                    {
                        c = op.GetSource(1);
                        edgeVal = !edgeVal;
                    }
                    else
                    {
                        break;
                    }
                }
                else if (op.Inst == Instruction.CompareNotEqual)
                {
                    if (op.GetSource(1).Type == OperandType.Constant && op.GetSource(1).Value == 0)
                    {
                        c = op.GetSource(0);
                    }
                    else if (op.GetSource(0).Type == OperandType.Constant && op.GetSource(0).Value == 0)
                    {
                        c = op.GetSource(1);
                    }
                    else
                    {
                        break;
                    }
                }
                else
                {
                    break;
                }
            }

            if (c.Type != OperandType.LocalVariable || !defBlock.ContainsKey(c))
            {
                return false;
            }

            cond = c;
            value = edgeVal;
            return true;
        }

        private static bool TryAddEdgeFacts(
            BasicBlock pred,
            BasicBlock succ,
            Dictionary<Operand, BasicBlock> defBlock,
            Dictionary<Operand, bool> facts)
        {
            if (succ != null && TryGetDirectEdgeFact(pred, succ, defBlock, out Operand c0, out bool v0))
            {
                if (facts.TryGetValue(c0, out bool existing) && existing != v0)
                {
                    return false;
                }

                facts[c0] = v0;
            }

            BasicBlock cur = pred;
            for (int steps = 0; steps < 16 && cur != null && cur.ImmediateDominator != null && cur.ImmediateDominator != cur; steps++)
            {
                BasicBlock dom = cur.ImmediateDominator;
                if (cur.Predecessors.Count == 1 && cur.Predecessors[0] == dom &&
                    TryGetDirectEdgeFact(dom, cur, defBlock, out Operand c, out bool v))
                {
                    if (facts.TryGetValue(c, out bool existing))
                    {
                        if (existing != v)
                        {
                            return false;
                        }
                    }
                    else
                    {
                        facts[c] = v;
                    }
                }

                cur = dom;
            }

            return true;
        }

        private static int FindIncomingPhiSourceIndex(PhiNode phi, BasicBlock pred)
        {
            for (BasicBlock dom = pred; dom != null; dom = dom.ImmediateDominator == dom ? null : dom.ImmediateDominator)
            {
                for (int index = 0; index < phi.SourcesCount; index++)
                {
                    if (phi.GetBlock(index) == dom)
                    {
                        return index;
                    }
                }
            }

            return -1;
        }

        private static Dictionary<Operand, bool> FilterFactsForPhi(
            Dictionary<Operand, bool> facts,
            BasicBlock targetPhiBlock,
            BasicBlock useSiteBlock,
            Dictionary<Operand, BasicBlock> defBlock,
            bool hasDom)
        {
            Dictionary<Operand, bool> next = [];
            if (facts.Count == 0 || !hasDom || targetPhiBlock == null || !Dominates(targetPhiBlock, useSiteBlock, hasDom))
            {
                return next;
            }

            // A condition C defined in D that strictly dominates targetPhiBlock cannot be redefined
            // between the last execution of targetPhiBlock and useSiteBlock (since targetPhiBlock
            // dominates useSiteBlock, every path D -> useSiteBlock passes through targetPhiBlock).
            foreach (KeyValuePair<Operand, bool> kv in facts)
            {
                if (defBlock.TryGetValue(kv.Key, out BasicBlock cDef) &&
                    cDef != targetPhiBlock &&
                    Dominates(cDef, targetPhiBlock, hasDom))
                {
                    next[kv.Key] = kv.Value;
                }
            }

            return next;
        }

        private static bool TryGenerateMultiTargetStorageOp(
            GtsContext gtsContext,
            ResourceManager resourceManager,
            IGpuAccessor gpuAccessor,
            TargetLanguage targetLanguage,
            BasicBlock block,
            Operation operation,
            out int functionId,
            out bool raw)
        {
            List<uint> targetCbs = [];
            raw = false;
            bool untraced = false;   // nxnative: at least one source needs a raw pool lookup

            void AddTarget(SearchResult result)
            {
                // A plain pointer in a game's uniform buffer has no size word by contract. Using the next
                // word as its size can make this range claim an address from a different buffer.
                // Acceleration structure addresses in c[0][0x900..0x9ff] (DMSH_C0_AS) are also raw pool addresses, not storage buffer descriptors.
                if ((!result.Handle && !IsAddressCb(result.SbCbSlot)) ||
                    (result.SbCbSlot == DriverReservedCb && result.SbCbOffset >= (0x900 / 4)))
                {
                    untraced = true;
                    return;
                }

                uint targetCb = PackCbSlotAndOffset(result.SbCbSlot, result.SbCbOffset, result.Handle);
                if (!targetCbs.Contains(targetCb))
                {
                    targetCbs.Add(targetCb);
                }
            }

            Operand globalAddress = operation.GetSource(0);

            if (globalAddress.AsgOp is Operation addOp && addOp.Inst == Instruction.Add)
            {
                Operand src1 = addOp.GetSource(0);
                Operand src2 = addOp.GetSource(1);

                if (src1.Type == OperandType.Constant && src2.Type == OperandType.LocalVariable)
                {
                    globalAddress = src2;
                }
                else if (src1.Type == OperandType.LocalVariable && src2.Type == OperandType.Constant)
                {
                    globalAddress = src1;
                }
            }

            if (globalAddress.AsgOp is PhiNode startPhi)
            {
                // nxnative: follow correlated branch conditions when walking PhiNode chains so mutually
                // exclusive predicated loads (e.g. `@P0 LDC r, c0[45]; @!P0 LDC r, c0[45]` in Maxwell
                // shaders) do not treat the unreachable prior register value as an untraced global pointer
                // and emit a spurious gmem_map fallback.
                bool hasDom = gtsContext.EntryBlock != null && gtsContext.EntryBlock.ImmediateDominator != null;
                Dictionary<Operand, BasicBlock> defBlock = hasDom ? gtsContext.GetDefBlocks() : null;
                HashSet<PhiNode> onStack = [];
                int phiVisits = 0;
                const int MaxPhiVisits = 64;

                void WalkPhi(PhiNode curPhi, Dictionary<Operand, bool> activeFacts)
                {
                    if (!onStack.Add(curPhi))
                    {
                        return;
                    }

                    if (++phiVisits > MaxPhiVisits)
                    {
                        untraced = true;
                        onStack.Remove(curPhi);
                        return;
                    }

                    if (!hasDom || curPhi.Block == null || curPhi.Block.Predecessors.Count == 0)
                    {
                        for (int srcIndex = 0; srcIndex < curPhi.SourcesCount; srcIndex++)
                        {
                            BasicBlock phiBlock = curPhi.GetBlock(srcIndex);
                            Operand phiSource = curPhi.GetSource(srcIndex);
                            SearchResult result = FindUniqueBaseAddressCb(gtsContext, phiBlock, phiSource, needsOffset: false);
                            if (result.Found)
                            {
                                AddTarget(result);
                            }
                            else if (phiSource.AsgOp is PhiNode phi2)
                            {
                                WalkPhi(phi2, []);
                            }
                            else
                            {
                                untraced = true;
                            }
                        }

                        onStack.Remove(curPhi);
                        return;
                    }

                    foreach (BasicBlock pred in curPhi.Block.Predecessors)
                    {
                        Dictionary<Operand, bool> edgeFacts = activeFacts.Count > 0 ? new Dictionary<Operand, bool>(activeFacts) : [];
                        if (!TryAddEdgeFacts(pred, curPhi.Block, defBlock, edgeFacts))
                        {
                            continue;
                        }

                        int srcIndex = FindIncomingPhiSourceIndex(curPhi, pred);
                        if (srcIndex < 0)
                        {
                            untraced = true;
                            continue;
                        }

                        BasicBlock phiBlock = curPhi.GetBlock(srcIndex);
                        Operand phiSource = curPhi.GetSource(srcIndex);

                        SearchResult result = FindUniqueBaseAddressCb(gtsContext, phiBlock, phiSource, needsOffset: false);

                        if (result.Found)
                        {
                            AddTarget(result);
                        }
                        else if (phiSource.AsgOp is PhiNode phi2)
                        {
                            Dictionary<Operand, bool> nextFacts = FilterFactsForPhi(edgeFacts, phi2.Block, pred, defBlock, hasDom);
                            WalkPhi(phi2, nextFacts);
                        }
                        else
                        {
                            untraced = true;
                        }
                    }

                    onStack.Remove(curPhi);
                }

                Dictionary<Operand, bool> initFacts = [];
                if (hasDom)
                {
                    if (!TryAddEdgeFacts(block, null, defBlock, initFacts))
                    {
                        initFacts.Clear();
                    }
                    else
                    {
                        initFacts = FilterFactsForPhi(initFacts, startPhi.Block, block, defBlock, hasDom);
                    }
                }

                WalkPhi(startPhi, initFacts);
            }
            else
            {
                SearchResult result = FindUniqueBaseAddressCb(gtsContext, block, operation.GetSource(0), needsOffset: false, operation.GetSource(1));

                if (result.Found)
                {
                    AddTarget(result);
                }
            }

            targetCbs.Sort();

            // nxnative: an address that is a storage buffer's on some paths and one the shader loaded from memory on others (PRAGMATA's cluster culling 251426e9d44fd558 reads each
            // instance's mesh header either at an offset of its push+0x170 buffer or at an address from the table at push+0x110, in other pools) misses every traced buffer on the
            // second kind of path. Ryujinx reads 0 there, which gave every instance 0 clusters, and nothing drawn by mesh shaders reached the title or the cockpit. Such a miss goes
            // through the memory pool table instead, as an access traced to no buffer does (TryGenerateRawStorageOp). The tag after the buffers keeps the helper apart from one
            // whose address is traced on every path. An access the table cannot serve (an atomic on a small integer) keeps the read of 0
            int rawFallback = -1;

            if (untraced && targetCbs.Count != 0 &&
                (gtsContext.TryGetFunctionId(operation, isMultiTarget: true, [], out rawFallback) ||
                 TryGenerateRawStorageOp(gtsContext, resourceManager, gpuAccessor, operation, out rawFallback)))
            {
                gpuAccessor.Log($"Global memory operation \"{operation.Inst}\" traced to a storage buffer on some paths only: the others go through the memory pool table.");
                targetCbs.Add(RawFallbackTag);
            }
            else
            {
                rawFallback = -1;
            }

            if (targetCbs.Count == 0)
            {
                gpuAccessor.Log($"Global memory operation \"{operation.Inst}\" traced to no storage buffer: it goes through the memory pool table.");
            }

            raw = targetCbs.Count == 0;

            // nxnative: metadata only, before helper reuse or vector-load folding. The host discovers the actual target pool at binding time; scalar, vector and mixed-path
            // accesses keep the existing raw table and helper signatures (including stores' write-log entries).
            if ((raw || rawFallback >= 0) && operation.Inst == Instruction.Load)
            {
                FindPointerSite(resourceManager, gpuAccessor, operation);
            }

            if (targetCbs.Count == 0)
            {
                bool fastInvBase = gtsContext.RawInvBaseByOp.ContainsKey(operation);
                var rawKey = (operation.Inst, operation.StorageKind, 1, fastInvBase);
                if (gtsContext.RawHoistedFunctions.TryGetValue(rawKey, out functionId))
                {
                    return true;
                }
                return TryGenerateRawStorageOp(gtsContext, resourceManager, gpuAccessor, operation, out functionId, 1, hoistedHdr: true, fastInvBase: fastInvBase);
            }

            if (gtsContext.TryGetFunctionId(operation, isMultiTarget: true, targetCbs, out functionId))
            {
                if (operation.GlobalCoherent)
                {
                    bool isStore = operation.Inst == Instruction.Store || operation.Inst.IsAtomic();
                    foreach (uint targetCb in targetCbs)
                    {
                        if (targetCb == RawFallbackTag)
                        {
                            continue;
                        }

                        (int sbCbSlot, int sbCbOffset) = UnpackCbSlotAndOffset(targetCb);
                        if (resourceManager.TryGetStorageBufferBinding(sbCbSlot, sbCbOffset, isStore, out int coherentBinding))
                        {
                            resourceManager.Properties.CoherentStorageBuffers.Add(coherentBinding);
                        }
                    }
                }

                return true;
            }

            int inArgumentsCount = 2;

            if (operation.Inst == Instruction.AtomicCompareAndSwap)
            {
                inArgumentsCount = 4;
            }
            else if (operation.Inst == Instruction.Store || operation.Inst.IsAtomic())
            {
                inArgumentsCount = 3;
            }

            EmitterContext context = new();

            Operand globalAddressLow = Argument(0);
            Operand globalAddressHigh = Argument(1);

            foreach (uint targetCb in targetCbs)
            {
                if (targetCb == RawFallbackTag)
                {
                    continue;
                }

                (int sbCbSlot, int sbCbOffset) = UnpackCbSlotAndOffset(targetCb);
                bool handle = IsHandleTarget(targetCb);

                Operand baseAddrLow = Cbuf(sbCbSlot, sbCbOffset);
                Operand baseAddrHigh = Cbuf(sbCbSlot, sbCbOffset + 1);
                Operand size = Cbuf(sbCbSlot, sbCbOffset + 2);

                if (handle)
                {
                    // nxnative: a bindless constant buffer handle (InstEmitAmpere.cs ABindlessConstant): address (handle & (2^45 - 1)) << 4, size (handle >> 45) << 4
                    Operand handleLow = baseAddrLow;
                    baseAddrLow = context.ShiftLeft(handleLow, Const(4));
                    baseAddrHigh = context.BitwiseAnd(context.BitwiseOr(context.ShiftLeft(baseAddrHigh, Const(4)), context.ShiftRightU32(handleLow, Const(28))), Const(0x1ffff));
                    size = context.ShiftLeft(context.ShiftRightU32(Cbuf(sbCbSlot, sbCbOffset + 1), Const(13)), Const(4));
                }

                Operand offset = context.ISubtract(globalAddressLow, baseAddrLow);
                Operand borrow = context.ICompareLessUnsigned(globalAddressLow, baseAddrLow);

                Operand inRangeLow = context.ICompareLessUnsigned(offset, size);

                Operand addrHighBorrowed = context.IAdd(globalAddressHigh, borrow);

                Operand inRangeHigh = context.ICompareEqual(addrHighBorrowed, baseAddrHigh);

                Operand inRange = context.BitwiseAnd(inRangeLow, inRangeHigh);

                Operand lblSkip = Label();
                context.BranchIfFalse(lblSkip, inRange);

                Operand compare = null;
                Operand value = null;

                if (inArgumentsCount == 4)
                {
                    compare = Argument(2);
                    value = Argument(3);
                }
                else if (inArgumentsCount == 3)
                {
                    value = Argument(2);
                }

                SearchResult result = new(sbCbSlot, sbCbOffset, handle);

                int alignment = gpuAccessor.QueryHostStorageBufferOffsetAlignment();

                Operand baseAddressMasked = context.BitwiseAnd(baseAddrLow, Const(-alignment));
                Operand hostOffset = context.ISubtract(globalAddressLow, baseAddressMasked);

                if (!TryGenerateStorageOp(
                    resourceManager,
                    targetLanguage,
                    context,
                    operation.Inst,
                    operation.StorageKind,
                    hostOffset,
                    compare,
                    value,
                    result,
                    out Operand resultValue,
                    operation.GlobalCoherent))
                {
                    functionId = 0;
                    return false;
                }

                if (resultValue != null)
                {
                    context.Return(resultValue);
                }
                else
                {
                    context.Return();
                }

                context.MarkLabel(lblSkip);
            }

            bool returnsValue = operation.Dest != null;

            if (rawFallback >= 0)
            {
                Operand[] args = new Operand[inArgumentsCount];

                for (int index = 0; index < inArgumentsCount; index++)
                {
                    args[index] = Argument(index);
                }

                Operand rawResult = context.Call(rawFallback, returnsValue, args);

                if (returnsValue)
                {
                    context.Return(rawResult);
                }
                else
                {
                    context.Return();
                }
            }
            else if (returnsValue)
            {
                context.Return(Const(0));
            }
            else
            {
                context.Return();
            }

            string functionName = GetFunctionName(operation, isMultiTarget: true, targetCbs);

            Function function = new(
                ControlFlowGraph.Create(context.GetOperations()).Blocks,
                functionName,
                returnsValue,
                inArgumentsCount,
                0);

            functionId = gtsContext.AddFunction(operation, isMultiTarget: true, targetCbs, function);

            return true;
        }

        // nxnative: the memory pool table the host binds for raw global memory (dmsh_abi.h DMSH_GMEM_MAP_*): a storage buffer reserved under this sentinel constant buffer
        // slot, which no constant buffer of the game has (dmsh_build.py turns it into DMSH_KIND_GMEM_MAP). 1 << GmemMapLog2 entries of GmemMapEntryWords words each,
        // {start lo, start hi, end lo, end hi, delta lo, delta hi, reserved, span}, followed at GmemRadixWord by a 4-level (9+9+9+9) page-table radix directory
        public const int GmemMapCbSlot = 0xff;
        private const int GmemMapLog2 = 14;
        private const int GmemMapEntryWords = 8;

        // nxnative: the write log (dmsh_abi.h DMSH_GMEM_LOG_*), reserved under the same sentinel slot at offset 1: a bitmap of the table entries the stores and atomics wrote through. The host
        // cannot know where a store through a loaded pointer lands before the GPU runs it, and it only wants the pools. Read first: a bit is set once, so nearly every store of a shader
        // that writes a whole frame costs a load, not an atomic (Ocarina of Time's movie compute ran at 41 ms a frame on a hash set of pages, which also ran out of slots)
        private const int GmemLogCbOffset = 1;

        // nxnative: a global memory access whose address the search traced to no storage buffer, an address the shader loaded from memory (Donkey Kong Bananza: gsys's vertex
        // shader that resets the terrain's indirect draw records reads each record's address from a storage buffer). Ryujinx drops such an access (a load reads 0). Here it
        // goes to the address itself: a tagged hint for its 2 MiB chunk, else a branchless binary search, finds the host's pool holding it, the address moves by that pool's delta (its Metal GPU address minus its
        // guest address) and is accessed through a physical storage buffer pointer. An address in no pool is still dropped
        private static bool TryGenerateRawStorageOp(
            GtsContext gtsContext,
            ResourceManager resourceManager,
            IGpuAccessor gpuAccessor,
            Operation operation,
            out int functionId,
            int vectorCount = 1,
            bool hoistedHdr = false,
            bool fastInvBase = false)
        {
            functionId = 0;

            bool isSmall = IsSmallInt(operation.StorageKind);

            if (isSmall && operation.Inst.IsAtomic())
            {
                gpuAccessor.Log($"Global memory operation \"{operation.Inst}\" on a small integer traced to no storage buffer: not implemented.");
                return false;
            }

            if (!resourceManager.TryGetStorageBufferBinding(GmemMapCbSlot, 0, write: false, out int mapBinding))
            {
                return false;
            }

            bool writes = operation.Inst == Instruction.Store || operation.Inst.IsAtomic();
            int logBinding = 0;

            if (writes && !resourceManager.TryGetStorageBufferBinding(GmemMapCbSlot, GmemLogCbOffset, write: true, out logBinding))
            {
                return false;
            }

            resourceManager.Properties.UsesPhysicalPointers = true;

            int baseArgs = 2;

            if (operation.Inst == Instruction.AtomicCompareAndSwap)
            {
                baseArgs = 4;
            }
            else if (operation.Inst == Instruction.Store)
            {
                baseArgs = 2 + vectorCount;
            }
            else if (operation.Inst.IsAtomic())
            {
                baseArgs = 3;
            }

            int inArgumentsCount = baseArgs + (hoistedHdr ? UnifiedHdrWordCount : 0) + (fastInvBase ? 7 : 0);

            EmitterContext context = new();

            Operand addrLow = Argument(0);
            Operand addrHigh = Argument(1);
            Operand wordLow = isSmall ? context.BitwiseAnd(addrLow, Const(~3)) : addrLow;
            int accessBytes = isSmall ? 4 : RawAccessBytes(operation.StorageKind, vectorCount);

            Operand hostLow = Local();
            Operand hostHigh = Local();
            Operand selected = writes ? Local() : null;
            Operand lblSkip = writes ? Label() : null;
            Operand lblEmitOp = fastInvBase ? Label() : null;

            if (fastInvBase)
            {
                int ibOff = baseArgs + (hoistedHdr ? UnifiedHdrWordCount : 0);
                Operand pLoLo = Argument(ibOff + 0);
                Operand pLoHi = Argument(ibOff + 1);
                Operand pHiLo = Argument(ibOff + 2);
                Operand pHiHi = Argument(ibOff + 3);
                Operand pDeltaLo = Argument(ibOff + 4);
                Operand pDeltaHi = Argument(ibOff + 5);
                Operand pMapIdx = Argument(ibOff + 6);

                Operand geLo = EmitCmpGe64(context, wordLow, addrHigh, pLoLo, pLoHi);
                Operand inUpper = EmitAddrInUpperBound(context, wordLow, addrHigh, pHiLo, pHiHi, accessBytes);
                Operand fastOk = context.BitwiseAnd(geLo, inUpper);

                Operand lblFastMiss = Label();
                context.BranchIfFalse(lblFastMiss, fastOk);
                var (fHostLo, fHostHi) = EmitAdd64(context, wordLow, addrHigh, pDeltaLo, pDeltaHi);
                context.Copy(hostLow, fHostLo);
                context.Copy(hostHigh, fHostHi);
                if (writes)
                {
                    context.Copy(selected, pMapIdx);
                }
                context.Branch(lblEmitOp);
                context.MarkLabel(lblFastMiss);
            }

            UnifiedHdr hdr = hoistedHdr ? UnifiedHdrFromArgs(baseArgs) : LoadUnifiedHdr(context, mapBinding);
            var r = EmitUnifiedLookup(gtsContext, context, mapBinding, hdr, wordLow, addrHigh, accessBytes);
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

            if (lblEmitOp != null)
            {
                context.MarkLabel(lblEmitOp);
            }

            if (writes)
            {
                Operand word = context.ShiftRightU32(selected, Const(5));
                Operand bit = context.ShiftLeft(Const(1), context.BitwiseAnd(selected, Const(31)));
                Operand lblLogged = Label();

                context.BranchIfTrue(lblLogged, context.ICompareNotEqual(context.BitwiseAnd(context.Load(StorageKind.StorageBuffer, logBinding, Const(0), word), bit), Const(0)));
                context.AtomicOr(StorageKind.StorageBuffer, logBinding, Const(0), word, bit);
                context.MarkLabel(lblLogged);
            }

            Operand resultValue = null;

            if (operation.Inst == Instruction.Load && vectorCount > 1)
            {
                // All the words of a 64- or 128-bit load in one vector load (ReplaceGlobalMemoryWithStorage, GenerateRawVectorLoad): word 0 returned, the others left in gmem_vec.
                // On a miss hostLow/hostHigh points at the shared 16 KiB zero bank, so the vector load writes 0 to all words branchlessly.
                resultValue = context.Add(Instruction.Load, StorageKind.GlobalMemoryVector, Local(), hostLow, hostHigh, Const(vectorCount), Const(resourceManager.GetRawVectorMemory()));
            }
            else if (operation.Inst == Instruction.Load)
            {
                resultValue = context.Load(StorageKind.GlobalMemory, hostLow, hostHigh);

                if (isSmall)
                {
                    resultValue = EmitSmallIntExtract(context, operation.StorageKind, resultValue, addrLow);
                }
            }
            else if (operation.Inst == Instruction.Store)
            {
                Operand value = Argument(2);

                if (isSmall)
                {
                    int bitSize = operation.StorageKind is StorageKind.GlobalMemoryS8 or StorageKind.GlobalMemoryU8 ? 8 : 16;
                    Operand bitOffset = HelperFunctionManager.GetBitOffset(context, addrLow);

                    Operand lblLoopHead = Label();
                    context.MarkLabel(lblLoopHead);

                    Operand oldValue = context.Load(StorageKind.GlobalMemory, hostLow, hostHigh);
                    Operand newValue = context.BitfieldInsert(oldValue, value, bitOffset, Const(bitSize));
                    Operand casResult = context.AtomicCompareAndSwap(StorageKind.GlobalMemory, hostLow, hostHigh, oldValue, newValue);

                    context.BranchIfTrue(lblLoopHead, context.ICompareNotEqual(casResult, oldValue));
                }
                else if (vectorCount > 1)
                {
                    // All words of a 64- or 128-bit store in one pool-table lookup and write-log check: such a store is aligned to its size on the GPU,
                    // and every pool entry starts and ends on a 4 KiB boundary (nvn_mtl.m gmem_map), so all words stay in the same entry and hostLow + 4*k cannot wrap 32 bits.
                    for (int k = 0; k < vectorCount; k++)
                    {
                        Operand wLo = k == 0 ? hostLow : context.IAdd(hostLow, Const(k * 4));
                        context.Store(StorageKind.GlobalMemory, wLo, hostHigh, Argument(2 + k));
                    }
                }
                else
                {
                    context.Store(StorageKind.GlobalMemory, hostLow, hostHigh, value);
                }
            }
            else if (operation.Inst == Instruction.AtomicCompareAndSwap)
            {
                resultValue = context.AtomicCompareAndSwap(StorageKind.GlobalMemory, hostLow, hostHigh, Argument(2), Argument(3));
            }
            else
            {
                resultValue = context.Add(operation.Inst, StorageKind.GlobalMemory, Local(), hostLow, hostHigh, Argument(2));
            }

            if (resultValue != null)
            {
                context.Return(resultValue);
            }
            else
            {
                context.Return();
            }

            bool returnsValue = operation.Dest != null;

            if (writes)
            {
                context.MarkLabel(lblSkip);
                if (returnsValue)
                {
                    context.Return(Const(0));
                }
                else
                {
                    context.Return();
                }
            }

            string rawSuffix = (vectorCount > 1 ? $"RawV{vectorCount}" : "Raw") + (fastInvBase ? "F" : string.Empty) + (hoistedHdr ? "H" : string.Empty);
            Function function = new(
                ControlFlowGraph.Create(context.GetOperations()).Blocks,
                GetFunctionName(operation, isMultiTarget: true, []) + rawSuffix,
                returnsValue,
                inArgumentsCount,
                0);

            functionId = hoistedHdr
                ? gtsContext.AddRawHoistedFunction(operation.Inst, operation.StorageKind, vectorCount, fastInvBase, function)
                : gtsContext.AddFunction(operation, isMultiTarget: true, [], function);

            return true;
        }

        // nxnative: cold wide-VA (>1 TiB) fallback walking the 4-level (9+9+9+9) radix directory rooted at radixWordOff (UnifiedHdr.RadixOff):
        // int dmsh_raw_find(address low, address high, radixWordOff). Covers all 48-bit virtual addresses (0..256 TiB) at 4 KiB page granularity; returns entry index (>= 1) or 0 on a miss.
        private static int GetRawFindFunction(GtsContext gtsContext, int mapBinding)
        {
            if (gtsContext.RawFindFunction >= 0)
            {
                return gtsContext.RawFindFunction;
            }

            EmitterContext context = new();

            Operand addrLow = Argument(0);
            Operand addrHigh = Argument(1);
            Operand radixWordOff = Argument(2);

            Operand MapWord(Operand wordIndex)
            {
                return context.Load(StorageKind.StorageBuffer, mapBinding, Const(0), wordIndex);
            }

            Operand lblMiss = Label();
            Operand lblDone = Label();
            context.BranchIfFalse(lblMiss, context.ICompareLessUnsigned(addrHigh, Const(65536)));

            Operand v = Local();
            context.Copy(v, MapWord(context.IAdd(radixWordOff, context.ShiftRightU32(addrHigh, Const(7)))));
            // Bit 31 set (signed < 0) = leaf entry index; 0 = unmapped; positive = child table word offset
            context.BranchIfFalse(lblDone, context.ICompareGreater(v, Const(0)));

            Operand l1Idx = context.BitwiseAnd(
                context.BitwiseOr(context.ShiftLeft(addrHigh, Const(2)), context.ShiftRightU32(addrLow, Const(30))),
                Const(511));
            context.Copy(v, MapWord(context.IAdd(v, l1Idx)));
            context.BranchIfFalse(lblDone, context.ICompareGreater(v, Const(0)));

            Operand l2Idx = context.BitwiseAnd(context.ShiftRightU32(addrLow, Const(21)), Const(511));
            context.Copy(v, MapWord(context.IAdd(v, l2Idx)));
            context.BranchIfFalse(lblDone, context.ICompareGreater(v, Const(0)));

            Operand l3Idx = context.BitwiseAnd(context.ShiftRightU32(addrLow, Const(12)), Const(511));
            context.Copy(v, MapWord(context.IAdd(v, l3Idx)));

            context.MarkLabel(lblDone);
            Operand sel = context.BitwiseAnd(v, Const((1 << GmemMapLog2) - 1));
            context.BranchIfFalse(lblMiss, context.ICompareNotEqual(sel, Const(0)));

            Operand found = context.IMultiply(sel, Const(GmemMapEntryWords));
            Operand entryStartLow = MapWord(found);
            Operand entryStartHigh = MapWord(context.IAdd(found, Const(1)));
            Operand endLow = MapWord(context.IAdd(found, Const(2)));
            Operand endHigh = MapWord(context.IAdd(found, Const(3)));
            Operand atOrAboveStart = EmitCmpGe64(context, addrLow, addrHigh, entryStartLow, entryStartHigh);
            Operand belowEnd = EmitCmpLt64(context, addrLow, addrHigh, endLow, endHigh);
            context.Return(context.ConditionalSelect(context.BitwiseAnd(atOrAboveStart, belowEnd), sel, Const(0)));

            context.MarkLabel(lblMiss);
            context.Return(Const(0));

            Function function = new(ControlFlowGraph.Create(context.GetOperations()).Blocks, "dmsh_raw_find", true, 3, 0);

            return gtsContext.RawFindFunction = gtsContext.AddRawFindFunction(function);
        }

        // nxnative: same-base raw global load coalescing.
        // Many Ampere/NVN2 shaders read a whole struct through one 64-bit loaded pointer (base + k_i or base + (dynOff + k_i)).
        // Because every gmem_map entry starts and ends on a 4 KiB boundary (nvn_mtl.m), any <= 4 KiB window [start, start + maxNeed)
        // crosses at most one entry boundary. One inline dmsh_raw_base(startLo, startHi, maxNeed) at the dominating anchor resolves
        // entry 0 (h0, r0) from the register cache (0 memory loads on hit) and, only on the cold r0 < maxNeed straddle path, resolves
        // entry 1 (h1, split, r1) at the 4 KiB boundary. Every member load then runs a zero-call inline LoadRawOff helper (no gmem_map
        // buffer, no noinline call) that stays bit-exact across adjacent pools, overlapping pools, gaps, and 4 GiB-straddling pools.
        private const int RawCoalesceMaxWindow = 4096;

        private static bool SameOperand(Operand a, Operand b)
        {
            if (ReferenceEquals(a, b))
            {
                return true;
            }
            return a != null && b != null && a.Type == OperandType.Constant && b.Type == OperandType.Constant && a.Value == b.Value;
        }

        private readonly struct RawBaseKey : IEquatable<RawBaseKey>
        {
            public readonly int BaseLoId;
            public readonly int BaseHiId;
            public readonly int DynOffId;
            public readonly int DynMask;
            public readonly bool IsBindlessHandle;

            public RawBaseKey(int baseLoId, int baseHiId, int dynOffId, int dynMask = -1, bool isBindlessHandle = false)
            {
                BaseLoId = baseLoId;
                BaseHiId = baseHiId;
                DynOffId = dynOffId;
                DynMask = dynMask;
                IsBindlessHandle = isBindlessHandle;
            }

            public bool Equals(RawBaseKey other) =>
                IsBindlessHandle == other.IsBindlessHandle &&
                DynMask == other.DynMask &&
                BaseLoId == other.BaseLoId &&
                BaseHiId == other.BaseHiId &&
                DynOffId == other.DynOffId;
            public override bool Equals(object obj) => obj is RawBaseKey other && Equals(other);
            public override int GetHashCode() => HashCode.Combine(IsBindlessHandle, DynMask, BaseLoId, BaseHiId, DynOffId);
        }

        // nxnative: Ampere bindless constant-buffer loads (InstEmitAmpere.ABindlessConstant) emit fresh SSA
        // (handleLo << 4, ((handleHi << 4) | (handleLo >> 28)) & 0x1ffff) per instruction; canonicalize the key to
        // the unshifted (handleLo, handleHi) so repeated loads sharing a handle coalesce onto one dmsh_raw_base.
        // Requiring the 0x1ffff mask ensures we never alias a 49-bit bindless handle with an unmasked 64-bit shift.
        private static bool TryMatchBindlessHandleBase(Operand baseLo, Operand baseHi, out Operand handleLo, out Operand handleHi)
        {
            handleLo = null;
            handleHi = null;

            baseLo = PeelCopy(baseLo);
            baseHi = PeelCopy(baseHi);

            if (baseLo is not { Type: OperandType.LocalVariable, AsgOp: Operation { Inst: Instruction.ShiftLeft } shlLo } ||
                shlLo.GetSource(1) is not { Type: OperandType.Constant, Value: 4 })
            {
                return false;
            }

            Operand hLo = PeelCopy(shlLo.GetSource(0));

            if (baseHi is not { Type: OperandType.LocalVariable, AsgOp: Operation { Inst: Instruction.BitwiseAnd } andHi })
            {
                return false;
            }

            Operand hiInner;
            if (andHi.GetSource(1) is { Type: OperandType.Constant, Value: 0x1ffff })
            {
                hiInner = PeelCopy(andHi.GetSource(0));
            }
            else if (andHi.GetSource(0) is { Type: OperandType.Constant, Value: 0x1ffff })
            {
                hiInner = PeelCopy(andHi.GetSource(1));
            }
            else
            {
                return false;
            }

            static bool IsHandleLoShiftRight28(Operand op, Operand expectedHandleLo)
            {
                op = PeelCopy(op);
                if (op is not { Type: OperandType.LocalVariable, AsgOp: Operation { Inst: Instruction.ShiftRightU32 } shr } ||
                    shr.GetSource(1) is not { Type: OperandType.Constant, Value: 28 })
                {
                    return false;
                }

                Operand src = PeelCopy(shr.GetSource(0));
                return SameOperand(src, expectedHandleLo) ||
                    (src.Type == OperandType.ConstantBuffer && expectedHandleLo.Type == OperandType.ConstantBuffer && src.Value == expectedHandleLo.Value);
            }

            if (IsHandleLoShiftRight28(hiInner, hLo))
            {
                handleLo = hLo;
                handleHi = Const(0);
                return true;
            }

            if (hiInner is { Type: OperandType.LocalVariable, AsgOp: Operation { Inst: Instruction.BitwiseOr } orHi })
            {
                Operand a = PeelCopy(orHi.GetSource(0));
                Operand b = PeelCopy(orHi.GetSource(1));
                Operand other = null;

                if (IsHandleLoShiftRight28(a, hLo))
                {
                    other = b;
                }
                else if (IsHandleLoShiftRight28(b, hLo))
                {
                    other = a;
                }

                if (other is { Type: OperandType.LocalVariable, AsgOp: Operation { Inst: Instruction.ShiftLeft } shlHi } &&
                    shlHi.GetSource(1) is { Type: OperandType.Constant, Value: 4 })
                {
                    handleLo = hLo;
                    handleHi = PeelCopy(shlHi.GetSource(0));
                    return true;
                }
            }

            return false;
        }

        private static RawBaseKey MakeRawBaseKey(Operand baseLo, Operand baseHi, Operand dynOff, int dynMask, bool ampere, ExprValueNumberer vn)
        {
            if (ampere && TryMatchBindlessHandleBase(baseLo, baseHi, out Operand hLo, out Operand hHi))
            {
                return new RawBaseKey(vn.GetId(hLo), vn.GetId(hHi), vn.GetId(dynOff), dynMask, isBindlessHandle: true);
            }
            return new RawBaseKey(vn.GetId(baseLo), vn.GetId(baseHi), vn.GetId(dynOff), dynMask, isBindlessHandle: false);
        }

        private readonly struct RawLoadCandidate
        {
            public readonly Operation Op;
            public readonly BasicBlock Block;
            public readonly int BlockIndex;
            public readonly int Order;
            public readonly int AccessBytes;
            public readonly int Pattern;   // 0 = exact (lo,hi), 1 = base+k, 2 = base+((dyn&mask)+k), 3 = base+dyn (zero-off P2)
            public readonly Operand BaseLo;
            public readonly Operand BaseHi;
            public readonly Operand DynOff;
            public readonly int DynMask;
            public readonly int Offset;

            public RawLoadCandidate(
                Operation op,
                BasicBlock block,
                int blockIndex,
                int order,
                int accessBytes,
                int pattern,
                Operand baseLo,
                Operand baseHi,
                Operand dynOff,
                int dynMask,
                int offset)
            {
                Op = op;
                Block = block;
                BlockIndex = blockIndex;
                Order = order;
                AccessBytes = accessBytes;
                Pattern = pattern;
                BaseLo = baseLo;
                BaseHi = baseHi;
                DynOff = dynOff;
                DynMask = dynMask;
                Offset = offset;
            }
        }

        private static Operand PeelCopy(Operand op)
        {
            for (int d = 0; d < 8 && op is { Type: OperandType.LocalVariable, AsgOp: Operation { Inst: Instruction.Copy } cp }; d++)
            {
                op = cp.GetSource(0);
            }
            return op;
        }

        private static Operand PeelZeroAdd(Operand op)
        {
            for (int d = 0; d < 8; d++)
            {
                op = PeelCopy(op);
                if (op is { Type: OperandType.LocalVariable, AsgOp: Operation { Inst: Instruction.Add } add })
                {
                    if (add.GetSource(0) is { Type: OperandType.Constant, Value: 0 }) { op = add.GetSource(1); continue; }
                    if (add.GetSource(1) is { Type: OperandType.Constant, Value: 0 }) { op = add.GetSource(0); continue; }
                }
                break;
            }
            return op;
        }

        private static Operand PeelZeroCarry(Operand hi, Operand sumLo)
        {
            hi = PeelZeroAdd(hi);
            if (hi is { Type: OperandType.LocalVariable, AsgOp: Operation { Inst: Instruction.Add } add })
            {
                if (IsZeroCarryTerm(add.GetSource(1), sumLo))
                {
                    return PeelZeroAdd(add.GetSource(0));
                }
                if (IsZeroCarryTerm(add.GetSource(0), sumLo))
                {
                    return PeelZeroAdd(add.GetSource(1));
                }
            }
            return hi;
        }

        private static bool IsUnsignedLtCarry(Operand cond, Operand sumLo, Operand termA, Operand termB)
        {
            cond = PeelCopy(cond);
            if (cond is not { Type: OperandType.LocalVariable, AsgOp: Operation op })
            {
                return false;
            }

            if (op.Inst == Instruction.CompareLessU32)
            {
                Operand lhs = PeelCopy(op.GetSource(0));
                Operand rhs = PeelCopy(op.GetSource(1));
                if (lhs != sumLo)
                {
                    return false;
                }
                if (rhs == termA || rhs == termB)
                {
                    return true;
                }
                if (rhs.Type == OperandType.Constant &&
                    ((termA.Type == OperandType.Constant && rhs.Value == termA.Value) ||
                     (termB.Type == OperandType.Constant && rhs.Value == termB.Value)))
                {
                    return true;
                }
                return false;
            }

            // Ampere IADD3 carry: ((lo < a) + (lo < lo)) != 0
            if (op.Inst == Instruction.CompareNotEqual &&
                (op.GetSource(1) is { Type: OperandType.Constant, Value: 0 } || op.GetSource(0) is { Type: OperandType.Constant, Value: 0 }))
            {
                Operand sumOp = op.GetSource(1) is { Type: OperandType.Constant, Value: 0 } ? op.GetSource(0) : op.GetSource(1);
                sumOp = PeelCopy(sumOp);
                if (sumOp is { Type: OperandType.LocalVariable, AsgOp: Operation { Inst: Instruction.Add or Instruction.BitwiseOr } comb })
                {
                    Operand a = comb.GetSource(0);
                    Operand b = comb.GetSource(1);
                    return (IsCarryTerm(a, sumLo, termA, termB) && IsZeroCarryTerm(b, sumLo)) ||
                           (IsCarryTerm(b, sumLo, termA, termB) && IsZeroCarryTerm(a, sumLo));
                }
            }

            return false;
        }

        private static bool IsZeroCarryTerm(Operand op, Operand sumLo)
        {
            op = PeelCopy(op);
            if (op is { Type: OperandType.Constant, Value: 0 })
            {
                return true;
            }
            if (op is { Type: OperandType.LocalVariable, AsgOp: Operation o })
            {
                if (o.Inst == Instruction.ConditionalSelect &&
                    o.GetSource(1) is { Type: OperandType.Constant, Value: 1 } &&
                    o.GetSource(2) is { Type: OperandType.Constant, Value: 0 })
                {
                    op = PeelCopy(o.GetSource(0));
                    if (op is { Type: OperandType.LocalVariable, AsgOp: Operation cmp } &&
                        cmp.Inst == Instruction.CompareLessU32 &&
                        (PeelCopy(cmp.GetSource(0)) == PeelCopy(cmp.GetSource(1)) ||
                         PeelCopy(cmp.GetSource(1)) is { Type: OperandType.Constant, Value: 0 }))
                    {
                        return true;
                    }
                }
                else if (o.Inst == Instruction.CompareLessU32 &&
                         (PeelCopy(o.GetSource(0)) == PeelCopy(o.GetSource(1)) ||
                          PeelCopy(o.GetSource(1)) is { Type: OperandType.Constant, Value: 0 }))
                {
                    return true;
                }
            }
            return false;
        }

        private static bool IsCarryTerm(Operand carryOp, Operand sumLo, Operand termA, Operand termB)
        {
            carryOp = PeelCopy(carryOp);
            if (carryOp is not { Type: OperandType.LocalVariable, AsgOp: Operation op })
            {
                return false;
            }
            if (op.Inst == Instruction.ConditionalSelect &&
                op.GetSource(1) is { Type: OperandType.Constant, Value: 1 } &&
                op.GetSource(2) is { Type: OperandType.Constant, Value: 0 })
            {
                return IsUnsignedLtCarry(op.GetSource(0), sumLo, termA, termB);
            }
            if (op.Inst == Instruction.BitwiseAnd &&
                (op.GetSource(1) is { Type: OperandType.Constant, Value: 1 } || op.GetSource(0) is { Type: OperandType.Constant, Value: 1 }))
            {
                Operand inner = op.GetSource(1) is { Type: OperandType.Constant, Value: 1 } ? op.GetSource(0) : op.GetSource(1);
                return IsUnsignedLtCarry(inner, sumLo, termA, termB);
            }
            return IsUnsignedLtCarry(carryOp, sumLo, termA, termB);
        }

        private static bool TryMatchHiCarry(Operand hi, Operand sumLo, Operand termA, Operand termB, out Operand baseHi)
        {
            hi = PeelZeroAdd(hi);
            if (IsCarryTerm(hi, sumLo, termA, termB))
            {
                baseHi = Const(0);
                return true;
            }
            if (hi is { Type: OperandType.LocalVariable, AsgOp: Operation { Inst: Instruction.Add } add })
            {
                Operand s0 = add.GetSource(0);
                Operand s1 = add.GetSource(1);
                if (IsCarryTerm(s1, sumLo, termA, termB))
                {
                    baseHi = PeelZeroAdd(s0);
                    return true;
                }
                if (IsCarryTerm(s0, sumLo, termA, termB))
                {
                    baseHi = PeelZeroAdd(s1);
                    return true;
                }
            }
            baseHi = null;
            return false;
        }

        private static uint KnownAlign(Operand op)
        {
            op = PeelZeroAdd(op);
            if (op is not { Type: OperandType.LocalVariable, AsgOp: Operation asg })
            {
                return 0;
            }
            if (asg.Inst == Instruction.ShiftLeft && asg.GetSource(1) is { Type: OperandType.Constant } sh && sh.Value > 0 && sh.Value < 31)
            {
                return 1u << sh.Value;
            }
            if (asg.Inst is Instruction.Multiply or Instruction.BitwiseAnd)
            {
                Operand c = asg.GetSource(1).Type == OperandType.Constant ? asg.GetSource(1)
                          : asg.GetSource(0).Type == OperandType.Constant ? asg.GetSource(0)
                          : null;
                if (c != null && c.Value != 0)
                {
                    uint v = (uint)c.Value;
                    return v & (0u - v);
                }
            }
            return 0;
        }

        private static bool DynOffCannotWrap(Operand dynOff, int minOff, int maxOff)
        {
            if (minOff < 0 || maxOff < minOff)
            {
                return false;
            }
            uint align = KnownAlign(dynOff);
            // If low log2(align) bits of dynOff are zero and 0 <= minOff <= maxOff < align, then
            // (dynOff + minOff) + (k - minOff) = dynOff | k can never carry out of bit log2(align)-1.
            return align > 0 && (uint)maxOff < align;
        }

        private static bool IsAlignMask(int mask)
        {
            if (mask >= -1)
            {
                return false;
            }
            uint lowBits = (uint)(~mask);
            return (lowBits & (lowBits + 1u)) == 0;
        }

        // Extract (dynBase & dynMask) + k from:
        //   dyn + k
        //   (dyn + k1) & alignMask         (exact mod 2^32 when (k1 & ~alignMask) == 0)
        //   ((dyn + k1) & alignMask) + k2  (e.g. ALdcBindless word 1: ((Rb + off) & -4) + 4)
        //   (dyn & alignMask) + k2
        //   dyn & alignMask                (when requireConst == false)
        // Canonicalizes dynMask to -1 when KnownAlign(dynBase) already guarantees the masked bits are zero.
        private static bool TryExtractDynOffset(Operand op, bool requireConst, out Operand dynBase, out int dynMask, out int k)
        {
            Operand cur = PeelCopy(op);
            int totalK = 0;
            int mask = -1;

            if (TryExtractAddConst(cur, out Operand outerInner, out int k2))
            {
                totalK = k2;
                cur = outerInner;
            }

            if (cur is { Type: OperandType.LocalVariable, AsgOp: Operation { Inst: Instruction.BitwiseAnd } andOp })
            {
                Operand s0 = andOp.GetSource(0);
                Operand s1 = andOp.GetSource(1);
                Operand c = s1.Type == OperandType.Constant ? s1
                          : s0.Type == OperandType.Constant ? s0
                          : null;
                Operand x = c == s1 ? s0 : s1;
                if (c != null && x.Type == OperandType.LocalVariable && IsAlignMask(c.Value))
                {
                    int alignMask = c.Value;
                    int lowBits = ~alignMask;
                    Operand inner = PeelCopy(x);
                    if (TryExtractAddConst(inner, out Operand innerBase, out int k1) &&
                        (k1 & lowBits) == 0 &&
                        totalK + k1 <= RawCoalesceMaxWindow)
                    {
                        totalK += k1;
                        mask = alignMask;
                        cur = innerBase;
                    }
                    else
                    {
                        mask = alignMask;
                        cur = inner;
                    }
                }
            }

            if (requireConst && totalK == 0)
            {
                dynBase = null;
                dynMask = -1;
                k = 0;
                return false;
            }

            if (mask != -1)
            {
                uint needAlign = (uint)(~mask) + 1u;
                if (KnownAlign(cur) >= needAlign)
                {
                    mask = -1;
                }
            }

            dynBase = cur;
            dynMask = mask;
            k = totalK;
            return true;
        }

        private static bool TryExtractAddConst(Operand op, out Operand baseOp, out int k)
        {
            op = PeelCopy(op);
            if (op is { Type: OperandType.LocalVariable, AsgOp: Operation { Inst: Instruction.Add } add })
            {
                Operand s0 = add.GetSource(0);
                Operand s1 = add.GetSource(1);
                if (s1.Type == OperandType.Constant && s0.Type == OperandType.LocalVariable && s1.Value >= 0 && s1.Value <= RawCoalesceMaxWindow)
                {
                    baseOp = PeelCopy(s0);
                    k = s1.Value;
                    return true;
                }
                if (s0.Type == OperandType.Constant && s1.Type == OperandType.LocalVariable && s0.Value >= 0 && s0.Value <= RawCoalesceMaxWindow)
                {
                    baseOp = PeelCopy(s1);
                    k = s0.Value;
                    return true;
                }
            }
            baseOp = null;
            k = 0;
            return false;
        }

        private static bool IsPureRawLoad(GtsContext gtsContext, BasicBlock block, Operation operation)
        {
            Operand globalAddressHigh = operation.GetSource(1);

            if (FindUniqueBaseAddressCb(gtsContext, block, operation.GetSource(0), needsOffset: true, globalAddressHigh).Found)
            {
                return false;
            }

            Queue<PhiNode> phis = new();
            HashSet<PhiNode> visited = [];
            Operand globalAddress = operation.GetSource(0);

            if (globalAddress.AsgOp is Operation addOp && addOp.Inst == Instruction.Add)
            {
                Operand src1 = addOp.GetSource(0);
                Operand src2 = addOp.GetSource(1);

                if (src1.Type == OperandType.Constant && src2.Type == OperandType.LocalVariable)
                {
                    globalAddress = src2;
                }
                else if (src1.Type == OperandType.LocalVariable && src2.Type == OperandType.Constant)
                {
                    globalAddress = src1;
                }
            }

            if (globalAddress.AsgOp is PhiNode phi && visited.Add(phi))
            {
                phis.Enqueue(phi);
            }
            else if (FindUniqueBaseAddressCb(gtsContext, block, operation.GetSource(0), needsOffset: false, globalAddressHigh).Found)
            {
                return false;
            }

            while (phis.TryDequeue(out phi))
            {
                for (int srcIndex = 0; srcIndex < phi.SourcesCount; srcIndex++)
                {
                    BasicBlock phiBlock = phi.GetBlock(srcIndex);
                    Operand phiSource = phi.GetSource(srcIndex);

                    if (FindUniqueBaseAddressCb(gtsContext, phiBlock, phiSource, needsOffset: false).Found)
                    {
                        return false;
                    }
                    else if (phiSource.AsgOp is PhiNode phi2 && visited.Add(phi2))
                    {
                        phis.Enqueue(phi2);
                    }
                }
            }

            return true;
        }

        private static bool Dominates(BasicBlock a, BasicBlock b, bool hasDom)
        {
            if (a == b)
            {
                return true;
            }
            if (!hasDom)
            {
                return false;
            }
            for (BasicBlock cur = b; cur != null; cur = cur.ImmediateDominator == cur ? null : cur.ImmediateDominator)
            {
                if (cur == a)
                {
                    return true;
                }
            }
            return false;
        }

        private static BasicBlock LowestCommonDominator(BasicBlock a, BasicBlock b)
        {
            if (a == null || b == null)
            {
                return null;
            }
            if (a == b)
            {
                return a;
            }
            HashSet<BasicBlock> ancestors = [];
            for (BasicBlock cur = a; cur != null; cur = cur.ImmediateDominator == cur ? null : cur.ImmediateDominator)
            {
                ancestors.Add(cur);
            }
            for (BasicBlock cur = b; cur != null; cur = cur.ImmediateDominator == cur ? null : cur.ImmediateDominator)
            {
                if (ancestors.Contains(cur))
                {
                    return cur;
                }
            }
            return null;
        }

        private static bool OperandDominates(Operand op, BasicBlock target, Dictionary<Operand, BasicBlock> defBlock, bool hasDom)
        {
            if (op == null || op.Type != OperandType.LocalVariable)
            {
                return true;
            }
            return defBlock.TryGetValue(op, out BasicBlock db) && Dominates(db, target, hasDom);
        }

        private static void ExtractCandidateBase(
            RawBaseKey key,
            RawLoadCandidate anchor,
            ExprValueNumberer vn,
            out Operand baseLo,
            out Operand baseHi,
            out Operand dynOff,
            out int dynMask)
        {
            if (anchor.Pattern == 3)
            {
                if (key.DynOffId < 0)
                {
                    baseLo = PeelCopy(anchor.Op.GetSource(0));
                    baseHi = PeelZeroCarry(anchor.Op.GetSource(1), baseLo);
                    dynOff = null;
                    dynMask = -1;
                }
                else
                {
                    TryExtractDynOffset(anchor.DynOff, requireConst: false, out Operand dB, out int mB, out _);
                    if (vn.GetId(dB) == key.DynOffId && mB == key.DynMask)
                    {
                        baseLo = anchor.BaseLo;
                        baseHi = anchor.BaseHi;
                        dynOff = dB;
                        dynMask = mB;
                    }
                    else
                    {
                        TryExtractDynOffset(anchor.BaseLo, requireConst: false, out Operand dA, out int mA, out _);
                        baseLo = anchor.DynOff;
                        baseHi = anchor.BaseHi;
                        dynOff = dA;
                        dynMask = mA;
                    }
                }
            }
            else
            {
                baseLo = anchor.BaseLo;
                baseHi = anchor.BaseHi;
                dynOff = anchor.DynOff;
                dynMask = anchor.DynMask;
            }
        }

        private static bool TryResolveHoistBase(
            RawBaseKey key,
            RawLoadCandidate seed,
            BasicBlock lca,
            Dictionary<Operand, BasicBlock> defBlock,
            bool hasDom,
            ExprValueNumberer vn,
            out Operand baseLo,
            out Operand baseHi,
            out Operand dynOff,
            out int dynMask,
            out bool reconstructBindless)
        {
            ExtractCandidateBase(key, seed, vn, out Operand candLo, out Operand candHi, out dynOff, out dynMask);
            if (!OperandDominates(dynOff, lca, defBlock, hasDom))
            {
                baseLo = null;
                baseHi = null;
                reconstructBindless = false;
                return false;
            }
            if (OperandDominates(candLo, lca, defBlock, hasDom) &&
                OperandDominates(candHi, lca, defBlock, hasDom))
            {
                baseLo = candLo;
                baseHi = candHi;
                reconstructBindless = false;
                return true;
            }
            if (key.IsBindlessHandle &&
                TryMatchBindlessHandleBase(candLo, candHi, out Operand hLo, out Operand hHi) &&
                OperandDominates(hLo, lca, defBlock, hasDom) &&
                OperandDominates(hHi, lca, defBlock, hasDom))
            {
                baseLo = hLo;
                baseHi = hHi;
                reconstructBindless = true;
                return true;
            }
            baseLo = null;
            baseHi = null;
            reconstructBindless = false;
            return false;
        }

        private static int RawAccessBytes(StorageKind kind, int vectorCount)
        {
            if (vectorCount > 1)
            {
                return vectorCount * 4;
            }
            return kind switch
            {
                StorageKind.GlobalMemoryS8 or StorageKind.GlobalMemoryU8 => 1,
                StorageKind.GlobalMemoryS16 or StorageKind.GlobalMemoryU16 => 2,
                _ => 4,
            };
        }

        private static void BuildRawCoalesceGroups(GtsContext gtsContext, BasicBlock[] blocks)
        {
            if (blocks.Length == 0)
            {
                return;
            }

            bool hasDom = blocks[0].ImmediateDominator != null;
            Dictionary<Operand, BasicBlock> defBlock = [];
            bool shaderHasMemWrite = false;
            foreach (BasicBlock block in blocks)
            {
                for (LinkedListNode<INode> node = block.Operations.First; node != null; node = node.Next)
                {
                    if (node.Value is Operation defOp)
                    {
                        if (defOp.Dest != null)
                        {
                            defBlock[defOp.Dest] = block;
                        }
                        if ((IsGlobalMemory(defOp.StorageKind) && defOp.Inst != Instruction.Load) ||
                            (defOp.StorageKind == StorageKind.StorageBuffer && defOp.Inst != Instruction.Load) ||
                            defOp.Inst == Instruction.Call)
                        {
                            shaderHasMemWrite = true;
                        }
                    }
                    else if (node.Value is PhiNode phi && phi.Dest != null)
                    {
                        defBlock[phi.Dest] = block;
                    }
                }
            }

            ExprValueNumberer vn = new(gtsContext, defBlock, shaderHasMemWrite);
            List<RawLoadCandidate> candidates = [];
            HashSet<RawBaseKey> explicitP1 = [];
            HashSet<RawBaseKey> explicitP2 = [];

            for (int bi = 0; bi < blocks.Length; bi++)
            {
                BasicBlock block = blocks[bi];
                HashSet<int> vecHeads = [];
                int order = 0;

                for (LinkedListNode<INode> node = block.Operations.First; node != null; node = node.Next, order++)
                {
                    if (node.Value is not Operation op || op.Inst != Instruction.Load || !IsGlobalMemory(op.StorageKind))
                    {
                        continue;
                    }

                    // Skip follower words of a raw vector load whose word 0 is in this block (consumed by ReplaceRawVectorFollowers).
                    if (op.StorageKind == StorageKind.GlobalMemory && op.GlobalVectorCount > 1)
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

                    if (!IsPureRawLoad(gtsContext, block, op))
                    {
                        continue;
                    }

                    int vecCount = (op.StorageKind == StorageKind.GlobalMemory && op.GlobalVectorCount > 1 && op.GlobalVectorWord == 0)
                        ? op.GlobalVectorCount
                        : 1;
                    int accessBytes = RawAccessBytes(op.StorageKind, vecCount);

                    Operand lo = PeelCopy(op.GetSource(0));
                    Operand hi = PeelZeroCarry(op.GetSource(1), lo);

                    // Pattern 1: lo = baseLo + k, hi = baseHi + carry(lo < baseLo)
                    if (TryExtractAddConst(lo, out Operand p1BaseLo, out int p1K) &&
                        TryMatchHiCarry(hi, lo, p1BaseLo, Const(p1K), out Operand p1BaseHi))
                    {
                        explicitP1.Add(MakeRawBaseKey(p1BaseLo, p1BaseHi, null, -1, gtsContext.Ampere, vn));
                        candidates.Add(new RawLoadCandidate(op, block, bi, order, accessBytes, 1, p1BaseLo, p1BaseHi, null, -1, p1K));
                        continue;
                    }

                    // Pattern 2: lo = baseLo + ((dynOff & dynMask) + k), hi = baseHi + carry(lo < baseLo)
                    if (lo is { Type: OperandType.LocalVariable, AsgOp: Operation { Inst: Instruction.Add } loAdd })
                    {
                        Operand a = PeelCopy(loAdd.GetSource(0));
                        Operand b = PeelCopy(loAdd.GetSource(1));
                        if (TryMatchHiCarry(hi, lo, a, b, out Operand p2BaseHi))
                        {
                            if (TryExtractDynOffset(b, requireConst: true, out Operand dynB, out int maskB, out int kB))
                            {
                                explicitP2.Add(MakeRawBaseKey(a, p2BaseHi, dynB, maskB, gtsContext.Ampere, vn));
                                candidates.Add(new RawLoadCandidate(op, block, bi, order, accessBytes, 2, a, p2BaseHi, dynB, maskB, kB));
                                continue;
                            }
                            if (TryExtractDynOffset(a, requireConst: true, out Operand dynA, out int maskA, out int kA))
                            {
                                explicitP2.Add(MakeRawBaseKey(b, p2BaseHi, dynA, maskA, gtsContext.Ampere, vn));
                                candidates.Add(new RawLoadCandidate(op, block, bi, order, accessBytes, 2, b, p2BaseHi, dynA, maskA, kA));
                                continue;
                            }
                            // Pattern 3: lo = a + b with carry (candidate zero-offset match for Pattern 2 (a, hi, b) or (b, hi, a), else Pattern 0)
                            candidates.Add(new RawLoadCandidate(op, block, bi, order, accessBytes, 3, a, p2BaseHi, b, -1, 0));
                            continue;
                        }
                    }

                    // Pattern 0: exact (lo, hi) + 0
                    candidates.Add(new RawLoadCandidate(op, block, bi, order, accessBytes, 0, lo, hi, null, -1, 0));
                }
            }

            if (candidates.Count < 2)
            {
                OptimizeLoopRawHoisting(gtsContext, blocks, defBlock, hasDom, vn, shaderHasMemWrite);
                return;
            }

            Dictionary<RawBaseKey, List<RawLoadCandidate>> byKey = [];

            foreach (RawLoadCandidate c in candidates)
            {
                RawBaseKey key;
                if (c.Pattern == 1 || c.Pattern == 2)
                {
                    key = MakeRawBaseKey(c.BaseLo, c.BaseHi, c.DynOff, c.DynMask, gtsContext.Ampere, vn);
                }
                else if (c.Pattern == 3)
                {
                    TryExtractDynOffset(c.DynOff, requireConst: false, out Operand dB, out int mB, out _);
                    TryExtractDynOffset(c.BaseLo, requireConst: false, out Operand dA, out int mA, out _);
                    RawBaseKey kAB = MakeRawBaseKey(c.BaseLo, c.BaseHi, dB, mB, gtsContext.Ampere, vn);
                    RawBaseKey kBA = MakeRawBaseKey(c.DynOff, c.BaseHi, dA, mA, gtsContext.Ampere, vn);
                    if (explicitP2.Contains(kAB))
                    {
                        key = kAB;
                    }
                    else if (explicitP2.Contains(kBA))
                    {
                        key = kBA;
                    }
                    else
                    {
                        Operand p0Lo = PeelCopy(c.Op.GetSource(0));
                        key = MakeRawBaseKey(p0Lo, PeelZeroCarry(c.Op.GetSource(1), p0Lo), null, -1, gtsContext.Ampere, vn);
                    }
                }
                else
                {
                    key = MakeRawBaseKey(c.BaseLo, c.BaseHi, null, -1, gtsContext.Ampere, vn);
                }

                if (!byKey.TryGetValue(key, out List<RawLoadCandidate> list))
                {
                    list = [];
                    byKey[key] = list;
                }
                list.Add(c);
            }

            foreach ((RawBaseKey key, List<RawLoadCandidate> list) in byKey)
            {
                // For bindless-CB handle groups, dmsh_raw_base + 2 LoadRawOff helpers costs more instructions/registers
                // than 2 plain scalar lookups (e.g. standalone dynamic LDC.64 pairs); require >= 3 members to coalesce.
                int minGroupSize = key.IsBindlessHandle ? 3 : 2;
                if (list.Count < minGroupSize)
                {
                    continue;
                }

                // Pass 1: dominance-anchored groups (zero speculation); candidates are already in (BlockIndex, Order) order.
                bool[] used = new bool[list.Count];
                List<int> memberIndices = [];
                for (int i = 0; i < list.Count; i++)
                {
                    if (used[i])
                    {
                        continue;
                    }

                    RawLoadCandidate anchor = list[i];
                    memberIndices.Clear();
                    memberIndices.Add(i);
                    int minOff = anchor.Offset;
                    int maxOff = anchor.Offset;
                    int maxEnd = anchor.Offset + anchor.AccessBytes;

                    for (int j = i + 1; j < list.Count; j++)
                    {
                        if (used[j])
                        {
                            continue;
                        }

                        RawLoadCandidate cand = list[j];
                        if (!Dominates(anchor.Block, cand.Block, hasDom))
                        {
                            continue;
                        }

                        int newMin = Math.Min(minOff, cand.Offset);
                        int newMaxEnd = Math.Max(maxEnd, cand.Offset + cand.AccessBytes);
                        if (newMaxEnd - newMin > RawCoalesceMaxWindow)
                        {
                            continue;
                        }

                        minOff = newMin;
                        maxOff = Math.Max(maxOff, cand.Offset);
                        maxEnd = newMaxEnd;
                        memberIndices.Add(j);
                    }

                    if (memberIndices.Count < minGroupSize)
                    {
                        continue;
                    }

                    ExtractCandidateBase(key, anchor, vn, out Operand groupBaseLo, out Operand groupBaseHi, out Operand groupDynOff, out int groupDynMask);

                    RawCoalesceGroup group = new(groupBaseLo, groupBaseHi, groupDynOff, groupDynMask, minOff, maxOff, maxEnd, anchor.Op, anchor.Block)
                    {
                        MemberCount = memberIndices.Count
                    };
                    foreach (int idx in memberIndices)
                    {
                        used[idx] = true;
                        RawLoadCandidate m = list[idx];
                        gtsContext.RawCoalesced[m.Op] = new RawCoalesceMember(group, m.Offset);
                    }
                }

                // Pass 2: lowest-common-dominator (LCA) hoisting for sibling guarded blocks (e.g. sequential bounds-checked
                // loads `if (cb_size >= k + 4) load(base + k)`). Requires >= 3 distinct blocks so 2-arm if/else pairs
                // do not speculatively hoist, and verifies every required operand dominates the LCA block.
                if (!hasDom)
                {
                    continue;
                }

                HashSet<BasicBlock> distinctBlocks = [];
                for (int i = 0; i < list.Count; i++)
                {
                    if (used[i])
                    {
                        continue;
                    }

                    RawLoadCandidate seed = list[i];
                    BasicBlock curLca = seed.Block;
                    if (!TryResolveHoistBase(key, seed, curLca, defBlock, hasDom, vn,
                            out Operand baseLo, out Operand baseHi, out Operand dynOff, out int dynMask, out bool reconstructBindless))
                    {
                        continue;
                    }

                    memberIndices.Clear();
                    memberIndices.Add(i);
                    distinctBlocks.Clear();
                    distinctBlocks.Add(seed.Block);
                    int minOff = seed.Offset;
                    int maxOff = seed.Offset;
                    int maxEnd = seed.Offset + seed.AccessBytes;

                    for (int j = i + 1; j < list.Count; j++)
                    {
                        if (used[j])
                        {
                            continue;
                        }

                        RawLoadCandidate cand = list[j];
                        int newMin = Math.Min(minOff, cand.Offset);
                        int newMaxEnd = Math.Max(maxEnd, cand.Offset + cand.AccessBytes);
                        if (newMaxEnd - newMin > RawCoalesceMaxWindow)
                        {
                            continue;
                        }

                        BasicBlock nextLca = LowestCommonDominator(curLca, cand.Block);
                        if (nextLca == null ||
                            !TryResolveHoistBase(key, seed, nextLca, defBlock, hasDom, vn,
                                out Operand nextLo, out Operand nextHi, out Operand nextDyn, out int nextMask, out bool nextReconstruct))
                        {
                            continue;
                        }

                        curLca = nextLca;
                        baseLo = nextLo;
                        baseHi = nextHi;
                        dynOff = nextDyn;
                        dynMask = nextMask;
                        reconstructBindless = nextReconstruct;
                        minOff = newMin;
                        maxOff = Math.Max(maxOff, cand.Offset);
                        maxEnd = newMaxEnd;
                        memberIndices.Add(j);
                        distinctBlocks.Add(cand.Block);
                    }

                    if (memberIndices.Count < minGroupSize || distinctBlocks.Count < 3 || curLca == seed.Block)
                    {
                        continue;
                    }

                    RawCoalesceGroup group = new(baseLo, baseHi, dynOff, dynMask, minOff, maxOff, maxEnd, seed.Op, seed.Block, curLca, reconstructBindless)
                    {
                        MemberCount = memberIndices.Count
                    };
                    foreach (int idx in memberIndices)
                    {
                        used[idx] = true;
                        RawLoadCandidate m = list[idx];
                        gtsContext.RawCoalesced[m.Op] = new RawCoalesceMember(group, m.Offset);
                    }
                }
            }

            OptimizeLoopRawHoisting(gtsContext, blocks, defBlock, hasDom, vn, shaderHasMemWrite);
        }

        // Resolve (startLo, startHi, maxNeed) once for a <= 4 KiB window of coalesced raw loads into 5 registers (b0Lo, b0Hi, b1Lo, b1Hi, split).
        // Takes the LCD-hoisted UnifiedHdr (args 3..12) and optional pre-resolved loop-invariant base (args 13..18).
        private static int GetRawBaseFunction(GtsContext gtsContext, ResourceManager resourceManager, int mapBinding, bool fastInvBase = false)
        {
            if (fastInvBase)
            {
                if (gtsContext.RawBaseFastFunction >= 0)
                {
                    return gtsContext.RawBaseFastFunction;
                }
            }
            else if (gtsContext.RawBaseFunction >= 0)
            {
                return gtsContext.RawBaseFunction;
            }

            EmitterContext context = new();
            Operand startLo = Argument(0);
            Operand startHi = Argument(1);
            Operand maxNeed = Argument(2);
            UnifiedHdr hdr = UnifiedHdrFromArgs(3);

            int[] baseMem = resourceManager.GetRawBaseMemory();

            if (fastInvBase)
            {
                int ibOff = 3 + UnifiedHdrWordCount;
                Operand pLoLo = Argument(ibOff + 0);
                Operand pLoHi = Argument(ibOff + 1);
                Operand pHiLo = Argument(ibOff + 2);
                Operand pHiHi = Argument(ibOff + 3);
                Operand pDeltaLo = Argument(ibOff + 4);
                Operand pDeltaHi = Argument(ibOff + 5);

                Operand hasNeedF = context.ICompareNotEqual(maxNeed, Const(0));
                Operand geLo = EmitCmpGe64(context, startLo, startHi, pLoLo, pLoHi);
                Operand ltHi = EmitCmpLt64(context, startLo, startHi, pHiLo, pHiHi);
                var (fRemLo, fRemHi) = EmitSub64(context, pHiLo, pHiHi, startLo, startHi, out _);
                Operand fRemGeNeed = context.BitwiseOr(
                    context.ICompareNotEqual(fRemHi, Const(0)),
                    context.ICompareGreaterOrEqualUnsigned(fRemLo, maxNeed));
                Operand fastOk = context.BitwiseAnd(context.BitwiseAnd(hasNeedF, context.BitwiseAnd(geLo, ltHi)), fRemGeNeed);

                Operand lblFastMiss = Label();
                context.BranchIfFalse(lblFastMiss, fastOk);
                var (fb0Lo, fb0Hi) = EmitAdd64(context, startLo, startHi, pDeltaLo, pDeltaHi);
                EmitSingleSpanRawBaseHit(context, baseMem, fb0Lo, fb0Hi);
                context.MarkLabel(lblFastMiss);
            }

            var r0 = EmitUnifiedLookup(gtsContext, context, mapBinding, hdr, startLo, startHi, 1);
            Operand hasNeed = context.ICompareNotEqual(maxNeed, Const(0));
            Operand ok0 = context.BitwiseAnd(r0.Ok, hasNeed);
            Operand b0Lo = context.ConditionalSelect(ok0, r0.HostLo, r0.ZbLo);
            Operand b0Hi = context.ConditionalSelect(ok0, r0.HostHi, r0.ZbHi);

            Operand rem0 = EmitClampedRem32(context, r0.HiLo, r0.HiHi, startLo, startHi);
            Operand pageSplit = context.ISubtract(Const(4096), context.BitwiseAnd(startLo, Const(4095)));
            Operand sp = context.ConditionalSelect(ok0, rem0, pageSplit);
            Operand needS1 = context.BitwiseAnd(hasNeed, context.ICompareLessUnsigned(sp, maxNeed));

            Operand lblStraddle = Label();
            context.BranchIfTrue(lblStraddle, needS1);

            EmitSingleSpanRawBaseHit(context, baseMem, b0Lo, b0Hi);

            context.MarkLabel(lblStraddle);
            var (p1Lo, p1Hi) = EmitAdd64(context, startLo, startHi, sp);
            var r1 = EmitUnifiedLookup(gtsContext, context, mapBinding, hdr, p1Lo, p1Hi, 1);
            // r1.Host = p1 + delta1 = start + sp + delta1 -> base1 = r1.Host - sp = start + delta1
            var (h1Lo, h1Hi) = EmitSub64(context, r1.HostLo, r1.HostHi, sp, null, out _);
            Operand b1Lo = context.ConditionalSelect(r1.Ok, h1Lo, r0.ZbLo);
            Operand b1Hi = context.ConditionalSelect(r1.Ok, h1Hi, r0.ZbHi);
            // Collapse split to 4096 when b0 == b1 so split < 4096 guarantees h0 != h1.
            Operand sameBase = context.BitwiseAnd(
                context.ICompareEqual(b0Lo, b1Lo),
                context.ICompareEqual(b0Hi, b1Hi));
            Operand spOut = context.ConditionalSelect(sameBase, Const(4096), sp);

            StoreRawBaseMem(context, baseMem, b0Lo, b0Hi, b1Lo, b1Hi, spOut, null);
            context.Return(spOut);

            Function function = new(
                ControlFlowGraph.Create(context.GetOperations()).Blocks,
                fastInvBase ? "dmsh_raw_base_fast" : "dmsh_raw_base",
                true,
                3 + UnifiedHdrWordCount + (fastInvBase ? 6 : 0),
                0);
            int fnId = gtsContext.AddRawHelperFunction(function);
            if (fastInvBase)
            {
                gtsContext.RawBaseFastFunction = fnId;
            }
            else
            {
                gtsContext.RawBaseFunction = fnId;
            }
            return fnId;
        }

        private static string RawKindSuffix(StorageKind kind, int vectorCount)
        {
            if (vectorCount > 1)
            {
                return $"_v{vectorCount}";
            }
            return kind switch
            {
                StorageKind.GlobalMemoryS8 => "_s8",
                StorageKind.GlobalMemoryU8 => "_u8",
                StorageKind.GlobalMemoryS16 => "_s16",
                StorageKind.GlobalMemoryU16 => "_u16",
                _ => string.Empty,
            };
        }

        private static Operand EmitSmallIntExtract(EmitterContext context, StorageKind kind, Operand wordVal, Operand byteAddrLo)
        {
            Operand bitOffset = HelperFunctionManager.GetBitOffset(context, byteAddrLo);
            return kind switch
            {
                StorageKind.GlobalMemoryS8 => context.BitfieldExtractS32(context.ShiftRightS32(wordVal, bitOffset), Const(0), Const(8)),
                StorageKind.GlobalMemoryS16 => context.BitfieldExtractS32(context.ShiftRightS32(wordVal, bitOffset), Const(0), Const(16)),
                StorageKind.GlobalMemoryU8 => context.BitwiseAnd(context.ShiftRightU32(wordVal, bitOffset), Const(byte.MaxValue)),
                _ => context.BitwiseAnd(context.ShiftRightU32(wordVal, bitOffset), Const(ushort.MaxValue)),
            };
        }

        // Zero-call inline load helper for coalesced raw loads using 5-reg zero-bank addressing (h0Lo, h0Hi, h1Lo, h1Hi, split).
        // Takes no gmem_map binding and makes no noinline calls, so Metal/LLVM keeps struct loads straight-line.
        // For giant groups (>64 members, e.g. PRAGMATA 171-184 back-to-back LoadRawOff), guarded=true emits a 1-branch BB barrier
        // to work around Apple LLVM's AGX pre-RA superblock scheduler hoisting 171+ 64-bit pointers simultaneously (+1.5 KB spill).
        private static int GetRawOffLoadFunction(GtsContext gtsContext, ResourceManager resourceManager, StorageKind kind, int vectorCount, bool guarded)
        {
            var key = (kind, vectorCount, guarded);
            if (gtsContext.RawOffFunctions.TryGetValue(key, out int id))
            {
                return id;
            }

            bool isSmall = IsSmallInt(kind);
            int accessBytes = RawAccessBytes(kind, vectorCount);
            bool takesZb = (!guarded && accessBytes > 1) || (guarded && accessBytes == 1);
            EmitterContext context = new();

            Operand h0Lo = Argument(0);
            Operand h0Hi = Argument(1);
            Operand h1Lo = Argument(2);
            Operand h1Hi = Argument(3);
            Operand split = Argument(4);
            Operand delta = Argument(5);
            Operand zbLoArg = takesZb ? Argument(6) : null;
            Operand zbHiArg = takesZb ? Argument(7) : null;

            Operand EmitLoadAt(Operand ptrLo, Operand ptrHi)
            {
                if (vectorCount > 1)
                {
                    return context.Add(Instruction.Load, StorageKind.GlobalMemoryVector, Local(), ptrLo, ptrHi, Const(vectorCount), Const(resourceManager.GetRawVectorMemory()), delta);
                }
                if (isSmall)
                {
                    Operand rawWord = context.Add(Instruction.Load, StorageKind.GlobalMemory, Local(), ptrLo, ptrHi, delta, Const(1));
                    return EmitSmallIntExtract(context, kind, rawWord, context.IAdd(ptrLo, delta));
                }
                return context.Add(Instruction.Load, StorageKind.GlobalMemory, Local(), ptrLo, ptrHi, delta);
            }

            Operand lblZero = guarded ? Label() : null;
            Operand useLo;
            Operand useHi;

            if (accessBytes > 1)
            {
                Operand need = context.IAdd(delta, Const(accessBytes));
                Operand in0Full = context.ICompareLessOrEqualUnsigned(need, split);
                Operand in1Full = context.ICompareGreaterOrEqualUnsigned(delta, split);
                if (guarded)
                {
                    context.BranchIfFalse(lblZero, context.BitwiseOr(in0Full, in1Full));
                    useLo = context.ConditionalSelect(in0Full, h0Lo, h1Lo);
                    useHi = context.ConditionalSelect(in0Full, h0Hi, h1Hi);
                }
                else
                {
                    useLo = context.ConditionalSelect(in0Full, h0Lo, context.ConditionalSelect(in1Full, h1Lo, zbLoArg));
                    useHi = context.ConditionalSelect(in0Full, h0Hi, context.ConditionalSelect(in1Full, h1Hi, zbHiArg));
                }
            }
            else
            {
                Operand in0 = context.ICompareLessUnsigned(delta, split);
                useLo = context.ConditionalSelect(in0, h0Lo, h1Lo);
                useHi = context.ConditionalSelect(in0, h0Hi, h1Hi);
                if (guarded)
                {
                    Operand notZb = context.BitwiseOr(
                        context.ICompareNotEqual(useLo, zbLoArg),
                        context.ICompareNotEqual(useHi, zbHiArg));
                    context.BranchIfFalse(lblZero, notZb);
                }
            }

            context.Return(EmitLoadAt(useLo, useHi));

            if (guarded)
            {
                context.MarkLabel(lblZero);
                for (int k = 0; k < vectorCount - 1; k++)
                {
                    context.Store(StorageKind.LocalMemory, resourceManager.GetRawVectorMemory(), Const(k), Const(0));
                }
                context.Return(Const(0));
            }

            string name = "LoadRawOff" + RawKindSuffix(kind, vectorCount) + (guarded ? "_g" : string.Empty);
            Function function = new(ControlFlowGraph.Create(context.GetOperations()).Blocks, name, true, takesZb ? 8 : 6, 0);
            id = gtsContext.AddRawHelperFunction(function);
            gtsContext.RawOffFunctions[key] = id;
            return id;
        }

        private static LinkedListNode<INode> GenerateCoalescedRawLoad(
            GtsContext gtsContext,
            ResourceManager resourceManager,
            IGpuAccessor gpuAccessor,
            LinkedListNode<INode> node,
            Operation operation,
            RawCoalesceMember member)
        {
            if (!resourceManager.TryGetStorageBufferBinding(GmemMapCbSlot, 0, write: false, out int mapBinding))
            {
                return null;
            }

            resourceManager.Properties.UsesPhysicalPointers = true;
            gpuAccessor.Log($"Global memory operation \"{operation.Inst}\" traced to no storage buffer: it goes through the memory pool table.");
            FindPointerSite(resourceManager, gpuAccessor, operation);

            RawCoalesceGroup g = member.Group;
            if (g.Split == null)
            {
                void EmitSetup(Operation op)
                {
                    if (g.HoistBlock != null)
                    {
                        g.HoistBlock.Append(op);
                    }
                    else
                    {
                        node.List.AddBefore(node, op);
                    }
                }

                Operand baseLo = g.BaseLo;
                Operand baseHi = g.BaseHi;
                if (g.ReconstructBindlessBase)
                {
                    (baseLo, baseHi) = EmitReconstructBindlessBase(EmitSetup, g.BaseLo, g.BaseHi);
                }

                Operand startLo, startHi, d0 = null, effDyn = null;
                if (g.DynOff == null)
                {
                    if (g.MinOff == 0)
                    {
                        startLo = baseLo;
                        startHi = baseHi;
                    }
                    else
                    {
                        startLo = Local();
                        Operand lt = Local();
                        Operand carry = Local();
                        startHi = Local();
                        EmitSetup(new Operation(Instruction.Add, startLo, baseLo, Const(g.MinOff)));
                        EmitSetup(new Operation(Instruction.CompareLessU32, lt, startLo, baseLo));
                        EmitSetup(new Operation(Instruction.ConditionalSelect, carry, lt, Const(1), Const(0)));
                        EmitSetup(new Operation(Instruction.Add, startHi, baseHi, carry));
                    }
                }
                else
                {
                    effDyn = g.DynOff;
                    if (g.DynMask != -1)
                    {
                        effDyn = Local();
                        EmitSetup(new Operation(Instruction.BitwiseAnd, effDyn, g.DynOff, Const(g.DynMask)));
                    }
                    if (g.MinOff == 0)
                    {
                        d0 = effDyn;
                    }
                    else
                    {
                        d0 = Local();
                        EmitSetup(new Operation(Instruction.Add, d0, effDyn, Const(g.MinOff)));
                    }
                    startLo = Local();
                    Operand lt = Local();
                    Operand carry = Local();
                    startHi = Local();
                    EmitSetup(new Operation(Instruction.Add, startLo, baseLo, d0));
                    EmitSetup(new Operation(Instruction.CompareLessU32, lt, startLo, baseLo));
                    EmitSetup(new Operation(Instruction.ConditionalSelect, carry, lt, Const(1), Const(0)));
                    EmitSetup(new Operation(Instruction.Add, startHi, baseHi, carry));
                }

                int maxNeed = g.MaxEnd - g.MinOff;
                Operand effMaxNeed = Const(maxNeed);
                if (effDyn != null && !DynOffCannotWrap(effDyn, g.MinOff, g.MaxOff))
                {
                    uint maxSpan = (uint)(g.MaxOff - g.MinOff);
                    if (maxSpan > 0)
                    {
                        Operand noWrap = Local();
                        effMaxNeed = Local();
                        EmitSetup(new Operation(Instruction.CompareLessOrEqualU32, noWrap, d0, Const(unchecked((int)(uint.MaxValue - maxSpan)))));
                        EmitSetup(new Operation(Instruction.ConditionalSelect, effMaxNeed, noWrap, Const(maxNeed), Const(0)));
                    }
                }

                UnifiedHdr hdr = EnsureHoistedUnifiedHdr(gtsContext, mapBinding, node);
                bool useFastInv = g.InvBase != null;
                if (useFastInv)
                {
                    EnsureLoopInvBaseEmitted(gtsContext, resourceManager, mapBinding, g.InvBase, node);
                }

                int baseFn = GetRawBaseFunction(gtsContext, resourceManager, mapBinding, useFastInv);
                int[] baseMem = resourceManager.GetRawBaseMemory();
                Operand splitRet = Local();
                Operand[] callArgs = new Operand[4 + UnifiedHdrWordCount + (useFastInv ? 6 : 0)];
                callArgs[0] = Const(baseFn);
                callArgs[1] = startLo;
                callArgs[2] = startHi;
                callArgs[3] = effMaxNeed;
                int pos = 4;
                hdr.CopyTo(callArgs, ref pos);
                if (useFastInv)
                {
                    g.InvBase.CopyTo(callArgs, ref pos, includeMapIdx: false);
                }
                EmitSetup(new Operation(Instruction.Call, splitRet, callArgs));
                var (h0Lo, h0Hi, h1Lo, h1Hi, split, _) = LoadRawBaseMem(EmitSetup, baseMem, loadSixth: false);

                g.H0Lo = h0Lo;
                g.H0Hi = h0Hi;
                g.H1Lo = h1Lo;
                g.H1Hi = h1Hi;
                g.Split = split;
            }

            int vectorCount = (operation.StorageKind == StorageKind.GlobalMemory && operation.GlobalVectorCount > 1 && operation.GlobalVectorWord == 0)
                ? operation.GlobalVectorCount
                : 1;
            bool guarded = g.MemberCount > 64;
            int rawAccessBytes = RawAccessBytes(operation.StorageKind, vectorCount);
            bool takesZb = (!guarded && rawAccessBytes > 1) || (guarded && rawAccessBytes == 1);
            int offFn = GetRawOffLoadFunction(gtsContext, resourceManager, operation.StorageKind, vectorCount, guarded);

            Operand ret = Local();
            Operation callOp;
            if (takesZb)
            {
                EnsureHoistedZb(gtsContext, mapBinding, node);
                callOp = new(Instruction.Call, ret, Const(offFn), g.H0Lo, g.H0Hi, g.H1Lo, g.H1Hi, g.Split, Const(member.Delta), gtsContext.HoistedZbLo, gtsContext.HoistedZbHi);
            }
            else
            {
                callOp = new(Instruction.Call, ret, Const(offFn), g.H0Lo, g.H0Hi, g.H1Lo, g.H1Hi, g.Split, Const(member.Delta));
            }

            node.List.AddBefore(node, callOp);
            operation.TurnIntoCopy(ret);
            if (vectorCount > 1)
            {
                ReplaceRawVectorFollowers(resourceManager, node, operation);
            }
            return node;
        }

        // nxnative: the last entry of a multi-target helper's buffers whose misses go through the memory pool table (TryGenerateMultiTargetStorageOp); no constant buffer has slot 0xffff
        private const uint RawFallbackTag = uint.MaxValue;

        // nxnative: bit 15 marks a target whose words hold a bindless constant buffer handle (SearchResult.Handle); constant buffer slots stay below it
        private const int HandleBit = 0x8000;

        // nxnative: a raw load's pointer source for host-side pool discovery. Ocarina of Time's model shaders read five pointers at bytes 0-0x20 of storage slot 1 and load through each plus an index;
        // 99.5% of its raw-table accesses (2,173 shaders) have that form. The address's low word is the sum of a storage buffer word at a constant offset and index terms, and its high
        // word holds the next word of the same buffer: that pair is the pointer. When the high word names no such word, a single candidate in the low word is taken: the host
        // only adds a real pool to the existing table; a guessed source cannot change the address the shader reads. Returns the source number, or -1
        private static int FindPointerSite(ResourceManager resourceManager, IGpuAccessor gpuAccessor, Operation operation)
        {
            List<(int, int)> low = [];
            List<(int, int)> high = [];
            CollectPointerWords(operation.GetSource(0), 0, low, []);
            CollectPointerWords(operation.GetSource(1), 0, high, []);

            (int, int)? pick = null;

            foreach ((int binding, int word) in low)
            {
                if (high.Contains((binding, word + 1)))
                {
                    if (pick != null && pick != (binding, word))
                    {
                        return -1;   // two pointers summed: none is the base
                    }

                    pick = (binding, word);
                }
            }

            if (pick == null && low.Count == 1)
            {
                pick = low[0];
            }

            if (pick is not (int pb, int pw) || pw > 0xfff8 / 4 || !resourceManager.TryGetStorageBufferDescriptor(pb, out int cbSlot, out int cbOffset))
            {
                return -1;
            }

            var key = (cbSlot, cbOffset, pw * 4);

            if (!resourceManager.PointerSites.TryGetValue(key, out int site))
            {
                if (resourceManager.PointerSites.Count >= 64)
                {
                    return -1;
                }

                site = resourceManager.PointerSites.Count;
                resourceManager.PointerSites.Add(key, site);
                gpuAccessor.Log($"gptr site {site}: c{cbSlot}[{cbOffset}] +{pw * 4}");
            }

            return site;
        }

        // The storage buffer words at constant offsets an address word is summed from: (binding, word offset), through copies, adds, ORs and masks
        private static void CollectPointerWords(Operand op, int depth, List<(int, int)> words, HashSet<INode> seen)
        {
            if (op == null || op.Type != OperandType.LocalVariable || depth > 16 || op.AsgOp == null || !seen.Add(op.AsgOp))
            {
                return;
            }

            if (op.AsgOp is PhiNode phi)
            {
                for (int i = 0; i < phi.SourcesCount; i++)
                {
                    CollectPointerWords(phi.GetSource(i), depth + 1, words, seen);
                }

                return;
            }

            if (op.AsgOp is not Operation o) return;

            switch (o.Inst)
            {
                case Instruction.Load:
                    if (o.StorageKind == StorageKind.StorageBuffer && o.SourcesCount == 3 && o.GetSource(0).Type == OperandType.Constant)
                    {
                        long? word = ConstValue(o.GetSource(2), 0);

                        if (word is long w && w >= 0 && w <= int.MaxValue && !words.Contains((o.GetSource(0).Value, (int)w)))
                        {
                            words.Add((o.GetSource(0).Value, (int)w));
                        }
                    }

                    return;
                case Instruction.Copy:
                case Instruction.Add:
                case Instruction.BitwiseOr:
                    for (int i = 0; i < o.SourcesCount; i++)
                    {
                        CollectPointerWords(o.GetSource(i), depth + 1, words, seen);
                    }

                    return;
                case Instruction.Subtract:
                    CollectPointerWords(o.GetSource(0), depth + 1, words, seen);
                    return;
                case Instruction.BitwiseAnd:
                    if (o.GetSource(1).Type == OperandType.Constant)
                    {
                        CollectPointerWords(o.GetSource(0), depth + 1, words, seen);
                    }
                    else if (o.GetSource(0).Type == OperandType.Constant)
                    {
                        CollectPointerWords(o.GetSource(1), depth + 1, words, seen);
                    }

                    return;
            }
        }

        // A value made only of constants, or null
        private static long? ConstValue(Operand op, int depth)
        {
            if (op == null)
            {
                return 0;
            }

            if (op.Type == OperandType.Constant)
            {
                return op.Value;
            }

            if (op.Type != OperandType.LocalVariable || depth > 16 || op.AsgOp is not Operation o)
            {
                return null;
            }

            long? a = o.SourcesCount > 0 ? ConstValue(o.GetSource(0), depth + 1) : null;
            long? b = o.SourcesCount > 1 ? ConstValue(o.GetSource(1), depth + 1) : null;

            return o.Inst switch
            {
                Instruction.Copy => a,
                Instruction.Add when a.HasValue && b.HasValue => a + b,
                Instruction.Subtract when a.HasValue && b.HasValue => a - b,
                Instruction.Multiply when a.HasValue && b.HasValue => a * b,
                Instruction.ShiftLeft when a.HasValue && b.HasValue => a << (int)b,
                Instruction.ShiftRightU32 when a.HasValue && b.HasValue => (long)((uint)a >> (int)b),
                Instruction.BitwiseAnd when a.HasValue && b.HasValue => a & b,
                Instruction.BitwiseOr when a.HasValue && b.HasValue => a | b,
                _ => null,
            };
        }

        private static uint PackCbSlotAndOffset(int cbSlot, int cbOffset, bool handle = false)
        {
            return (uint)((ushort)(cbSlot | (handle ? HandleBit : 0)) | ((ushort)cbOffset << 16));
        }

        private static (int, int) UnpackCbSlotAndOffset(uint packed)
        {
            return ((ushort)packed & (HandleBit - 1), (ushort)(packed >> 16));
        }

        private static bool IsHandleTarget(uint packed) => (packed & HandleBit) != 0;

        private static string GetFunctionName(Operation baseOp, bool isMultiTarget, IReadOnlyList<uint> targetCbs)
        {
            StringBuilder nameBuilder = new();
            nameBuilder.Append(baseOp.Inst.ToString());

            nameBuilder.Append(baseOp.StorageKind switch
            {
                StorageKind.GlobalMemoryS8 => "S8",
                StorageKind.GlobalMemoryS16 => "S16",
                StorageKind.GlobalMemoryU8 => "U8",
                StorageKind.GlobalMemoryU16 => "U16",
                _ => string.Empty,
            });

            if (isMultiTarget)
            {
                nameBuilder.Append("Multi");
            }

            foreach (uint targetCb in targetCbs)
            {
                if (targetCb == RawFallbackTag)
                {
                    nameBuilder.Append("_raw");
                    continue;
                }

                (int sbCbSlot, int sbCbOffset) = UnpackCbSlotAndOffset(targetCb);

                nameBuilder.Append($"_c{sbCbSlot}o{sbCbOffset}{(IsHandleTarget(targetCb) ? "h" : "")}");
            }

            return nameBuilder.ToString();
        }

        private static bool TryGenerateStorageOp(
            ResourceManager resourceManager,
            TargetLanguage targetLanguage,
            EmitterContext context,
            Instruction inst,
            StorageKind storageKind,
            Operand offset,
            Operand compare,
            Operand value,
            SearchResult result,
            out Operand resultValue,
            bool coherent = false)
        {
            resultValue = null;
            bool isStore = inst.IsAtomic() || inst == Instruction.Store;

            if (!resourceManager.TryGetStorageBufferBinding(result.SbCbSlot, result.SbCbOffset, isStore, out int binding))
            {
                return false;
            }

            if (coherent)
            {
                resourceManager.Properties.CoherentStorageBuffers.Add(binding);
            }

            Operand wordOffset = context.ShiftRightU32(offset, Const(2));

            if (inst.IsAtomic())
            {
                if (IsSmallInt(storageKind))
                {
                    throw new NotImplementedException();
                }

                switch (inst)
                {
                    case Instruction.AtomicAdd:
                        resultValue = context.AtomicAdd(StorageKind.StorageBuffer, binding, Const(0), wordOffset, value);
                        break;
                    case Instruction.AtomicAnd:
                        resultValue = context.AtomicAnd(StorageKind.StorageBuffer, binding, Const(0), wordOffset, value);
                        break;
                    case Instruction.AtomicCompareAndSwap:
                        resultValue = context.AtomicCompareAndSwap(StorageKind.StorageBuffer, binding, Const(0), wordOffset, compare, value);
                        break;
                    case Instruction.AtomicMaxS32:
                        if (targetLanguage == TargetLanguage.Spirv)
                        {
                            resultValue = context.AtomicMaxS32(StorageKind.StorageBuffer, binding, Const(0), wordOffset, value);
                        }
                        else
                        {
                            resultValue = GenerateAtomicCasLoop(context, wordOffset, binding, (memValue) =>
                            {
                                return context.IMaximumS32(memValue, value);
                            });
                        }

                        break;
                    case Instruction.AtomicMaxU32:
                        resultValue = context.AtomicMaxU32(StorageKind.StorageBuffer, binding, Const(0), wordOffset, value);
                        break;
                    case Instruction.AtomicMinS32:
                        if (targetLanguage == TargetLanguage.Spirv)
                        {
                            resultValue = context.AtomicMinS32(StorageKind.StorageBuffer, binding, Const(0), wordOffset, value);
                        }
                        else
                        {
                            resultValue = GenerateAtomicCasLoop(context, wordOffset, binding, (memValue) =>
                            {
                                return context.IMinimumS32(memValue, value);
                            });
                        }

                        break;
                    case Instruction.AtomicMinU32:
                        resultValue = context.AtomicMinU32(StorageKind.StorageBuffer, binding, Const(0), wordOffset, value);
                        break;
                    case Instruction.AtomicOr:
                        resultValue = context.AtomicOr(StorageKind.StorageBuffer, binding, Const(0), wordOffset, value);
                        break;
                    case Instruction.AtomicSwap:
                        resultValue = context.AtomicSwap(StorageKind.StorageBuffer, binding, Const(0), wordOffset, value);
                        break;
                    case Instruction.AtomicXor:
                        resultValue = context.AtomicXor(StorageKind.StorageBuffer, binding, Const(0), wordOffset, value);
                        break;
                }
            }
            else if (inst == Instruction.Store)
            {
                int bitSize = storageKind switch
                {
                    StorageKind.GlobalMemoryS8 or
                    StorageKind.GlobalMemoryU8 => 8,
                    StorageKind.GlobalMemoryS16 or
                    StorageKind.GlobalMemoryU16 => 16,
                    _ => 32,
                };

                if (bitSize < 32)
                {
                    Operand bitOffset = HelperFunctionManager.GetBitOffset(context, offset);

                    GenerateAtomicCasLoop(context, wordOffset, binding, (memValue) =>
                    {
                        return context.BitfieldInsert(memValue, value, bitOffset, Const(bitSize));
                    });
                }
                else
                {
                    context.Store(StorageKind.StorageBuffer, binding, Const(0), wordOffset, value);
                }
            }
            else
            {
                value = context.Load(StorageKind.StorageBuffer, binding, Const(0), wordOffset);

                if (IsSmallInt(storageKind))
                {
                    Operand bitOffset = HelperFunctionManager.GetBitOffset(context, offset);

                    switch (storageKind)
                    {
                        case StorageKind.GlobalMemoryS8:
                            value = context.ShiftRightS32(value, bitOffset);
                            value = context.BitfieldExtractS32(value, Const(0), Const(8));
                            break;
                        case StorageKind.GlobalMemoryS16:
                            value = context.ShiftRightS32(value, bitOffset);
                            value = context.BitfieldExtractS32(value, Const(0), Const(16));
                            break;
                        case StorageKind.GlobalMemoryU8:
                            value = context.ShiftRightU32(value, bitOffset);
                            value = context.BitwiseAnd(value, Const(byte.MaxValue));
                            break;
                        case StorageKind.GlobalMemoryU16:
                            value = context.ShiftRightU32(value, bitOffset);
                            value = context.BitwiseAnd(value, Const(ushort.MaxValue));
                            break;
                    }
                }

                resultValue = value;
            }

            return true;
        }

        private static Operand GenerateAtomicCasLoop(EmitterContext context, Operand wordOffset, int binding, Func<Operand, Operand> opCallback)
        {
            Operand lblLoopHead = Label();

            context.MarkLabel(lblLoopHead);

            Operand oldValue = context.Load(StorageKind.StorageBuffer, binding, Const(0), wordOffset);
            Operand newValue = opCallback(oldValue);

            Operand casResult = context.AtomicCompareAndSwap(
                StorageKind.StorageBuffer,
                binding,
                Const(0),
                wordOffset,
                oldValue,
                newValue);

            Operand casFail = context.ICompareNotEqual(casResult, oldValue);

            context.BranchIfTrue(lblLoopHead, casFail);

            return oldValue;
        }

        private static SearchResult FindUniqueBaseAddressCb(GtsContext gtsContext, BasicBlock block, Operand globalAddress, bool needsOffset, Operand globalAddressHigh = null)
        {
            if (gtsContext.RawOnly) return SearchResult.NotFound;
            globalAddress = Utils.FindLastOperation(globalAddress, block);

            if (TryUnwrapHandle(gtsContext, globalAddress, globalAddressHigh, block, out Operand handleCb))
            {
                return GetBaseAddressCbWithOffset(gtsContext, handleCb, Const(0), 0, handle: true);
            }

            if (globalAddress.Type == OperandType.ConstantBuffer)
            {
                return GetBaseAddressCbWithOffset(gtsContext, globalAddress, Const(0), 0);
            }

            Operation operation = globalAddress.AsgOp as Operation;

            if (operation == null || operation.Inst != Instruction.Add)
            {
                return FindBaseAddressCbFromMemory(gtsContext, operation, 0, needsOffset);
            }

            Operand src1 = operation.GetSource(0);
            Operand src2 = operation.GetSource(1);

            int constOffset = 0;

            if ((src1.Type == OperandType.LocalVariable && src2.Type == OperandType.Constant) ||
                (src2.Type == OperandType.LocalVariable && src1.Type == OperandType.Constant))
            {
                Operand baseAddr;
                Operand offset;

                if (src1.Type == OperandType.LocalVariable)
                {
                    baseAddr = Utils.FindLastOperation(src1, block);
                    offset = src2;
                }
                else
                {
                    baseAddr = Utils.FindLastOperation(src2, block);
                    offset = src1;
                }

                SearchResult result = TryUnwrapHandle(gtsContext, baseAddr, globalAddressHigh, block, out Operand baseHandleCb)
                    ? GetBaseAddressCbWithOffset(gtsContext, baseHandleCb, offset, 0, handle: true)
                    : GetBaseAddressCbWithOffset(gtsContext, baseAddr, offset, 0);
                if (result.Found)
                {
                    return result;
                }

                constOffset = offset.Value;
                operation = baseAddr.AsgOp as Operation;

                if (operation == null || operation.Inst != Instruction.Add)
                {
                    return FindBaseAddressCbFromMemory(gtsContext, operation, constOffset, needsOffset);
                }
            }

            src1 = operation.GetSource(0);
            src2 = operation.GetSource(1);

            // nxnative: a source that is a bindless constant buffer handle's address (handle << 4) stands for the handle's words as a base only. As the offset it stays the
            // shifted value: EA SPORTS FC 27's vertex shaders add c3[0].y << 4 to a storage buffer's c0 address, and an offset of c3[0].y read the wrong element
            bool handle1 = TryUnwrapHandle(gtsContext, Utils.FindLastOperation(src1, block), globalAddressHigh, block, out Operand handleCb1);
            bool handle2 = TryUnwrapHandle(gtsContext, Utils.FindLastOperation(src2, block), globalAddressHigh, block, out Operand handleCb2);
            Operand base1 = handle1 ? handleCb1 : src1;
            Operand base2 = handle2 ? handleCb2 : src2;

            // If we have two possible results, we give preference to the ones from
            // the driver reserved constant buffer, as those are the ones that
            // contains the base address.

            // If both are constant buffer, give preference to the second operand,
            // because constant buffer are always encoded as the second operand,
            // so the second operand will always be the one from the last instruction.
            // Unless only the first is from the driver reserved buffer: Ampere code adds uniform registers
            // (Donkey Kong Bananza's effect compute shaders: c0 storage entry + offset from c1, by UIMAD.WIDE),
            // and the IR keeps the order of their sources.

            // NVN2's push constants (c[24]) hold addresses too: PRAGMATA's compute shaders add an offset from c1 to a buffer entry the game pushed (push block 1), and the c1
            // operand, the shader's own constants, was taken for the base (its first word, 8): the buffer had no slot and the shader did not load
            if (CanHoldBaseAddress(gtsContext, base1) && (!CanHoldBaseAddress(gtsContext, base2) ||
                (IsAddressCb(base1.GetCbufSlot()) && !IsAddressCb(base2.GetCbufSlot()))))
            {
                return GetBaseAddressCbWithOffset(gtsContext, base1, src2, constOffset, handle1);
            }

            return GetBaseAddressCbWithOffset(gtsContext, base2, src1, constOffset, handle2);
        }

        // nxnative: a bindless constant buffer read's address is the handle << 4 (InstEmitAmpere.cs ABindlessConstant, the low word: the handle's low word << 4, and the high
        // word: ((hi << 4) | (lo >> 28)) & 0x1ffff, plus optional carry). Requiring the matching high word ensures a 16-byte-strided integer offset in a push constant
        // (c[24][off] << 4, e.g. Indiana Jones's terrain LOD and hair-strand compute shaders adding it to a UBO 64-bit buffer pointer) is never mistaken for a bindless handle base.
        private static bool TryUnwrapHandle(GtsContext gtsContext, Operand value, Operand globalAddressHigh, BasicBlock block, out Operand handleCb)
        {
            handleCb = null;

            if (gtsContext.Ampere &&
                globalAddressHigh != null &&
                value.AsgOp is Operation shift &&
                shift.Inst == Instruction.ShiftLeft &&
                shift.GetSource(1).Type == OperandType.Constant &&
                shift.GetSource(1).Value == 4)
            {
                Operand source = Utils.FindLastOperation(shift.GetSource(0), block);

                if (source.Type == OperandType.ConstantBuffer &&
                    MatchesBindlessHandleHigh(value, source, globalAddressHigh, block))
                {
                    handleCb = source;

                    return true;
                }
            }

            return false;
        }

        private static bool MatchesBindlessHandleHigh(Operand baseLo, Operand handleLoCb, Operand addrHigh, BasicBlock block)
        {
            static bool MatchOne(Operand loOp, Operand loCb, Operand candidate, BasicBlock blk)
            {
                if (!TryMatchBindlessHandleBase(loOp, candidate, out Operand hLo, out Operand hHi))
                {
                    return false;
                }

                hLo = Utils.FindLastOperation(hLo, blk);
                hHi = Utils.FindLastOperation(hHi, blk);

                return hLo.Type == OperandType.ConstantBuffer &&
                    hLo.Value == loCb.Value &&
                    hHi.Type == OperandType.ConstantBuffer &&
                    hHi.GetCbufSlot() == loCb.GetCbufSlot() &&
                    hHi.GetCbufOffset() == loCb.GetCbufOffset() + 1;
            }

            Operand hi = Utils.FindLastOperation(addrHigh, block);

            if (MatchOne(baseLo, handleLoCb, hi, block))
            {
                return true;
            }

            if (hi.AsgOp is Operation add && add.Inst == Instruction.Add)
            {
                return MatchOne(baseLo, handleLoCb, Utils.FindLastOperation(add.GetSource(0), block), block) ||
                       MatchOne(baseLo, handleLoCb, Utils.FindLastOperation(add.GetSource(1), block), block);
            }

            return false;
        }

        private static SearchResult FindBaseAddressCbFromMemory(GtsContext gtsContext, Operation operation, int constOffset, bool needsOffset)
        {
            if (operation != null)
            {
                if (TryGetMemoryOffsets(operation, out LsMemoryType type, out Operand bo, out int co) &&
                    gtsContext.TryGetMemoryTargetCb(type, bo, co, out SearchResult result) &&
                    (result.Offset != null || !needsOffset))
                {
                    if (constOffset != 0)
                    {
                        return new SearchResult(
                            result.SbCbSlot,
                            result.SbCbOffset,
                            result.Offset,
                            result.ConstOffset + constOffset,
                            result.Handle);
                    }

                    return result;
                }
            }

            return SearchResult.NotFound;
        }

        // c1 supplied by the shader package contains literals. Treating them as a binding can also give later reloads the wrong provenance when a local spill word is reused.
        // c0[0x900..0x9ff] (DMSH_C0_AS) holds NVN2 acceleration structure guest addresses, not storage buffer descriptors: reads through them go through gmem_map.
        private static bool CanHoldBaseAddress(GtsContext gtsContext, Operand operand) => operand.Type == OperandType.ConstantBuffer &&
            (operand.GetCbufSlot() != ShaderConstantsCb || !gtsContext.HasEmbeddedConstants) &&
            !(operand.GetCbufSlot() == DriverReservedCb && operand.GetCbufOffset() >= (0x900 / 4));

        private static SearchResult GetBaseAddressCbWithOffset(GtsContext gtsContext, Operand baseAddress, Operand offset, int constOffset, bool handle = false)
        {
            if (CanHoldBaseAddress(gtsContext, baseAddress))
            {
                int sbCbSlot = baseAddress.GetCbufSlot();
                int sbCbOffset = baseAddress.GetCbufOffset();

                // We require the offset to be aligned to 1 word (64 bits),
                // since the address size is 64-bit and the GPU only supports aligned memory access.
                if ((sbCbOffset & 1) == 0)
                {
                    return new SearchResult(sbCbSlot, sbCbOffset, offset, constOffset, handle);
                }
            }

            return SearchResult.NotFound;
        }

        private static bool TryGetMemoryOffsets(Operation operation, out LsMemoryType type, out Operand baseOffset, out int constOffset)
        {
            baseOffset = null;

            if (operation.Inst is Instruction.Load or Instruction.Store)
            {
                if (operation.StorageKind == StorageKind.SharedMemory)
                {
                    type = LsMemoryType.Shared;
                    return TryGetSharedMemoryOffsets(operation, out baseOffset, out constOffset);
                }
                else if (operation.StorageKind == StorageKind.LocalMemory)
                {
                    type = LsMemoryType.Local;
                    return TryGetLocalMemoryOffset(operation, out constOffset);
                }
            }

            type = default;
            constOffset = 0;
            return false;
        }

        private static bool TryGetSharedMemoryOffsets(Operation operation, out Operand baseOffset, out int constOffset)
        {
            baseOffset = null;
            constOffset = 0;

            // The byte offset is right shifted by 2 to get the 32-bit word offset,
            // so we want to get the byte offset back, since each one of those word
            // offsets are a new "local variable" which will not match.

            if (operation.GetSource(1).AsgOp is Operation shiftRightOp &&
                shiftRightOp.Inst == Instruction.ShiftRightU32 &&
                shiftRightOp.GetSource(1).Type == OperandType.Constant &&
                shiftRightOp.GetSource(1).Value == 2)
            {
                baseOffset = shiftRightOp.GetSource(0);
            }

            // Check if we have a constant offset being added to the base offset.

            if (baseOffset?.AsgOp is Operation addOp && addOp.Inst == Instruction.Add)
            {
                Operand src1 = addOp.GetSource(0);
                Operand src2 = addOp.GetSource(1);

                if (src1.Type == OperandType.Constant && src2.Type == OperandType.LocalVariable)
                {
                    constOffset = src1.Value;
                    baseOffset = src2;
                }
                else if (src1.Type == OperandType.LocalVariable && src2.Type == OperandType.Constant)
                {
                    baseOffset = src1;
                    constOffset = src2.Value;
                }
            }

            return baseOffset != null && baseOffset.Type == OperandType.LocalVariable;
        }

        private static bool TryGetLocalMemoryOffset(Operation operation, out int constOffset)
        {
            Operand offset = operation.GetSource(1);

            if (offset.Type == OperandType.Constant)
            {
                constOffset = offset.Value;
                return true;
            }

            constOffset = 0;
            return false;
        }
    }
}
