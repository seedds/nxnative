using Ryujinx.Graphics.Shader.Instructions;
using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using Ryujinx.Graphics.Shader.StructuredIr;
using System;
using System.Collections.Generic;

namespace Ryujinx.Graphics.Shader.Translation.Optimizations
{
    class BindlessElimination
    {
        private const int NvnTextureBufferIndex = 2;   // nxnative: as BindlessToArray, see TryTableHandle
        private const int NvnSlotArrayLength = 32;      // nxnative: the arrays of GenerateBindlessAccess that are not indexed in the pools
        private const int NvnHandleStride = 8;          // nxnative: c[2] handle stride (dmsh_abi.h DMSH_C2_ROW)
        private const int NvnCombinedTexBase = 0x20;    // nxnative: c[2] combined texture table (dmsh_abi.h DMSH_C2_TEX)
        private const int NvnSeparateTexBase = 0x168;   // nxnative: c[2] separate texture table (dmsh_abi.h DMSH_C2_SEPTEX)
        private const int NvnSeparateSamplerBase = 0x568;   // nxnative: c[2]'s separate sampler table (dmsh_abi.h DMSH_C2_SAMP), 128 slots of 8 bytes; a word there is a sampler handle, never a texture's
        private const int NvnSeparateSamplerEnd = NvnSeparateSamplerBase + NvnHandleStride * 128;

        // nxnative: deferSeveral leaves the reads whose handle merges several constant buffer handles to a second sweep (see TryTableHandle)
        public static void RunPass(BasicBlock block, ResourceManager resourceManager, IGpuAccessor gpuAccessor, bool deferSeveral = false)
        {
            // We can turn a bindless into regular access by recognizing the pattern
            // produced by the compiler for separate texture and sampler.
            // We check for the following conditions:
            // - The handle is a constant buffer value.
            // - The handle is the result of a bitwise OR logical operation.
            // - Both sources of the OR operation comes from a constant buffer.
            LinkedListNode<INode> nextNode;

            for (LinkedListNode<INode> node = block.Operations.First; node != null; node = nextNode)
            {
                nextNode = node.Next;

                if (node.Value is not TextureOperation texOp)
                {
                    continue;
                }

                if ((texOp.Flags & TextureFlags.Bindless) == 0)
                {
                    if (texOp.Set == TextureOperation.SlotQuerySet &&
                        texOp.Inst is Instruction.TextureQuerySize or Instruction.TextureQuerySamples)
                    {
                        LowerMetadataQuery(block, node, texOp, OperandHelper.Const(resourceManager.GetSlotTextureQueryBinding(texOp.Binding)), handle: null, lodSourceIndex: 0);
                    }

                    continue;
                }

                if (TryConvertBindless(block, node, resourceManager, gpuAccessor, texOp))
                {
                    continue;
                }

                TableHandle table = TryTableHandle(block, resourceManager, gpuAccessor, texOp, node, deferSeveral);

                if (table == TableHandle.Deferred)
                {
                    continue;
                }

                bool converted = table == TableHandle.Set && TryConvertBindless(block, node, resourceManager, gpuAccessor, texOp);
                if (!converted && texOp.Inst == Instruction.ImageAtomic && texOp.Flags.HasFlag(TextureFlags.AtomicMetal))
                {
                    // Dynamic 32-bit atomics use the same descriptor IDs as the other image operations. Preserve the instruction's signed type, if known.
                    // With a descriptor-sized operation the format comes from the runtime descriptor. A sign-independent operation can use an unsigned view.
                    // Cyberpunk 2077 loads the handles of 14 engine compute shaders from a table at an address pushed into block 7.
                    if (texOp.Format == TextureFormat.Unknown)
                    {
                        if ((texOp.Flags & TextureFlags.AtomicMask) is TextureFlags.Minimum or TextureFlags.Maximum)
                        {
                            throw new NotSupportedException("Metal image min/max requires known descriptor signedness.");
                        }

                        texOp.Format = TextureFormat.R32Uint;
                    }

                    if (!GenerateBindlessAccess(block, resourceManager, gpuAccessor, texOp, node))
                    {
                        throw new NotSupportedException("Metal image atomics require a statically resolved image handle.");
                    }

                    continue;
                }

                if (!converted &&
                    !GenerateBindlessAccess(block, resourceManager, gpuAccessor, texOp, node))
                {
                    // If we can't do bindless elimination, remove the texture operation.
                    // Set any destination variables to zero.

                    string typeName = texOp.Inst.IsImage()
                        ? texOp.Type.GetGlslImageTypeName(texOp.Format.GetComponentType())
                        : texOp.Type.GlslTextureTypeName;

                    gpuAccessor.Log($"Failed to find handle source for bindless access of type \"{typeName}\".");

                    if (Environment.GetEnvironmentVariable("DMSH_BINDLESS_TRACE") != null)   // nxnative: what the handle is made of, for a diagnosis (dmsh_xlate on one job)
                    {
                        Console.Error.WriteLine($"bindless {typeName} handle: {Describe(texOp.GetSource(0), 0)}");
                    }

                    for (int destIndex = 0; destIndex < texOp.DestsCount; destIndex++)
                    {
                        block.Operations.AddBefore(node, new Operation(Instruction.Copy, texOp.GetDest(destIndex), OperandHelper.Const(0)));
                    }

                    Utils.DeleteNode(node, texOp);
                }
            }
        }

        // nxnative: NVN keeps every texture and image handle in c[2]. When a handle reaches the instruction through phis whose other inputs are not made of c[2]
        // words (undefined, or another value the compiler kept in the same register on a path where the predicated read does not run: float arithmetic, texture
        // results, uniform words), the read can only name a texture those c[2] words give. Unreal's Niagara vertex factories read particle attributes this way, under a
        // predicate (float or half data): GenerateBindlessAccess refuses such a phi, so the read was removed and its result 0 (58,122 reads, 3,197 of FINAL
        // FANTASY RESONANCE's shaders), and its fire and smoke meshes collapsed to a point. Only those phis come here: one GenerateBindlessAccess takes keeps its
        // path. One such handle takes the phi's place. Several (the float and the half buffer reaching one read) give one read each, before this one, and the result is the
        // read whose handle equals the phi's value at run time (the host fills c[2] with the bound handles, or with distinct slot indices for dynamic handle arrays);
        // when none does, the path that got there does not use the result, and the last one is taken. The caller converts this operation as usual.
        // Every use of a handle shares one binding, typed by the instructions that read it, so a candidate that other reads use as a texture of another shape (a 2D array
        // where this read is 2D: two of Unreal's global pixel shaders in FINAL FANTASY RESONANCE) would make the read invalid and is left out. Those reads are converted in a
        // second sweep (deferSeveral), once every other read has registered its texture.
        // A game's own uniform buffer holds other data than handles, so a word of it alone is no handle here, but a texture word ORed with a sampler word of its bank or a constant sampler is one: Unreal
        // Engine 5.4 on the Switch 2 keeps its handles in c[3] and builds them under a guard (R = c[3][a]; R |= c[3][b]) for a read under a guard Utils.FindLastOperation cannot tie to it: !UP0
        // and !P0 with UP0 the vote of P0, P4 and P5 with P5 = P4 && !P1, and P6 and a branch over !P6. The phi then also takes the handle's first word and what the register held before.
        // With the OR unguarded the phi lies on its source, not on the handle.
        // A handle whose words the shader loads from memory on some path (a Load, or a global load GlobalToStorage served through a helper: IsLoaded) is a real
        // bindless access, also as a source of the OR, for an access GenerateBindlessAccess indexes the pools for (pooled: any image, or a sampled texture other than a buffer texture): that reads or writes
        // the resource the handle names whatever its source. Sampled buffer textures keep their candidates for those leaves (their slot arrays take c[2]'s handles only). PRAGMATA's
        // compute shader 02e1292114121308 reads its texture with (an ID from a material record, through the pool table) | constant sampler 0x104, under the guard that loads the ID; the
        // register held c[24] + 0x114 (a pushed buffer address's high word) on the other path, and that word alone was taken as the handle: the host had no slot for it and the dispatch ran
        // without its shader
        private enum TableHandle { None, Set, Deferred }

        // A global load GlobalToStorage served is a copy that keeps the load's storage kind, of its helper's result (or of 0 where it dropped the load): Copy.GlobalMemory(Call)
        private static bool IsLoaded(Operand leaf) => leaf.AsgOp is Operation op && (op.Inst is Instruction.Load or Instruction.Call || (op.Inst == Instruction.Copy && op.StorageKind != StorageKind.None));

        // NVN embeds c[1] in the shader package. A dynamically indexed literal (such as a BRX jump offset) cannot supply a runtime texture handle.
        private static bool IsShaderLiteralLoad(Operation load, ResourceManager resourceManager, IGpuAccessor gpuAccessor)
        {
            return load.StorageKind == StorageKind.ConstantBuffer &&
                   gpuAccessor.QueryConstantBuffer1Size() > 0 &&
                   load.GetSource(0) is { Type: OperandType.Constant } binding &&
                   resourceManager.TryGetConstantBufferSlot(binding.Value, out int slot) && slot == 1;
        }

        private static bool IsPooled(TextureOperation texOp) => texOp.Inst.IsImage() || (texOp.Type & SamplerType.Mask) != SamplerType.TextureBuffer;   // as GenerateBindlessAccess

        private static TableHandle TryTableHandle(BasicBlock block, ResourceManager resourceManager, IGpuAccessor gpuAccessor, TextureOperation texOp, LinkedListNode<INode> node, bool deferSeveral)
        {
            Operand handle = texOp.GetSource(0);

            if (handle.AsgOp is not PhiNode and not Operation { Inst: Instruction.BitwiseOr } || IsBindlessHandleAllowed(handle))
            {
                return TableHandle.None;   // GenerateBindlessAccess takes it, as before (a choice among c[2] words: the dynamic handle arrays of tex_dyn_slots)
            }

            List<(Operand Texture, Operand Sampler)> found = new();

            foreach (Operand leaf in PhiLeaves(handle))
            {
                if (IsTableWord(leaf))
                {
                    AddCandidate(found, leaf, null);
                }
                else if (!texOp.Inst.IsImage() && leaf.AsgOp is Operation orOp && orOp.Inst == Instruction.BitwiseOr)
                {
                    List<Operand> textures = PhiLeaves(orOp.GetSource(0)), samplers = PhiLeaves(orOp.GetSource(1));

                    if (IsPooled(texOp) && (textures.Exists(IsLoaded) || samplers.Exists(IsLoaded)))
                    {
                        return TableHandle.None;   // loaded from memory on some path (above)
                    }

                    foreach (Operand texture in textures)
                    {
                        foreach (Operand sampler in samplers)
                        {
                            (Operand t, Operand sm) = IsSamplerWord(texture) && !IsSamplerWord(sampler) ? (sampler, texture) : (texture, sampler);   // either order, as TryConvertBindless

                            if (IsHandleTextureWord(t) && (IsSameBankWord(sm, t) || (sm.Type == OperandType.Constant && (sm.Value & 0xfffff) == 0)))
                            {
                                AddCandidate(found, t, sm);
                            }
                        }
                    }
                }
                else if (IsPooled(texOp) ? IsLoaded(leaf) :
                    leaf.AsgOp is Operation { Inst: Instruction.Load } load && !IsShaderLiteralLoad(load, resourceManager, gpuAccessor))
                {
                    return TableHandle.None;   // a handle loaded from memory or an input is a real bindless access (GenerateBindlessAccess)
                }
            }

            // A word alone that an ORed candidate also takes is that handle on its way (R = word; R |= other word), not a handle of its own
            found = found.FindAll(candidate => candidate.Sampler != null || !found.Exists(other => other.Sampler != null && (other.Texture.Value == candidate.Texture.Value || other.Sampler.Value == candidate.Texture.Value && other.Sampler.Type == OperandType.ConstantBuffer)));

            if (found.Count > 1)
            {
                if (texOp.Inst.IsImageStore())
                {
                    return TableHandle.None;   // one operation per candidate would store into every candidate
                }

                if (deferSeveral)
                {
                    return TableHandle.Deferred;
                }

                found = found.FindAll(candidate => resourceManager.GetTextureTypes(candidate.Texture.GetCbufSlot(), candidate.Texture.GetCbufOffset(), texOp.Inst.IsImage())
                    .TrueForAll(type => SameShape(type, texOp.Type)));
            }

            if (found.Count == 0)
            {
                return TableHandle.None;
            }

            int last = found.Count - 1;
            Operand[] matches = new Operand[last];
            Operand[][] results = new Operand[last][];

            for (int index = 0; index < last; index++)
            {
                Operand candidate = CandidateHandle(block, node, found[index]);
                Operand[] sources = new Operand[texOp.SourcesCount];
                results[index] = new Operand[texOp.DestsCount];

                for (int srcIndex = 0; srcIndex < sources.Length; srcIndex++)
                {
                    sources[srcIndex] = srcIndex == 0 ? candidate : texOp.GetSource(srcIndex);
                }

                for (int destIndex = 0; destIndex < results[index].Length; destIndex++)
                {
                    results[index][destIndex] = OperandHelper.Local();
                }

                TextureOperation read = new(texOp.Inst, texOp.Type, texOp.Format, texOp.Flags, texOp.Set, texOp.Binding, texOp.Index, results[index], sources);
                LinkedListNode<INode> readNode = block.Operations.AddBefore(node, read);

                if (!TryConvertBindless(block, readNode, resourceManager, gpuAccessor, read))
                {
                    for (int destIndex = 0; destIndex < results[index].Length; destIndex++)
                    {
                        block.Operations.AddBefore(readNode, new Operation(Instruction.Copy, results[index][destIndex], OperandHelper.Const(0)));
                    }

                    Utils.DeleteNode(readNode, read);
                }

                matches[index] = OperandHelper.Local();
                block.Operations.AddBefore(node, new Operation(Instruction.CompareEqual, matches[index], handle, candidate));
            }

            texOp.SetSource(0, CandidateHandle(block, node, found[last]));

            LinkedListNode<INode> after = node;

            for (int destIndex = 0; destIndex < texOp.DestsCount && last > 0; destIndex++)
            {
                Operand dest = texOp.GetDest(destIndex);
                Operand value = OperandHelper.Local();
                texOp.SetDest(destIndex, value);

                for (int index = last - 1; index >= 0; index--)
                {
                    Operand selected = index == 0 ? dest : OperandHelper.Local();
                    after = block.Operations.AddAfter(after, new Operation(Instruction.ConditionalSelect, selected, matches[index], results[index][destIndex], value));
                    value = selected;
                }
            }

            gpuAccessor.Log(found.Count == 1
                ? "Bindless handle taken from the one constant buffer handle among its phi inputs."
                : $"Bindless handle chosen at run time among {found.Count} constant buffer handles of its phi inputs.");

            if (Environment.GetEnvironmentVariable("DMSH_BINDLESS_TRACE") != null)   // nxnative: what the handle was made of, for a diagnosis (dmsh_xlate on one job)
            {
                Console.Error.WriteLine($"bindless handle from {found.Count} phi candidate(s): {Describe(handle, 0)}");
            }

            return TableHandle.Set;
        }

        // Whether a texture of the given type can be read as this instruction's (a 1D texture and a texture buffer are told apart only by the descriptor)
        private static bool SameShape(SamplerType type, SamplerType opType)
        {
            const SamplerType Shape = SamplerType.Mask | SamplerType.Array | SamplerType.Multisample;

            static SamplerType Of(SamplerType t)
            {
                t &= Shape;

                return t == SamplerType.TextureBuffer ? SamplerType.Texture1D : t;
            }

            return Of(type) == Of(opType);
        }

        private static Operand CandidateHandle(BasicBlock block, LinkedListNode<INode> node, (Operand Texture, Operand Sampler) candidate)
        {
            if (candidate.Sampler == null)
            {
                return candidate.Texture;
            }

            Operand combined = OperandHelper.Local();
            block.Operations.AddBefore(node, new Operation(Instruction.BitwiseOr, combined, candidate.Texture, candidate.Sampler));

            return combined;
        }

        private static bool IsTableWord(Operand operand)   // a c[2] word in the texture/image handle tables (not c[2]'s separate sampler table or header words)
        {
            if (operand.Type != OperandType.ConstantBuffer || operand.GetCbufSlot() != NvnTextureBufferIndex) return false;
            int offset = operand.GetCbufOffset() * 4;
            return offset >= NvnCombinedTexBase && offset < NvnSeparateSamplerBase && (offset - NvnCombinedTexBase) % NvnHandleStride == 0;
        }

        // nxnative: a constant-buffer word that can hold an NVN texture handle (c[2]'s texture tables or game uniform buffers c[3..16]).
        // Excludes c[0], c[1] literals, and c[24] push constants so non-handle register values on untaken phi paths cannot synthesize unresolvable static bindings.
        private static bool IsHandleTextureWord(Operand operand)
        {
            if (operand.Type != OperandType.ConstantBuffer) return false;
            int slot = operand.GetCbufSlot();
            if (slot == NvnTextureBufferIndex) return IsTableWord(operand);
            return slot >= Constants.NxFirstUniformSlot && slot < Constants.NxFirstUniformSlot + Constants.NxUniformSlots;
        }

        private static bool IsSamplerWord(Operand operand)
        {
            if (operand.Type != OperandType.ConstantBuffer || operand.GetCbufSlot() != NvnTextureBufferIndex) return false;
            int offset = operand.GetCbufOffset() * 4;
            return offset >= NvnSeparateSamplerBase && offset < NvnSeparateSamplerEnd;
        }

        private static bool IsSameBankWord(Operand operand, Operand word)
        {
            return operand.Type == OperandType.ConstantBuffer && operand.GetCbufSlot() == word.GetCbufSlot();
        }

        private static void AddCandidate(List<(Operand Texture, Operand Sampler)> found, Operand texture, Operand sampler)
        {
            foreach ((Operand t, Operand s) in found)
            {
                if (t.Value == texture.Value && (s == null ? sampler == null : sampler != null && s.Type == sampler.Type && s.Value == sampler.Value))
                {
                    return;
                }
            }

            found.Add((texture, sampler));
        }

        // nxnative: an operand as text for DMSH_BINDLESS_TRACE: constant buffer words, constants, and operations with their sources, four levels deep
        private static string Describe(Operand o, int depth)
        {
            if (o == null) return "null";
            switch (o.Type)
            {
                case OperandType.ConstantBuffer: return $"c[{o.GetCbufSlot()}][0x{o.GetCbufOffset() * 4:x}]";
                case OperandType.Constant: return $"0x{o.Value:x}";
                case OperandType.Undefined: return "undefined";
                case OperandType.Register: return $"r{o.Value}";
            }
            if (depth > 4) return "...";
            if (o.AsgOp is PhiNode phi)
            {
                List<string> parts = new();
                for (int i = 0; i < phi.SourcesCount; i++) parts.Add(Describe(phi.GetSource(i), depth + 1));
                return "phi(" + string.Join(", ", parts) + ")";
            }
            if (o.AsgOp is Operation op)
            {
                List<string> parts = new();
                for (int i = 0; i < op.SourcesCount; i++) parts.Add(Describe(op.GetSource(i), depth + 1));
                string kind = op.StorageKind != StorageKind.None ? "." + op.StorageKind : "";
                return $"{op.Inst}{kind}(" + string.Join(", ", parts) + ")";
            }
            return o.Type.ToString();
        }

        // The values a phi can take, through the phis it merges (each visited once).
        private static List<Operand> PhiLeaves(Operand operand)
        {
            List<Operand> leaves = new();
            HashSet<PhiNode> visited = new();
            Stack<Operand> pending = new();
            pending.Push(operand);

            while (pending.Count > 0)
            {
                Operand current = pending.Pop();

                if (current.AsgOp is PhiNode phi)
                {
                    if (visited.Add(phi))
                    {
                        for (int index = 0; index < phi.SourcesCount; index++)
                        {
                            pending.Push(phi.GetSource(index));
                        }
                    }
                }
                else
                {
                    leaves.Add(current);
                }
            }

            return leaves;
        }

        // nxnative: prove whether a non-pooled fallback handle can only come from c[2]'s texture/sampler tables within slots 0..31.
        // Only then may the host fill c[2] with slot indices and bind slot k at array element k (NVN_RB_TEXD / NVN_RB_SAMPD).
        private static bool IsC2SlotOffset(Operand operand, int tableBase)
        {
            if (operand.Type != OperandType.ConstantBuffer || operand.GetCbufSlot() != NvnTextureBufferIndex) return false;
            int offset = operand.GetCbufOffset() * 4;
            return offset >= tableBase &&
                   offset < tableBase + NvnHandleStride * NvnSlotArrayLength &&
                   (offset - tableBase) % NvnHandleStride == 0;
        }

        private static bool IsC2SlotCombinedTextureWord(Operand operand) => IsC2SlotOffset(operand, NvnCombinedTexBase);
        private static bool IsC2SlotSeparateTextureWord(Operand operand) => IsC2SlotOffset(operand, NvnSeparateTexBase);
        private static bool IsC2SlotSeparateSamplerWord(Operand operand) => IsC2SlotOffset(operand, NvnSeparateSamplerBase);

        private static Operand UnwrapCopyAndMask(Operand operand, uint mask)
        {
            HashSet<INode> visited = null;
            while (operand.AsgOp is Operation op)
            {
                if (op.Inst == Instruction.Copy && op.StorageKind == StorageKind.None)
                {
                    visited ??= new();
                    if (!visited.Add(op)) break;
                    operand = op.GetSource(0);
                    continue;
                }

                if (mask != 0 && op.Inst == Instruction.BitwiseAnd)
                {
                    Operand s0 = op.GetSource(0), s1 = op.GetSource(1);
                    if (s0.Type == OperandType.Constant && (uint)s0.Value == mask)
                    {
                        visited ??= new();
                        if (!visited.Add(op)) break;
                        operand = s1;
                        continue;
                    }
                    if (s1.Type == OperandType.Constant && (uint)s1.Value == mask)
                    {
                        visited ??= new();
                        if (!visited.Add(op)) break;
                        operand = s0;
                        continue;
                    }
                }

                break;
            }

            return operand;
        }

        private static List<Operand> C2SlotLeaves(Operand operand, uint mask = 0)
        {
            List<Operand> leaves = new();
            HashSet<INode> visited = new();
            Stack<Operand> pending = new();
            pending.Push(operand);

            while (pending.Count > 0)
            {
                Operand current = UnwrapCopyAndMask(pending.Pop(), mask);

                if (current.AsgOp is PhiNode phi)
                {
                    if (visited.Add(phi))
                    {
                        for (int index = 0; index < phi.SourcesCount; index++)
                        {
                            pending.Push(phi.GetSource(index));
                        }
                    }
                }
                else
                {
                    leaves.Add(current);
                }
            }

            return leaves;
        }

        private static bool AllC2LeavesMatch(Operand operand, Func<Operand, bool> predicate, uint mask)
        {
            bool any = false;
            foreach (Operand leaf in C2SlotLeaves(operand, mask))
            {
                if (leaf.Type == OperandType.Undefined) continue;
                if (!predicate(leaf)) return false;
                any = true;
            }
            return any;
        }

        private static bool IsC2SlotHandle(Operand handle)
        {
            bool any = false;
            foreach (Operand leaf in C2SlotLeaves(handle))
            {
                if (leaf.Type == OperandType.Undefined) continue;

                Operand bare = UnwrapCopyAndMask(leaf, 0xfffff);
                if (IsC2SlotCombinedTextureWord(bare) || IsC2SlotSeparateTextureWord(bare))
                {
                    any = true;
                    continue;
                }

                if (leaf.AsgOp is Operation { Inst: Instruction.BitwiseOr } orOp)
                {
                    Operand s0 = orOp.GetSource(0), s1 = orOp.GetSource(1);
                    bool matched = (AllC2LeavesMatch(s0, IsC2SlotSeparateTextureWord, 0xfffff) && AllC2LeavesMatch(s1, IsC2SlotSeparateSamplerWord, 0xfff00000)) ||
                                   (AllC2LeavesMatch(s1, IsC2SlotSeparateTextureWord, 0xfffff) && AllC2LeavesMatch(s0, IsC2SlotSeparateSamplerWord, 0xfff00000));
                    if (matched)
                    {
                        any = true;
                        continue;
                    }
                }

                return false;
            }

            return any;
        }

        private static bool GenerateBindlessAccess(
            BasicBlock block,
            ResourceManager resourceManager,
            IGpuAccessor gpuAccessor,
            TextureOperation texOp,
            LinkedListNode<INode> node)
        {
            if (!gpuAccessor.QueryHostSupportsSeparateSampler())
            {
                // We depend on combining samplers and textures in the shader being supported for this.

                return false;
            }

            Operand bindlessHandle = texOp.GetSource(0);

            // nxnative: a sampled texture other than a buffer texture indexes the game's whole texture and sampler pools (dmsh_reflect.py pool_arrays, nvn_mtl.m pool_gpu), and any
            // non-atomic image (2D, 3D, array, cube, 1D or buffer image, whether its handle comes from c2, a uniform buffer, memory or arithmetic) indexes the image pool by ID
            // (nvn_mtl.m img_pool_gpu). Only sampled buffer textures keep arrays of NvnSlotArrayLength, which the replay binds slot by slot when proven to come only from c[2] slots < 32
            bool pooled = IsPooled(texOp);

            // nxnative: a pooled access takes its handle from any source. Its texture / image ID indexes the pool as the GPU's does, so where the handle comes from does not matter;
            // a handle the shader computes (RE Engine: a heap index from game memory or a uniform buffer, clamped to its range and ORed with a sampler ID) or loads from memory
            // (The Duskbloods' GXFogVolume_* fog volume) was deleted or clamped to 31 before. Sampled buffer-texture slot arrays keep Ryujinx's limit: the replay binds them only when proven c[2]-only
            if (!pooled && !IsBindlessHandleAllowed(bindlessHandle))
            {
                return false;
            }

            bool c2Slots = !pooled && IsC2SlotHandle(bindlessHandle);

            if (pooled && gpuAccessor.QueryTextureArrayLengthFromPool() > NvnSlotArrayLength &&
                texOp.Inst is Instruction.TextureQuerySize or Instruction.TextureQuerySamples)
            {
                LowerPoolQuery(block, resourceManager, texOp, node, bindlessHandle);
                return true;
            }

            Operand textureHandle = OperandHelper.Local();
            Operand samplerHandle = OperandHelper.Local();
            Operand textureIndex = OperandHelper.Local();

            block.Operations.AddBefore(node, new Operation(Instruction.BitwiseAnd, textureHandle, bindlessHandle, OperandHelper.Const(0xfffff)));
            block.Operations.AddBefore(node, new Operation(Instruction.ShiftRightU32, samplerHandle, bindlessHandle, OperandHelper.Const(20)));

            int texturePoolLength = pooled ? Math.Max(BindlessToArray.MinimumArrayLength, gpuAccessor.QueryTextureArrayLengthFromPool()) : NvnSlotArrayLength;

            block.Operations.AddBefore(node, new Operation(Instruction.MinimumU32, textureIndex, textureHandle, OperandHelper.Const(texturePoolLength - 1)));

            texOp.SetSource(0, textureIndex);

            bool hasSampler = !texOp.Inst.IsImage();

            // A pooled wrapped 1D fetch can name a native buffer or a 1D texture.
            // Keep its binding separate so Metal can select by the live descriptor.
            int poolHandle = TextureHandle.PackOffsets(
                pooled && texOp.Flags.HasFlag(TextureFlags.RowWrap) ? 1 : 0, 0, TextureHandleType.Direct);
            SetBindingPair textureSetAndBinding = resourceManager.GetTextureOrImageBinding(
                texOp.Inst,
                texOp.Type,
                texOp.Format,
                texOp.Flags & ~TextureFlags.Bindless,
                0,
                poolHandle,
                texturePoolLength,
                hasSampler);

            if (!pooled)
            {
                resourceManager.NoteDynamicSlotArray(textureSetAndBinding, c2Slots);
            }

            if (hasSampler)
            {
                Operand samplerIndex = OperandHelper.Local();

                int samplerPoolLength = pooled ? Math.Max(BindlessToArray.MinimumArrayLength, gpuAccessor.QuerySamplerArrayLengthFromPool()) : NvnSlotArrayLength;

                block.Operations.AddBefore(node, new Operation(Instruction.MinimumU32, samplerIndex, samplerHandle, OperandHelper.Const(samplerPoolLength - 1)));

                texOp.InsertSource(1, samplerIndex);

                SetBindingPair samplerSetAndBinding = resourceManager.GetTextureOrImageBinding(
                    texOp.Inst,
                    SamplerType.None,
                    texOp.Format,
                    TextureFlags.None,
                    0,
                    TextureHandle.PackOffsets(0, 0, TextureHandleType.Direct),
                    samplerPoolLength);

                if (!pooled)
                {
                    resourceManager.NoteDynamicSlotArray(samplerSetAndBinding, c2Slots);
                }

                texOp.TurnIntoArray(textureSetAndBinding, samplerSetAndBinding);
            }
            else
            {
                texOp.TurnIntoArray(textureSetAndBinding);
            }

            return true;
        }

        // TXQ gets the shape from the descriptor. A handle loaded at run time can name any texture target,
        // and a static query-only slot with no other instruction has no shape in the shader.
        // The host's view metadata (DMSH_TEX_QUERY_* in dmsh_abi.h) has six u32 words per row:
        // pool mode (handle != null) reads row min(id, buf[0]) at 1 + index * 6; per-slot mode reads words 0..5.
        private static void LowerPoolQuery(
            BasicBlock block,
            ResourceManager resourceManager,
            TextureOperation query,
            LinkedListNode<INode> node,
            Operand handle)
        {
            LowerMetadataQuery(block, node, query, OperandHelper.Const(resourceManager.GetTextureQueryBinding()), handle, lodSourceIndex: 1);
        }

        private static void LowerMetadataQuery(
            BasicBlock block,
            LinkedListNode<INode> node,
            TextureOperation query,
            Operand binding,
            Operand handle,
            int lodSourceIndex)
        {
            Operand Const(int value) => OperandHelper.Const(value);

            Operand Emit(Instruction inst, params Operand[] args)
            {
                Operand dest = OperandHelper.Local();
                block.Operations.AddBefore(node, new Operation(inst, dest, args));
                return dest;
            }

            Operand Read(Operand word)
            {
                Operand dest = OperandHelper.Local();
                block.Operations.AddBefore(node, new Operation(Instruction.Load, StorageKind.StorageBuffer, dest, binding, Const(0), word));
                return dest;
            }

            Operand row = null;
            if (handle != null)
            {
                Operand id = Emit(Instruction.BitwiseAnd, handle, Const(0xfffff));
                Operand index = Emit(Instruction.MinimumU32, id, Read(Const(0)));
                row = Emit(Instruction.Multiply, index, Const(6));
            }

            Operand At(int field) => row != null ? Read(Emit(Instruction.Add, row, Const(1 + field))) : Read(Const(field));

            Operand result;
            if (query.Inst == Instruction.TextureQuerySamples)
            {
                result = At(4);
            }
            else if (query.Index == 3)
            {
                result = At(3);
            }
            else
            {
                Operand lod = query.GetSource(lodSourceIndex);
                Operand dimension = At(query.Index);
                Operand mipped = Emit(Instruction.BitwiseAnd, At(5), Const(1 << query.Index));
                Operand shift = Emit(Instruction.ConditionalSelect, Emit(Instruction.CompareNotEqual, mipped, Const(0)),
                    Emit(Instruction.MinimumU32, lod, Const(31)), Const(0));
                Operand size = Emit(Instruction.MaximumU32, Emit(Instruction.ShiftRightU32, dimension, shift), Const(1));
                Operand valid = Emit(Instruction.CompareLessU32, lod, At(3));
                result = Emit(Instruction.ConditionalSelect, valid, size, Const(0));
            }

            Operand dest = query.Dest;
            block.Operations.AddBefore(node, new Operation(Instruction.Copy, dest, result));
            Utils.DeleteNode(node, query);
        }

        private static bool IsBindlessHandleAllowed(Operand bindlessHandle)
        {
            // nxnative: inspect all leaves across nested phis rather than blindly accepting nested PhiNodes, so a phi carrying non-handle register values
            // on an untaken path falls through to TryTableHandle instead of reaching GenerateBindlessAccess as an unproven cb0_40000000 array.
            if (IsC2SlotHandle(bindlessHandle))
            {
                return true;
            }

            List<Operand> leaves = PhiLeaves(bindlessHandle);

            if (leaves.Count == 0)
            {
                return false;
            }

            foreach (Operand leaf in leaves)
            {
                if (!IsBindlessAccessAllowed(leaf))
                {
                    return false;
                }
            }

            return true;
        }

        private static bool IsBindlessAccessAllowed(Operand bindlessHandle)
        {
            if (bindlessHandle.Type == OperandType.ConstantBuffer)
            {
                // Bindless access with handles from constant buffer is allowed.

                return true;
            }

            if (bindlessHandle.AsgOp is not Operation handleOp ||
                handleOp.Inst != Instruction.Load ||
                (handleOp.StorageKind != StorageKind.Input && handleOp.StorageKind != StorageKind.StorageBuffer))
            {
                // Right now, we only allow bindless access when the handle comes from a shader input or storage buffer.
                // This is an artificial limitation to prevent it from being used in cases where it
                // would have a large performance impact of loading all textures in the pool.
                // It might be removed in the future, if we can mitigate the performance impact.

                return false;
            }

            return true;
        }

        // nxnative: a fixed word loaded through compute's c0 uniform-address table is the same handle word as c[3 + slot][offset]. Resolve only its binding provenance here;
        // ordinary storage reads and dynamically indexed words keep their existing paths, and the original load is not rewritten for any other use.
        private static Operand UniformHandleWord(Operand source, ResourceManager resourceManager)
        {
            if (source.AsgOp is not Operation { Inst: Instruction.Load, StorageKind: StorageKind.StorageBuffer, SourcesCount: 3 } load ||
                load.GetSource(0).Type != OperandType.Constant || load.GetSource(1).Type != OperandType.Constant || load.GetSource(1).Value != 0 ||
                !resourceManager.TryGetComputeUniformSlot(load.GetSource(0).Value, out int slot) || slot >= Constants.NxUniformSlots) return source;

            Operand offset = load.GetSource(2);
            // GlobalToStorage emits a byte offset >> 2 before the next constant-folding sweep.
            if (offset.AsgOp is Operation { Inst: Instruction.ShiftRightU32 } shift &&
                shift.GetSource(0).Type == OperandType.Constant && shift.GetSource(1).Type == OperandType.Constant && shift.GetSource(1).Value == 2)
            {
                offset = OperandHelper.Const((int)((uint)shift.GetSource(0).Value >> 2));
            }

            return offset.Type == OperandType.Constant && (uint)offset.Value < Constants.ConstantBufferSize / 4
                ? OperandHelper.Cbuf(Constants.NxFirstUniformSlot + slot, offset.Value) : source;
        }

        private static bool TryConvertBindless(BasicBlock block, LinkedListNode<INode> node, ResourceManager resourceManager, IGpuAccessor gpuAccessor, TextureOperation texOp)
        {
            if (texOp.Inst == Instruction.TextureSample || texOp.Inst.IsTextureQuery())
            {
                Operand bindlessHandle = texOp.GetSource(0);

                // In some cases the compiler uses a shuffle operation to get the handle,
                // for some textureGrad implementations. In those cases, we can skip the shuffle.
                if (bindlessHandle.AsgOp is Operation shuffleOp && shuffleOp.Inst == Instruction.Shuffle)
                {
                    bindlessHandle = shuffleOp.GetSource(0);
                }

                bindlessHandle = UniformHandleWord(Utils.FindLastOperation(bindlessHandle, block), resourceManager);

                // Some instructions do not encode an accurate sampler type:
                // - Most instructions uses the same type for 1D and Buffer.
                // - Query instructions may not have any type.
                // For those cases, we need to try getting the type from current GPU state,
                // as long bindless elimination is successful and we know where the texture descriptor is located.
                bool rewriteSamplerType =
                    texOp.Type == SamplerType.TextureBuffer ||
                    texOp.Inst == Instruction.TextureQuerySamples ||
                    texOp.Inst == Instruction.TextureQuerySize;

                if (bindlessHandle.Type == OperandType.ConstantBuffer)
                {
                    SetHandle(
                        block,
                        node,
                        resourceManager,
                        gpuAccessor,
                        texOp,
                        bindlessHandle.GetCbufOffset(),
                        bindlessHandle.GetCbufSlot(),
                        rewriteSamplerType,
                        isImage: false);

                    return true;
                }

                if (!TryGetOperation(bindlessHandle.AsgOp, out Operation handleCombineOp))
                {
                    return false;
                }

                if (handleCombineOp.Inst != Instruction.BitwiseOr)
                {
                    return false;
                }

                Operand src0 = UniformHandleWord(Utils.FindLastOperation(handleCombineOp.GetSource(0), block), resourceManager);
                Operand src1 = UniformHandleWord(Utils.FindLastOperation(handleCombineOp.GetSource(1), block), resourceManager);

                // For cases where we have a constant, ensure that the constant is always
                // the second operand.
                // Since this is a commutative operation, both are fine,
                // and having a "canonical" representation simplifies some checks below.
                if (src0.Type == OperandType.Constant && src1.Type != OperandType.Constant)
                {
                    (src0, src1) = (src1, src0);
                }

                // nxnative: the compiler ORs the two words in either order (Star Fox: the sampler word first in 62 pixel shaders, which named the sampler's word as the texture,
                // a binding with no slot). A word in c[2]'s separate sampler table is the sampler, the other the texture
                if (IsSamplerWord(src0) && !IsSamplerWord(src1))
                {
                    (src0, src1) = (src1, src0);
                }

                TextureHandleType handleType = TextureHandleType.SeparateSamplerHandle;

                // Try to match the following patterns:
                // Masked pattern:
                //  - samplerHandle = samplerHandle & 0xFFF00000;
                //  - textureHandle = textureHandle & 0xFFFFF;
                //  - combinedHandle = samplerHandle | textureHandle;
                //  Where samplerHandle and textureHandle comes from a constant buffer.
                // Shifted pattern:
                //  - samplerHandle = samplerId << 20;
                //  - combinedHandle = samplerHandle | textureHandle;
                //  Where samplerId and textureHandle comes from a constant buffer.
                // Constant pattern:
                //  - combinedHandle = samplerHandleConstant | textureHandle;
                //  Where samplerHandleConstant is a constant value, and textureHandle comes from a constant buffer.
                if (src0.AsgOp is Operation src0AsgOp)
                {
                    if (src1.AsgOp is Operation src1AsgOp &&
                        src0AsgOp.Inst == Instruction.BitwiseAnd &&
                        src1AsgOp.Inst == Instruction.BitwiseAnd)
                    {
                        src0 = GetSourceForMaskedHandle(src0AsgOp, 0xFFFFF, resourceManager);
                        src1 = GetSourceForMaskedHandle(src1AsgOp, 0xFFF00000, resourceManager);

                        // The OR operation is commutative, so we can also try to swap the operands to get a match.
                        if (src0 == null || src1 == null)
                        {
                            src0 = GetSourceForMaskedHandle(src1AsgOp, 0xFFFFF, resourceManager);
                            src1 = GetSourceForMaskedHandle(src0AsgOp, 0xFFF00000, resourceManager);
                        }

                        if (src0 == null || src1 == null)
                        {
                            return false;
                        }
                    }
                    else if (src0AsgOp.Inst == Instruction.ShiftLeft)
                    {
                        Operand shift = src0AsgOp.GetSource(1);

                        if (shift.Type == OperandType.Constant && shift.Value == 20)
                        {
                            src0 = src1;
                            src1 = src0AsgOp.GetSource(0);
                            handleType = TextureHandleType.SeparateSamplerId;
                        }
                    }
                }
                else if (src1.AsgOp is Operation src1AsgOp && src1AsgOp.Inst == Instruction.ShiftLeft)
                {
                    Operand shift = src1AsgOp.GetSource(1);

                    if (shift.Type == OperandType.Constant && shift.Value == 20)
                    {
                        src1 = src1AsgOp.GetSource(0);
                        handleType = TextureHandleType.SeparateSamplerId;
                    }
                }
                else if (src1.Type == OperandType.Constant && (src1.Value & 0xfffff) == 0)
                {
                    handleType = TextureHandleType.SeparateConstantSamplerHandle;
                }

                src0 = UniformHandleWord(src0, resourceManager);
                src1 = UniformHandleWord(src1, resourceManager);

                if (src0.Type != OperandType.ConstantBuffer)
                {
                    return false;
                }

                if (handleType == TextureHandleType.SeparateConstantSamplerHandle)
                {
                    SetHandle(
                        block,
                        node,
                        resourceManager,
                        gpuAccessor,
                        texOp,
                        TextureHandle.PackOffsets(src0.GetCbufOffset(), (src1.Value >> 20) & 0xfff, handleType),
                        TextureHandle.PackSlots(src0.GetCbufSlot(), 0),
                        rewriteSamplerType,
                        isImage: false);

                    return true;
                }
                else if (src1.Type == OperandType.ConstantBuffer)
                {
                    SetHandle(
                        block,
                        node,
                        resourceManager,
                        gpuAccessor,
                        texOp,
                        TextureHandle.PackOffsets(src0.GetCbufOffset(), src1.GetCbufOffset(), handleType),
                        TextureHandle.PackSlots(src0.GetCbufSlot(), src1.GetCbufSlot()),
                        rewriteSamplerType,
                        isImage: false);

                    return true;
                }
            }
            else if (texOp.Inst.IsImage())
            {
                Operand src0 = UniformHandleWord(Utils.FindLastOperation(texOp.GetSource(0), block), resourceManager);

                if (src0.Type == OperandType.ConstantBuffer)
                {
                    int cbufOffset = src0.GetCbufOffset();
                    int cbufSlot = src0.GetCbufSlot();

                    if (texOp.Format == TextureFormat.Unknown)
                    {
                        if (texOp.Inst == Instruction.ImageAtomic)
                        {
                            texOp.Format = ShaderProperties.GetTextureFormatAtomic(gpuAccessor, cbufOffset, cbufSlot,
                                strict: texOp.Flags.HasFlag(TextureFlags.AtomicMetal));
                        }
                        else
                        {
                            texOp.Format = ShaderProperties.GetTextureFormat(gpuAccessor, cbufOffset, cbufSlot);
                        }
                    }

                    bool rewriteSamplerType = texOp.Type == SamplerType.TextureBuffer;

                    SetHandle(block, node, resourceManager, gpuAccessor, texOp, cbufOffset, cbufSlot, rewriteSamplerType, isImage: true);

                    return true;
                }
            }

            return false;
        }

        private static bool TryGetOperation(INode asgOp, out Operation outOperation)
        {
            if (asgOp is PhiNode phi)
            {
                // If we have a phi, let's check if all inputs are effectively the same value.
                // If so, we can "see through" the phi and pick any of the inputs (since they are all the same).
                // nxnative: the inputs are gathered through the phis they come from, as a loop makes (a handle kept in a loop variable
                // reaches the phi from the loop's own phi). Upstream compared the phi's direct inputs only and gave up on such handles.

                Operand firstSrc = null;
                HashSet<PhiNode> visited = new();
                Stack<PhiNode> pending = new();
                pending.Push(phi);

                while (pending.Count > 0)
                {
                    PhiNode current = pending.Pop();

                    if (!visited.Add(current))
                    {
                        continue;
                    }

                    for (int index = 0; index < current.SourcesCount; index++)
                    {
                        Operand src = current.GetSource(index);

                        if (src.AsgOp is PhiNode srcPhi)
                        {
                            pending.Push(srcPhi);
                        }
                        else if (firstSrc == null)
                        {
                            firstSrc = src;
                        }
                        else if (!IsSameOperand(firstSrc, src))
                        {
                            outOperation = null;

                            return false;
                        }
                    }
                }

                if (firstSrc == null)
                {
                    outOperation = null;

                    return false;
                }

                asgOp = firstSrc.AsgOp;
            }

            if (asgOp is Operation operation)
            {
                outOperation = operation;

                return true;
            }

            outOperation = null;

            return false;
        }

        private static bool IsSameOperand(Operand x, Operand y)
        {
            if (x == y)
            {
                return true;
            }

            if (x.Type == y.Type && x.Type == OperandType.LocalVariable)
            {
                // nxnative: the second source may also be the same constant (a constant sampler ORed into a texture handle).
                return x.AsgOp is Operation xOp &&
                    y.AsgOp is Operation yOp &&
                    xOp.Inst == Instruction.BitwiseOr &&
                    yOp.Inst == Instruction.BitwiseOr &&
                    AreBothEqualConstantBuffers(xOp.GetSource(0), yOp.GetSource(0)) &&
                    (AreBothEqualConstantBuffers(xOp.GetSource(1), yOp.GetSource(1)) || AreBothEqualConstants(xOp.GetSource(1), yOp.GetSource(1)));
            }

            return false;
        }

        private static bool AreBothEqualConstantBuffers(Operand x, Operand y)
        {
            return x.Type == y.Type && x.Value == y.Value && x.Type == OperandType.ConstantBuffer;
        }

        private static bool AreBothEqualConstants(Operand x, Operand y)
        {
            return x.Type == y.Type && x.Value == y.Value && x.Type == OperandType.Constant;
        }

        private static Operand GetSourceForMaskedHandle(Operation asgOp, uint mask, ResourceManager resourceManager)
        {
            // Assume it was already checked that the operation is bitwise AND.

            Operand src0 = UniformHandleWord(asgOp.GetSource(0), resourceManager);
            Operand src1 = UniformHandleWord(asgOp.GetSource(1), resourceManager);

            if (src0.Type == OperandType.ConstantBuffer && src1.Type == OperandType.ConstantBuffer)
            {
                // We can't check if the mask matches here as both operands are from a constant buffer.
                // Be optimistic and assume it matches. Avoid constant buffer 1 as official drivers
                // uses this one to store compiler constants.

                return src0.GetCbufSlot() == 1 ? src1 : src0;
            }
            else if (src0.Type == OperandType.ConstantBuffer && src1.Type == OperandType.Constant)
            {
                if ((uint)src1.Value == mask)
                {
                    return src0;
                }
            }
            else if (src0.Type == OperandType.Constant && src1.Type == OperandType.ConstantBuffer)
            {
                if ((uint)src0.Value == mask)
                {
                    return src1;
                }
            }

            return null;
        }

        private static void SetHandle(
            BasicBlock block,
            LinkedListNode<INode> node,
            ResourceManager resourceManager,
            IGpuAccessor gpuAccessor,
            TextureOperation texOp,
            int cbufOffset,
            int cbufSlot,
            bool rewriteSamplerType,
            bool isImage)
        {
            if (rewriteSamplerType)
            {
                if (texOp.Inst is Instruction.TextureQuerySize or Instruction.TextureQuerySamples)
                {
                    int metaSlot = gpuAccessor.QueryTextureMetadataSlot(cbufOffset, cbufSlot);
                    if (metaSlot >= 0)
                    {
                        LowerMetadataQuery(block, node, texOp, OperandHelper.Const(resourceManager.GetSlotTextureQueryBinding(metaSlot)), handle: null, lodSourceIndex: 1);
                        return;
                    }
                }

                SamplerType newType = gpuAccessor.QuerySamplerType(cbufOffset, cbufSlot);

                if (texOp.Inst.IsTextureQuery())
                {
                    texOp.Type = newType;
                }
                else if (texOp.Type == SamplerType.TextureBuffer && newType == SamplerType.Texture1D)
                {
                    int coordsCount = 2;

                    if (InstEmit.Sample1DAs2D)
                    {
                        newType = SamplerType.Texture2D;
                        texOp.InsertSource(coordsCount++, OperandHelper.Const(0));
                    }

                    if (!isImage &&
                        (texOp.Flags & TextureFlags.IntCoords) != 0 &&
                        (texOp.Flags & TextureFlags.LodLevel) == 0)
                    {
                        // IntCoords textures must always have explicit LOD.
                        texOp.SetLodLevelFlag();
                        texOp.InsertSource(coordsCount, OperandHelper.Const(0));
                    }

                    texOp.Type = newType;
                }
            }

            SetBindingPair setAndBinding = resourceManager.GetTextureOrImageBinding(
                texOp.Inst,
                texOp.Type,
                texOp.Format,
                texOp.Flags & ~TextureFlags.Bindless,
                cbufSlot,
                cbufOffset);

            texOp.SetBinding(setAndBinding);
        }
    }
}
