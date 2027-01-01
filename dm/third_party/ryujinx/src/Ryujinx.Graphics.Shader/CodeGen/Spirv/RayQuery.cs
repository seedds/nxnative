using Ryujinx.Graphics.Shader.Instructions;
using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using Ryujinx.Graphics.Shader.StructuredIr;
using Ryujinx.Graphics.Shader.Translation;
using System;
using System.Collections.Generic;
using System.Linq;
using static Spv.Specification;
using SpvInstruction = Spv.Generator.Instruction;

namespace Ryujinx.Graphics.Shader.CodeGen.Spirv
{
    static partial class Instructions
    {
        // Sources: private hit-memory ID, Vulkan ray flags, mask, origin.xyz,
        // tmin, direction.xyz, tmax. The software scheduler admits only opaque
        // triangles; a procedural/nonopaque candidate is an explicit fault.
        // Context words: type,t,primitive,geometry,instance,customID,front,u,v,
        // inverse[12] (row-major 3x4), fault. No opaque BVH representation leaks.
        private static OperationResult GenerateRayQueryTrace(CodeGenContext context, AstOperation operation)
        {
            if (operation.SourcesCount != 11 || context.RayQueryScene == null ||
                operation.GetSource(1) is not AstOperand { Type: OperandType.Constant, Value: 1 } ||
                operation.GetSource(0) is not AstOperand { Type: OperandType.Constant } memory ||
                !context.Properties.LocalMemories.TryGetValue(memory.Value, out MemoryDefinition definition) ||
                definition.ArrayLength < 22 || definition.Type != (AggregateType.Array | AggregateType.U32))
            {
                throw new InvalidOperationException("RayQueryTrace requires a scene and a 22-word private hit context.");
            }

            SpvInstruction u32 = context.TypeU32(), f32 = context.TypeFP32(), boolean = context.TypeBool();
            SpvInstruction query = context.RayQueryVariable;
            SpvInstruction zero = context.Constant(u32, 0), one = context.Constant(u32, 1);
            SpvInstruction committed = context.Constant(context.TypeS32(), 1);
            SpvInstruction Src(int index, AggregateType type) => context.Get(type, operation.GetSource(index));
            void Store(int index, SpvInstruction value)
            {
                context.Store(context.AccessChain(context.TypePointer(StorageClass.Private, u32),
                    context.LocalMemories[memory.Value], context.Constant(context.TypeS32(), index)), value);
            }
            SpvInstruction Bits(SpvInstruction value) => context.Bitcast(u32, value);
            SpvInstruction Vector(int first) => context.CompositeConstruct(context.TypeVector(f32, 3),
                Src(first, AggregateType.FP32), Src(first + 1, AggregateType.FP32), Src(first + 2, AggregateType.FP32));

            for (int word = 0; word < 22; word++) Store(word, zero);
            context.RayQueryInitializeKHR(query, context.Load(context.TypeAccelerationStructureKHR(), context.RayQueryScene),
                Src(1, AggregateType.U32), Src(2, AggregateType.U32), Vector(3), Src(6, AggregateType.FP32),
                Vector(7), Src(10, AggregateType.FP32));

            SpvInstruction header = context.Label(), candidate = context.Label();
            SpvInstruction next = context.Label(), done = context.Label();
            context.Branch(header);
            context.AddLabel(header);
            SpvInstruction proceed = context.RayQueryProceedKHR(boolean, query);
            context.LoopMerge(done, next, LoopControlMask.MaskNone);
            context.BranchConditional(proceed, candidate, done);
            context.AddLabel(candidate);
            Store(21, one); // Do not silently treat unsupported candidates as misses.
            context.Branch(next);
            context.AddLabel(next);
            context.Branch(header);
            context.AddLabel(done);

            SpvInstruction type = context.RayQueryGetIntersectionTypeKHR(u32, query, committed);
            Store(0, type);
            SpvInstruction hit = context.Label(), merge = context.Label();
            SpvInstruction isTriangle = context.IEqual(boolean, type, one);
            context.SelectionMerge(merge, SelectionControlMask.MaskNone);
            context.BranchConditional(isTriangle, hit, merge);
            context.AddLabel(hit);
            Store(1, Bits(context.RayQueryGetIntersectionTKHR(f32, query, committed)));
            Store(2, context.RayQueryGetIntersectionPrimitiveIndexKHR(u32, query, committed));
            Store(3, context.RayQueryGetIntersectionGeometryIndexKHR(u32, query, committed));
            Store(4, context.RayQueryGetIntersectionInstanceIdKHR(u32, query, committed));
            Store(5, context.RayQueryGetIntersectionInstanceCustomIndexKHR(u32, query, committed));
            Store(6, context.Select(u32, context.RayQueryGetIntersectionFrontFaceKHR(boolean, query, committed), one, zero));
            SpvInstruction barycentric = context.RayQueryGetIntersectionBarycentricsKHR(context.TypeVector(f32, 2), query, committed);
            Store(7, Bits(context.CompositeExtract(f32, barycentric, 0)));
            Store(8, Bits(context.CompositeExtract(f32, barycentric, 1)));
            SpvInstruction inverse = context.RayQueryGetIntersectionWorldToObjectKHR(
                context.TypeMatrix(context.TypeVector(f32, 3), 4), query, committed);
            for (int row = 0; row < 3; row++)
            {
                for (int column = 0; column < 4; column++)
                {
                    Store(9 + row * 4 + column, Bits(context.CompositeExtract(f32, inverse, column, row)));
                }
            }
            context.Branch(merge);
            context.AddLabel(merge);
            return OperationResult.Invalid;
        }

        private static OperationResult GenerateRayQueryInit(CodeGenContext context, AstOperation operation)
        {
            if (operation.SourcesCount != 10 || context.RayQueryScene == null)
            {
                throw new InvalidOperationException("RayQueryInit requires a scene and 10 ray parameters.");
            }
            SpvInstruction f32 = context.TypeFP32();
            SpvInstruction Src(int index, AggregateType type) => context.Get(type, operation.GetSource(index));
            SpvInstruction Vector(int first) => context.CompositeConstruct(context.TypeVector(f32, 3),
                Src(first, AggregateType.FP32), Src(first + 1, AggregateType.FP32), Src(first + 2, AggregateType.FP32));
            context.RayQueryInitializeKHR(context.RayQueryVariable,
                context.Load(context.TypeAccelerationStructureKHR(), context.RayQueryScene),
                Src(0, AggregateType.U32), Src(1, AggregateType.U32),
                Vector(2), Src(5, AggregateType.FP32), Vector(6), Src(9, AggregateType.FP32));
            return OperationResult.Invalid;
        }

        private static OperationResult GenerateRayQueryProceed(CodeGenContext context, AstOperation operation)
        {
            if (operation.SourcesCount != 1 || operation.GetSource(0) is not AstOperand { Type: OperandType.Constant } memory ||
                !context.Properties.LocalMemories.TryGetValue(memory.Value, out MemoryDefinition definition) ||
                definition.ArrayLength < 22 || definition.Type != (AggregateType.Array | AggregateType.U32))
            {
                throw new InvalidOperationException("RayQueryProceed requires a 22-word private hit context.");
            }
            SpvInstruction u32 = context.TypeU32(), boolean = context.TypeBool();
            SpvInstruction proceed = context.RayQueryProceedKHR(boolean, context.RayQueryVariable);
            SpvInstruction val = context.Select(u32, proceed, context.Constant(u32, 1), context.Constant(u32, 0));
            context.Store(context.AccessChain(context.TypePointer(StorageClass.Private, u32),
                context.LocalMemories[memory.Value], context.Constant(context.TypeS32(), 21)), val);
            return OperationResult.Invalid;
        }

        private static OperationResult GenerateRayQueryReadHit(CodeGenContext context, AstOperation operation)
        {
            if (operation.SourcesCount != 2 ||
                operation.GetSource(0) is not AstOperand { Type: OperandType.Constant } memory ||
                operation.GetSource(1) is not AstOperand { Type: OperandType.Constant } scopeOp ||
                scopeOp.Value is not (0 or 1) ||
                !context.Properties.LocalMemories.TryGetValue(memory.Value, out MemoryDefinition definition) ||
                definition.ArrayLength < 22 || definition.Type != (AggregateType.Array | AggregateType.U32))
            {
                throw new InvalidOperationException("RayQueryReadHit requires a 22-word private hit context and scope 0/1.");
            }
            SpvInstruction u32 = context.TypeU32(), f32 = context.TypeFP32(), boolean = context.TypeBool();
            SpvInstruction query = context.RayQueryVariable;
            SpvInstruction zero = context.Constant(u32, 0), one = context.Constant(u32, 1), two = context.Constant(u32, 2);
            SpvInstruction scope = context.Constant(context.TypeS32(), scopeOp.Value);
            void Store(int index, SpvInstruction value)
            {
                context.Store(context.AccessChain(context.TypePointer(StorageClass.Private, u32),
                    context.LocalMemories[memory.Value], context.Constant(context.TypeS32(), index)), value);
            }
            SpvInstruction Bits(SpvInstruction value) => context.Bitcast(u32, value);
            SpvInstruction rawType = context.RayQueryGetIntersectionTypeKHR(u32, query, scope);
            SpvInstruction isTriangle = scopeOp.Value == 1
                ? context.IEqual(boolean, rawType, one)
                : context.IEqual(boolean, rawType, zero);
            SpvInstruction normType = scopeOp.Value == 1 ? rawType : context.Select(u32, isTriangle, one, two);
            Store(0, normType);
            SpvInstruction hit = context.Label(), merge = context.Label();
            context.SelectionMerge(merge, SelectionControlMask.MaskNone);
            context.BranchConditional(isTriangle, hit, merge);
            context.AddLabel(hit);
            Store(1, Bits(context.RayQueryGetIntersectionTKHR(f32, query, scope)));
            Store(2, context.RayQueryGetIntersectionPrimitiveIndexKHR(u32, query, scope));
            Store(3, context.RayQueryGetIntersectionGeometryIndexKHR(u32, query, scope));
            Store(4, context.RayQueryGetIntersectionInstanceIdKHR(u32, query, scope));
            Store(5, context.RayQueryGetIntersectionInstanceCustomIndexKHR(u32, query, scope));
            Store(6, context.Select(u32, context.RayQueryGetIntersectionFrontFaceKHR(boolean, query, scope), one, zero));
            SpvInstruction barycentric = context.RayQueryGetIntersectionBarycentricsKHR(context.TypeVector(f32, 2), query, scope);
            Store(7, Bits(context.CompositeExtract(f32, barycentric, 0)));
            Store(8, Bits(context.CompositeExtract(f32, barycentric, 1)));
            if (scopeOp.Value == 1)
            {
                SpvInstruction inverse = context.RayQueryGetIntersectionWorldToObjectKHR(
                    context.TypeMatrix(context.TypeVector(f32, 3), 4), query, scope);
                for (int row = 0; row < 3; row++)
                {
                    for (int column = 0; column < 4; column++)
                    {
                        Store(9 + row * 4 + column, Bits(context.CompositeExtract(f32, inverse, column, row)));
                    }
                }
                if (definition.ArrayLength >= 34)
                {
                    SpvInstruction forward = context.RayQueryGetIntersectionObjectToWorldKHR(
                        context.TypeMatrix(context.TypeVector(f32, 3), 4), query, scope);
                    for (int row = 0; row < 3; row++)
                    {
                        for (int column = 0; column < 4; column++)
                        {
                            Store(22 + row * 4 + column, Bits(context.CompositeExtract(f32, forward, column, row)));
                        }
                    }
                }
            }
            context.Branch(merge);
            context.AddLabel(merge);
            return OperationResult.Invalid;
        }

        private static OperationResult GenerateRayQueryConfirm(CodeGenContext context, AstOperation operation)
        {
            context.RayQueryConfirmIntersectionKHR(context.RayQueryVariable);
            return OperationResult.Invalid;
        }

        private static OperationResult GenerateRayQueryTerminate(CodeGenContext context, AstOperation operation)
        {
            context.RayQueryTerminateKHR(context.RayQueryVariable);
            return OperationResult.Invalid;
        }

        // Ampere TTU inline RayQuery step (InstEmitAmpereTtu.ATtuGo).
        // Sources: private ttu_state memory ID (48 x u32), c[0] constant buffer binding.
        private static OperationResult GenerateTtuStep(CodeGenContext context, AstOperation operation)
        {
            if (operation.SourcesCount != 2 ||
                operation.GetSource(0) is not AstOperand { Type: OperandType.Constant } memory ||
                operation.GetSource(1) is not AstOperand { Type: OperandType.Constant } c0Operand ||
                !context.Properties.LocalMemories.TryGetValue(memory.Value, out MemoryDefinition definition) ||
                definition.ArrayLength < 48 || definition.Type != (AggregateType.Array | AggregateType.U32))
            {
                throw new InvalidOperationException("TtuStep requires a 48-word private ttu_state array and c[0] binding.");
            }

            if (context.AccelerationStructures.Count == 0 || context.RayQueryVariable == null)
            {
                throw new InvalidOperationException("TtuStep requires at least one acceleration structure binding.");
            }

            SpvInstruction u32 = context.TypeU32(), s32 = context.TypeS32(), f32 = context.TypeFP32(), boolean = context.TypeBool();
            SpvInstruction vec2f = context.TypeVector(f32, 2), vec3f = context.TypeVector(f32, 3);
            SpvInstruction ptrPrivU32 = context.TypePointer(StorageClass.Private, u32);
            SpvInstruction ptrUniformF32 = context.TypePointer(StorageClass.Uniform, f32);
            SpvInstruction asType = context.TypeAccelerationStructureKHR();
            SpvInstruction query = context.RayQueryVariable;
            SpvInstruction stateMem = context.LocalMemories[memory.Value];

            SpvInstruction UConst(uint v) => context.Constant(u32, v);
            SpvInstruction SConst(int v) => context.Constant(s32, v);

            SpvInstruction zeroU = UConst(0), oneU = UConst(1), signMask = UConst(0x80000000u), absMask = UConst(0x7fffffffu);
            SpvInstruction candScope = SConst(0), commScope = SConst(1);

            SpvInstruction LoadU(int index) => context.Load(u32, context.AccessChain(ptrPrivU32, stateMem, SConst(index)));
            SpvInstruction LoadF(int index) => context.Bitcast(f32, LoadU(index));
            void StoreU(int index, SpvInstruction value) => context.Store(context.AccessChain(ptrPrivU32, stateMem, SConst(index)), value);
            SpvInstruction Bits(SpvInstruction value) => context.Bitcast(u32, value);
            SpvInstruction And(SpvInstruction a, SpvInstruction b) => context.BitwiseAnd(u32, a, b);
            SpvInstruction Or(SpvInstruction a, SpvInstruction b) => context.BitwiseOr(u32, a, b);
            SpvInstruction Shl(SpvInstruction a, SpvInstruction b) => context.ShiftLeftLogical(u32, a, b);
            SpvInstruction Shr(SpvInstruction a, SpvInstruction b) => context.ShiftRightLogical(u32, a, b);
            SpvInstruction Land(SpvInstruction a, SpvInstruction b) => context.LogicalAnd(boolean, a, b);

            // Pack (geometryIndex, primitiveIndex) into Ampere TTU 0x300.Rd+0 modes 0..5 (top 3 bits < 6 so indirect/OMM paths are bypassed).
            SpvInstruction PackGeomPrim(SpvInstruction geom, SpvInstruction prim)
            {
                SpvInstruction m5 = Or(UConst(5u << 29), Or(Shl(And(geom, UConst(0xfffffu)), UConst(8)), And(prim, UConst(0xffu))));
                SpvInstruction m4 = Or(UConst(4u << 29), Or(Shl(geom, UConst(12)), prim));
                SpvInstruction m3 = Or(UConst(3u << 29), Or(Shl(geom, UConst(16)), prim));
                SpvInstruction m2 = Or(UConst(2u << 29), Or(Shl(geom, UConst(20)), prim));
                SpvInstruction m1 = Or(UConst(1u << 29), Or(Shl(geom, UConst(24)), prim));
                SpvInstruction m0 = And(prim, UConst(0x0fffffffu));

                SpvInstruction fit4 = Land(context.ULessThan(boolean, geom, UConst(1u << 16)), context.ULessThan(boolean, prim, UConst(1u << 12)));
                SpvInstruction fit3 = Land(context.ULessThan(boolean, geom, UConst(1u << 12)), context.ULessThan(boolean, prim, UConst(1u << 16)));
                SpvInstruction fit2 = Land(context.ULessThan(boolean, geom, UConst(1u << 8)), context.ULessThan(boolean, prim, UConst(1u << 20)));
                SpvInstruction fit1 = Land(context.ULessThan(boolean, geom, UConst(1u << 4)), context.ULessThan(boolean, prim, UConst(1u << 24)));
                SpvInstruction fit0 = Land(context.IEqual(boolean, geom, zeroU), context.ULessThan(boolean, prim, UConst(1u << 28)));

                SpvInstruction res = context.Select(u32, fit4, m4, m5);
                res = context.Select(u32, fit3, m3, res);
                res = context.Select(u32, fit2, m2, res);
                res = context.Select(u32, fit1, m1, res);
                return context.Select(u32, fit0, m0, res);
            }

            void WriteMiss()
            {
                StoreU(InstEmit.TtuOut300 + 0, zeroU);
                StoreU(InstEmit.TtuOut300 + 1, zeroU);
                StoreU(InstEmit.TtuOut300 + 2, zeroU);
                StoreU(InstEmit.TtuOut300 + 3, UConst(0xe0000000u));
                StoreU(InstEmit.TtuOut320 + 0, zeroU);
                StoreU(InstEmit.TtuOut320 + 1, zeroU);
                StoreU(InstEmit.TtuOut380 + 0, zeroU);
                StoreU(InstEmit.TtuOut380 + 1, zeroU);
                StoreU(InstEmit.TtuOut380 + 2, zeroU);
                StoreU(InstEmit.TtuOut380 + 3, zeroU);
                StoreU(InstEmit.TtuPrevCandidate, zeroU);
            }

            void WriteHit(bool isCandidate)
            {
                SpvInstruction scope = isCandidate ? candScope : commScope;
                SpvInstruction hitTBits = Bits(context.RayQueryGetIntersectionTKHR(f32, query, scope));
                SpvInstruction geom = context.RayQueryGetIntersectionGeometryIndexKHR(u32, query, scope);
                SpvInstruction prim = context.RayQueryGetIntersectionPrimitiveIndexKHR(u32, query, scope);
                SpvInstruction inst = context.RayQueryGetIntersectionInstanceIdKHR(u32, query, scope);
                SpvInstruction front = context.RayQueryGetIntersectionFrontFaceKHR(boolean, query, scope);
                SpvInstruction bary = context.RayQueryGetIntersectionBarycentricsKHR(vec2f, query, scope);

                SpvInstruction baryU = And(Bits(context.CompositeExtract(f32, bary, 0)), absMask);
                SpvInstruction baryV = And(Bits(context.CompositeExtract(f32, bary, 1)), absMask);
                SpvInstruction backBit = context.Select(u32, front, zeroU, signMask);
                SpvInstruction hitTWord = isCandidate ? Or(hitTBits, signMask) : And(hitTBits, absMask);

                StoreU(InstEmit.TtuOut300 + 0, PackGeomPrim(geom, prim));
                StoreU(InstEmit.TtuOut300 + 1, hitTWord);
                StoreU(InstEmit.TtuOut300 + 2, Or(baryU, backBit));
                StoreU(InstEmit.TtuOut300 + 3, baryV);
                StoreU(InstEmit.TtuOut320 + 0, zeroU);
                StoreU(InstEmit.TtuOut320 + 1, context.IAdd(u32, inst, oneU));
                StoreU(InstEmit.TtuOut380 + 0, zeroU);
                StoreU(InstEmit.TtuOut380 + 1, isCandidate ? oneU : zeroU);
                StoreU(InstEmit.TtuOut380 + 2, zeroU);
                StoreU(InstEmit.TtuOut380 + 3, zeroU);

                if (isCandidate)
                {
                    StoreU(InstEmit.TtuPrevCandidate, oneU);
                    StoreU(InstEmit.TtuPrevCandT, And(hitTBits, absMask));
                }
                else
                {
                    StoreU(InstEmit.TtuPrevCandidate, zeroU);
                }
            }

            // Skip-all degenerate ray check: 0x080.w1 bits[1:0] == 3 (emitted by NV compiler when ray dir == 0).
            SpvInstruction triState = LoadU(InstEmit.TtuSlot080 + 1);
            SpvInstruction skipAll = context.IEqual(boolean, And(triState, UConst(3u)), UConst(3u));
            SpvInstruction lblSkip = context.Label(), lblRun = context.Label(), lblDone = context.Label();
            context.SelectionMerge(lblDone, SelectionControlMask.MaskNone);
            context.BranchConditional(skipAll, lblSkip, lblRun);

            context.AddLabel(lblSkip);
            WriteMiss();
            context.Branch(lblDone);

            context.AddLabel(lblRun);
            SpvInstruction hasInit = context.INotEqual(boolean, LoadU(InstEmit.TtuHasInit), zeroU);
            SpvInstruction lblInit = context.Label(), lblResume = context.Label(), lblAfterInit = context.Label();
            context.SelectionMerge(lblAfterInit, SelectionControlMask.MaskNone);
            context.BranchConditional(hasInit, lblInit, lblResume);

            // Initial trace (0x200 was written).
            context.AddLabel(lblInit);
            {
                SpvInstruction flags0 = LoadU(InstEmit.TtuSlot000 + 0);
                SpvInstruction cullMask = And(Shr(flags0, UConst(24)), UConst(0xffu));
                SpvInstruction termFirst = Shr(And(flags0, UConst(0x80u)), UConst(5));
                SpvInstruction cullFace = And(flags0, UConst(0x30u));

                SpvInstruction opaqueAct = And(Shr(triState, UConst(12)), UConst(3u));
                SpvInstruction nonOpaqueAct = And(Shr(triState, UConst(16)), UConst(3u));

                SpvInstruction fOpaque = context.Select(u32,
                    Land(context.IEqual(boolean, opaqueAct, zeroU), context.IEqual(boolean, nonOpaqueAct, zeroU)),
                    UConst(0x01u), zeroU);
                SpvInstruction fNoOpaque = context.Select(u32,
                    Land(context.IEqual(boolean, opaqueAct, oneU), context.IEqual(boolean, nonOpaqueAct, oneU)),
                    UConst(0x02u), zeroU);
                SpvInstruction fCullOpaque = context.Select(u32, context.IEqual(boolean, opaqueAct, UConst(2u)), UConst(0x40u), zeroU);
                SpvInstruction fCullNoOpaque = context.Select(u32, context.IEqual(boolean, nonOpaqueAct, UConst(2u)), UConst(0x80u), zeroU);

                SpvInstruction vkFlags = Or(Or(termFirst, cullFace), Or(Or(fOpaque, fNoOpaque), Or(fCullOpaque, fCullNoOpaque)));

                SpvInstruction origin = context.CompositeConstruct(vec3f, LoadF(InstEmit.TtuSlot040 + 0), LoadF(InstEmit.TtuSlot040 + 1), LoadF(InstEmit.TtuSlot040 + 2));
                SpvInstruction tmin = LoadF(InstEmit.TtuSlot040 + 3);
                SpvInstruction dir = context.CompositeConstruct(vec3f, LoadF(InstEmit.TtuSlot050 + 0), LoadF(InstEmit.TtuSlot050 + 1), LoadF(InstEmit.TtuSlot050 + 2));
                SpvInstruction tmax = LoadF(InstEmit.TtuSlot050 + 3);

                StoreU(InstEmit.TtuPrevCandidate, zeroU);

                var asSlots = context.AccelerationStructures.ToList();
                if (asSlots.Count == 1)
                {
                    context.RayQueryInitializeKHR(query, context.Load(asType, asSlots[0].Value), vkFlags, cullMask, origin, tmin, dir, tmax);
                }
                else
                {
                    // Multi-AS shader: match 48-bit TLAS address in 0x200 against c[0][0x900 + 8*slot].
                    SpvInstruction c0Var = context.ConstantBuffers[c0Operand.Value];
                    SpvInstruction rootLo = LoadU(InstEmit.TtuSlot200 + 0);
                    SpvInstruction addrMask = UConst(0x0fffffffu);
                    SpvInstruction rootHi = And(LoadU(InstEmit.TtuSlot200 + 1), addrMask);

                    void EmitAsSelect(int idx)
                    {
                        var (slot, asVar) = asSlots[idx];
                        if (idx == asSlots.Count - 1)
                        {
                            context.RayQueryInitializeKHR(query, context.Load(asType, asVar), vkFlags, cullMask, origin, tmin, dir, tmax);
                            return;
                        }

                        int wordIdx = (0x900 / 4) + slot * 2;
                        SpvInstruction c0Lo = Bits(context.Load(f32, context.AccessChain(ptrUniformF32, c0Var, SConst(0), SConst(wordIdx / 4), SConst(wordIdx & 3))));
                        SpvInstruction c0Hi = And(
                            Bits(context.Load(f32, context.AccessChain(ptrUniformF32, c0Var, SConst(0), SConst((wordIdx + 1) / 4), SConst((wordIdx + 1) & 3)))),
                            addrMask);
                        SpvInstruction matches = Land(context.IEqual(boolean, rootLo, c0Lo), context.IEqual(boolean, rootHi, c0Hi));

                        SpvInstruction lblMatch = context.Label(), lblOther = context.Label(), lblMerge = context.Label();
                        context.SelectionMerge(lblMerge, SelectionControlMask.MaskNone);
                        context.BranchConditional(matches, lblMatch, lblOther);

                        context.AddLabel(lblMatch);
                        context.RayQueryInitializeKHR(query, context.Load(asType, asVar), vkFlags, cullMask, origin, tmin, dir, tmax);
                        context.Branch(lblMerge);

                        context.AddLabel(lblOther);
                        EmitAsSelect(idx + 1);
                        context.Branch(lblMerge);

                        context.AddLabel(lblMerge);
                    }

                    EmitAsSelect(0);
                }

                context.Branch(lblAfterInit);
            }

            // Resume trace (0x100 was written): if previous step paused on a candidate and tmax shrank to <= prev_cand_t, confirm it.
            context.AddLabel(lblResume);
            {
                SpvInstruction wasCand = context.INotEqual(boolean, LoadU(InstEmit.TtuPrevCandidate), zeroU);
                SpvInstruction shrunk = context.FOrdLessThanEqual(boolean, LoadF(InstEmit.TtuSlot050 + 3), LoadF(InstEmit.TtuPrevCandT));
                SpvInstruction doConfirm = Land(wasCand, shrunk);

                SpvInstruction lblConfirm = context.Label(), lblResumeDone = context.Label();
                context.SelectionMerge(lblResumeDone, SelectionControlMask.MaskNone);
                context.BranchConditional(doConfirm, lblConfirm, lblResumeDone);

                context.AddLabel(lblConfirm);
                context.RayQueryConfirmIntersectionKHR(query);
                context.Branch(lblResumeDone);

                context.AddLabel(lblResumeDone);
                context.Branch(lblAfterInit);
            }

            // Advance RayQueryProceedKHR (looping past any unsupported procedural AABB candidates).
            context.AddLabel(lblAfterInit);
            SpvInstruction lblLoopHeader = context.Label();
            SpvInstruction lblProceedTrue = context.Label();
            SpvInstruction lblCandTri = context.Label();
            SpvInstruction lblCandSkip = context.Label();
            SpvInstruction lblProceedFalse = context.Label();
            SpvInstruction lblCommTri = context.Label();
            SpvInstruction lblCommMiss = context.Label();
            SpvInstruction lblCommDone = context.Label();
            SpvInstruction lblLoopContinue = context.Label();
            SpvInstruction lblLoopExit = context.Label();

            context.Branch(lblLoopHeader);
            context.AddLabel(lblLoopHeader);
            context.LoopMerge(lblLoopExit, lblLoopContinue, LoopControlMask.MaskNone);
            SpvInstruction proceed = context.RayQueryProceedKHR(boolean, query);
            context.BranchConditional(proceed, lblProceedTrue, lblProceedFalse);

            context.AddLabel(lblProceedTrue);
            SpvInstruction candType = context.RayQueryGetIntersectionTypeKHR(u32, query, candScope);
            SpvInstruction isCandTri = context.IEqual(boolean, candType, zeroU);
            context.SelectionMerge(lblCandSkip, SelectionControlMask.MaskNone);
            context.BranchConditional(isCandTri, lblCandTri, lblCandSkip);

            context.AddLabel(lblCandTri);
            WriteHit(isCandidate: true);
            context.Branch(lblLoopExit);

            context.AddLabel(lblCandSkip);
            context.Branch(lblLoopContinue);

            context.AddLabel(lblProceedFalse);
            SpvInstruction commType = context.RayQueryGetIntersectionTypeKHR(u32, query, commScope);
            SpvInstruction isCommTri = context.IEqual(boolean, commType, oneU);
            context.SelectionMerge(lblCommDone, SelectionControlMask.MaskNone);
            context.BranchConditional(isCommTri, lblCommTri, lblCommMiss);

            context.AddLabel(lblCommTri);
            WriteHit(isCandidate: false);
            context.Branch(lblCommDone);

            context.AddLabel(lblCommMiss);
            WriteMiss();
            context.Branch(lblCommDone);

            context.AddLabel(lblCommDone);
            context.Branch(lblLoopExit);

            context.AddLabel(lblLoopContinue);
            context.Branch(lblLoopHeader);

            context.AddLabel(lblLoopExit);
            context.Branch(lblDone);

            context.AddLabel(lblDone);
            return OperationResult.Invalid;
        }
    }
}
