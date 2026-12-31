using Ryujinx.Graphics.Shader.CodeGen;
using Ryujinx.Graphics.Shader.CodeGen.Glsl;
using Ryujinx.Graphics.Shader.CodeGen.Spirv;
using Ryujinx.Graphics.Shader.Decoders;
using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using Ryujinx.Graphics.Shader.StructuredIr;
using Ryujinx.Graphics.Shader.Translation.Optimizations;
using Ryujinx.Graphics.Shader.Translation.Transforms;
using System;
using System.Collections.Generic;
using System.Numerics;
using System.Linq;
using static Ryujinx.Graphics.Shader.IntermediateRepresentation.OperandHelper;
using static Ryujinx.Graphics.Shader.Translation.Translator;

namespace Ryujinx.Graphics.Shader.Translation
{
    public class TranslatorContext
    {
        private readonly DecodedProgram _program;
        private readonly int _localMemorySize;
        private IoUsage _vertexOutput;

        public ulong Address { get; }
        public int Size { get; }
        public int Cb1DataSize => _program.Cb1DataSize;

        internal AttributeUsage AttributeUsage => _program.AttributeUsage;

        internal ShaderDefinitions Definitions { get; }

        public ShaderStage Stage => Definitions.Stage;

        internal IGpuAccessor GpuAccessor { get; }

        internal TranslationOptions Options { get; }
        internal RayTracingProgram RayTracingProgram { get; }
        internal RayTracingResources Continuations { get; private set; }
        public IReadOnlyDictionary<ulong, int[]> GetRayTracingAccelerationSlots() => Continuations?.GetAccelerationSlots() ??
            throw new InvalidOperationException("No translated ray-tracing program.");

        private bool IsTransformFeedbackEmulated => !GpuAccessor.QueryHostSupportsTransformFeedback() && GpuAccessor.QueryTransformFeedbackEnabled();
        public bool HasStore => RayTracingProgram != null || _program.UsedFeatures.HasFlag(FeatureFlags.Store) || (IsTransformFeedbackEmulated && Definitions.LastInVertexPipeline);
        internal bool UsesViewportMask => _program.UsedFeatures.HasFlag(FeatureFlags.ViewportMask);
        internal bool UsesDirectCbe => _program.UsedFeatures.HasFlag(FeatureFlags.DirectCbe);   // nxnative: DirectCbeWrites

        public bool LayerOutputWritten { get; private set; }
        public int LayerOutputAttribute { get; private set; }

        internal TranslatorContext(
            ulong address,
            int size,
            int localMemorySize,
            ShaderDefinitions definitions,
            IGpuAccessor gpuAccessor,
            TranslationOptions options,
            DecodedProgram program,
            RayTracingProgram rayTracingProgram = null)
        {
            Address = address;
            Size = size;
            _program = program;
            _localMemorySize = localMemorySize;
            _vertexOutput = new IoUsage(FeatureFlags.None, 0, -1);
            Definitions = definitions;
            GpuAccessor = gpuAccessor;
            Options = options;
            RayTracingProgram = rayTracingProgram;
        }

        private static bool IsLoadUserDefined(Operation operation)
        {
            // TODO: Check if sources count match and all sources are constant.
            return operation.Inst == Instruction.Load && (IoVariable)operation.GetSource(0).Value == IoVariable.UserDefined;
        }

        private static bool IsStoreUserDefined(Operation operation)
        {
            // TODO: Check if sources count match and all sources are constant.
            return operation.Inst == Instruction.Store && (IoVariable)operation.GetSource(0).Value == IoVariable.UserDefined;
        }

        private static FunctionCode[] Combine(FunctionCode[] a, FunctionCode[] b, int aStart)
        {
            // Here we combine two shaders.
            // For shader A:
            // - All user attribute stores on shader A are turned into copies to a
            // temporary variable. It's assumed that shader B will consume them.
            // - All return instructions are turned into branch instructions, the
            // branch target being the start of the shader B code.
            // For shader B:
            // - All user attribute loads on shader B are turned into copies from a
            // temporary variable, as long that attribute is written by shader A.
            FunctionCode[] output = new FunctionCode[a.Length + b.Length - 1];

            List<Operation> ops = new(a.Length + b.Length);

            Operand[] temps = new Operand[AttributeConsts.UserAttributesCount * 4];

            Operand lblB = Label();

            for (int index = aStart; index < a[0].Code.Length; index++)
            {
                Operation operation = a[0].Code[index];

                if (IsStoreUserDefined(operation))
                {
                    int tIndex = operation.GetSource(1).Value * 4 + operation.GetSource(2).Value;

                    Operand temp = temps[tIndex];

                    if (temp == null)
                    {
                        temp = Local();

                        temps[tIndex] = temp;
                    }

                    operation.Dest = temp;
                    operation.TurnIntoCopy(operation.GetSource(operation.SourcesCount - 1));
                }

                if (operation.Inst == Instruction.Return)
                {
                    ops.Add(new Operation(Instruction.Branch, lblB));
                }
                else
                {
                    ops.Add(operation);
                }
            }

            ops.Add(new Operation(Instruction.MarkLabel, lblB));

            for (int index = 0; index < b[0].Code.Length; index++)
            {
                Operation operation = b[0].Code[index];

                if (IsLoadUserDefined(operation))
                {
                    int tIndex = operation.GetSource(1).Value * 4 + operation.GetSource(2).Value;

                    Operand temp = temps[tIndex];

                    if (temp != null)
                    {
                        operation.TurnIntoCopy(temp);
                    }
                }

                ops.Add(operation);
            }

            output[0] = new FunctionCode(ops.ToArray());

            for (int i = 1; i < a.Length; i++)
            {
                output[i] = a[i];
            }

            for (int i = 1; i < b.Length; i++)
            {
                output[a.Length + i - 1] = b[i];
            }

            return output;
        }

        internal int GetDepthRegister()
        {
            // nxnative: the colours are read four registers per render target with any component enabled (component c of the n-th
            // such target in R(4n + c), as PrepareForReturn reads them), then the sample mask register, then the depth. Upstream
            // counted enabled components, which agrees only when every enabled target has all four: Ocarina of Time's agl_common
            // depth pass (OmapTargets 0x10f, RT0 RGBA and RT2 R) computes its depth into R9, and R6, which was read, holds a step before it
            int targets = 0;

            for (int rt = 0; rt < 8; rt++)
            {
                if ((Definitions.OmapTargets & (0xf << (rt * 4))) != 0)
                {
                    targets++;
                }
            }

            return targets * 4 + 1;
        }

        public void SetLayerOutputAttribute(int attr)
        {
            LayerOutputWritten = true;
            LayerOutputAttribute = attr;
        }

        public void SetLastInVertexPipeline()
        {
            Definitions.LastInVertexPipeline = true;
        }

        public void SetNextStage(TranslatorContext nextStage)
        {
            AttributeUsage.MergeFromtNextStage(
                Definitions.GpPassthrough,
                nextStage._program.UsedFeatures.HasFlag(FeatureFlags.FixedFuncAttr),
                nextStage.AttributeUsage);

            // We don't consider geometry shaders using the geometry shader passthrough feature
            // as being the last because when this feature is used, it can't actually modify any of the outputs,
            // so the stage that comes before it is the last one that can do modifications.
            if (nextStage.Definitions.Stage != ShaderStage.Fragment &&
                (nextStage.Definitions.Stage != ShaderStage.Geometry || !nextStage.Definitions.GpPassthrough))
            {
                Definitions.LastInVertexPipeline = false;
            }
        }

        public ShaderProgram Translate(bool asCompute = false)
        {
            ResourceManager resourceManager = CreateResourceManager(asCompute);

            bool usesLocalMemory = RayTracingProgram != null || _program.UsedFeatures.HasFlag(FeatureFlags.LocalMemory);

            resourceManager.SetCurrentLocalMemory(_localMemorySize, usesLocalMemory);
            if (RayTracingProgram != null) Continuations = new RayTracingResources(resourceManager, RayTracingProgram);

            if (Stage == ShaderStage.Compute)
            {
                bool usesSharedMemory = _program.UsedFeatures.HasFlag(FeatureFlags.SharedMemory);

                resourceManager.SetCurrentSharedMemory(GpuAccessor.QueryComputeSharedMemorySize(), usesSharedMemory);
            }

            FunctionCode[] code = EmitShader(this, resourceManager, _program, asCompute, initializeOutputs: true, out _);

            return Translate(code, resourceManager, _program.UsedFeatures, _program.ClipDistancesWritten, asCompute);
        }

        public ShaderProgram Translate(TranslatorContext other, bool asCompute = false)
        {
            ResourceManager resourceManager = CreateResourceManager(asCompute);

            bool usesLocalMemory = _program.UsedFeatures.HasFlag(FeatureFlags.LocalMemory);
            resourceManager.SetCurrentLocalMemory(_localMemorySize, usesLocalMemory);

            FunctionCode[] code = EmitShader(this, resourceManager, _program, asCompute, initializeOutputs: false, out _);

            bool otherUsesLocalMemory = other._program.UsedFeatures.HasFlag(FeatureFlags.LocalMemory);
            resourceManager.SetCurrentLocalMemory(other._localMemorySize, otherUsesLocalMemory);

            FunctionCode[] otherCode = EmitShader(other, resourceManager, other._program, asCompute, initializeOutputs: true, out int aStart);

            code = Combine(otherCode, code, aStart);

            return Translate(
                code,
                resourceManager,
                _program.UsedFeatures | other._program.UsedFeatures,
                (byte)(_program.ClipDistancesWritten | other._program.ClipDistancesWritten),
                asCompute);
        }

        private ShaderProgram Translate(FunctionCode[] functions, ResourceManager resourceManager, FeatureFlags usedFeatures, byte clipDistancesWritten, bool asCompute)
        {
            if (asCompute)
            {
                usedFeatures |= FeatureFlags.VtgAsCompute;
            }

            ControlFlowGraph[] cfgs = new ControlFlowGraph[functions.Length];
            RegisterUsage.FunctionRegisterUsage[] frus = new RegisterUsage.FunctionRegisterUsage[functions.Length];
            bool rayTracing = RayTracingProgram != null;

            for (int i = 0; i < functions.Length; i++)
            {
                Operation[] code = functions[i].Code;
                if (rayTracing && i != 0)
                {
                    ulong faddr = _program.GetFunctionById(i).Address;
                    bool anyHit = RayTracingProgram.Entries.Any(e => e.Address == faddr && e.Stage == RayTracingStage.AnyHit);
                    RayTracingControlFlow.ValidateOperations(code, anyHit);
                    code = NativeFunctionState.CheckLocalMemory(code, resourceManager.LocalMemoryId, Continuations.Fault,
                        RayTracingProgram.LocalMemoryBias, RayTracingProgram.LocalMemoryBytes);
                    code = NativeFunctionState.Lower(code, Continuations.Registers, Continuations.Fault);
                }
                cfgs[i] = ControlFlowGraph.Create(code);
                if (rayTracing && i != 0) NativeFunctionState.ValidateExits(cfgs[i]);

                if (i != 0 && !rayTracing)
                {
                    frus[i] = RegisterUsage.RunPass(cfgs[i]);
                }
            }

            if (rayTracing)
            {
                // Typed current-hit provenance needs every successor's original
                // SSA graph. No per-function optimizer runs before this proof.
                foreach (ControlFlowGraph cfg in cfgs)
                {
                    Dominance.FindDominators(cfg);
                    Dominance.FindDominanceFrontiers(cfg.Blocks);
                    Ssa.Rename(cfg.Blocks);
                }
                var nativeFunctions = Enumerable.Range(1, cfgs.Length - 1).ToDictionary(i => i,
                    i => new RayTracingHitContext.FunctionCfg(i, cfgs[i].Blocks));
                var successors = RayTracingProgram.Entries.Where(e => e.Stage == RayTracingStage.RayGeneration && e.OwnerId != e.LogicalId)
                    .Select(e => nativeFunctions[_program.GetFunctionByAddress(e.Address).Id]).ToArray();
                var complete = new RayTracingHitContext.CompleteSuccessorSet(successors, nativeFunctions, Continuations.Fault);
                foreach (RayTracingEntry entry in RayTracingProgram.Entries.Where(e => e.Stage == RayTracingStage.ClosestHit))
                    RayTracingHitContext.Lower(cfgs[_program.GetFunctionByAddress(entry.Address).Id].Blocks,
                        Continuations.Registers, Continuations.Hit, new(18, 19, 40), complete);
            }

            List<Function> funcs = new(functions.Length);

            for (int i = 0; i < functions.Length; i++)
            {
                funcs.Add(null);
            }

            HelperFunctionManager hfm = new(funcs, Definitions.Stage);
            // Raw memory helpers share one cache across the shader. If any function writes,
            // the loads must also cache the pool index used to log writes on a cache hit.
            bool hasGlobalWrite = GlobalToStorage.HasGlobalWrites(cfgs);

            for (int i = 0; i < functions.Length; i++)
            {
                ControlFlowGraph cfg = cfgs[i];

                int inArgumentsCount = 0;
                int outArgumentsCount = 0;

                if (i != 0 && !rayTracing)
                {
                    RegisterUsage.FunctionRegisterUsage fru = frus[i];

                    inArgumentsCount = fru.InArguments.Length;
                    outArgumentsCount = fru.OutArguments.Length;
                }

                if (cfg.Blocks.Length != 0)
                {
                    if (!rayTracing)
                    {
                        RegisterUsage.FixupCalls(cfg.Blocks, frus);
                        Dominance.FindDominators(cfg);
                        Dominance.FindDominanceFrontiers(cfg.Blocks);
                        Ssa.Rename(cfg.Blocks);
                    }

                    TransformContext context = new(
                        hfm,
                        cfg.Blocks,
                        Definitions,
                        resourceManager,
                        GpuAccessor,
                        Options.TargetApi,
                        Options.TargetLanguage,
                        Definitions.Stage,
                        Options.Flags.HasFlag(TranslationFlags.Ampere),
                        ref usedFeatures);

                    Optimizer.RunPass(ref context, hasGlobalWrite, isMain: i == 0);
                    TransformPasses.RunPass(context);

                    funcs[i] = new Function(context.Blocks, $"fun{i}", false, inArgumentsCount, outArgumentsCount);
                }
                else
                {
                    funcs[i] = new Function(cfg.Blocks, $"fun{i}", false, inArgumentsCount, outArgumentsCount);
                }
            }

            // nxnative: after the lowering passes, on the shared memory accesses the code generator will see, with every function translated (a call follows its callee)
            SharedMemoryFence.RunPass(funcs, functions.Length, hfm, Definitions.Stage, usedFeatures);

            resourceManager.UnifyArrayTypes(funcs);   // nxnative

            // Large RT libraries can exceed SPIR-V's 0x3fffff ID bound in a single
            // module. Split into a driver shard + entry shards linked into one metallib.
            if (rayTracing && Options.TargetLanguage == TargetLanguage.Spirv)
            {
                int entryCount = functions.Length - 1;
                int CountOps(Function f)
                {
                    int n = 0;
                    foreach (BasicBlock b in f.Blocks) n += b.Operations.Count;
                    return n;
                }
                int totalOps = 0;
                for (int i = 0; i < funcs.Count; i++) totalOps += CountOps(funcs[i]);
                if (entryCount > 16 || totalOps > 250000)
                {
                    return GenerateShardedRt(
                        funcs, entryCount, AttributeUsage, GetDefinitions(asCompute), Definitions,
                        resourceManager, usedFeatures, clipDistancesWritten);
                }
            }

            ShaderProgram single = Generate(
                funcs,
                AttributeUsage,
                GetDefinitions(asCompute),
                Definitions,
                resourceManager,
                usedFeatures,
                clipDistancesWritten);

            if (rayTracing && Options.TargetLanguage == TargetLanguage.Spirv &&
                single.BinaryCode != null && single.BinaryCode.Length >= 16 &&
                BitConverter.ToUInt32(single.BinaryCode, 12) > 0x3fffffu)
            {
                return GenerateShardedRt(
                    funcs, functions.Length - 1, AttributeUsage, GetDefinitions(asCompute), Definitions,
                    resourceManager, usedFeatures, clipDistancesWritten);
            }

            return single;
        }

        private ShaderProgram GenerateShardedRt(
            IReadOnlyList<Function> funcs,
            int entryCount,
            AttributeUsage attributeUsage,
            ShaderDefinitions definitions,
            ShaderDefinitions originalDefinitions,
            ResourceManager resourceManager,
            FeatureFlags usedFeatures,
            byte clipDistancesWritten)
        {
            Function Named(Function f, string name) =>
                new(f.Blocks, name, f.ReturnsValue, f.InArgumentsCount, f.OutArgumentsCount);
            Function EmptyStub(string name)
            {
                BasicBlock b = new(0);
                b.Operations.AddLast(new Operation(Instruction.Return, (Operand)null));
                return new Function([b], name, false, 0, 0);
            }
            int CountOps(Function f)
            {
                int n = 0;
                foreach (BasicBlock b in f.Blocks) n += b.Operations.Count;
                return n;
            }

            List<ShaderShard> shards = new();
            // 1. Driver shard: real main0 calling empty stubs for entries 1..entryCount.
            List<Function> driverFuncs = new(funcs.Count) { funcs[0] };
            for (int i = 1; i <= entryCount; i++) driverFuncs.Add(EmptyStub($"dmsh_rt_entry_{i}"));
            for (int i = entryCount + 1; i < funcs.Count; i++) driverFuncs.Add(funcs[i]);
            ShaderProgram driverProg = Generate(driverFuncs, attributeUsage, definitions, originalDefinitions,
                resourceManager, usedFeatures, clipDistancesWritten);
            shards.Add(new ShaderShard("driver", [], driverProg.BinaryCode));

            // 2. Partition entries 1..entryCount into balanced shards well below SPIR-V's 0x3fffff ID limit.
            List<List<int>> batches = new();
            List<int> current = new();
            int currentOps = 0;
            const int MaxShardOps = 35000;
            for (int i = 1; i <= entryCount; i++)
            {
                int ops = CountOps(funcs[i]);
                if (current.Count > 0 && currentOps + ops > MaxShardOps)
                {
                    batches.Add(current);
                    current = new();
                    currentOps = 0;
                }
                current.Add(i);
                currentOps += ops;
            }
            if (current.Count > 0) batches.Add(current);

            for (int bi = 0; bi < batches.Count; bi++)
            {
                HashSet<int> owned = batches[bi].ToHashSet();
                BasicBlock mainBlock = new(0);
                foreach (int idx in batches[bi])
                    mainBlock.Operations.AddLast(new Operation(Instruction.Call, null, OperandHelper.Const(idx)));
                mainBlock.Operations.AddLast(new Operation(Instruction.Return, (Operand)null));
                Function synthMain = new([mainBlock], "fun0", false, 0, 0);

                List<Function> shardFuncs = new(funcs.Count) { synthMain };
                for (int i = 1; i <= entryCount; i++)
                {
                    string name = $"dmsh_rt_entry_{i}";
                    shardFuncs.Add(owned.Contains(i) ? Named(funcs[i], name) : EmptyStub(name));
                }
                for (int i = entryCount + 1; i < funcs.Count; i++) shardFuncs.Add(funcs[i]);

                ShaderProgram sp = Generate(shardFuncs, attributeUsage, definitions, originalDefinitions,
                    resourceManager, usedFeatures, clipDistancesWritten);
                shards.Add(new ShaderShard($"shard{bi}", batches[bi].Select(i => $"dmsh_rt_entry_{i}").ToArray(), sp.BinaryCode));
            }

            driverProg.Shards = shards;
            return driverProg;
        }

        private ShaderProgram Generate(
            IReadOnlyList<Function> funcs,
            AttributeUsage attributeUsage,
            ShaderDefinitions definitions,
            ShaderDefinitions originalDefinitions,
            ResourceManager resourceManager,
            FeatureFlags usedFeatures,
            byte clipDistancesWritten)
        {
            StructuredProgramInfo sInfo = StructuredProgram.MakeStructuredProgram(
                funcs,
                attributeUsage,
                definitions,
                resourceManager,
                Options.TargetLanguage,
                Options.Flags.HasFlag(TranslationFlags.DebugMode));

            int geometryVerticesPerPrimitive = Definitions.OutputTopology switch
            {
                OutputTopology.LineStrip => 2,
                OutputTopology.TriangleStrip => 3,
                _ => 1
            };

            BufferDescriptor[] cBuffers = resourceManager.GetConstantBufferDescriptors();
            BufferDescriptor[] sBuffers = resourceManager.GetStorageBufferDescriptors();

            ShaderFirstStore[] firstStores = Options.Flags.HasFlag(TranslationFlags.MetalFirstStore) &&
                originalDefinitions.Stage == ShaderStage.Compute &&
                definitions.Stage == ShaderStage.Compute
                ? FirstStoreHoist.Extract(sInfo, definitions, cBuffers, sBuffers, GpuAccessor)
                : Array.Empty<ShaderFirstStore>();

            ShaderProgramInfo info = new ShaderProgramInfo(
                cBuffers,
                sBuffers,
                resourceManager.GetTextureDescriptors(),
                resourceManager.GetImageDescriptors(),
                originalDefinitions.Stage,
                geometryVerticesPerPrimitive,
                originalDefinitions.MaxOutputVertices,
                originalDefinitions.ThreadsPerInputPrimitive,
                usedFeatures.HasFlag(FeatureFlags.FragCoordXY),
                usedFeatures.HasFlag(FeatureFlags.InstanceId),
                usedFeatures.HasFlag(FeatureFlags.DrawParameters),
                usedFeatures.HasFlag(FeatureFlags.RtLayer),
                clipDistancesWritten,
                originalDefinitions.OmapTargets,
                firstStores);

            HostCapabilities hostCapabilities = new HostCapabilities(
                GpuAccessor.QueryHostReducedPrecision(),
                GpuAccessor.QueryHostSupportsFragmentShaderInterlock(),
                GpuAccessor.QueryHostSupportsFragmentShaderOrderingIntel(),
                GpuAccessor.QueryHostSupportsGeometryShaderPassthrough(),
                GpuAccessor.QueryHostSupportsShaderBallot(),
                GpuAccessor.QueryHostSupportsShaderBarrierDivergence(),
                GpuAccessor.QueryHostSupportsShaderFloat64(),
                GpuAccessor.QueryHostSupportsShaderNonUniformIndexing(),
                GpuAccessor.QueryHostSupportsTextureShadowLod(),
                GpuAccessor.QueryHostSupportsViewportMask(),
                Options.Flags.HasFlag(TranslationFlags.MetalImageAtomics));

            CodeGenParameters parameters = new CodeGenParameters(attributeUsage, definitions, resourceManager.Properties, hostCapabilities, GpuAccessor, Options.TargetApi);

            return Options.TargetLanguage switch
            {
                TargetLanguage.Glsl => new ShaderProgram(info, TargetLanguage.Glsl, GlslGenerator.Generate(sInfo, parameters)),
                TargetLanguage.Spirv => new ShaderProgram(info, TargetLanguage.Spirv, SpirvGenerator.Generate(sInfo, parameters)),
                _ => throw new NotImplementedException(Options.TargetLanguage.ToString()),
            };
        }

        private ResourceManager CreateResourceManager(bool vertexAsCompute)
        {
            ResourceManager resourceManager = new(Definitions.Stage, GpuAccessor, GetResourceReservations());

            resourceManager.UniformBounds = Options.Flags.HasFlag(TranslationFlags.MetalUniformBounds);   // nxnative: before any uniform slot gets its binding
            resourceManager.BufferImageBias = Options.Flags.HasFlag(TranslationFlags.MetalBufferImageBias);   // nxnative: see ResourceManager.NoteBufferImage
            resourceManager.StorageBounds = Options.Flags.HasFlag(TranslationFlags.MetalStorageBounds);   // nxnative: before any storage buffer gets its binding

            if (IsTransformFeedbackEmulated)
            {
                StructureType tfeDataStruct = new(new StructureField[]
                {
                    new(AggregateType.Array | AggregateType.U32, "data", 0)
                });

                for (int i = 0; i < ResourceReservations.TfeBuffersCount; i++)
                {
                    int binding = resourceManager.Reservations.GetTfeBufferStorageBufferBinding(i);
                    BufferDefinition tfeDataBuffer = new(BufferLayout.Std430, 1, binding, $"tfe_data{i}", tfeDataStruct);
                    resourceManager.Properties.AddOrUpdateStorageBuffer(tfeDataBuffer);
                }
            }

            if (vertexAsCompute)
            {
                int vertexInfoCbBinding = resourceManager.Reservations.VertexInfoConstantBufferBinding;
                BufferDefinition vertexInfoBuffer = new(BufferLayout.Std140, 0, vertexInfoCbBinding, "vb_info", VertexInfoBuffer.GetStructureType());
                resourceManager.Properties.AddOrUpdateConstantBuffer(vertexInfoBuffer);

                StructureType vertexOutputStruct = new(new StructureField[]
                {
                    new(AggregateType.Array | AggregateType.FP32, "data", 0)
                });

                int vertexOutputSbBinding = resourceManager.Reservations.VertexOutputStorageBufferBinding;
                BufferDefinition vertexOutputBuffer = new(BufferLayout.Std430, 1, vertexOutputSbBinding, "vertex_output", vertexOutputStruct);
                resourceManager.Properties.AddOrUpdateStorageBuffer(vertexOutputBuffer);

                if (Stage == ShaderStage.Vertex)
                {
                    SetBindingPair ibSetAndBinding = resourceManager.Reservations.GetIndexBufferTextureSetAndBinding();
                    TextureDefinition indexBuffer = new(ibSetAndBinding.SetIndex, ibSetAndBinding.Binding, "ib_data", SamplerType.TextureBuffer);
                    resourceManager.Properties.AddOrUpdateTexture(indexBuffer);

                    int inputMap = _program.AttributeUsage.UsedInputAttributes;

                    while (inputMap != 0)
                    {
                        int location = BitOperations.TrailingZeroCount(inputMap);
                        SetBindingPair setAndBinding = resourceManager.Reservations.GetVertexBufferTextureSetAndBinding(location);
                        TextureDefinition vaBuffer = new(setAndBinding.SetIndex, setAndBinding.Binding, $"vb_data{location}", SamplerType.TextureBuffer);
                        resourceManager.Properties.AddOrUpdateTexture(vaBuffer);

                        inputMap &= ~(1 << location);
                    }
                }
                else if (Stage == ShaderStage.Geometry)
                {
                    SetBindingPair trbSetAndBinding = resourceManager.Reservations.GetTopologyRemapBufferTextureSetAndBinding();
                    TextureDefinition remapBuffer = new(trbSetAndBinding.SetIndex, trbSetAndBinding.Binding, "trb_data", SamplerType.TextureBuffer);
                    resourceManager.Properties.AddOrUpdateTexture(remapBuffer);

                    int geometryVbOutputSbBinding = resourceManager.Reservations.GeometryVertexOutputStorageBufferBinding;
                    BufferDefinition geometryVbOutputBuffer = new(BufferLayout.Std430, 1, geometryVbOutputSbBinding, "geometry_vb_output", vertexOutputStruct);
                    resourceManager.Properties.AddOrUpdateStorageBuffer(geometryVbOutputBuffer);

                    StructureType geometryIbOutputStruct = new(new StructureField[]
                    {
                        new(AggregateType.Array | AggregateType.U32, "data", 0)
                    });

                    int geometryIbOutputSbBinding = resourceManager.Reservations.GeometryIndexOutputStorageBufferBinding;
                    BufferDefinition geometryIbOutputBuffer = new(BufferLayout.Std430, 1, geometryIbOutputSbBinding, "geometry_ib_output", geometryIbOutputStruct);
                    resourceManager.Properties.AddOrUpdateStorageBuffer(geometryIbOutputBuffer);
                }

                resourceManager.SetVertexAsComputeLocalMemories(Definitions.Stage, Definitions.InputTopology);
            }

            return resourceManager;
        }

        private ShaderDefinitions GetDefinitions(bool vertexAsCompute)
        {
            if (vertexAsCompute)
            {
                return new ShaderDefinitions(ShaderStage.Compute, 32, GpuAccessor.QueryGeometryInputFixed() ? 1 : 32, 1);
            }
            else
            {
                return Definitions;
            }
        }

        public ResourceReservations GetResourceReservations()
        {
            IoUsage ioUsage = _program.GetIoUsage();

            if (Definitions.GpPassthrough)
            {
                ioUsage = ioUsage.Combine(_vertexOutput);
            }

            return new ResourceReservations(GpuAccessor, IsTransformFeedbackEmulated, vertexAsCompute: true, _vertexOutput, ioUsage);
        }

        public void SetVertexOutputMapForGeometryAsCompute(TranslatorContext vertexContext)
        {
            _vertexOutput = vertexContext._program.GetIoUsage();
        }

        public ShaderProgram GenerateVertexPassthroughForCompute()
        {
            AttributeUsage attributeUsage = new AttributeUsage(GpuAccessor);
            ResourceManager resourceManager = new ResourceManager(ShaderStage.Vertex, GpuAccessor);

            ResourceReservations reservations = GetResourceReservations();

            int vertexInfoCbBinding = reservations.VertexInfoConstantBufferBinding;

            if (Stage == ShaderStage.Vertex)
            {
                BufferDefinition vertexInfoBuffer = new(BufferLayout.Std140, 0, vertexInfoCbBinding, "vb_info", VertexInfoBuffer.GetStructureType());
                resourceManager.Properties.AddOrUpdateConstantBuffer(vertexInfoBuffer);
            }

            StructureType vertexInputStruct = new(new StructureField[]
            {
                new(AggregateType.Array | AggregateType.FP32, "data", 0)
            });

            int vertexDataSbBinding = reservations.VertexOutputStorageBufferBinding;
            BufferDefinition vertexOutputBuffer = new(BufferLayout.Std430, 1, vertexDataSbBinding, "vb_input", vertexInputStruct);
            resourceManager.Properties.AddOrUpdateStorageBuffer(vertexOutputBuffer);

            EmitterContext context = new EmitterContext();

            Operand vertexIndex = Options.TargetApi == TargetApi.OpenGL
                ? context.Load(StorageKind.Input, IoVariable.VertexId)
                : context.Load(StorageKind.Input, IoVariable.VertexIndex);

            if (Stage == ShaderStage.Vertex)
            {
                Operand vertexCount = context.Load(StorageKind.ConstantBuffer, vertexInfoCbBinding, Const((int)VertexInfoBufferField.VertexCounts), Const(0));

                // Base instance will be always zero when this shader is used, so which one we use here doesn't really matter.
                Operand instanceId = Options.TargetApi == TargetApi.OpenGL
                    ? context.Load(StorageKind.Input, IoVariable.InstanceId)
                    : context.Load(StorageKind.Input, IoVariable.InstanceIndex);

                vertexIndex = context.IAdd(context.IMultiply(instanceId, vertexCount), vertexIndex);
            }

            Operand baseOffset = context.IMultiply(vertexIndex, Const(reservations.OutputSizePerInvocation));

            foreach ((IoDefinition ioDefinition, int inputOffset) in reservations.Offsets)
            {
                if (ioDefinition.StorageKind != StorageKind.Output)
                {
                    continue;
                }

                Operand vertexOffset = inputOffset != 0 ? context.IAdd(baseOffset, Const(inputOffset)) : baseOffset;
                Operand value = context.Load(StorageKind.StorageBuffer, vertexDataSbBinding, Const(0), vertexOffset);

                if (ioDefinition.IoVariable == IoVariable.UserDefined)
                {
                    context.Store(StorageKind.Output, ioDefinition.IoVariable, null, Const(ioDefinition.Location), Const(ioDefinition.Component), value);
                    attributeUsage.SetOutputUserAttribute(ioDefinition.Location);
                }
                else if (ResourceReservations.IsVectorOrArrayVariable(ioDefinition.IoVariable))
                {
                    context.Store(StorageKind.Output, ioDefinition.IoVariable, null, Const(ioDefinition.Component), value);
                }
                else
                {
                    context.Store(StorageKind.Output, ioDefinition.IoVariable, null, value);
                }
            }

            Operation[] operations = context.GetOperations();
            ControlFlowGraph cfg = ControlFlowGraph.Create(operations);
            Function function = new Function(cfg.Blocks, "main", false, 0, 0);

            TransformFeedbackOutput[] transformFeedbackOutputs = GetTransformFeedbackOutputs(GpuAccessor, out ulong transformFeedbackVecMap);

            ShaderDefinitions definitions = new ShaderDefinitions(ShaderStage.Vertex, transformFeedbackVecMap, transformFeedbackOutputs)
            {
                LastInVertexPipeline = true
            };

            return Generate(
                new[] { function },
                attributeUsage,
                definitions,
                definitions,
                resourceManager,
                FeatureFlags.None,
                0);
        }

        public ShaderProgram GenerateGeometryPassthrough()
        {
            int outputAttributesMask = AttributeUsage.UsedOutputAttributes;
            int layerOutputAttr = LayerOutputAttribute;

            if (LayerOutputWritten)
            {
                outputAttributesMask |= 1 << ((layerOutputAttr - AttributeConsts.UserAttributeBase) / 16);
            }

            OutputTopology outputTopology;
            int maxOutputVertices;

            switch (Definitions.InputTopology)
            {
                case InputTopology.Points:
                    outputTopology = OutputTopology.PointList;
                    maxOutputVertices = 1;
                    break;
                case InputTopology.Lines:
                case InputTopology.LinesAdjacency:
                    outputTopology = OutputTopology.LineStrip;
                    maxOutputVertices = 2;
                    break;
                default:
                    outputTopology = OutputTopology.TriangleStrip;
                    maxOutputVertices = 3;
                    break;
            }

            AttributeUsage attributeUsage = new AttributeUsage(GpuAccessor);
            ResourceManager resourceManager = new ResourceManager(ShaderStage.Geometry, GpuAccessor);

            EmitterContext context = new EmitterContext();

            for (int v = 0; v < maxOutputVertices; v++)
            {
                int outAttrsMask = outputAttributesMask;

                while (outAttrsMask != 0)
                {
                    int attrIndex = BitOperations.TrailingZeroCount(outAttrsMask);

                    outAttrsMask &= ~(1 << attrIndex);

                    for (int c = 0; c < 4; c++)
                    {
                        int attr = AttributeConsts.UserAttributeBase + attrIndex * 16 + c * 4;

                        Operand value = context.Load(StorageKind.Input, IoVariable.UserDefined, Const(attrIndex), Const(v), Const(c));

                        if (attr == layerOutputAttr)
                        {
                            context.Store(StorageKind.Output, IoVariable.Layer, null, value);
                        }
                        else
                        {
                            context.Store(StorageKind.Output, IoVariable.UserDefined, null, Const(attrIndex), Const(c), value);
                        }
                    }
                }

                for (int c = 0; c < 4; c++)
                {
                    Operand value = context.Load(StorageKind.Input, IoVariable.Position, Const(v), Const(c));

                    context.Store(StorageKind.Output, IoVariable.Position, null, Const(c), value);
                }

                context.EmitVertex();
            }

            context.EndPrimitive();

            Operation[] operations = context.GetOperations();
            ControlFlowGraph cfg = ControlFlowGraph.Create(operations);
            Function function = new Function(cfg.Blocks, "main", false, 0, 0);

            ShaderDefinitions definitions = new ShaderDefinitions(
                ShaderStage.Geometry,
                GpuAccessor.QueryGraphicsState(),
                false,
                1,
                outputTopology,
                maxOutputVertices);

            return Generate(
                new[] { function },
                attributeUsage,
                definitions,
                definitions,
                resourceManager,
                FeatureFlags.RtLayer,
                0);
        }
    }
}
