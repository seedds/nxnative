using Ryujinx.Common;
using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using Ryujinx.Graphics.Shader.StructuredIr;
using System;
using System.Collections.Generic;
using System.Globalization;

namespace Ryujinx.Graphics.Shader.Translation
{
    class ResourceManager
    {
        // Those values are used if the shader as local or shared memory access,
        // but for some reason the supplied size was 0.
        private const int DefaultLocalMemorySize = 128;
        private const int DefaultSharedMemorySize = 4096;

        private static readonly string[] _stagePrefixes = new string[] { "cp", "vp", "tcp", "tep", "gp", "fp" };

        private readonly IGpuAccessor _gpuAccessor;
        private readonly ShaderStage _stage;
        private readonly string _stagePrefix;

        private readonly SetBindingPair[] _cbSlotToBindingMap;
        private readonly SetBindingPair[] _sbSlotToBindingMap;
        private uint _sbSlotWritten;
        private uint _sbSlotBounded;   // nxnative: TranslationFlags.MetalStorageBounds
        private int _textureQueryBinding = -1;
        private int _ttuStateMemoryId = -1;

        private readonly Dictionary<int, int> _sbSlots;
        private readonly Dictionary<int, int> _sbSlotsReverse;

        private readonly HashSet<int> _usedConstantBufferBindings;

        private readonly record struct TextureInfo(int CbufSlot, int Handle, int ArrayLength, bool Separate, SamplerType Type, TextureFormat Format);

        private struct TextureMeta
        {
            public int Set;
            public int Binding;
            public bool AccurateType;
            public SamplerType Type;
            public TextureUsageFlags UsageFlags;
        }

        private readonly Dictionary<TextureInfo, TextureMeta> _usedTextures;
        private readonly Dictionary<TextureInfo, TextureMeta> _usedImages;
        private readonly Dictionary<SetBindingPair, bool> _c2SlotArrays;   // nxnative: true iff every access through this non-pooled fallback array uses only c[2] slots < 32

        public int LocalMemoryId { get; private set; }
        public int SharedMemoryId { get; private set; }

        public int LocalVertexDataMemoryId { get; private set; }
        public int LocalTopologyRemapMemoryId { get; private set; }
        public int LocalVertexIndexVertexRateMemoryId { get; private set; }
        public int LocalVertexIndexInstanceRateMemoryId { get; private set; }
        public int LocalGeometryOutputVertexCountMemoryId { get; private set; }
        public int LocalGeometryOutputIndexCountMemoryId { get; private set; }
        public int LocalGeometryPrimitiveOpenMemoryId { get; private set; }

        public ShaderProperties Properties { get; }

        // nxnative: ray-tracing programs make thousands of raw accesses per function; their helpers then load the gmem header (GlobalToStorage)

        public bool RawHelpersLoadHeader { get; set; }

        public ResourceReservations Reservations { get; }

        // nxnative: TranslationFlags.MetalUniformBounds
        public bool UniformBounds { get; set; }

        // nxnative: TranslationFlags.MetalBufferImageBias
        public bool BufferImageBias { get; set; }

        // nxnative: TranslationFlags.MetalStorageBounds
        public bool StorageBounds { get; set; }

        public ResourceManager(ShaderStage stage, IGpuAccessor gpuAccessor, ResourceReservations reservations = null)
        {
            _gpuAccessor = gpuAccessor;
            Properties = new();
            Reservations = reservations;
            _stage = stage;
            _stagePrefix = GetShaderStagePrefix(stage);

            // Constant buffer banks 0-17 (Maxwell's), 24: NVN2's push constants (c[24]), 25: the uniform slots' sizes (Constants.NxUniformSizesBank), 26: the
            // buffer images' offsets (Constants.NxBufferImageBiasBank), and 27: the storage buffers' lengths (Constants.NxStorageLengthsBank)
            _cbSlotToBindingMap = new SetBindingPair[Constants.NxStorageLengthsBank + 1];
            // Storage buffers the global-to-storage pass found: the stage's storage buffer table and, for compute, its uniform buffer address table (NVN 16 + 16 slots)
            _sbSlotToBindingMap = new SetBindingPair[32];
            _cbSlotToBindingMap.AsSpan().Fill(new(-1, -1));
            _sbSlotToBindingMap.AsSpan().Fill(new(-1, -1));

            _sbSlots = new();
            _sbSlotsReverse = new();

            _usedConstantBufferBindings = new();

            _usedTextures = new();
            _usedImages = new();
            _c2SlotArrays = new();

            Properties.AddOrUpdateConstantBuffer(new(BufferLayout.Std140, 0, SupportBuffer.Binding, "support_buffer", SupportBuffer.GetStructureType()));

            LocalMemoryId = -1;
            SharedMemoryId = -1;
        }

        public void SetCurrentLocalMemory(int size, bool isUsed)
        {
            if (isUsed)
            {
                if (size <= 0)
                {
                    size = DefaultLocalMemorySize;
                }

                MemoryDefinition lmem = new MemoryDefinition("local_memory", AggregateType.Array | AggregateType.U32, BitUtils.DivRoundUp(size, sizeof(uint)));

                LocalMemoryId = Properties.AddLocalMemory(lmem);
            }
            else
            {
                LocalMemoryId = -1;
            }
        }

        public void SetCurrentSharedMemory(int size, bool isUsed)
        {
            if (isUsed)
            {
                if (size <= 0)
                {
                    size = DefaultSharedMemorySize;
                }

                MemoryDefinition smem = new MemoryDefinition("shared_memory", AggregateType.Array | AggregateType.U32, BitUtils.DivRoundUp(size, sizeof(uint)));

                SharedMemoryId = Properties.AddSharedMemory(smem);
            }
            else
            {
                SharedMemoryId = -1;
            }
        }

        // nxnative: the scratch of Ampere HMMA (InstEmitAmpereTensor.AHmma, helper dmsh_hmma16816_f16): a shared memory of its own, 256 words for each subgroup of the
        // workgroup, made the first time an HMMA needs it
        public int HmmaScratchMemoryId { get; private set; } = -1;

        public int GetHmmaScratchMemoryId(int subgroups)
        {
            if (HmmaScratchMemoryId < 0)
            {
                HmmaScratchMemoryId = Properties.AddSharedMemory(new MemoryDefinition("hmma_scratch", AggregateType.Array | AggregateType.U32, 256 * subgroups));
            }

            return HmmaScratchMemoryId;
        }

        // nxnative: a mesh shader's stage input (ISBERD modes 0x30 / 0x34 / 0x38, the payload its task wrote) as a shared memory of its own, when the job keeps it apart from stage_memory
        // (QueryAmpereStageInputWords). dmsh_meshstage.py backs it with the device buffer the task stored its payload in: Metal holds an object payload to 16 KB and threadgroup memory to 32 KB
        public int StageInputMemoryId { get; private set; } = -1;

        public int GetStageInputMemoryId(int words)
        {
            if (StageInputMemoryId < 0)
            {
                StageInputMemoryId = Properties.AddSharedMemory(new MemoryDefinition("dm_stage_in", AggregateType.Array | AggregateType.U32, words));
            }

            return StageInputMemoryId;
        }

        public void SetVertexAsComputeLocalMemories(ShaderStage stage, InputTopology inputTopology)
        {
            LocalVertexDataMemoryId = AddMemoryDefinition("local_vertex_data", AggregateType.Array | AggregateType.FP32, Reservations.OutputSizePerInvocation);

            if (stage == ShaderStage.Vertex)
            {
                LocalVertexIndexVertexRateMemoryId = AddMemoryDefinition("local_vertex_index_vr", AggregateType.U32);
                LocalVertexIndexInstanceRateMemoryId = AddMemoryDefinition("local_vertex_index_ir", AggregateType.U32);
            }
            else if (stage == ShaderStage.Geometry)
            {
                LocalTopologyRemapMemoryId = AddMemoryDefinition("local_topology_remap", AggregateType.Array | AggregateType.U32, inputTopology.InputVertexCount);

                LocalGeometryOutputVertexCountMemoryId = AddMemoryDefinition("local_geometry_output_vertex", AggregateType.U32);
                LocalGeometryOutputIndexCountMemoryId = AddMemoryDefinition("local_geometry_output_index", AggregateType.U32);
                if (Reservations.GeometryInputFixed)
                    LocalGeometryPrimitiveOpenMemoryId = AddMemoryDefinition("local_geometry_primitive_open", AggregateType.U32);
            }
        }

        // nxnative: the pool table entry cached in private registers across a shader's raw global memory helpers (GlobalToStorage.TryGenerateRawStorageOp):
        // {baseLo, baseHi, span, deltaLo, deltaHi} and, when the shader has any global write/atomic, the entry index for gmem_log.
        // Zero-initialized: span == 0 sends the first access (and any 4 GiB-straddling entry) through dmsh_raw_find.
        private int[] _rawCacheMemoryIds;
        private int[] _rawCacheMemory2Ids;

        public int[] GetRawCacheMemory(bool withIndex)
        {
            if (_rawCacheMemoryIds == null)
            {
                int count = withIndex ? 6 : 5;
                _rawCacheMemoryIds = new int[count];
                string[] names = ["gmem_lo", "gmem_hi", "gmem_span", "gmem_dlo", "gmem_dhi", "gmem_idx"];
                for (int i = 0; i < count; i++)
                {
                    _rawCacheMemoryIds[i] = Properties.AddLocalMemory(new MemoryDefinition(names[i], AggregateType.U32, 1, zeroInit: true));
                }
            }

            return _rawCacheMemoryIds;
        }

        // nxnative: second private register-cache slot for shaders with >= 2 raw global lookup sites (e.g. alternating index + struct buffers in a loop),
        // preventing 1-entry thrashing without adding register pressure to single-site shaders.
        public int[] GetRawCacheMemory2(bool withIndex)
        {
            if (_rawCacheMemory2Ids == null)
            {
                int count = withIndex ? 6 : 5;
                _rawCacheMemory2Ids = new int[count];
                string[] names = ["gmem2_lo", "gmem2_hi", "gmem2_span", "gmem2_dlo", "gmem2_dhi", "gmem2_idx"];
                for (int i = 0; i < count; i++)
                {
                    _rawCacheMemory2Ids[i] = Properties.AddLocalMemory(new MemoryDefinition(names[i], AggregateType.U32, 1, zeroInit: true));
                }
            }

            return _rawCacheMemory2Ids;
        }

        // nxnative: words 1 to 3 of a raw vector load (GlobalToStorage.TryGenerateRawStorageOp), one for the shader: the helper writes them and the loads of those words read them
        // right after its call, before any other access
        private int _rawVectorMemoryId = -1;

        public int GetRawVectorMemory()
        {
            if (_rawVectorMemoryId < 0)
            {
                _rawVectorMemoryId = Properties.AddLocalMemory(new MemoryDefinition("gmem_vec", AggregateType.Array | AggregateType.U32, 3));
            }

            return _rawVectorMemoryId;
        }

        // nxnative: 2-entry span outputs {h0lo, h0hi, h1lo, h1hi, split, r1} written by dmsh_raw_base for same-base coalesced raw loads (GlobalToStorage.GetRawBaseFunction);
        // read immediately into SSA locals right after the inline call so Metal/LLVM keeps them in registers.
        private int[] _rawBaseMemoryIds;

        public int[] GetRawBaseMemory()
        {
            if (_rawBaseMemoryIds == null)
            {
                string[] names = ["gmem_h0lo", "gmem_h0hi", "gmem_h1lo", "gmem_h1hi", "gmem_split", "gmem_r1"];
                _rawBaseMemoryIds = new int[names.Length];
                for (int i = 0; i < names.Length; i++)
                {
                    _rawBaseMemoryIds[i] = Properties.AddLocalMemory(new MemoryDefinition(names[i], AggregateType.U32, 1));
                }
            }

            return _rawBaseMemoryIds;
        }

        private int AddMemoryDefinition(string name, AggregateType type, int arrayLength = 1)
        {
            return Properties.AddLocalMemory(new MemoryDefinition(name, type, arrayLength));
        }

        public int GetConstantBufferBinding(int slot)
        {
            SetBindingPair setAndBinding = _cbSlotToBindingMap[slot];
            if (setAndBinding.Binding < 0)
            {
                setAndBinding = _gpuAccessor.CreateConstantBufferBinding(slot);
                _cbSlotToBindingMap[slot] = setAndBinding;
                string slotNumber = slot.ToString(CultureInfo.InvariantCulture);
                AddNewConstantBuffer(setAndBinding.SetIndex, setAndBinding.Binding, $"{_stagePrefix}_c{slotNumber}");

                // nxnative: a game uniform slot's reads are bounded by the size the game bound (NoteUniformRead)
                if (UniformBounds && slot >= Constants.NxFirstUniformSlot && slot < Constants.NxFirstUniformSlot + Constants.NxUniformSlots)
                {
                    Properties.AddBoundedConstantBuffer(setAndBinding.Binding, slot - Constants.NxFirstUniformSlot);
                }
            }

            return setAndBinding.Binding;
        }

        // nxnative: each read of a game uniform slot, as the structured program meets it (TranslationFlags.MetalUniformBounds). A read at a fixed offset needs no code: the
        // slot's extent of such reads goes to the host (BufferDescriptor.FixedSize), which gives a binding shorter than it zeros up to there. A read at a computed offset is
        // compared with the slot's size in the size table, which only a shader with such a read declares (CodeGen/Spirv/Instructions.cs TryGenerateBoundedUniformLoad)
        public void NoteUniformRead(int binding, bool fixedOffset, int word)
        {
            if (!Properties.BoundedConstantBuffers.TryGetValue(binding, out int sizeIndex))
            {
                return;
            }

            if (fixedOffset)
            {
                Properties.FixedUniformWords[sizeIndex] = Math.Max(Properties.FixedUniformWords[sizeIndex], word + 1);
            }
            else
            {
                Properties.UniformSizesBinding = GetUniformSizesBinding();
            }
        }

        // nxnative: the size table, bank Constants.NxUniformSizesBank: one u32 a game uniform slot, in uint4 data[4] (a std140 array of u32 would take 16 bytes an element).
        // Declared at the shader's first read of a game uniform slot at a computed offset (NoteUniformRead)
        private int GetUniformSizesBinding()
        {
            int slot = Constants.NxUniformSizesBank;
            SetBindingPair setAndBinding = _cbSlotToBindingMap[slot];

            if (setAndBinding.Binding < 0)
            {
                setAndBinding = _gpuAccessor.CreateConstantBufferBinding(slot);
                _cbSlotToBindingMap[slot] = setAndBinding;

                StructureType type = new(new[]
                {
                    new StructureField(AggregateType.Array | AggregateType.Vector4 | AggregateType.U32, "data", (Constants.NxUniformSlots + 3) / 4),
                });

                Properties.AddOrUpdateConstantBuffer(new(BufferLayout.Std140, setAndBinding.SetIndex, setAndBinding.Binding, $"{_stagePrefix}_c{slot.ToString(CultureInfo.InvariantCulture)}", type));
                SetUsedConstantBufferBinding(setAndBinding.Binding);
            }

            return setAndBinding.Binding;
        }

        // nxnative: each operation on a buffer image or a buffer texture, as the structured program meets it (TranslationFlags.MetalBufferImageBias). Each gets the
        // next entries of the offset table at its first operation, one for a single binding and one per element for an array of buffer textures (an access reads the
        // entry of the element it indexes), and the shader declares the table, as long as its entries, with the first of them (CodeGen/Spirv/Instructions.cs
        // BiasBufferImageCoordinate). The index is the handle's: declarations of one handle in other formats are one texture at one offset, and the build finds a
        // binding's index by its slot and handle (dmsh_reflect.py buffer_image_bias). An image handle and a texture handle name different descriptors, so each kind has
        // its own. An array of images keeps its coordinates: the host binds an array of images as it is
        private readonly Dictionary<(bool IsImage, int CbufSlot, int Handle), int> _bufferImageBiasByHandle = new();
        private int _bufferBiasEntries;

        public void NoteBufferResource(bool isImage, int setIndex, int binding, bool rowWrap = false)
        {
            SetBindingPair pair = new(setIndex, binding);
            IReadOnlyDictionary<SetBindingPair, int> noted = isImage ? Properties.BufferImageBiases : Properties.BufferTextureBiases;

            if (!BufferImageBias || noted.ContainsKey(pair) ||
                !(isImage ? Properties.Images : Properties.Textures).TryGetValue(pair, out TextureDefinition definition) || definition.ArrayLength < 1 ||
                (isImage && definition.ArrayLength != 1))
            {
                return;
            }

            (bool, int, int)? handle = null;

            foreach ((TextureInfo info, TextureMeta meta) in isImage ? _usedImages : _usedTextures)
            {
                if (meta.Set == setIndex && meta.Binding == binding)
                {
                    handle = (isImage, info.CbufSlot, info.Handle);
                    break;
                }
            }

            // Only a game's texture or image, which the host binds by its handle: the translator's own buffer textures (the geometry topology table, trb_data) are views it
            // makes at offset 0, and the build would find no binding to give their entries to
            if (handle == null)
            {
                return;
            }

            if (!_bufferImageBiasByHandle.TryGetValue(handle.Value, out int index))
            {
                if (_bufferBiasEntries + definition.ArrayLength * (rowWrap ? 2 : 1) > Constants.NxBufferImageBiases)
                {
                    return;
                }

                index = _bufferBiasEntries;
                _bufferBiasEntries += definition.ArrayLength * (rowWrap ? 2 : 1);
                _bufferImageBiasByHandle.Add(handle.Value, index);
            }

            if (isImage)
            {
                Properties.AddBufferImageBias(pair, index);
            }
            else
            {
                Properties.AddBufferTextureBias(pair, index);
                if (rowWrap) Properties.BufferRowWidths[pair] = index + definition.ArrayLength;
            }

            Properties.BufferImageBiasBinding = GetBufferImageBiasBinding();
        }

        // nxnative: the offset table, bank Constants.NxBufferImageBiasBank: one u32 an entry, in uint4 data[], declared again as it grows
        private int GetBufferImageBiasBinding()
        {
            int slot = Constants.NxBufferImageBiasBank;
            SetBindingPair setAndBinding = _cbSlotToBindingMap[slot];

            if (setAndBinding.Binding < 0)
            {
                setAndBinding = _gpuAccessor.CreateConstantBufferBinding(slot);
                _cbSlotToBindingMap[slot] = setAndBinding;
                SetUsedConstantBufferBinding(setAndBinding.Binding);
            }

            StructureType type = new(new[]
            {
                new StructureField(AggregateType.Array | AggregateType.Vector4 | AggregateType.U32, "data", (_bufferBiasEntries + 3) / 4),
            });

            Properties.AddOrUpdateConstantBuffer(new(BufferLayout.Std140, setAndBinding.SetIndex, setAndBinding.Binding, $"{_stagePrefix}_c{slot.ToString(CultureInfo.InvariantCulture)}", type));

            return setAndBinding.Binding;
        }

        // nxnative: GlobalToStorage lowers a compute uniform-address load to a storage binding. Its origin still identifies the uniform slot, including when the loaded word is a texture handle.
        public bool TryGetComputeUniformSlot(int binding, out int uniformSlot)
        {
            uniformSlot = -1;
            if (_stage != ShaderStage.Compute) return false;

            foreach ((int slot, int key) in _sbSlotsReverse)
            {
                if (_sbSlotToBindingMap[slot].Binding != binding) continue;
                (int cb, int offset) = UnpackSbCbInfo(key);
                int address = offset * 4 - Constants.NxComputeUniformBase;
                if (cb != 0 || address < 0 || address % Constants.NxComputeUniformStride != 0 || address / Constants.NxComputeUniformStride >= Constants.NxComputeUniformSlots) return false;
                uniformSlot = address / Constants.NxComputeUniformStride;
                return true;
            }

            return false;
        }

        // nxnative: the constant buffer word that holds the address of a storage buffer binding (the NVN descriptor the host reads it from), for raw pointer discovery
        public bool TryGetStorageBufferDescriptor(int binding, out int sbCbSlot, out int sbCbOffset)
        {
            for (int slot = 0; slot < _sbSlotToBindingMap.Length; slot++)
            {
                if (_sbSlotToBindingMap[slot].Binding == binding && _sbSlotsReverse.TryGetValue(slot, out int key))
                {
                    (sbCbSlot, sbCbOffset) = UnpackSbCbInfo(key);
                    return true;
                }
            }

            sbCbSlot = sbCbOffset = 0;
            return false;
        }

        // nxnative: the shader's raw pointer sources (GlobalToStorage.FindPointerSite), by (storage buffer cb slot, cb word, byte offset of the pointer word); the value is the site number
        public readonly Dictionary<(int, int, int), int> PointerSites = new();

        private readonly Dictionary<int, int> _slotTextureQueryBindings = new();

        public int GetTextureQueryBinding()
        {
            if (_textureQueryBinding < 0)
            {
                SetBindingPair binding = _gpuAccessor.CreateStorageBufferBinding(0);
                AddNewStorageBuffer(binding.SetIndex, binding.Binding, "nvn_texture_query");
                _textureQueryBinding = binding.Binding;
            }

            return _textureQueryBinding;
        }

        // nxnative: per-slot descriptor metadata (DMSH_TEX_QUERY_WORDS) for an untyped static TXQ on c[2] slot (combined 0..31, image 32..39, separate 128..255)
        public int GetSlotTextureQueryBinding(int slot)
        {
            if (!_slotTextureQueryBindings.TryGetValue(slot, out int bindingNumber))
            {
                SetBindingPair binding = _gpuAccessor.CreateStorageBufferBinding(0);
                AddNewStorageBuffer(binding.SetIndex, binding.Binding, $"nvn_texq_{slot.ToString(CultureInfo.InvariantCulture)}");
                bindingNumber = binding.Binding;
                _slotTextureQueryBindings.Add(slot, bindingNumber);
            }

            return bindingNumber;
        }

        // nxnative: private state array for Ampere TTU inline RayQuery (48 u32 words: inputs, flags, candidate tracking, outputs).
        public int GetTtuStateMemoryId()
        {
            if (_ttuStateMemoryId < 0)
            {
                _ttuStateMemoryId = Properties.AddLocalMemory(new MemoryDefinition("ttu_state", AggregateType.Array | AggregateType.U32, 48, zeroInit: true));
            }

            return _ttuStateMemoryId;
        }

        // nxnative: register an NVN2 stage acceleration structure binding (0..31) read from c[0][0x900 + 8*slot].
        public void EnsureAccelerationStructureBinding(int slot)
        {
            if (slot < 0 || slot >= 32 || Properties.AccelerationStructures.ContainsKey(slot))
            {
                return;
            }

            SetBindingPair binding = _gpuAccessor.CreateAccelerationStructureBinding(slot);
            Properties.AddOrUpdateAccelerationStructure(slot, binding, $"{_stagePrefix}_as_{slot.ToString(CultureInfo.InvariantCulture)}");
        }

        public bool TryGetStorageBufferBinding(int sbCbSlot, int sbCbOffset, bool write, out int binding)
        {
            if (!TryGetSbSlot((byte)sbCbSlot, (ushort)sbCbOffset, out int slot))
            {
                binding = 0;
                return false;
            }

            SetBindingPair setAndBinding = _sbSlotToBindingMap[slot];

            if (setAndBinding.Binding < 0)
            {
                setAndBinding = _gpuAccessor.CreateStorageBufferBinding(slot);
                _sbSlotToBindingMap[slot] = setAndBinding;
                string slotNumber = slot.ToString(CultureInfo.InvariantCulture);
                AddNewStorageBuffer(setAndBinding.SetIndex, setAndBinding.Binding, $"{_stagePrefix}_s{slotNumber}");
            }

            if (write)
            {
                _sbSlotWritten |= 1u << slot;
            }

            // nxnative: every game storage buffer (NVN's own c[0] table, game uniform slots c[3]+, and push constants c[24]) is bounded by the host's
            // length table (TranslationFlags.MetalStorageBounds), matching Switch's GPU page table when a binding reaches past a sparse pool's mapped run
            // (out-of-bounds loads return 0, stores/atomics are dropped). Only the host's raw global-memory pool table (GlobalToStorage.GmemMapCbSlot) stays unbounded
            if (StorageBounds && sbCbSlot != Optimizations.GlobalToStorage.GmemMapCbSlot && (_sbSlotBounded & (1u << slot)) == 0)
            {
                _sbSlotBounded |= 1u << slot;
                Properties.AddBoundedStorageBuffer(setAndBinding.Binding, slot);
                // NVN's storage slots carry the size needed to build a per-binding page table. Other pointers have no size.
                if (sbCbSlot == 0)
                {
                    Properties.SparseStorageBuffers.Add(setAndBinding.Binding);
                }
                Properties.StorageLengthsBinding = GetStorageLengthsBinding();
            }

            binding = setAndBinding.Binding;
            return true;
        }

        // nxnative: bank 27 holds the contiguous bounds followed by one uint4 of sparse page metadata per storage slot (dmsh_abi.h).
        private int GetStorageLengthsBinding()
        {
            int slot = Constants.NxStorageLengthsBank;
            SetBindingPair setAndBinding = _cbSlotToBindingMap[slot];

            if (setAndBinding.Binding < 0)
            {
                setAndBinding = _gpuAccessor.CreateConstantBufferBinding(slot);
                _cbSlotToBindingMap[slot] = setAndBinding;

                StructureType type = new(new[]
                {
                    new StructureField(AggregateType.Array | AggregateType.Vector4 | AggregateType.U32, "data", Constants.NxStorageLengthSlots * 6 / 4),
                });

                Properties.AddOrUpdateConstantBuffer(new(BufferLayout.Std140, setAndBinding.SetIndex, setAndBinding.Binding, $"{_stagePrefix}_c{slot.ToString(CultureInfo.InvariantCulture)}", type));
                SetUsedConstantBufferBinding(setAndBinding.Binding);
            }

            return setAndBinding.Binding;
        }

        private bool TryGetSbSlot(byte sbCbSlot, ushort sbCbOffset, out int slot)
        {
            int key = PackSbCbInfo(sbCbSlot, sbCbOffset);

            if (!_sbSlots.TryGetValue(key, out slot))
            {
                slot = _sbSlots.Count;

                if (slot >= _sbSlotToBindingMap.Length)
                {
                    return false;
                }

                _sbSlots.Add(key, slot);
                _sbSlotsReverse.Add(slot, key);
            }

            return true;
        }

        public bool TryGetConstantBufferSlot(int binding, out int slot)
        {
            for (slot = 0; slot < _cbSlotToBindingMap.Length; slot++)
            {
                if (_cbSlotToBindingMap[slot].Binding == binding)
                {
                    return true;
                }
            }

            slot = 0;
            return false;
        }

        public SetBindingPair GetTextureOrImageBinding(
            Instruction inst,
            SamplerType type,
            TextureFormat format,
            TextureFlags flags,
            int cbufSlot,
            int handle,
            int arrayLength = 1,
            bool separate = false)
        {
            inst &= Instruction.Mask;
            bool isImage = inst.IsImage();
            bool isWrite = inst.IsImageStore();
            bool accurateType = !inst.IsTextureQuery();
            bool intCoords = isImage || flags.HasFlag(TextureFlags.IntCoords) || inst == Instruction.TextureQuerySize;
            bool coherent = flags.HasFlag(TextureFlags.Coherent);

            if (!isImage)
            {
                format = TextureFormat.Unknown;
            }

            SetBindingPair setAndBinding = GetTextureOrImageBinding(
                cbufSlot,
                handle,
                arrayLength,
                type,
                format,
                isImage,
                intCoords,
                isWrite,
                accurateType,
                coherent,
                separate);

            _gpuAccessor.RegisterTexture(handle, cbufSlot);

            return setAndBinding;
        }

        private SetBindingPair GetTextureOrImageBinding(
            int cbufSlot,
            int handle,
            int arrayLength,
            SamplerType type,
            TextureFormat format,
            bool isImage,
            bool intCoords,
            bool write,
            bool accurateType,
            bool coherent,
            bool separate)
        {
            int dimensions = type == SamplerType.None ? 0 : type.Dimensions;
            Dictionary<TextureInfo, TextureMeta> dict = isImage ? _usedImages : _usedTextures;

            TextureUsageFlags usageFlags = TextureUsageFlags.None;

            if (intCoords)
            {
                usageFlags |= TextureUsageFlags.NeedsScaleValue;

                bool canScale = _stage.SupportsRenderScale && arrayLength == 1 && !write && dimensions == 2;

                if (!canScale)
                {
                    // Resolution scaling cannot be applied to this texture right now.
                    // Flag so that we know to blacklist scaling on related textures when binding them.
                    usageFlags |= TextureUsageFlags.ResScaleUnsupported;
                }
            }

            if (write)
            {
                usageFlags |= TextureUsageFlags.ImageStore;
            }

            if (coherent)
            {
                usageFlags |= TextureUsageFlags.ImageCoherent;
            }

            // For array textures, we also want to use type as key,
            // since we may have texture handles stores in the same buffer, but for textures with different types.
            SamplerType keyType = arrayLength > 1 ? type : SamplerType.None;
            TextureInfo info = new TextureInfo(cbufSlot, handle, arrayLength, separate, keyType, format);
            TextureMeta meta = new TextureMeta()
            {
                AccurateType = accurateType,
                Type = type,
                UsageFlags = usageFlags,
            };

            int setIndex;
            int binding;

            if (dict.TryGetValue(info, out TextureMeta existingMeta))
            {
                dict[info] = MergeTextureMeta(meta, existingMeta);
                setIndex = existingMeta.Set;
                binding = existingMeta.Binding;
            }
            else
            {
                if (arrayLength > 1 && (setIndex = _gpuAccessor.CreateExtraSet()) >= 0)
                {
                    // We reserved an "extra set" for the array.
                    // In this case the binding is always the first one (0).
                    // Using separate sets for array is better as we need to do less descriptor set updates.

                    binding = 0;
                }
                else
                {
                    bool isBuffer = (type & SamplerType.Mask) == SamplerType.TextureBuffer;

                    SetBindingPair setAndBinding = isImage
                        ? _gpuAccessor.CreateImageBinding(arrayLength, isBuffer)
                        : _gpuAccessor.CreateTextureBinding(arrayLength, isBuffer);

                    setIndex = setAndBinding.SetIndex;
                    binding = setAndBinding.Binding;
                }

                meta.Set = setIndex;
                meta.Binding = binding;

                dict.Add(info, meta);
            }

            string nameSuffix;
            string prefix = isImage ? "i" : "t";

            if (arrayLength != 1 && type != SamplerType.None)
            {
                prefix += type.ShortTypeName;
            }

            if (isImage)
            {
                nameSuffix = cbufSlot < 0
                    ? $"{prefix}_tcb_{handle:X}_{format.ToGlslFormat()}"
                    : $"{prefix}_cb{cbufSlot}_{handle:X}_{format.ToGlslFormat()}";
            }
            else if (type == SamplerType.None)
            {
                nameSuffix = cbufSlot < 0 ? $"s_tcb_{handle:X}" : $"s_cb{cbufSlot}_{handle:X}";
            }
            else
            {
                nameSuffix = cbufSlot < 0 ? $"{prefix}_tcb_{handle:X}" : $"{prefix}_cb{cbufSlot}_{handle:X}";
            }

            TextureDefinition definition = new TextureDefinition(
                setIndex,
                binding,
                arrayLength,
                separate,
                $"{_stagePrefix}_{nameSuffix}",
                meta.Type,
                info.Format,
                meta.UsageFlags);

            if (isImage)
            {
                Properties.AddOrUpdateImage(definition);
            }
            else
            {
                Properties.AddOrUpdateTexture(definition);
            }

            return new SetBindingPair(setIndex, binding);
        }

        // nxnative: the types other instructions gave the texture whose handle word is at the given offset of constant buffer cbufSlot (whatever sampler it was paired with),
        // for BindlessElimination.TryTableHandle; arrays of handles are left out
        public List<SamplerType> GetTextureTypes(int cbufSlot, int textureOffset, bool isImage)
        {
            List<SamplerType> types = new();

            foreach ((TextureInfo info, TextureMeta meta) in isImage ? _usedImages : _usedTextures)
            {
                (int offset, _, _) = TextureHandle.UnpackOffsets(info.Handle);
                (int slot, _) = TextureHandle.UnpackSlots(info.CbufSlot, cbufSlot);

                if (info.ArrayLength == 1 && meta.AccurateType && slot == cbufSlot && offset == textureOffset)
                {
                    types.Add(meta.Type);
                }
            }

            return types;
        }

        // nxnative: one texture read as an array by some instructions and as a plain texture by others. A handle has one binding, declared with one type: the declaration took the
        // last instruction's and the descriptor the first accurate one's, and each instruction built its coordinates for its own, so a 2D read of a binding declared a 2D array had
        // no layer (SPIRV-Cross then wrote `coord.z` of a float2, which Metal refuses: PRAGMATA, 24 pixel shaders, cb65542 handle 0x3041000E sampled with TEX 2D at level 0 and with
        // TXD ARRAY_2D). The GPU reads the texture the handle names with the coordinates each instruction gives, and without a layer that is layer 0. So such a binding is an
        // array for every instruction, and those that give no layer read layer 0. 1D and 2D only (a cube array's layer goes with the reference of a shadow read, and 3D has none);
        // a level-of-detail query takes no layer either way. Runs once every function is translated (TranslatorContext)
        public void UnifyArrayTypes(IReadOnlyList<Function> funcs)
        {
            Dictionary<SetBindingPair, List<TextureOperation>> ops = new();

            foreach (Function func in funcs)
            {
                foreach (BasicBlock block in func.Blocks)
                {
                    foreach (INode node in block.Operations)
                    {
                        if (node is TextureOperation texOp && !texOp.Inst.IsImage() && (texOp.Flags & TextureFlags.Bindless) == 0 && texOp.Type != SamplerType.None)
                        {
                            SetBindingPair pair = new(texOp.Set, texOp.Binding);

                            if (!ops.TryGetValue(pair, out List<TextureOperation> list))
                            {
                                ops.Add(pair, list = new());
                            }

                            list.Add(texOp);
                        }
                    }
                }
            }

            foreach ((SetBindingPair pair, List<TextureOperation> list) in ops)
            {
                if (!Properties.Textures.TryGetValue(pair, out TextureDefinition definition) || definition.ArrayLength != 1)
                {
                    continue;   // an array of textures: its instructions' first source is the index
                }

                SamplerType kind = list[0].Type & SamplerType.Mask;
                bool sameKind = list.TrueForAll(o => (o.Type & SamplerType.Mask) == kind && (o.Type & SamplerType.Multisample) == 0);
                bool mixed = list.Exists(o => (o.Type & SamplerType.Array) != 0) && list.Exists(o => (o.Type & SamplerType.Array) == 0);

                if (!sameKind || !mixed || kind is not (SamplerType.Texture1D or SamplerType.Texture2D))
                {
                    continue;
                }

                foreach (TextureOperation texOp in list)
                {
                    if ((texOp.Type & SamplerType.Array) != 0)
                    {
                        continue;
                    }

                    if (texOp.Inst == Instruction.TextureSample)
                    {
                        bool intCoords = (texOp.Flags & TextureFlags.IntCoords) != 0;

                        texOp.InsertSource(texOp.Type.Dimensions, intCoords ? OperandHelper.Const(0) : OperandHelper.ConstF(0f));
                    }

                    texOp.Type |= SamplerType.Array;
                }

                Properties.AddOrUpdateTexture(new TextureDefinition(
                    definition.Set, definition.Binding, definition.ArrayLength, definition.Separate, definition.Name, definition.Type | SamplerType.Array, definition.Format, definition.Flags));

                foreach ((TextureInfo info, TextureMeta meta) in new List<KeyValuePair<TextureInfo, TextureMeta>>(_usedTextures))
                {
                    if (meta.Set == pair.SetIndex && meta.Binding == pair.Binding && meta.Type != SamplerType.None)
                    {
                        TextureMeta array = meta;
                        array.Type |= SamplerType.Array;
                        _usedTextures[info] = array;
                    }
                }
            }
        }

        private static TextureMeta MergeTextureMeta(TextureMeta meta, TextureMeta existingMeta)
        {
            meta.Set = existingMeta.Set;
            meta.Binding = existingMeta.Binding;
            meta.UsageFlags |= existingMeta.UsageFlags;

            // If the texture we have has inaccurate type information, then
            // we prefer the most accurate one.
            if (existingMeta.AccurateType)
            {
                meta.AccurateType = true;
                meta.Type = existingMeta.Type;
            }

            return meta;
        }

        public void SetUsageFlagsForTextureQuery(int binding, SamplerType type)
        {
            TextureInfo selectedInfo = default;
            TextureMeta selectedMeta = default;
            bool found = false;

            foreach ((TextureInfo info, TextureMeta meta) in _usedTextures)
            {
                if (meta.Binding == binding)
                {
                    selectedInfo = info;
                    selectedMeta = meta;
                    found = true;
                    break;
                }
            }

            if (found)
            {
                selectedMeta.UsageFlags |= TextureUsageFlags.NeedsScaleValue;
                
                int dimensions = type.Dimensions;
                bool canScale = _stage.SupportsRenderScale && selectedInfo.ArrayLength == 1 && dimensions == 2;

                if (!canScale)
                {
                    // Resolution scaling cannot be applied to this texture right now.
                    // Flag so that we know to blacklist scaling on related textures when binding them.
                    selectedMeta.UsageFlags |= TextureUsageFlags.ResScaleUnsupported;
                }

                _usedTextures[selectedInfo] = selectedMeta;
            }
        }

        public void SetUsedConstantBufferBinding(int binding)
        {
            _usedConstantBufferBindings.Add(binding);
        }

        public BufferDescriptor[] GetConstantBufferDescriptors()
        {
            BufferDescriptor[] descriptors = new BufferDescriptor[_usedConstantBufferBindings.Count];

            int descriptorIndex = 0;

            for (int slot = 0; slot < _cbSlotToBindingMap.Length; slot++)
            {
                SetBindingPair setAndBinding = _cbSlotToBindingMap[slot];

                if (setAndBinding.Binding >= 0 && _usedConstantBufferBindings.Contains(setAndBinding.Binding))
                {
                    // nxnative: the bytes of a game uniform slot read at fixed offsets (NoteUniformRead)
                    int fixedSize = Properties.BoundedConstantBuffers.TryGetValue(setAndBinding.Binding, out int sizeIndex) ? Properties.FixedUniformWords[sizeIndex] * 4 : 0;

                    descriptors[descriptorIndex++] = new BufferDescriptor(setAndBinding.SetIndex, setAndBinding.Binding, slot, fixedSize);
                }
            }

            if (descriptors.Length != descriptorIndex)
            {
                Array.Resize(ref descriptors, descriptorIndex);
            }

            return descriptors;
        }

        public BufferDescriptor[] GetStorageBufferDescriptors()
        {
            BufferDescriptor[] descriptors = new BufferDescriptor[_sbSlots.Count];

            int descriptorIndex = 0;

            foreach ((int key, int slot) in _sbSlots)
            {
                SetBindingPair setAndBinding = _sbSlotToBindingMap[slot];

                if (setAndBinding.Binding >= 0)
                {
                    (int sbCbSlot, int sbCbOffset) = UnpackSbCbInfo(key);
                    BufferUsageFlags flags = (_sbSlotWritten & (1u << slot)) != 0 ? BufferUsageFlags.Write : BufferUsageFlags.None;
                    if ((_sbSlotBounded & (1u << slot)) != 0)
                    {
                        flags |= BufferUsageFlags.Bounded;   // nxnative: TranslationFlags.MetalStorageBounds
                    }

                    descriptors[descriptorIndex++] = new BufferDescriptor(setAndBinding.SetIndex, setAndBinding.Binding, slot, sbCbSlot, sbCbOffset, flags);
                }
            }

            if (descriptors.Length != descriptorIndex)
            {
                Array.Resize(ref descriptors, descriptorIndex);
            }

            return descriptors;
        }

        // nxnative: every access sharing a non-pooled fallback array must be proven c[2]-slot-only for the array to stay proven
        public void NoteDynamicSlotArray(SetBindingPair binding, bool isC2Slots)
        {
            _c2SlotArrays[binding] = _c2SlotArrays.TryGetValue(binding, out bool prev) ? prev && isC2Slots : isC2Slots;
        }

        public TextureDescriptor[] GetTextureDescriptors(bool includeArrays = true)
        {
            // nxnative: with each buffer texture's index in the offset table (NoteBufferResource) and c[2] slot-array proof
            return GetDescriptors(
                _usedTextures,
                includeArrays,
                meta => Properties.BufferTextureBiases.TryGetValue(new(meta.Set, meta.Binding), out int index) ? index : -1,
                meta => _c2SlotArrays.TryGetValue(new(meta.Set, meta.Binding), out bool c2) && c2);
        }

        public TextureDescriptor[] GetImageDescriptors(bool includeArrays = true)
        {
            // nxnative: with each buffer image's index in the offset table (NoteBufferResource)
            return GetDescriptors(_usedImages, includeArrays, meta => Properties.BufferImageBiases.TryGetValue(new(meta.Set, meta.Binding), out int index) ? index : -1);
        }

        private static TextureDescriptor[] GetDescriptors(
            IReadOnlyDictionary<TextureInfo, TextureMeta> usedResources,
            bool includeArrays,
            Func<TextureMeta, int> bufferBias = null,
            Func<TextureMeta, bool> c2SlotArray = null)
        {
            List<TextureDescriptor> descriptors = new();

            bool hasAnyArray = false;

            foreach ((TextureInfo info, TextureMeta meta) in usedResources)
            {
                if (info.ArrayLength > 1)
                {
                    hasAnyArray = true;
                    continue;
                }

                descriptors.Add(new TextureDescriptor(
                    meta.Set,
                    meta.Binding,
                    meta.Type,
                    info.Format,
                    info.CbufSlot,
                    info.Handle,
                    info.ArrayLength,
                    info.Separate,
                    meta.UsageFlags,
                    bufferBias?.Invoke(meta) ?? -1,
                    accurateType: meta.AccurateType));
            }

            if (hasAnyArray && includeArrays)
            {
                foreach ((TextureInfo info, TextureMeta meta) in usedResources)
                {
                    if (info.ArrayLength <= 1)
                    {
                        continue;
                    }

                    descriptors.Add(new TextureDescriptor(
                        meta.Set,
                        meta.Binding,
                        meta.Type,
                        info.Format,
                        info.CbufSlot,
                        info.Handle,
                        info.ArrayLength,
                        info.Separate,
                        meta.UsageFlags,
                        bufferBias?.Invoke(meta) ?? -1,   // nxnative: an array of buffer textures' first entry in the offset table
                        c2SlotArray?.Invoke(meta) ?? false,
                        meta.AccurateType));
                }
            }

            return descriptors.ToArray();
        }

        public bool TryGetCbufSlotAndHandleForTexture(int binding, out int cbufSlot, out int handle)
        {
            foreach ((TextureInfo info, TextureMeta meta) in _usedTextures)
            {
                if (meta.Binding == binding)
                {
                    cbufSlot = info.CbufSlot;
                    handle = info.Handle;

                    return true;
                }
            }

            cbufSlot = 0;
            handle = 0;
            return false;
        }

        private static int FindDescriptorIndex(TextureDescriptor[] array, int binding)
        {
            return Array.FindIndex(array, x => x.Binding == binding);
        }

        public int FindTextureDescriptorIndex(int binding)
        {
            return FindDescriptorIndex(GetTextureDescriptors(), binding);
        }

        public int FindImageDescriptorIndex(int binding)
        {
            return FindDescriptorIndex(GetImageDescriptors(), binding);
        }

        public bool IsArrayOfTexturesOrImages(int binding, bool isImage)
        {
            foreach ((TextureInfo info, TextureMeta meta) in isImage ? _usedImages : _usedTextures)
            {
                if (meta.Binding == binding)
                {
                    return info.ArrayLength != 1;
                }
            }

            return false;
        }

        private void AddNewConstantBuffer(int setIndex, int binding, string name)
        {
            StructureType type = new(new[]
            {
                new StructureField(AggregateType.Array | AggregateType.Vector4 | AggregateType.FP32, "data", Constants.ConstantBufferSize / 16),
            });

            Properties.AddOrUpdateConstantBuffer(new(BufferLayout.Std140, setIndex, binding, name, type));
        }

        private void AddNewStorageBuffer(int setIndex, int binding, string name)
        {
            StructureType type = new(new[]
            {
                new StructureField(AggregateType.Array | AggregateType.U32, "data", 0),
            });

            Properties.AddOrUpdateStorageBuffer(new(BufferLayout.Std430, setIndex, binding, name, type));
        }

        public static string GetShaderStagePrefix(ShaderStage stage)
        {
            uint index = (uint)stage;

            return index >= _stagePrefixes.Length ? "invalid" : _stagePrefixes[index];
        }

        private static int PackSbCbInfo(int sbCbSlot, int sbCbOffset)
        {
            return sbCbOffset | (sbCbSlot << 16);
        }

        private static (int, int) UnpackSbCbInfo(int key)
        {
            return ((byte)(key >> 16), (ushort)key);
        }
    }
}
