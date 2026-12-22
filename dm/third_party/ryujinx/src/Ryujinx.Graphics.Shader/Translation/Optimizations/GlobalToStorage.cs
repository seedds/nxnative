using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using System;
using System.Collections.Generic;
using System.Linq;
using System.Text;
using static Ryujinx.Graphics.Shader.IntermediateRepresentation.OperandHelper;

namespace Ryujinx.Graphics.Shader.Translation.Optimizations
{
    static class GlobalToStorage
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

            // nxnative: whether the shader contains any global memory store or atomic (needs gmem_idx in the shared raw cache for gmem_log)
            public readonly bool HasGlobalWrite;

            // nxnative: enable 2-entry private register cache when the shader has >= 2 distinct raw global lookup sites
            public bool TwoEntryRawCache;

            // nxnative: entry block + LCD hoist block for UnifiedHdr (including zbLo, zbHi) for FC=1/FC=2 raw ops & LoadRawOff sites
            public BasicBlock EntryBlock;
            public BasicBlock UnifiedHdrBlock;
            public UnifiedHdr? HoistedUnifiedHdr;
            public Operand HoistedZbLo;
            public Operand HoistedZbHi;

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
        }

        // nxnative: a group of pure raw global loads sharing one base pointer (baseLo, baseHi, optional dynOff & dynMask) with constant byte offsets within 4 KiB.
        // Because every gmem_map entry is 4 KiB page-aligned, a <= 4 KiB window crosses at most one entry boundary (at most two entries).
        // One dmsh_raw_base call at the dominating anchor (or lowest common dominator / loop preheader block) resolves (h0, r0, h1, split, r1);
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
            public Operand R0;
            public Operand H1Lo;
            public Operand H1Hi;
            public Operand Split;
            public Operand R1;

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
            gtsContext.TwoEntryRawCache = CountRawLookupSites(gtsContext, blocks) >= 2;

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
            SearchResult result = FindUniqueBaseAddressCb(gtsContext, block, globalAddress, needsOffset: true);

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
            int extraLen = (extraHdr.HasValue ? 16 : 0) + (extraInvBase != null ? 7 : 0);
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
                UnifiedHdr h = extraHdr.Value;
                sources[pos++] = h.ZbLo;
                sources[pos++] = h.ZbHi;
                sources[pos++] = h.L1BaseLo;
                sources[pos++] = h.L1BaseHi;
                sources[pos++] = h.L1SpanLo;
                sources[pos++] = h.L1SpanHi;
                sources[pos++] = h.L1Off;
                sources[pos++] = h.L2GpuLo;
                sources[pos++] = h.L2GpuHi;
                sources[pos++] = h.M1DeltaLo;
                sources[pos++] = h.M1DeltaHi;
                sources[pos++] = h.M1LoLo;
                sources[pos++] = h.M1LoHi;
                sources[pos++] = h.M1HiLo;
                sources[pos++] = h.M1HiHi;
                sources[pos++] = h.M1FlagsK;
            }
            if (extraInvBase != null)
            {
                sources[pos++] = extraInvBase.PoolLoLo;
                sources[pos++] = extraInvBase.PoolLoHi;
                sources[pos++] = extraInvBase.PoolHiLo;
                sources[pos++] = extraInvBase.PoolHiHi;
                sources[pos++] = extraInvBase.DeltaLo;
                sources[pos++] = extraInvBase.DeltaHi;
                sources[pos++] = extraInvBase.MapIdx;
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
                out Operand resultValue))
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
            Queue<PhiNode> phis = new();
            HashSet<PhiNode> visited = [];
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

            if (globalAddress.AsgOp is PhiNode phi && visited.Add(phi))
            {
                phis.Enqueue(phi);
            }
            else
            {
                SearchResult result = FindUniqueBaseAddressCb(gtsContext, block, operation.GetSource(0), needsOffset: false);

                if (result.Found)
                {
                    AddTarget(result);
                }
            }

            while (phis.TryDequeue(out phi))
            {
                for (int srcIndex = 0; srcIndex < phi.SourcesCount; srcIndex++)
                {
                    BasicBlock phiBlock = phi.GetBlock(srcIndex);
                    Operand phiSource = phi.GetSource(srcIndex);

                    SearchResult result = FindUniqueBaseAddressCb(gtsContext, phiBlock, phiSource, needsOffset: false);

                    if (result.Found)
                    {
                        AddTarget(result);
                    }
                    else if (phiSource.AsgOp is PhiNode phi2)
                    {
                        if (visited.Add(phi2))
                        {
                            phis.Enqueue(phi2);
                        }
                    }
                    else
                    {
                        untraced = true;
                    }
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
                    out Operand resultValue))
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
        private const int GmemRadixWord = (1 << GmemMapLog2) * GmemMapEntryWords;
        // nxnative: Unified 2-level (1 MiB L1 / 4 KiB L2) header embedded in g_gmem_buf right after the 512-word L0 radix root (dmsh_abi.h DMSH_UMA_HDR_WORD)
        private const int GmemUmaHdrWord = GmemRadixWord + 512;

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
            public readonly Operand ZbLo, ZbHi, L1BaseLo, L1BaseHi, L1SpanLo, L1SpanHi, L1Off, L2GpuLo, L2GpuHi;
            public readonly Operand M1DeltaLo, M1DeltaHi, M1LoLo, M1LoHi, M1HiLo, M1HiHi, M1FlagsK;

            public UnifiedHdr(
                Operand zbLo, Operand zbHi,
                Operand l1BaseLo, Operand l1BaseHi,
                Operand l1SpanLo, Operand l1SpanHi,
                Operand l1Off, Operand l2GpuLo, Operand l2GpuHi,
                Operand m1DeltaLo = null, Operand m1DeltaHi = null,
                Operand m1LoLo = null, Operand m1LoHi = null,
                Operand m1HiLo = null, Operand m1HiHi = null,
                Operand m1FlagsK = null)
            {
                ZbLo = zbLo;
                ZbHi = zbHi;
                L1BaseLo = l1BaseLo;
                L1BaseHi = l1BaseHi;
                L1SpanLo = l1SpanLo;
                L1SpanHi = l1SpanHi;
                L1Off = l1Off;
                L2GpuLo = l2GpuLo;
                L2GpuHi = l2GpuHi;
                M1DeltaLo = m1DeltaLo;
                M1DeltaHi = m1DeltaHi;
                M1LoLo = m1LoLo;
                M1LoHi = m1LoHi;
                M1HiLo = m1HiLo;
                M1HiHi = m1HiHi;
                M1FlagsK = m1FlagsK;
            }
        }

        private static UnifiedHdr LoadUnifiedHdr(EmitterContext context, int mapBinding)
        {
            return new UnifiedHdr(
                LoadMapWord(context, mapBinding, Const(GmemUmaHdrWord + 0)),
                LoadMapWord(context, mapBinding, Const(GmemUmaHdrWord + 1)),
                LoadMapWord(context, mapBinding, Const(GmemUmaHdrWord + 2)),
                LoadMapWord(context, mapBinding, Const(GmemUmaHdrWord + 3)),
                LoadMapWord(context, mapBinding, Const(GmemUmaHdrWord + 4)),
                LoadMapWord(context, mapBinding, Const(GmemUmaHdrWord + 5)),
                LoadMapWord(context, mapBinding, Const(GmemUmaHdrWord + 6)),
                LoadMapWord(context, mapBinding, Const(GmemUmaHdrWord + 7)),
                LoadMapWord(context, mapBinding, Const(GmemUmaHdrWord + 15)),
                LoadMapWord(context, mapBinding, Const(GmemUmaHdrWord + 8)),
                LoadMapWord(context, mapBinding, Const(GmemUmaHdrWord + 9)),
                LoadMapWord(context, mapBinding, Const(GmemUmaHdrWord + 10)),
                LoadMapWord(context, mapBinding, Const(GmemUmaHdrWord + 11)),
                LoadMapWord(context, mapBinding, Const(GmemUmaHdrWord + 12)),
                LoadMapWord(context, mapBinding, Const(GmemUmaHdrWord + 13)),
                LoadMapWord(context, mapBinding, Const(GmemUmaHdrWord + 14)));
        }

        private static UnifiedHdr UnifiedHdrFromArgs(int startArg)
        {
            return new UnifiedHdr(
                Argument(startArg + 0), Argument(startArg + 1),
                Argument(startArg + 2), Argument(startArg + 3),
                Argument(startArg + 4), Argument(startArg + 5),
                Argument(startArg + 6), Argument(startArg + 7), Argument(startArg + 8),
                Argument(startArg + 9), Argument(startArg + 10),
                Argument(startArg + 11), Argument(startArg + 12),
                Argument(startArg + 13), Argument(startArg + 14),
                Argument(startArg + 15));
        }

        // Bit-exact check that [addr, addr + accessBytes) lies within [0, hi).
        // When accessBytes > 1, reuses hiLo < addrLo as both the low-word underflow check and the 64-bit subtraction borrow
        // (remGeSpan already rejects addr == hi), eliminating a duplicate 64-bit comparison.
        private static Operand EmitAddrInUpperBound(EmitterContext context, Operand addrLo, Operand addrHi, Operand hiLo, Operand hiHi, int accessBytes)
        {
            if (accessBytes <= 1)
            {
                return context.BitwiseOr(
                    context.ICompareLessUnsigned(addrHi, hiHi),
                    context.BitwiseAnd(context.ICompareEqual(addrHi, hiHi), context.ICompareLessUnsigned(addrLo, hiLo)));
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
            Operand relLo = context.ISubtract(addrLo, hdr.L1BaseLo);
            Operand relBorrow = context.ConditionalSelect(context.ICompareLessUnsigned(addrLo, hdr.L1BaseLo), Const(1), Const(0));
            Operand relHi = context.ISubtract(context.ISubtract(addrHi, hdr.L1BaseHi), relBorrow);

            Operand inSpan = context.BitwiseOr(
                context.ICompareLessUnsigned(relHi, hdr.L1SpanHi),
                context.BitwiseAnd(context.ICompareEqual(relHi, hdr.L1SpanHi), context.ICompareLessUnsigned(relLo, hdr.L1SpanLo)));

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

            Operand hostLo = context.IAdd(addrLo, deltaLo);
            Operand hostCarry = context.ConditionalSelect(context.ICompareLessUnsigned(hostLo, addrLo), Const(1), Const(0));
            Operand hostHi = context.IAdd(context.IAdd(addrHi, deltaHi), hostCarry);

            return (ok, hostLo, hostHi, mapIdx, hdr.ZbLo, hdr.ZbHi, hiLo, hiHi, deltaLo, deltaHi);
        }

        // nxnative: branchless Mode 1 single-base lookup via hoisted m1_hook in g_gmem_buf (FC=2).
        // Fails closed (ok=false) when m1_hi == 0 (sparse or multi-delta pools).
        private static (Operand Ok, Operand HostLo, Operand HostHi, Operand MapIdx, Operand ZbLo, Operand ZbHi, Operand LoLo, Operand LoHi, Operand HiLo, Operand HiHi)
            EmitMode1Lookup(EmitterContext context, UnifiedHdr hdr, Operand addrLo, Operand addrHi, int accessBytes)
        {
            Operand zbLo = hdr.ZbLo;
            Operand zbHi = hdr.ZbHi;
            Operand deltaLo = hdr.M1DeltaLo;
            Operand deltaHi = hdr.M1DeltaHi;
            Operand loLo = hdr.M1LoLo;
            Operand loHi = hdr.M1LoHi;
            Operand hiLo = hdr.M1HiLo;
            Operand hiHi = hdr.M1HiHi;
            Operand mapIdx = context.ShiftRightU32(hdr.M1FlagsK, Const(16));

            Operand geLo = context.BitwiseOr(
                context.ICompareGreaterUnsigned(addrHi, loHi),
                context.BitwiseAnd(context.ICompareEqual(addrHi, loHi), context.ICompareGreaterOrEqualUnsigned(addrLo, loLo)));
            Operand inUpper = EmitAddrInUpperBound(context, addrLo, addrHi, hiLo, hiHi, accessBytes);
            Operand ok = context.BitwiseAnd(geLo, inUpper);

            Operand hostLo = context.IAdd(addrLo, deltaLo);
            Operand hostCarry = context.ConditionalSelect(context.ICompareLessUnsigned(hostLo, addrLo), Const(1), Const(0));
            Operand hostHi = context.IAdd(context.IAdd(addrHi, deltaHi), hostCarry);

            return (ok, hostLo, hostHi, mapIdx, zbLo, zbHi, loLo, loHi, hiLo, hiHi);
        }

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
            else if (operation.Inst == Instruction.Store || operation.Inst.IsAtomic())
            {
                baseArgs = 3;
            }

            int inArgumentsCount = baseArgs + (hoistedHdr ? 16 : 0) + (fastInvBase ? 7 : 0);

            EmitterContext context = new();

            Operand addrLow = Argument(0);
            Operand addrHigh = Argument(1);

            Operand MapWord(Operand entry, int word)
            {
                return context.Load(StorageKind.StorageBuffer, mapBinding, Const(0), context.IAdd(entry, Const(word)));
            }

            Operand lblSkip = Label();
            Operand lblV0 = Label();
            Operand lblV2 = Label();
            Operand lblEmitOp = Label();

            Operand wordLow = isSmall ? context.BitwiseAnd(addrLow, Const(~3)) : addrLow;
            int accessBytes = isSmall ? 4 : RawAccessBytes(operation.StorageKind, vectorCount);

            Operand hostLow = Local();
            Operand hostHigh = Local();
            Operand selected = writes ? Local() : null;

            // Dispatch on DMSH_GMEM_V2_FC (236): constant-folded by Metal at pipeline compile time.
            Operand gmemMode = EmitGmemV2Mode(context);
            context.BranchIfTrue(lblV0, context.ICompareEqual(gmemMode, Const(0)));
            context.BranchIfTrue(lblV2, context.ICompareEqual(gmemMode, Const(2)));

            // FC=1: Unified 2-level 1 MiB / 4 KiB gmem_map in g_gmem_buf (0 CFG branches on reads, direct leaf.y>>48 gmem_log on writes)
            {
                if (fastInvBase)
                {
                    int ibOff = baseArgs + (hoistedHdr ? 16 : 0);
                    Operand pLoLo = Argument(ibOff + 0);
                    Operand pLoHi = Argument(ibOff + 1);
                    Operand pHiLo = Argument(ibOff + 2);
                    Operand pHiHi = Argument(ibOff + 3);
                    Operand pDeltaLo = Argument(ibOff + 4);
                    Operand pDeltaHi = Argument(ibOff + 5);
                    Operand pMapIdx = Argument(ibOff + 6);

                    Operand geLo = context.BitwiseOr(
                        context.ICompareGreaterUnsigned(addrHigh, pLoHi),
                        context.BitwiseAnd(context.ICompareEqual(addrHigh, pLoHi), context.ICompareGreaterOrEqualUnsigned(wordLow, pLoLo)));
                    Operand inUpper = EmitAddrInUpperBound(context, wordLow, addrHigh, pHiLo, pHiHi, accessBytes);
                    Operand fastOk = context.BitwiseAnd(geLo, inUpper);

                    Operand lblFastMiss = Label();
                    context.BranchIfFalse(lblFastMiss, fastOk);
                    Operand fHostLo = context.IAdd(wordLow, pDeltaLo);
                    Operand fCarry = context.ConditionalSelect(context.ICompareLessUnsigned(fHostLo, wordLow), Const(1), Const(0));
                    Operand fHostHi = context.IAdd(context.IAdd(addrHigh, pDeltaHi), fCarry);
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
                var r1 = EmitUnifiedLookup(context, resourceManager, mapBinding, hdr, wordLow, addrHigh, accessBytes);
                if (writes)
                {
                    context.BranchIfFalse(lblSkip, r1.Ok);
                    context.Copy(hostLow, r1.HostLo);
                    context.Copy(hostHigh, r1.HostHi);
                    context.Copy(selected, r1.MapIdx);
                }
                else
                {
                    context.Copy(hostLow, context.ConditionalSelect(r1.Ok, r1.HostLo, r1.ZbLo));
                    context.Copy(hostHigh, context.ConditionalSelect(r1.Ok, r1.HostHi, r1.ZbHi));
                }
                context.Branch(lblEmitOp);
            }

            // FC=2: Mode 1 single-base m1_hook in g_gmem_buf (fails closed on sparse / multi-delta pools)
            context.MarkLabel(lblV2);
            {
                UnifiedHdr hdr2 = hoistedHdr ? UnifiedHdrFromArgs(baseArgs) : LoadUnifiedHdr(context, mapBinding);
                var r2 = EmitMode1Lookup(context, hdr2, wordLow, addrHigh, accessBytes);
                if (writes)
                {
                    context.BranchIfFalse(lblSkip, r2.Ok);
                    context.Copy(hostLow, r2.HostLo);
                    context.Copy(hostHigh, r2.HostHi);
                    context.Copy(selected, r2.MapIdx);
                }
                else
                {
                    context.Copy(hostLow, context.ConditionalSelect(r2.Ok, r2.HostLo, r2.ZbLo));
                    context.Copy(hostHigh, context.ConditionalSelect(r2.Ok, r2.HostHi, r2.ZbHi));
                }
                context.Branch(lblEmitOp);
            }

            // FC=0: origin/main 4-level radix directory (bit-exact)
            context.MarkLabel(lblV0);
            {
                // Look up the pool entry directly through the loop-free 4-level radix table (dmsh_raw_find, kept inline with zero software register cache).
                Operand foundIdx = context.Call(GetRawFindFunction(gtsContext, mapBinding), true, addrLow, addrHigh);
                context.BranchIfFalse(lblSkip, context.ICompareNotEqual(foundIdx, Const(0)));
                Operand found = context.IMultiply(foundIdx, Const(GmemMapEntryWords));
                Operand deltaLo = MapWord(found, 4);
                Operand deltaHi = MapWord(found, 5);
                if (writes)
                {
                    context.Copy(selected, foundIdx);
                }
                Operand hLo = context.IAdd(wordLow, deltaLo);
                Operand carry = context.ConditionalSelect(context.ICompareLessUnsigned(hLo, wordLow), Const(1), Const(0));
                Operand hHi = context.IAdd(context.IAdd(addrHigh, deltaHi), carry);
                context.Copy(hostLow, hLo);
                context.Copy(hostHigh, hHi);
            }

            context.MarkLabel(lblEmitOp);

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
                // The first word's entry holds them all: such a load is aligned to its size on the GPU, and every entry starts and ends on a pool's 4 KiB boundary
                // (nvn_mtl.m gmem_map). Ocarina of Time's foliage mesh shaders read 464 of their 506 raw words as 116 such loads, which Metal's compiler kept as four word
                // loads each, every one through a pointer of its own: one vector load each (first as an overlay of those shaders) took the frame's GPU time from 17.0 to
                // 13.9 ms on an M4 Pro (docs/reference/shaders.md, 128-bit raw global loads read one word at a time)
                resultValue = context.Add(Instruction.Load, StorageKind.GlobalMemoryVector, Local(), hostLow, hostHigh, Const(vectorCount), Const(resourceManager.GetRawVectorMemory()));
            }
            else if (operation.Inst == Instruction.Load)
            {
                resultValue = context.Load(StorageKind.GlobalMemory, hostLow, hostHigh);

                if (isSmall)
                {
                    Operand bitOffset = HelperFunctionManager.GetBitOffset(context, addrLow);

                    resultValue = operation.StorageKind switch
                    {
                        StorageKind.GlobalMemoryS8 => context.BitfieldExtractS32(context.ShiftRightS32(resultValue, bitOffset), Const(0), Const(8)),
                        StorageKind.GlobalMemoryS16 => context.BitfieldExtractS32(context.ShiftRightS32(resultValue, bitOffset), Const(0), Const(16)),
                        StorageKind.GlobalMemoryU8 => context.BitwiseAnd(context.ShiftRightU32(resultValue, bitOffset), Const(byte.MaxValue)),
                        _ => context.BitwiseAnd(context.ShiftRightU32(resultValue, bitOffset), Const(ushort.MaxValue)),
                    };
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

            context.MarkLabel(lblSkip);

            bool returnsValue = operation.Dest != null;

            if (returnsValue)
            {
                // A miss reads 0 in every word of a vector load, as the word loads it replaces did: gmem_vec has no initial value, and the caller reads its words after the call
                for (int k = 0; k < vectorCount - 1; k++)
                {
                    context.Store(StorageKind.LocalMemory, resourceManager.GetRawVectorMemory(), Const(k), Const(0));
                }

                context.Return(Const(0));
            }
            else
            {
                context.Return();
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

        // nxnative: find the memory pool table entry holding an address through the 4-level (9+9+9+9) radix directory
        // appended at GmemRadixWord (dmsh_abi.h DMSH_GMEM_RADIX_WORD), then check its exact 64-bit bounds: int dmsh_raw_find(address low, address high).
        // Covers all 48-bit virtual addresses (0..256 TiB) at 4 KiB page granularity with zero loops and zero binary search; returns entry index (>= 1) or 0 on a miss.
        private static int GetRawFindFunction(GtsContext gtsContext, int mapBinding)
        {
            if (gtsContext.RawFindFunction >= 0)
            {
                return gtsContext.RawFindFunction;
            }

            EmitterContext context = new();

            Operand addrLow = Argument(0);
            Operand addrHigh = Argument(1);

            Operand MapWord(Operand wordIndex)
            {
                return context.Load(StorageKind.StorageBuffer, mapBinding, Const(0), wordIndex);
            }

            Operand lblMiss = Label();
            Operand lblDone = Label();
            context.BranchIfFalse(lblMiss, context.ICompareLessUnsigned(addrHigh, Const(65536)));

            Operand v = Local();
            context.Copy(v, MapWord(context.IAdd(Const(GmemRadixWord), context.ShiftRightU32(addrHigh, Const(7)))));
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
            Operand atOrAboveStart = context.BitwiseOr(
                context.ICompareGreaterUnsigned(addrHigh, entryStartHigh),
                context.BitwiseAnd(context.ICompareEqual(addrHigh, entryStartHigh), context.ICompareGreaterOrEqualUnsigned(addrLow, entryStartLow)));
            Operand belowEnd = context.BitwiseOr(
                context.ICompareLessUnsigned(addrHigh, endHigh),
                context.BitwiseAnd(context.ICompareEqual(addrHigh, endHigh), context.ICompareLessUnsigned(addrLow, endLow)));
            context.Return(context.ConditionalSelect(context.BitwiseAnd(atOrAboveStart, belowEnd), sel, Const(0)));

            context.MarkLabel(lblMiss);
            context.Return(Const(0));

            Function function = new(ControlFlowGraph.Create(context.GetOperations()).Blocks, "dmsh_raw_find", true, 2, 0);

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

        private static int OperandHash(Operand a)
        {
            if (a == null)
            {
                return 0;
            }
            return a.Type == OperandType.Constant ? HashCode.Combine(1, a.Value) : a.GetHashCode();
        }

        private readonly struct RawBaseKey : IEquatable<RawBaseKey>
        {
            public readonly Operand BaseLo;
            public readonly Operand BaseHi;
            public readonly Operand DynOff;
            public readonly int DynMask;
            public readonly bool IsBindlessHandle;

            public RawBaseKey(Operand baseLo, Operand baseHi, Operand dynOff, int dynMask = -1, bool isBindlessHandle = false)
            {
                BaseLo = baseLo;
                BaseHi = baseHi;
                DynOff = dynOff;
                DynMask = dynMask;
                IsBindlessHandle = isBindlessHandle;
            }

            public bool Equals(RawBaseKey other) =>
                IsBindlessHandle == other.IsBindlessHandle &&
                DynMask == other.DynMask &&
                SameOperand(BaseLo, other.BaseLo) &&
                SameOperand(BaseHi, other.BaseHi) &&
                SameOperand(DynOff, other.DynOff);
            public override bool Equals(object obj) => obj is RawBaseKey other && Equals(other);
            public override int GetHashCode() => HashCode.Combine(IsBindlessHandle, DynMask, OperandHash(BaseLo), OperandHash(BaseHi), OperandHash(DynOff));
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
                return op is { Type: OperandType.LocalVariable, AsgOp: Operation { Inst: Instruction.ShiftRightU32 } shr } &&
                       shr.GetSource(1) is { Type: OperandType.Constant, Value: 28 } &&
                       SameOperand(PeelCopy(shr.GetSource(0)), expectedHandleLo);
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

        private static RawBaseKey MakeRawBaseKey(Operand baseLo, Operand baseHi, Operand dynOff, int dynMask, bool ampere)
        {
            if (ampere && TryMatchBindlessHandleBase(baseLo, baseHi, out Operand hLo, out Operand hHi))
            {
                return new RawBaseKey(hLo, hHi, dynOff, dynMask, isBindlessHandle: true);
            }
            return new RawBaseKey(baseLo, baseHi, dynOff, dynMask, isBindlessHandle: false);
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
            if (FindUniqueBaseAddressCb(gtsContext, block, operation.GetSource(0), needsOffset: true).Found)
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
            else if (FindUniqueBaseAddressCb(gtsContext, block, operation.GetSource(0), needsOffset: false).Found)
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
            out Operand baseLo,
            out Operand baseHi,
            out Operand dynOff,
            out int dynMask)
        {
            if (anchor.Pattern == 3)
            {
                if (key.DynOff == null)
                {
                    baseLo = PeelCopy(anchor.Op.GetSource(0));
                    baseHi = PeelZeroCarry(anchor.Op.GetSource(1), baseLo);
                    dynOff = null;
                    dynMask = -1;
                }
                else
                {
                    TryExtractDynOffset(anchor.DynOff, requireConst: false, out Operand dB, out int mB, out _);
                    if (SameOperand(dB, key.DynOff) && mB == key.DynMask)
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
            out Operand baseLo,
            out Operand baseHi,
            out Operand dynOff,
            out int dynMask,
            out bool reconstructBindless)
        {
            ExtractCandidateBase(key, seed, out Operand candLo, out Operand candHi, out dynOff, out dynMask);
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
                OperandDominates(key.BaseLo, lca, defBlock, hasDom) &&
                OperandDominates(key.BaseHi, lca, defBlock, hasDom))
            {
                baseLo = key.BaseLo;
                baseHi = key.BaseHi;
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
                        explicitP1.Add(MakeRawBaseKey(p1BaseLo, p1BaseHi, null, -1, gtsContext.Ampere));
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
                                explicitP2.Add(MakeRawBaseKey(a, p2BaseHi, dynB, maskB, gtsContext.Ampere));
                                candidates.Add(new RawLoadCandidate(op, block, bi, order, accessBytes, 2, a, p2BaseHi, dynB, maskB, kB));
                                continue;
                            }
                            if (TryExtractDynOffset(a, requireConst: true, out Operand dynA, out int maskA, out int kA))
                            {
                                explicitP2.Add(MakeRawBaseKey(b, p2BaseHi, dynA, maskA, gtsContext.Ampere));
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

            Dictionary<Operand, BasicBlock> defBlock = null;
            if (hasDom)
            {
                defBlock = [];
                foreach (BasicBlock block in blocks)
                {
                    for (LinkedListNode<INode> node = block.Operations.First; node != null; node = node.Next)
                    {
                        if (node.Value is Operation defOp && defOp.Dest != null)
                        {
                            defBlock[defOp.Dest] = block;
                        }
                        else if (node.Value is PhiNode phi && phi.Dest != null)
                        {
                            defBlock[phi.Dest] = block;
                        }
                    }
                }
            }

            if (candidates.Count < 2)
            {
                OptimizeLoopRawHoisting(gtsContext, blocks, defBlock, hasDom);
                return;
            }

            Dictionary<RawBaseKey, List<RawLoadCandidate>> byKey = [];

            foreach (RawLoadCandidate c in candidates)
            {
                RawBaseKey key;
                if (c.Pattern == 1 || c.Pattern == 2)
                {
                    key = MakeRawBaseKey(c.BaseLo, c.BaseHi, c.DynOff, c.DynMask, gtsContext.Ampere);
                }
                else if (c.Pattern == 3)
                {
                    TryExtractDynOffset(c.DynOff, requireConst: false, out Operand dB, out int mB, out _);
                    TryExtractDynOffset(c.BaseLo, requireConst: false, out Operand dA, out int mA, out _);
                    RawBaseKey kAB = MakeRawBaseKey(c.BaseLo, c.BaseHi, dB, mB, gtsContext.Ampere);
                    RawBaseKey kBA = MakeRawBaseKey(c.DynOff, c.BaseHi, dA, mA, gtsContext.Ampere);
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
                        key = MakeRawBaseKey(p0Lo, PeelZeroCarry(c.Op.GetSource(1), p0Lo), null, -1, gtsContext.Ampere);
                    }
                }
                else
                {
                    key = MakeRawBaseKey(c.BaseLo, c.BaseHi, null, -1, gtsContext.Ampere);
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

                    ExtractCandidateBase(key, anchor, out Operand groupBaseLo, out Operand groupBaseHi, out Operand groupDynOff, out int groupDynMask);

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
                    if (!TryResolveHoistBase(key, seed, curLca, defBlock, hasDom,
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
                            !TryResolveHoistBase(key, seed, nextLca, defBlock, hasDom,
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

            OptimizeLoopRawHoisting(gtsContext, blocks, defBlock, hasDom);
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
            Dictionary<BasicBlock, HashSet<BasicBlock>> loopBodies = [];
            foreach (BasicBlock h in blocks)
            {
                foreach (BasicBlock u in h.Predecessors)
                {
                    if (!Dominates(h, u, hasDom))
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

                BasicBlock bestPre = null;
                List<BasicBlock> liftedLoops = [];
                foreach (BasicBlock h in enc)
                {
                    BasicBlock pre = h.ImmediateDominator;
                    if (pre == null || pre == h || hoistedPerLoop.GetValueOrDefault(h) >= MaxHoistedBasesPerLoop)
                    {
                        break;
                    }
                    if (OperandDominates(g.BaseLo, pre, defBlock, hasDom) &&
                        OperandDominates(g.BaseHi, pre, defBlock, hasDom) &&
                        OperandDominates(g.DynOff, pre, defBlock, hasDom))
                    {
                        bestPre = pre;
                        liftedLoops.Add(h);
                    }
                    else
                    {
                        break;
                    }
                }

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

                BasicBlock bestPre = null;
                List<BasicBlock> liftedLoops = [];
                foreach (BasicBlock h in enc)
                {
                    BasicBlock pre = h.ImmediateDominator;
                    if (pre == null || pre == h || rawOpsPerLoop.GetValueOrDefault(h) > MaxLoopRawOpsForHoist)
                    {
                        break;
                    }
                    if (OperandDominates(g.BaseLo, pre, defBlock, hasDom) &&
                        OperandDominates(g.BaseHi, pre, defBlock, hasDom))
                    {
                        bestPre = pre;
                        liftedLoops.Add(h);
                    }
                    else
                    {
                        break;
                    }
                }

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
                    if (innerPre == null || innerPre == innerH || rawOpsPerLoop.GetValueOrDefault(innerH) > MaxLoopRawOpsForHoist)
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

                    BasicBlock bestPre = innerPre;
                    List<BasicBlock> liftedLoops = [innerH];
                    for (int li = 1; li < enc.Count; li++)
                    {
                        BasicBlock h = enc[li];
                        BasicBlock pre = h.ImmediateDominator;
                        if (pre == null || pre == h || rawOpsPerLoop.GetValueOrDefault(h) > MaxLoopRawOpsForHoist)
                        {
                            break;
                        }
                        if (OperandDominates(invLo, pre, defBlock, hasDom) &&
                            OperandDominates(invHi, pre, defBlock, hasDom))
                        {
                            bestPre = pre;
                            liftedLoops.Add(h);
                        }
                        else
                        {
                            break;
                        }
                    }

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
            Dictionary<BasicBlock, HashSet<BasicBlock>> loopBodies = [];
            foreach (BasicBlock h in blocks)
            {
                foreach (BasicBlock u in h.Predecessors)
                {
                    if (!Dominates(h, u, true)) continue;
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
                                if (body.Add(pred)) stack.Push(pred);
                            }
                        }
                    }
                }
            }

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

        // Count distinct raw global lookup sites (coalesced groups + uncoalesced raw ops) to enable the 2-entry cache only when needed.
        private static int CountRawLookupSites(GtsContext gtsContext, BasicBlock[] blocks)
        {
            HashSet<RawCoalesceGroup> groups = [];
            foreach (RawCoalesceMember m in gtsContext.RawCoalesced.Values)
            {
                groups.Add(m.Group);
            }
            int sites = groups.Count;
            if (sites >= 2)
            {
                return sites;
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
                    if (!FindUniqueBaseAddressCb(gtsContext, block, op.GetSource(0), needsOffset: false).Found)
                    {
                        if (++sites >= 2)
                        {
                            return sites;
                        }
                    }
                }
            }
            return sites;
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
            UnifiedHdr hdr = new(
                Argument(2), Argument(3),
                Argument(4), Argument(5),
                Argument(6), Argument(7),
                Argument(8), Argument(9), Argument(10));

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

            context.Store(StorageKind.LocalMemory, baseMem[0], poolLoLo);
            context.Store(StorageKind.LocalMemory, baseMem[1], poolLoHi);
            context.Store(StorageKind.LocalMemory, baseMem[2], poolHiLo);
            context.Store(StorageKind.LocalMemory, baseMem[3], poolHiHi);
            context.Store(StorageKind.LocalMemory, baseMem[4], r.DeltaLo);
            context.Store(StorageKind.LocalMemory, baseMem[5], r.DeltaHi);
            context.Return(r.MapIdx);

            context.MarkLabel(lblNoop);
            for (int i = 0; i < 6; i++)
            {
                context.Store(StorageKind.LocalMemory, baseMem[i], Const(0));
            }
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
                Operand shlLo = Local();
                Operand shrLo = Local();
                invBase.HoistBlock.Append(new Operation(Instruction.ShiftLeft, shlLo, bLo, Const(4)));
                invBase.HoistBlock.Append(new Operation(Instruction.ShiftRightU32, shrLo, bLo, Const(28)));
                Operand hiBits;
                if (bHi is { Type: OperandType.Constant, Value: 0 })
                {
                    hiBits = shrLo;
                }
                else
                {
                    Operand shlHi = Local();
                    hiBits = Local();
                    invBase.HoistBlock.Append(new Operation(Instruction.ShiftLeft, shlHi, bHi, Const(4)));
                    invBase.HoistBlock.Append(new Operation(Instruction.BitwiseOr, hiBits, shlHi, shrLo));
                }
                Operand maskedHi = Local();
                invBase.HoistBlock.Append(new Operation(Instruction.BitwiseAnd, maskedHi, hiBits, Const(0x1ffff)));
                bLo = shlLo;
                bHi = maskedHi;
            }

            int invFn = GetRawInvBaseFunction(gtsContext, resourceManager, mapBinding);
            int[] baseMem = resourceManager.GetRawBaseMemory();
            Operand mapIdx = Local();
            Operand pLoLo = Local();
            Operand pLoHi = Local();
            Operand pHiLo = Local();
            Operand pHiHi = Local();
            Operand dLo = Local();
            Operand dHi = Local();

            invBase.HoistBlock.Append(new Operation(Instruction.Call, mapIdx, Const(invFn),
                bLo, bHi,
                hdr.ZbLo, hdr.ZbHi, hdr.L1BaseLo, hdr.L1BaseHi, hdr.L1SpanLo, hdr.L1SpanHi, hdr.L1Off, hdr.L2GpuLo, hdr.L2GpuHi));
            invBase.HoistBlock.Append(new Operation(Instruction.Load, StorageKind.LocalMemory, pLoLo, Const(baseMem[0])));
            invBase.HoistBlock.Append(new Operation(Instruction.Load, StorageKind.LocalMemory, pLoHi, Const(baseMem[1])));
            invBase.HoistBlock.Append(new Operation(Instruction.Load, StorageKind.LocalMemory, pHiLo, Const(baseMem[2])));
            invBase.HoistBlock.Append(new Operation(Instruction.Load, StorageKind.LocalMemory, pHiHi, Const(baseMem[3])));
            invBase.HoistBlock.Append(new Operation(Instruction.Load, StorageKind.LocalMemory, dLo, Const(baseMem[4])));
            invBase.HoistBlock.Append(new Operation(Instruction.Load, StorageKind.LocalMemory, dHi, Const(baseMem[5])));

            invBase.PoolLoLo = pLoLo;
            invBase.PoolLoHi = pLoHi;
            invBase.PoolHiLo = pHiLo;
            invBase.PoolHiHi = pHiHi;
            invBase.DeltaLo = dLo;
            invBase.DeltaHi = dHi;
            invBase.MapIdx = mapIdx;
        }

        // Resolve (startLo, startHi, maxNeed) once for a <= 4 KiB window of coalesced raw loads.
        // Takes the function-entry hoisted UnifiedHdr (args 3..11) and optional pre-resolved loop-invariant base (args 12..17).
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

            Operand MapWord(Operand entry, int word)
            {
                return context.Load(StorageKind.StorageBuffer, mapBinding, Const(0), context.IAdd(entry, Const(word)));
            }

            int[] baseMem = resourceManager.GetRawBaseMemory();

            Operand lblV0 = Label();
            Operand lblV2 = Label();
            Operand gmemMode = EmitGmemV2Mode(context);
            context.BranchIfTrue(lblV0, context.ICompareEqual(gmemMode, Const(0)));
            context.BranchIfTrue(lblV2, context.ICompareEqual(gmemMode, Const(2)));

            // FC=1: 5-reg zero_bank page-split dmsh_raw_base (base0Lo, base0Hi, base1Lo, base1Hi, cut)
            {
                if (fastInvBase)
                {
                    Operand pLoLo = Argument(19);
                    Operand pLoHi = Argument(20);
                    Operand pHiLo = Argument(21);
                    Operand pHiHi = Argument(22);
                    Operand pDeltaLo = Argument(23);
                    Operand pDeltaHi = Argument(24);

                    Operand hasNeedF = context.ICompareNotEqual(maxNeed, Const(0));
                    Operand geLo = context.BitwiseOr(
                        context.ICompareGreaterUnsigned(startHi, pLoHi),
                        context.BitwiseAnd(context.ICompareEqual(startHi, pLoHi), context.ICompareGreaterOrEqualUnsigned(startLo, pLoLo)));
                    Operand ltHi = context.BitwiseOr(
                        context.ICompareLessUnsigned(startHi, pHiHi),
                        context.BitwiseAnd(context.ICompareEqual(startHi, pHiHi), context.ICompareLessUnsigned(startLo, pHiLo)));
                    Operand fRemLo = context.ISubtract(pHiLo, startLo);
                    Operand fRemBorrow = context.ConditionalSelect(context.ICompareLessUnsigned(pHiLo, startLo), Const(1), Const(0));
                    Operand fRemHi = context.ISubtract(context.ISubtract(pHiHi, startHi), fRemBorrow);
                    Operand fRemGeNeed = context.BitwiseOr(
                        context.ICompareNotEqual(fRemHi, Const(0)),
                        context.ICompareGreaterOrEqualUnsigned(fRemLo, maxNeed));
                    Operand fastOk = context.BitwiseAnd(context.BitwiseAnd(hasNeedF, context.BitwiseAnd(geLo, ltHi)), fRemGeNeed);

                    Operand lblFastMiss = Label();
                    context.BranchIfFalse(lblFastMiss, fastOk);
                    Operand fb0Lo = context.IAdd(startLo, pDeltaLo);
                    Operand fb0Carry = context.ConditionalSelect(context.ICompareLessUnsigned(fb0Lo, startLo), Const(1), Const(0));
                    Operand fb0Hi = context.IAdd(context.IAdd(startHi, pDeltaHi), fb0Carry);
                    context.Store(StorageKind.LocalMemory, baseMem[0], fb0Lo);
                    context.Store(StorageKind.LocalMemory, baseMem[1], fb0Hi);
                    context.Store(StorageKind.LocalMemory, baseMem[2], fb0Lo);
                    context.Store(StorageKind.LocalMemory, baseMem[3], fb0Hi);
                    context.Store(StorageKind.LocalMemory, baseMem[4], Const(4096));
                    context.Store(StorageKind.LocalMemory, baseMem[5], Const(0));
                    context.Return(Const(4096));
                    context.MarkLabel(lblFastMiss);
                }

                var r0 = EmitUnifiedLookup(context, resourceManager, mapBinding, hdr, startLo, startHi, 1);
                Operand hasNeed = context.ICompareNotEqual(maxNeed, Const(0));
                Operand ok0 = context.BitwiseAnd(r0.Ok, hasNeed);
                Operand b0Lo = context.ConditionalSelect(ok0, r0.HostLo, r0.ZbLo);
                Operand b0Hi = context.ConditionalSelect(ok0, r0.HostHi, r0.ZbHi);

                Operand rem0Lo = context.ISubtract(r0.HiLo, startLo);
                Operand rem0Borrow = context.ConditionalSelect(context.ICompareLessUnsigned(r0.HiLo, startLo), Const(1), Const(0));
                Operand rem0Hi = context.ISubtract(context.ISubtract(r0.HiHi, startHi), rem0Borrow);
                Operand rem0 = context.ConditionalSelect(context.ICompareNotEqual(rem0Hi, Const(0)), Const(-1), rem0Lo);

                Operand pageSplit = context.ISubtract(Const(4096), context.BitwiseAnd(startLo, Const(4095)));
                Operand spV1 = context.ConditionalSelect(ok0, rem0, pageSplit);
                Operand needS1 = context.BitwiseAnd(hasNeed, context.ICompareLessUnsigned(spV1, maxNeed));

                Operand lblV1Straddle = Label();
                context.BranchIfTrue(lblV1Straddle, needS1);

                context.Store(StorageKind.LocalMemory, baseMem[0], b0Lo);
                context.Store(StorageKind.LocalMemory, baseMem[1], b0Hi);
                context.Store(StorageKind.LocalMemory, baseMem[2], b0Lo);
                context.Store(StorageKind.LocalMemory, baseMem[3], b0Hi);
                context.Store(StorageKind.LocalMemory, baseMem[4], Const(4096));
                context.Store(StorageKind.LocalMemory, baseMem[5], Const(0));
                context.Return(Const(4096));

                context.MarkLabel(lblV1Straddle);
                Operand p1LoV1 = context.IAdd(startLo, spV1);
                Operand p1CarryV1 = context.ConditionalSelect(context.ICompareLessUnsigned(p1LoV1, startLo), Const(1), Const(0));
                Operand p1HiV1 = context.IAdd(startHi, p1CarryV1);
                var r1 = EmitUnifiedLookup(context, resourceManager, mapBinding, hdr, p1LoV1, p1HiV1, 1);
                // r1.Host = p1 + delta1 = start + spV1 + delta1 -> base1 = r1.Host - spV1 = start + delta1
                Operand h1LoV1 = context.ISubtract(r1.HostLo, spV1);
                Operand h1BorrowV1 = context.ConditionalSelect(context.ICompareLessUnsigned(r1.HostLo, spV1), Const(1), Const(0));
                Operand h1HiV1 = context.ISubtract(r1.HostHi, h1BorrowV1);
                Operand b1Lo = context.ConditionalSelect(r1.Ok, h1LoV1, r0.ZbLo);
                Operand b1Hi = context.ConditionalSelect(r1.Ok, h1HiV1, r0.ZbHi);
                // Collapse split to 4096 when b0 == b1 so split < 4096 guarantees h0 != h1 (halves LoadRawOff ALU).
                Operand sameBase = context.BitwiseAnd(
                    context.ICompareEqual(b0Lo, b1Lo),
                    context.ICompareEqual(b0Hi, b1Hi));
                Operand spOut = context.ConditionalSelect(sameBase, Const(4096), spV1);

                context.Store(StorageKind.LocalMemory, baseMem[0], b0Lo);
                context.Store(StorageKind.LocalMemory, baseMem[1], b0Hi);
                context.Store(StorageKind.LocalMemory, baseMem[2], b1Lo);
                context.Store(StorageKind.LocalMemory, baseMem[3], b1Hi);
                context.Store(StorageKind.LocalMemory, baseMem[4], spOut);
                context.Store(StorageKind.LocalMemory, baseMem[5], Const(0));
                context.Return(spOut);
            }

            // FC=2: Mode 1 m1_hook dmsh_raw_base (handles both in-bounds and LCD-before-m1_lo straddles branchlessly)
            context.MarkLabel(lblV2);
            {
                var r2 = EmitMode1Lookup(context, hdr, startLo, startHi, 1);
                Operand m1LoLo = r2.LoLo;
                Operand m1LoHi = r2.LoHi;
                Operand hasNeed = context.ICompareNotEqual(maxNeed, Const(0));
                Operand ok2 = context.BitwiseAnd(r2.Ok, hasNeed);

                Operand rem2Lo = context.ISubtract(r2.HiLo, startLo);
                Operand rem2Borrow = context.ConditionalSelect(context.ICompareLessUnsigned(r2.HiLo, startLo), Const(1), Const(0));
                Operand rem2Hi = context.ISubtract(context.ISubtract(r2.HiHi, startHi), rem2Borrow);
                Operand rem2 = context.ConditionalSelect(context.ICompareNotEqual(rem2Hi, Const(0)), Const(-1), rem2Lo);

                // LCD-hoisted anchor before m1_lo straddling into [m1_lo, m1_hi): m1_lo < m1_hi fails closed when m1_hi == 0.
                Operand m1NonEmpty = context.BitwiseOr(
                    context.ICompareLessUnsigned(m1LoHi, r2.HiHi),
                    context.BitwiseAnd(context.ICompareEqual(m1LoHi, r2.HiHi), context.ICompareLessUnsigned(m1LoLo, r2.HiLo)));
                Operand ltLo = context.BitwiseOr(
                    context.ICompareLessUnsigned(startHi, m1LoHi),
                    context.BitwiseAnd(context.ICompareEqual(startHi, m1LoHi), context.ICompareLessUnsigned(startLo, m1LoLo)));
                Operand gapLo = context.ISubtract(m1LoLo, startLo);
                Operand gapBorrow = context.ConditionalSelect(context.ICompareLessUnsigned(m1LoLo, startLo), Const(1), Const(0));
                Operand gapHi = context.ISubtract(context.ISubtract(m1LoHi, startHi), gapBorrow);
                Operand gap = context.ConditionalSelect(context.ICompareNotEqual(gapHi, Const(0)), Const(-1), gapLo);
                Operand straddleLo = context.BitwiseAnd(
                    context.BitwiseAnd(hasNeed, context.BitwiseAnd(m1NonEmpty, ltLo)),
                    context.ICompareLessUnsigned(gap, maxNeed));

                Operand b0Lo = context.ConditionalSelect(ok2, r2.HostLo, r2.ZbLo);
                Operand b0Hi = context.ConditionalSelect(ok2, r2.HostHi, r2.ZbHi);
                Operand b1Lo = context.ConditionalSelect(straddleLo, r2.HostLo, r2.ZbLo);
                Operand b1Hi = context.ConditionalSelect(straddleLo, r2.HostHi, r2.ZbHi);
                Operand cut2 = context.ConditionalSelect(ok2, rem2, context.ConditionalSelect(straddleLo, gap, Const(4096)));

                context.Store(StorageKind.LocalMemory, baseMem[0], b0Lo);
                context.Store(StorageKind.LocalMemory, baseMem[1], b0Hi);
                context.Store(StorageKind.LocalMemory, baseMem[2], b1Lo);
                context.Store(StorageKind.LocalMemory, baseMem[3], b1Hi);
                context.Store(StorageKind.LocalMemory, baseMem[4], cut2);
                context.Store(StorageKind.LocalMemory, baseMem[5], Const(0));
                context.Return(cut2);
            }

            // FC=0: origin/main 4-level radix dmsh_raw_base (bit-exact)
            context.MarkLabel(lblV0);
            Operand r0Local = Local();
            Operand lblStraddle = Label();
            Operand lblUnmapped = Label();

            Operand foundIdx = context.Call(GetRawFindFunction(gtsContext, mapBinding), true, startLo, startHi);
            context.BranchIfFalse(lblUnmapped, context.ICompareNotEqual(foundIdx, Const(0)));

            Operand found = context.IMultiply(foundIdx, Const(GmemMapEntryWords));
            Operand dLo = MapWord(found, 4);
            Operand dHi = MapWord(found, 5);

            Operand eLo = MapWord(found, 2);
            Operand eHi = MapWord(found, 3);
            Operand remLo = context.ISubtract(eLo, startLo);
            Operand borrow = context.ConditionalSelect(context.ICompareLessUnsigned(eLo, startLo), Const(1), Const(0));
            Operand remHi = context.ISubtract(context.ISubtract(eHi, startHi), borrow);
            Operand missRem = context.ConditionalSelect(context.ICompareNotEqual(remHi, Const(0)), Const(-1), remLo);

            Operand missHostLo = context.IAdd(startLo, dLo);
            Operand missCarry = context.ConditionalSelect(context.ICompareLessUnsigned(missHostLo, startLo), Const(1), Const(0));
            Operand missHostHi = context.IAdd(context.IAdd(startHi, dHi), missCarry);
            context.Store(StorageKind.LocalMemory, baseMem[0], missHostLo);
            context.Store(StorageKind.LocalMemory, baseMem[1], missHostHi);
            context.Store(StorageKind.LocalMemory, baseMem[2], Const(0));
            context.Store(StorageKind.LocalMemory, baseMem[3], Const(0));
            context.Store(StorageKind.LocalMemory, baseMem[4], maxNeed);
            context.Store(StorageKind.LocalMemory, baseMem[5], Const(0));
            context.Copy(r0Local, missRem);
            context.BranchIfTrue(lblStraddle, context.ICompareLessUnsigned(missRem, maxNeed));
            context.Return(missRem);

            context.MarkLabel(lblUnmapped);
            context.Store(StorageKind.LocalMemory, baseMem[0], Const(0));
            context.Store(StorageKind.LocalMemory, baseMem[1], Const(0));
            context.Store(StorageKind.LocalMemory, baseMem[2], Const(0));
            context.Store(StorageKind.LocalMemory, baseMem[3], Const(0));
            context.Store(StorageKind.LocalMemory, baseMem[4], maxNeed);
            context.Store(StorageKind.LocalMemory, baseMem[5], Const(0));
            context.Copy(r0Local, Const(0));

            context.MarkLabel(lblStraddle);
            Operand pageRem = context.ISubtract(Const(4096), context.BitwiseAnd(startLo, Const(4095)));
            Operand sp = context.ConditionalSelect(context.ICompareNotEqual(r0Local, Const(0)), r0Local, pageRem);
            Operand lblDone = Label();
            context.BranchIfFalse(lblDone, context.ICompareLessUnsigned(sp, maxNeed));

            Operand p1Lo = context.IAdd(startLo, sp);
            Operand p1Carry = context.ConditionalSelect(context.ICompareLessUnsigned(p1Lo, startLo), Const(1), Const(0));
            Operand p1Hi = context.IAdd(startHi, p1Carry);
            Operand idx1 = context.Call(GetRawFindFunction(gtsContext, mapBinding), true, p1Lo, p1Hi);
            context.BranchIfFalse(lblDone, context.ICompareNotEqual(idx1, Const(0)));

            Operand found1 = context.IMultiply(idx1, Const(GmemMapEntryWords));
            Operand e1Lo = MapWord(found1, 2);
            Operand e1Hi = MapWord(found1, 3);
            Operand d1Lo = MapWord(found1, 4);
            Operand d1Hi = MapWord(found1, 5);
            Operand r1Lo = context.ISubtract(e1Lo, startLo);
            Operand b1 = context.ConditionalSelect(context.ICompareLessUnsigned(e1Lo, startLo), Const(1), Const(0));
            Operand r1Hi = context.ISubtract(context.ISubtract(e1Hi, startHi), b1);
            Operand r1Span = context.ConditionalSelect(context.ICompareNotEqual(r1Hi, Const(0)), Const(-1), r1Lo);

            Operand h1Lo = context.IAdd(startLo, d1Lo);
            Operand c1 = context.ConditionalSelect(context.ICompareLessUnsigned(h1Lo, startLo), Const(1), Const(0));
            Operand h1Hi = context.IAdd(context.IAdd(startHi, d1Hi), c1);
            context.Store(StorageKind.LocalMemory, baseMem[2], h1Lo);
            context.Store(StorageKind.LocalMemory, baseMem[3], h1Hi);
            context.Store(StorageKind.LocalMemory, baseMem[4], sp);
            context.Store(StorageKind.LocalMemory, baseMem[5], r1Span);

            context.MarkLabel(lblDone);
            context.Return(r0Local);

            Function function = new(
                ControlFlowGraph.Create(context.GetOperations()).Blocks,
                fastInvBase ? "dmsh_raw_base_fast" : "dmsh_raw_base",
                true,
                fastInvBase ? 25 : 19,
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

        private static UnifiedHdr EnsureHoistedUnifiedHdr(GtsContext gtsContext, int mapBinding, LinkedListNode<INode> fallbackNode)
        {
            if (gtsContext.HoistedUnifiedHdr.HasValue)
            {
                return gtsContext.HoistedUnifiedHdr.Value;
            }

            Operand zbLo = Local();
            Operand zbHi = Local();
            Operand l1BaseLo = Local();
            Operand l1BaseHi = Local();
            Operand l1SpanLo = Local();
            Operand l1SpanHi = Local();
            Operand l1Off = Local();
            Operand l2GpuLo = Local();
            Operand l2GpuHi = Local();
            Operand m1DeltaLo = Local();
            Operand m1DeltaHi = Local();
            Operand m1LoLo = Local();
            Operand m1LoHi = Local();
            Operand m1HiLo = Local();
            Operand m1HiHi = Local();
            Operand m1FlagsK = Local();

            Operation[] loads =
            [
                new(Instruction.Load, StorageKind.StorageBuffer, zbLo, Const(mapBinding), Const(0), Const(GmemUmaHdrWord + 0)),
                new(Instruction.Load, StorageKind.StorageBuffer, zbHi, Const(mapBinding), Const(0), Const(GmemUmaHdrWord + 1)),
                new(Instruction.Load, StorageKind.StorageBuffer, l1BaseLo, Const(mapBinding), Const(0), Const(GmemUmaHdrWord + 2)),
                new(Instruction.Load, StorageKind.StorageBuffer, l1BaseHi, Const(mapBinding), Const(0), Const(GmemUmaHdrWord + 3)),
                new(Instruction.Load, StorageKind.StorageBuffer, l1SpanLo, Const(mapBinding), Const(0), Const(GmemUmaHdrWord + 4)),
                new(Instruction.Load, StorageKind.StorageBuffer, l1SpanHi, Const(mapBinding), Const(0), Const(GmemUmaHdrWord + 5)),
                new(Instruction.Load, StorageKind.StorageBuffer, l1Off, Const(mapBinding), Const(0), Const(GmemUmaHdrWord + 6)),
                new(Instruction.Load, StorageKind.StorageBuffer, l2GpuLo, Const(mapBinding), Const(0), Const(GmemUmaHdrWord + 7)),
                new(Instruction.Load, StorageKind.StorageBuffer, l2GpuHi, Const(mapBinding), Const(0), Const(GmemUmaHdrWord + 15)),
                new(Instruction.Load, StorageKind.StorageBuffer, m1DeltaLo, Const(mapBinding), Const(0), Const(GmemUmaHdrWord + 8)),
                new(Instruction.Load, StorageKind.StorageBuffer, m1DeltaHi, Const(mapBinding), Const(0), Const(GmemUmaHdrWord + 9)),
                new(Instruction.Load, StorageKind.StorageBuffer, m1LoLo, Const(mapBinding), Const(0), Const(GmemUmaHdrWord + 10)),
                new(Instruction.Load, StorageKind.StorageBuffer, m1LoHi, Const(mapBinding), Const(0), Const(GmemUmaHdrWord + 11)),
                new(Instruction.Load, StorageKind.StorageBuffer, m1HiLo, Const(mapBinding), Const(0), Const(GmemUmaHdrWord + 12)),
                new(Instruction.Load, StorageKind.StorageBuffer, m1HiHi, Const(mapBinding), Const(0), Const(GmemUmaHdrWord + 13)),
                new(Instruction.Load, StorageKind.StorageBuffer, m1FlagsK, Const(mapBinding), Const(0), Const(GmemUmaHdrWord + 14)),
            ];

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

            UnifiedHdr hdr = new(
                zbLo, zbHi, l1BaseLo, l1BaseHi, l1SpanLo, l1SpanHi, l1Off, l2GpuLo, l2GpuHi,
                m1DeltaLo, m1DeltaHi, m1LoLo, m1LoHi, m1HiLo, m1HiHi, m1FlagsK);
            gtsContext.HoistedUnifiedHdr = hdr;
            gtsContext.HoistedZbLo = zbLo;
            gtsContext.HoistedZbHi = zbHi;
            return hdr;
        }

        private static void EnsureHoistedZb(GtsContext gtsContext, int mapBinding, LinkedListNode<INode> fallbackNode)
        {
            if (gtsContext.HoistedZbLo == null)
            {
                EnsureHoistedUnifiedHdr(gtsContext, mapBinding, fallbackNode);
            }
        }

        // Zero-call inline load helper for coalesced raw loads: checks entry 0 (fast path), else entry 1 (4 KiB boundary straddle), else 0.
        // Takes no gmem_map binding and makes no noinline calls, so Metal/LLVM keeps all struct loads straight-line with zero register clobbers.
        // For unguarded accessBytes > 1, zbLo/zbHi are hoisted once into the function entry block and passed as args 8..9 (dead in FC=0).
        // For giant groups (>64 members, e.g. PRAGMATA 171-184 back-to-back LoadRawOff), guarded=true emits a 1-branch BB barrier in FC=1/FC=2
        // so LLVM's pre-RA superblock scheduler does not hoist 171+ 64-bit pointers simultaneously (+1.5 KB spill).
        private static int GetRawOffLoadFunction(GtsContext gtsContext, ResourceManager resourceManager, StorageKind kind, int vectorCount, bool guarded)
        {
            var key = (kind, vectorCount, guarded);
            if (gtsContext.RawOffFunctions.TryGetValue(key, out int id))
            {
                return id;
            }

            bool isSmall = IsSmallInt(kind);
            int accessBytes = RawAccessBytes(kind, vectorCount);
            bool takesZb = !guarded && accessBytes > 1;
            EmitterContext context = new();

            Operand h0Lo = Argument(0);
            Operand h0Hi = Argument(1);
            Operand r0 = Argument(2);
            Operand h1Lo = Argument(3);
            Operand h1Hi = Argument(4);
            Operand split = Argument(5);
            Operand r1 = Argument(6);
            Operand delta = Argument(7);
            Operand zbLoArg = takesZb ? Argument(8) : null;
            Operand zbHiArg = takesZb ? Argument(9) : null;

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

            Operand lblZero = Label();
            Operand lblV0 = Label();
            Operand gmemMode = EmitGmemV2Mode(context);
            context.BranchIfTrue(lblV0, context.ICompareEqual(gmemMode, Const(0)));

            // FC=1 & FC=2: branchless 5-reg zero_bank LoadRawOff (split < 4096 => h0 != h1; r0 & r1 dead)
            {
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
                        context.BranchIfFalse(lblZero, context.ICompareNotEqual(context.BitwiseOr(useLo, useHi), Const(0)));
                    }
                }
                context.Return(EmitLoadAt(useLo, useHi));
            }

            // FC=0: origin/main LoadRawOff (bit-exact)
            context.MarkLabel(lblV0);
            Operand need0 = context.IAdd(delta, Const(accessBytes));
            Operand in0_v0 = context.ICompareLessOrEqualUnsigned(need0, r0);
            Operand in1_v0 = context.BitwiseAnd(
                context.ICompareGreaterOrEqualUnsigned(delta, split),
                context.ICompareLessOrEqualUnsigned(need0, r1));
            Operand valid = context.BitwiseOr(in0_v0, in1_v0);

            context.BranchIfFalse(lblZero, valid);

            Operand useLo0 = context.ConditionalSelect(in0_v0, h0Lo, h1Lo);
            Operand useHi0 = context.ConditionalSelect(in0_v0, h0Hi, h1Hi);
            context.Return(EmitLoadAt(useLo0, useHi0));

            context.MarkLabel(lblZero);
            for (int k = 0; k < vectorCount - 1; k++)
            {
                context.Store(StorageKind.LocalMemory, resourceManager.GetRawVectorMemory(), Const(k), Const(0));
            }
            context.Return(Const(0));

            string name = "LoadRawOff" + RawKindSuffix(kind, vectorCount) + (guarded ? "_g" : string.Empty);
            Function function = new(ControlFlowGraph.Create(context.GetOperations()).Blocks, name, true, takesZb ? 10 : 8, 0);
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
            if (g.R0 == null)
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
                    Operand shlLo = Local();
                    Operand shrLo = Local();
                    EmitSetup(new Operation(Instruction.ShiftLeft, shlLo, g.BaseLo, Const(4)));
                    EmitSetup(new Operation(Instruction.ShiftRightU32, shrLo, g.BaseLo, Const(28)));
                    Operand hiBits;
                    if (g.BaseHi is { Type: OperandType.Constant, Value: 0 })
                    {
                        hiBits = shrLo;
                    }
                    else
                    {
                        Operand shlHi = Local();
                        hiBits = Local();
                        EmitSetup(new Operation(Instruction.ShiftLeft, shlHi, g.BaseHi, Const(4)));
                        EmitSetup(new Operation(Instruction.BitwiseOr, hiBits, shlHi, shrLo));
                    }
                    Operand maskedHi = Local();
                    EmitSetup(new Operation(Instruction.BitwiseAnd, maskedHi, hiBits, Const(0x1ffff)));
                    baseLo = shlLo;
                    baseHi = maskedHi;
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
                Operand noWrap = null;
                if (effDyn != null && !DynOffCannotWrap(effDyn, g.MinOff, g.MaxOff))
                {
                    uint maxSpan = (uint)(g.MaxOff - g.MinOff);
                    if (maxSpan > 0)
                    {
                        noWrap = Local();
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
                Operand rawR0 = Local();
                Operand h0Lo = Local();
                Operand h0Hi = Local();
                Operand h1Lo = Local();
                Operand h1Hi = Local();
                Operand split = Local();
                Operand rawR1 = Local();
                if (useFastInv)
                {
                    LoopInvBase ib = g.InvBase;
                    EmitSetup(new Operation(Instruction.Call, rawR0, Const(baseFn),
                        startLo, startHi, effMaxNeed,
                        hdr.ZbLo, hdr.ZbHi, hdr.L1BaseLo, hdr.L1BaseHi, hdr.L1SpanLo, hdr.L1SpanHi, hdr.L1Off, hdr.L2GpuLo, hdr.L2GpuHi,
                        hdr.M1DeltaLo, hdr.M1DeltaHi, hdr.M1LoLo, hdr.M1LoHi, hdr.M1HiLo, hdr.M1HiHi, hdr.M1FlagsK,
                        ib.PoolLoLo, ib.PoolLoHi, ib.PoolHiLo, ib.PoolHiHi, ib.DeltaLo, ib.DeltaHi));
                }
                else
                {
                    EmitSetup(new Operation(Instruction.Call, rawR0, Const(baseFn),
                        startLo, startHi, effMaxNeed,
                        hdr.ZbLo, hdr.ZbHi, hdr.L1BaseLo, hdr.L1BaseHi, hdr.L1SpanLo, hdr.L1SpanHi, hdr.L1Off, hdr.L2GpuLo, hdr.L2GpuHi,
                        hdr.M1DeltaLo, hdr.M1DeltaHi, hdr.M1LoLo, hdr.M1LoHi, hdr.M1HiLo, hdr.M1HiHi, hdr.M1FlagsK));
                }
                EmitSetup(new Operation(Instruction.Load, StorageKind.LocalMemory, h0Lo, Const(baseMem[0])));
                EmitSetup(new Operation(Instruction.Load, StorageKind.LocalMemory, h0Hi, Const(baseMem[1])));
                EmitSetup(new Operation(Instruction.Load, StorageKind.LocalMemory, h1Lo, Const(baseMem[2])));
                EmitSetup(new Operation(Instruction.Load, StorageKind.LocalMemory, h1Hi, Const(baseMem[3])));
                EmitSetup(new Operation(Instruction.Load, StorageKind.LocalMemory, split, Const(baseMem[4])));
                EmitSetup(new Operation(Instruction.Load, StorageKind.LocalMemory, rawR1, Const(baseMem[5])));

                Operand r0 = rawR0;
                Operand r1 = rawR1;
                if (noWrap != null)
                {
                    r0 = Local();
                    r1 = Local();
                    EmitSetup(new Operation(Instruction.ConditionalSelect, r0, noWrap, rawR0, Const(0)));
                    EmitSetup(new Operation(Instruction.ConditionalSelect, r1, noWrap, rawR1, Const(0)));
                }

                g.H0Lo = h0Lo;
                g.H0Hi = h0Hi;
                g.R0 = r0;
                g.H1Lo = h1Lo;
                g.H1Hi = h1Hi;
                g.Split = split;
                g.R1 = r1;
            }

            int vectorCount = (operation.StorageKind == StorageKind.GlobalMemory && operation.GlobalVectorCount > 1 && operation.GlobalVectorWord == 0)
                ? operation.GlobalVectorCount
                : 1;
            bool guarded = g.MemberCount > 64;
            bool takesZb = !guarded && RawAccessBytes(operation.StorageKind, vectorCount) > 1;
            int offFn = GetRawOffLoadFunction(gtsContext, resourceManager, operation.StorageKind, vectorCount, guarded);

            Operand ret = Local();
            Operation callOp;
            if (takesZb)
            {
                EnsureHoistedZb(gtsContext, mapBinding, node);
                callOp = new(Instruction.Call, ret, Const(offFn), g.H0Lo, g.H0Hi, g.R0, g.H1Lo, g.H1Hi, g.Split, g.R1, Const(member.Delta), gtsContext.HoistedZbLo, gtsContext.HoistedZbHi);
            }
            else
            {
                callOp = new(Instruction.Call, ret, Const(offFn), g.H0Lo, g.H0Hi, g.R0, g.H1Lo, g.H1Hi, g.Split, g.R1, Const(member.Delta));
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
            out Operand resultValue)
        {
            resultValue = null;
            bool isStore = inst.IsAtomic() || inst == Instruction.Store;

            if (!resourceManager.TryGetStorageBufferBinding(result.SbCbSlot, result.SbCbOffset, isStore, out int binding))
            {
                return false;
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

        private static SearchResult FindUniqueBaseAddressCb(GtsContext gtsContext, BasicBlock block, Operand globalAddress, bool needsOffset)
        {
            if (gtsContext.RawOnly) return SearchResult.NotFound;
            globalAddress = Utils.FindLastOperation(globalAddress, block);

            if (TryUnwrapHandle(gtsContext, globalAddress, block, out Operand handleCb))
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

                SearchResult result = TryUnwrapHandle(gtsContext, baseAddr, block, out Operand baseHandleCb)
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
            bool handle1 = TryUnwrapHandle(gtsContext, Utils.FindLastOperation(src1, block), block, out Operand handleCb1);
            bool handle2 = TryUnwrapHandle(gtsContext, Utils.FindLastOperation(src2, block), block, out Operand handleCb2);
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

        // nxnative: a bindless constant buffer read's address is the handle << 4 (InstEmitAmpere.cs ABindlessConstant, the low word: the handle's low word << 4). When the
        // handle is a constant buffer's words (c[0]'s uniform entries, a graphics stage's uniform bank mapped there, or a handle the game pushed into c[24]), the access is traced
        // to them as to an address, with SearchResult.Handle: the host decodes the handle it reads there (nvn_mtl.m NVN_RB_SBUFQ / NVN_RB_SBUFU), and a multi-target helper
        // compares the decoded address and size. Maxwell (NVN1) code has no bindless constant buffers: there a word << 4 is an offset or plain arithmetic, never a handle
        private static bool TryUnwrapHandle(GtsContext gtsContext, Operand value, BasicBlock block, out Operand handleCb)
        {
            handleCb = null;

            if (gtsContext.Ampere &&
                value.AsgOp is Operation shift &&
                shift.Inst == Instruction.ShiftLeft &&
                shift.GetSource(1).Type == OperandType.Constant &&
                shift.GetSource(1).Value == 4)
            {
                Operand source = Utils.FindLastOperation(shift.GetSource(0), block);

                if (source.Type == OperandType.ConstantBuffer)
                {
                    handleCb = source;

                    return true;
                }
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
