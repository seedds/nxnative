using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using Ryujinx.Graphics.Shader.StructuredIr;
using Ryujinx.Graphics.Shader.Translation;
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Numerics;
using static Spv.Specification;

namespace Ryujinx.Graphics.Shader.CodeGen.Spirv
{
    using SpvInstruction = Spv.Generator.Instruction;
    using SpvLiteralInteger = Spv.Generator.LiteralInteger;

    static partial class Instructions
    {
        private const MemorySemanticsMask DefaultMemorySemantics =
            MemorySemanticsMask.ImageMemory |
            MemorySemanticsMask.AtomicCounterMemory |
            MemorySemanticsMask.WorkgroupMemory |
            MemorySemanticsMask.UniformMemory |
            MemorySemanticsMask.AcquireRelease;

        private static readonly Func<CodeGenContext, AstOperation, OperationResult>[] _instTable;

        static Instructions()
        {
            _instTable = new Func<CodeGenContext, AstOperation, OperationResult>[(int)Instruction.Count];

#pragma warning disable IDE0055 // Disable formatting
            Add(Instruction.Absolute,                 GenerateAbsolute);
            Add(Instruction.Add,                      GenerateAdd);
            Add(Instruction.AtomicAdd,                GenerateAtomicAdd);
            Add(Instruction.AtomicAnd,                GenerateAtomicAnd);
            Add(Instruction.AtomicCompareAndSwap,     GenerateAtomicCompareAndSwap);
            Add(Instruction.AtomicMinS32,             GenerateAtomicMinS32);
            Add(Instruction.AtomicMinU32,             GenerateAtomicMinU32);
            Add(Instruction.AtomicMaxS32,             GenerateAtomicMaxS32);
            Add(Instruction.AtomicMaxU32,             GenerateAtomicMaxU32);
            Add(Instruction.AtomicOr,                 GenerateAtomicOr);
            Add(Instruction.AtomicSwap,               GenerateAtomicSwap);
            Add(Instruction.AtomicXor,                GenerateAtomicXor);
            Add(Instruction.Ballot,                   GenerateBallot);
            Add(Instruction.Barrier,                  GenerateBarrier);
            Add(Instruction.SubgroupBarrier,          GenerateSubgroupBarrier);
            Add(Instruction.BitCount,                 GenerateBitCount);
            Add(Instruction.BitfieldExtractS32,       GenerateBitfieldExtractS32);
            Add(Instruction.BitfieldExtractU32,       GenerateBitfieldExtractU32);
            Add(Instruction.BitfieldInsert,           GenerateBitfieldInsert);
            Add(Instruction.BitfieldReverse,          GenerateBitfieldReverse);
            Add(Instruction.BitwiseAnd,               GenerateBitwiseAnd);
            Add(Instruction.BitwiseExclusiveOr,       GenerateBitwiseExclusiveOr);
            Add(Instruction.BitwiseNot,               GenerateBitwiseNot);
            Add(Instruction.BitwiseOr,                GenerateBitwiseOr);
            Add(Instruction.Call,                     GenerateCall);
            Add(Instruction.RayQueryTrace,            GenerateRayQueryTrace);
            Add(Instruction.RayQueryInit,             GenerateRayQueryInit);
            Add(Instruction.RayQueryProceed,          GenerateRayQueryProceed);
            Add(Instruction.RayQueryReadHit,          GenerateRayQueryReadHit);
            Add(Instruction.RayQueryConfirm,          GenerateRayQueryConfirm);
            Add(Instruction.RayQueryTerminate,        GenerateRayQueryTerminate);
            Add(Instruction.TtuStep,                  GenerateTtuStep);
            Add(Instruction.Ceiling,                  GenerateCeiling);
            Add(Instruction.Clamp,                    GenerateClamp);
            Add(Instruction.ClampU32,                 GenerateClampU32);
            Add(Instruction.Comment,                  GenerateComment);
            Add(Instruction.CompareEqual,             GenerateCompareEqual);
            Add(Instruction.CompareGreater,           GenerateCompareGreater);
            Add(Instruction.CompareGreaterOrEqual,    GenerateCompareGreaterOrEqual);
            Add(Instruction.CompareGreaterOrEqualU32, GenerateCompareGreaterOrEqualU32);
            Add(Instruction.CompareGreaterU32,        GenerateCompareGreaterU32);
            Add(Instruction.CompareLess,              GenerateCompareLess);
            Add(Instruction.CompareLessOrEqual,       GenerateCompareLessOrEqual);
            Add(Instruction.CompareLessOrEqualU32,    GenerateCompareLessOrEqualU32);
            Add(Instruction.CompareLessU32,           GenerateCompareLessU32);
            Add(Instruction.CompareNotEqual,          GenerateCompareNotEqual);
            Add(Instruction.ConditionalSelect,        GenerateConditionalSelect);
            Add(Instruction.ConvertFP32ToFP64,        GenerateConvertFP32ToFP64);
            Add(Instruction.ConvertFP32ToS32,         GenerateConvertFP32ToS32);
            Add(Instruction.ConvertFP32ToU32,         GenerateConvertFP32ToU32);
            Add(Instruction.ConvertFP64ToFP32,        GenerateConvertFP64ToFP32);
            Add(Instruction.ConvertFP64ToS32,         GenerateConvertFP64ToS32);
            Add(Instruction.ConvertFP64ToU32,         GenerateConvertFP64ToU32);
            Add(Instruction.ConvertS32ToFP32,         GenerateConvertS32ToFP32);
            Add(Instruction.ConvertS32ToFP64,         GenerateConvertS32ToFP64);
            Add(Instruction.ConvertU32ToFP32,         GenerateConvertU32ToFP32);
            Add(Instruction.ConvertU32ToFP64,         GenerateConvertU32ToFP64);
            Add(Instruction.Cosine,                   GenerateCosine);
            Add(Instruction.Ddx,                      GenerateDdx);
            Add(Instruction.Ddy,                      GenerateDdy);
            Add(Instruction.Discard,                  GenerateDiscard);
            Add(Instruction.Divide,                   GenerateDivide);
            Add(Instruction.EmitVertex,               GenerateEmitVertex);
            Add(Instruction.EndPrimitive,             GenerateEndPrimitive);
            Add(Instruction.ExponentB2,               GenerateExponentB2);
            Add(Instruction.FSIBegin,                 GenerateFSIBegin);
            Add(Instruction.FSIEnd,                   GenerateFSIEnd);
            Add(Instruction.FindLSB,                  GenerateFindLSB);
            Add(Instruction.FindMSBS32,               GenerateFindMSBS32);
            Add(Instruction.FindMSBU32,               GenerateFindMSBU32);
            Add(Instruction.Floor,                    GenerateFloor);
            Add(Instruction.FusedMultiplyAdd,         GenerateFusedMultiplyAdd);
            Add(Instruction.HalfFusedMultiplyAdd,     GenerateHalfFusedMultiplyAdd);
            Add(Instruction.Half2Add,                 GenerateHalf2Add);
            Add(Instruction.Half2Mul,                 GenerateHalf2Mul);
            Add(Instruction.Half2Fma,                 GenerateHalf2Fma);
            Add(Instruction.Half2MinMax,              GenerateHalf2MinMax);
            Add(Instruction.GroupMemoryBarrier,       GenerateGroupMemoryBarrier);
            Add(Instruction.ImageAtomic,              GenerateImageAtomic);
            Add(Instruction.ImageLoad,                GenerateImageLoad);
            Add(Instruction.ImageStore,               GenerateImageStore);
            Add(Instruction.IsNan,                    GenerateIsNan);
            Add(Instruction.Load,                     GenerateLoad);
            Add(Instruction.Lod,                      GenerateLod);
            Add(Instruction.LogarithmB2,              GenerateLogarithmB2);
            Add(Instruction.LogicalAnd,               GenerateLogicalAnd);
            Add(Instruction.LogicalExclusiveOr,       GenerateLogicalExclusiveOr);
            Add(Instruction.LogicalNot,               GenerateLogicalNot);
            Add(Instruction.LogicalOr,                GenerateLogicalOr);
            Add(Instruction.LoopBreak,                GenerateLoopBreak);
            Add(Instruction.LoopContinue,             GenerateLoopContinue);
            Add(Instruction.Maximum,                  GenerateMaximum);
            Add(Instruction.MaximumU32,               GenerateMaximumU32);
            Add(Instruction.MemoryBarrier,            GenerateMemoryBarrier);
            Add(Instruction.Minimum,                  GenerateMinimum);
            Add(Instruction.MinimumU32,               GenerateMinimumU32);
            Add(Instruction.Modulo,                   GenerateModulo);
            Add(Instruction.Multiply,                 GenerateMultiply);
            Add(Instruction.MultiplyHighS32,          GenerateMultiplyHighS32);
            Add(Instruction.MultiplyHighU32,          GenerateMultiplyHighU32);
            Add(Instruction.Negate,                   GenerateNegate);
            Add(Instruction.PackDouble2x32,           GeneratePackDouble2x32);
            Add(Instruction.PackHalf2x16,             GeneratePackHalf2x16);
            Add(Instruction.ReciprocalSquareRoot,     GenerateReciprocalSquareRoot);
            Add(Instruction.Return,                   GenerateReturn);
            Add(Instruction.Round,                    GenerateRound);
            Add(Instruction.ShiftLeft,                GenerateShiftLeft);
            Add(Instruction.ShiftRightS32,            GenerateShiftRightS32);
            Add(Instruction.ShiftRightU32,            GenerateShiftRightU32);
            Add(Instruction.Shuffle,                  GenerateShuffle);
            Add(Instruction.ShuffleDown,              GenerateShuffleDown);
            Add(Instruction.ShuffleUp,                GenerateShuffleUp);
            Add(Instruction.ShuffleXor,               GenerateShuffleXor);
            Add(Instruction.Sine,                     GenerateSine);
            Add(Instruction.HyperbolicTangent,        GenerateHyperbolicTangent);
            Add(Instruction.QuadBroadcast,            GenerateQuadBroadcast);
            Add(Instruction.QuadSwap,                 GenerateQuadSwap);
            Add(Instruction.SquareRoot,               GenerateSquareRoot);
            Add(Instruction.Store,                    GenerateStore);
            Add(Instruction.Subtract,                 GenerateSubtract);
            Add(Instruction.SwizzleAdd,               GenerateSwizzleAdd);
            Add(Instruction.TextureSample,            GenerateTextureSample);
            Add(Instruction.TextureQuerySamples,      GenerateTextureQuerySamples);
            Add(Instruction.TextureQuerySize,         GenerateTextureQuerySize);
            Add(Instruction.Truncate,                 GenerateTruncate);
            Add(Instruction.UnpackDouble2x32,         GenerateUnpackDouble2x32);
            Add(Instruction.UnpackHalf2x16,           GenerateUnpackHalf2x16);
            Add(Instruction.VectorExtract,            GenerateVectorExtract);
            Add(Instruction.VoteAll,                  GenerateVoteAll);
            Add(Instruction.VoteAllEqual,             GenerateVoteAllEqual);
            Add(Instruction.VoteAny,                  GenerateVoteAny);
#pragma warning restore IDE0055
        }

        private static void Add(Instruction inst, Func<CodeGenContext, AstOperation, OperationResult> handler)
        {
            _instTable[(int)(inst & Instruction.Mask)] = handler;
        }

        public static OperationResult Generate(CodeGenContext context, AstOperation operation)
        {
            Func<CodeGenContext, AstOperation, OperationResult> handler = _instTable[(int)(operation.Inst & Instruction.Mask)];
            if (handler != null)
            {
                return handler(context, operation);
            }
            else
            {
                throw new NotImplementedException(operation.Inst.ToString());
            }
        }

        private static OperationResult GenerateAbsolute(CodeGenContext context, AstOperation operation)
        {
            return GenerateUnary(context, operation, context.Delegates.GlslFAbs, context.Delegates.GlslSAbs);
        }

        private static OperationResult GenerateAdd(CodeGenContext context, AstOperation operation)
        {
            return GenerateBinary(context, operation, context.Delegates.FAdd, context.Delegates.IAdd);
        }

        private static OperationResult GenerateAtomicAdd(CodeGenContext context, AstOperation operation)
        {
            return GenerateAtomicMemoryBinary(context, operation, context.Delegates.AtomicIAdd);
        }

        private static OperationResult GenerateAtomicAnd(CodeGenContext context, AstOperation operation)
        {
            return GenerateAtomicMemoryBinary(context, operation, context.Delegates.AtomicAnd);
        }

        private static OperationResult GenerateAtomicCompareAndSwap(CodeGenContext context, AstOperation operation)
        {
            return GenerateAtomicMemoryCas(context, operation);
        }

        private static OperationResult GenerateAtomicMinS32(CodeGenContext context, AstOperation operation)
        {
            return GenerateAtomicMemoryBinary(context, operation, context.Delegates.AtomicSMin);
        }

        private static OperationResult GenerateAtomicMinU32(CodeGenContext context, AstOperation operation)
        {
            return GenerateAtomicMemoryBinary(context, operation, context.Delegates.AtomicUMin);
        }

        private static OperationResult GenerateAtomicMaxS32(CodeGenContext context, AstOperation operation)
        {
            return GenerateAtomicMemoryBinary(context, operation, context.Delegates.AtomicSMax);
        }

        private static OperationResult GenerateAtomicMaxU32(CodeGenContext context, AstOperation operation)
        {
            return GenerateAtomicMemoryBinary(context, operation, context.Delegates.AtomicUMax);
        }

        private static OperationResult GenerateAtomicOr(CodeGenContext context, AstOperation operation)
        {
            return GenerateAtomicMemoryBinary(context, operation, context.Delegates.AtomicOr);
        }

        private static OperationResult GenerateAtomicSwap(CodeGenContext context, AstOperation operation)
        {
            return GenerateAtomicMemoryBinary(context, operation, context.Delegates.AtomicExchange);
        }

        private static OperationResult GenerateAtomicXor(CodeGenContext context, AstOperation operation)
        {
            return GenerateAtomicMemoryBinary(context, operation, context.Delegates.AtomicXor);
        }

        private static OperationResult GenerateBallot(CodeGenContext context, AstOperation operation)
        {
            IAstNode source = operation.GetSource(0);

            SpvInstruction uvec4Type = context.TypeVector(context.TypeU32(), 4);
            SpvInstruction execution = context.Constant(context.TypeU32(), Scope.Subgroup);

            SpvInstruction maskVector = context.GroupNonUniformBallot(uvec4Type, execution, context.Get(AggregateType.Bool, source));
            SpvInstruction mask = context.CompositeExtract(context.TypeU32(), maskVector, (SpvLiteralInteger)operation.Index);

            return new OperationResult(AggregateType.U32, mask);
        }

        private static OperationResult GenerateBarrier(CodeGenContext context, AstOperation operation)
        {
            // Barrier on divergent control flow paths may cause the GPU to hang,
            // so skip emitting the barrier for those cases.
            if (!context.HostCapabilities.SupportsShaderBarrierDivergence &&
                (context.CurrentBlock.Type != AstBlockType.Main || context.MayHaveReturned || !context.IsMainFunction))
            {
                context.Logger.Log("Shader has barrier on potentially divergent block, the barrier will be removed.");

                return OperationResult.Invalid;
            }

            context.ControlBarrier(
                context.Constant(context.TypeU32(), Scope.Workgroup),
                context.Constant(context.TypeU32(), Scope.Workgroup),
                context.Constant(context.TypeU32(), MemorySemanticsMask.WorkgroupMemory | MemorySemanticsMask.AcquireRelease));

            return OperationResult.Invalid;
        }

        // nxnative: the lanes of one subgroup (Metal: simdgroup_barrier), with their workgroup memory accesses ordered
        private static OperationResult GenerateSubgroupBarrier(CodeGenContext context, AstOperation operation)
        {
            context.ControlBarrier(
                context.Constant(context.TypeU32(), Scope.Subgroup),
                context.Constant(context.TypeU32(), Scope.Subgroup),
                context.Constant(context.TypeU32(), MemorySemanticsMask.WorkgroupMemory | MemorySemanticsMask.AcquireRelease));

            return OperationResult.Invalid;
        }

        private static OperationResult GenerateBitCount(CodeGenContext context, AstOperation operation)
        {
            return GenerateUnaryS32(context, operation, context.Delegates.BitCount);
        }

        private static OperationResult GenerateBitfieldExtractS32(CodeGenContext context, AstOperation operation)
        {
            return GenerateBitfieldExtractS32(context, operation, context.Delegates.BitFieldSExtract);
        }

        private static OperationResult GenerateBitfieldExtractU32(CodeGenContext context, AstOperation operation)
        {
            return GenerateTernaryU32(context, operation, context.Delegates.BitFieldUExtract);
        }

        private static OperationResult GenerateBitfieldInsert(CodeGenContext context, AstOperation operation)
        {
            return GenerateBitfieldInsert(context, operation, context.Delegates.BitFieldInsert);
        }

        private static OperationResult GenerateBitfieldReverse(CodeGenContext context, AstOperation operation)
        {
            return GenerateUnaryS32(context, operation, context.Delegates.BitReverse);
        }

        private static OperationResult GenerateBitwiseAnd(CodeGenContext context, AstOperation operation)
        {
            return GenerateBinaryS32(context, operation, context.Delegates.BitwiseAnd);
        }

        private static OperationResult GenerateBitwiseExclusiveOr(CodeGenContext context, AstOperation operation)
        {
            return GenerateBinaryS32(context, operation, context.Delegates.BitwiseXor);
        }

        private static OperationResult GenerateBitwiseNot(CodeGenContext context, AstOperation operation)
        {
            return GenerateUnaryS32(context, operation, context.Delegates.Not);
        }

        private static OperationResult GenerateBitwiseOr(CodeGenContext context, AstOperation operation)
        {
            return GenerateBinaryS32(context, operation, context.Delegates.BitwiseOr);
        }

        private static OperationResult GenerateCall(CodeGenContext context, AstOperation operation)
        {
            AstOperand funcId = (AstOperand)operation.GetSource(0);

            Debug.Assert(funcId.Type == OperandType.Constant);

            (StructuredFunction function, SpvInstruction spvFunc) = context.GetFunction(funcId.Value);

            SpvInstruction[] args = new SpvInstruction[operation.SourcesCount - 1];

            for (int i = 0; i < args.Length; i++)
            {
                IAstNode operand = operation.GetSource(i + 1);

                AstOperand local = (AstOperand)operand;
                Debug.Assert(local.Type == OperandType.LocalVariable);
                args[i] = context.GetLocalPointer(local);
                context.InvalidateLocalTexCoordState(local);
            }

            AggregateType retType = function.ReturnType;
            SpvInstruction result = context.FunctionCall(context.GetType(retType), spvFunc, args);
            return new OperationResult(retType, result);
        }

        private static OperationResult GenerateCeiling(CodeGenContext context, AstOperation operation)
        {
            return GenerateUnary(context, operation, context.Delegates.GlslCeil, null);
        }

        private static OperationResult GenerateClamp(CodeGenContext context, AstOperation operation)
        {
            return GenerateTernary(context, operation, context.Delegates.GlslFClamp, context.Delegates.GlslSClamp);
        }

        private static OperationResult GenerateClampU32(CodeGenContext context, AstOperation operation)
        {
            return GenerateTernaryU32(context, operation, context.Delegates.GlslUClamp);
        }

        private static OperationResult GenerateComment(CodeGenContext context, AstOperation operation)
        {
            return OperationResult.Invalid;
        }

        private static OperationResult GenerateCompareEqual(CodeGenContext context, AstOperation operation)
        {
            return GenerateCompare(context, operation, context.Delegates.FOrdEqual, context.Delegates.IEqual);
        }

        private static OperationResult GenerateCompareGreater(CodeGenContext context, AstOperation operation)
        {
            return GenerateCompare(context, operation, context.Delegates.FOrdGreaterThan, context.Delegates.SGreaterThan);
        }

        private static OperationResult GenerateCompareGreaterOrEqual(CodeGenContext context, AstOperation operation)
        {
            return GenerateCompare(context, operation, context.Delegates.FOrdGreaterThanEqual, context.Delegates.SGreaterThanEqual);
        }

        private static OperationResult GenerateCompareGreaterOrEqualU32(CodeGenContext context, AstOperation operation)
        {
            return GenerateCompareU32(context, operation, context.Delegates.UGreaterThanEqual);
        }

        private static OperationResult GenerateCompareGreaterU32(CodeGenContext context, AstOperation operation)
        {
            return GenerateCompareU32(context, operation, context.Delegates.UGreaterThan);
        }

        private static OperationResult GenerateCompareLess(CodeGenContext context, AstOperation operation)
        {
            return GenerateCompare(context, operation, context.Delegates.FOrdLessThan, context.Delegates.SLessThan);
        }

        private static OperationResult GenerateCompareLessOrEqual(CodeGenContext context, AstOperation operation)
        {
            return GenerateCompare(context, operation, context.Delegates.FOrdLessThanEqual, context.Delegates.SLessThanEqual);
        }

        private static OperationResult GenerateCompareLessOrEqualU32(CodeGenContext context, AstOperation operation)
        {
            return GenerateCompareU32(context, operation, context.Delegates.ULessThanEqual);
        }

        private static OperationResult GenerateCompareLessU32(CodeGenContext context, AstOperation operation)
        {
            return GenerateCompareU32(context, operation, context.Delegates.ULessThan);
        }

        private static OperationResult GenerateCompareNotEqual(CodeGenContext context, AstOperation operation)
        {
            return GenerateCompare(context, operation, context.Delegates.FOrdNotEqual, context.Delegates.INotEqual);
        }

        private static OperationResult GenerateConditionalSelect(CodeGenContext context, AstOperation operation)
        {
            IAstNode src1 = operation.GetSource(0);
            IAstNode src2 = operation.GetSource(1);
            IAstNode src3 = operation.GetSource(2);

            SpvInstruction cond = context.Get(AggregateType.Bool, src1);

            if (operation.Inst.HasFlag(Instruction.FP64))
            {
                return new OperationResult(AggregateType.FP64, context.Select(context.TypeFP64(), cond, context.GetFP64(src2), context.GetFP64(src3)));
            }
            else if (operation.Inst.HasFlag(Instruction.FP32))
            {
                return new OperationResult(AggregateType.FP32, context.Select(context.TypeFP32(), cond, context.GetFP32(src2), context.GetFP32(src3)));
            }
            else
            {
                return new OperationResult(AggregateType.S32, context.Select(context.TypeS32(), cond, context.GetS32(src2), context.GetS32(src3)));
            }
        }

        private static OperationResult GenerateConvertFP32ToFP64(CodeGenContext context, AstOperation operation)
        {
            IAstNode source = operation.GetSource(0);

            return new OperationResult(AggregateType.FP64, context.FConvert(context.TypeFP64(), context.GetFP32(source)));
        }

        private static OperationResult GenerateConvertFP32ToS32(CodeGenContext context, AstOperation operation)
        {
            IAstNode source = operation.GetSource(0);

            return new OperationResult(AggregateType.S32, context.ConvertFToS(context.TypeS32(), context.GetFP32(source)));
        }

        private static OperationResult GenerateConvertFP32ToU32(CodeGenContext context, AstOperation operation)
        {
            IAstNode source = operation.GetSource(0);

            return new OperationResult(AggregateType.U32, context.ConvertFToU(context.TypeU32(), context.GetFP32(source)));
        }

        private static OperationResult GenerateConvertFP64ToFP32(CodeGenContext context, AstOperation operation)
        {
            IAstNode source = operation.GetSource(0);

            return new OperationResult(AggregateType.FP32, context.FConvert(context.TypeFP32(), context.GetFP64(source)));
        }

        private static OperationResult GenerateConvertFP64ToS32(CodeGenContext context, AstOperation operation)
        {
            IAstNode source = operation.GetSource(0);

            return new OperationResult(AggregateType.S32, context.ConvertFToS(context.TypeS32(), context.GetFP64(source)));
        }

        private static OperationResult GenerateConvertFP64ToU32(CodeGenContext context, AstOperation operation)
        {
            IAstNode source = operation.GetSource(0);

            return new OperationResult(AggregateType.U32, context.ConvertFToU(context.TypeU32(), context.GetFP64(source)));
        }

        private static OperationResult GenerateConvertS32ToFP32(CodeGenContext context, AstOperation operation)
        {
            IAstNode source = operation.GetSource(0);

            return new OperationResult(AggregateType.FP32, context.ConvertSToF(context.TypeFP32(), context.GetS32(source)));
        }

        private static OperationResult GenerateConvertS32ToFP64(CodeGenContext context, AstOperation operation)
        {
            IAstNode source = operation.GetSource(0);

            return new OperationResult(AggregateType.FP64, context.ConvertSToF(context.TypeFP64(), context.GetS32(source)));
        }

        private static OperationResult GenerateConvertU32ToFP32(CodeGenContext context, AstOperation operation)
        {
            IAstNode source = operation.GetSource(0);

            return new OperationResult(AggregateType.FP32, context.ConvertUToF(context.TypeFP32(), context.GetU32(source)));
        }

        private static OperationResult GenerateConvertU32ToFP64(CodeGenContext context, AstOperation operation)
        {
            IAstNode source = operation.GetSource(0);

            return new OperationResult(AggregateType.FP64, context.ConvertUToF(context.TypeFP64(), context.GetU32(source)));
        }

        private static OperationResult GenerateCosine(CodeGenContext context, AstOperation operation)
        {
            return GenerateUnary(context, operation, context.Delegates.GlslCos, null);
        }

        private static OperationResult GenerateDdx(CodeGenContext context, AstOperation operation)
        {
            return GenerateUnaryFP32(context, operation, context.Delegates.DPdx);
        }

        private static OperationResult GenerateDdy(CodeGenContext context, AstOperation operation)
        {
            return GenerateUnaryFP32(context, operation, context.Delegates.DPdy);
        }

        private static OperationResult GenerateDiscard(CodeGenContext context, AstOperation operation)
        {
            context.Kill();
            return OperationResult.Invalid;
        }

        private static OperationResult GenerateDivide(CodeGenContext context, AstOperation operation)
        {
            return GenerateBinary(context, operation, context.Delegates.FDiv, context.Delegates.SDiv);
        }

        private static OperationResult GenerateEmitVertex(CodeGenContext context, AstOperation operation)
        {
            context.EmitVertex();

            return OperationResult.Invalid;
        }

        private static OperationResult GenerateEndPrimitive(CodeGenContext context, AstOperation operation)
        {
            context.EndPrimitive();

            return OperationResult.Invalid;
        }

        private static OperationResult GenerateExponentB2(CodeGenContext context, AstOperation operation)
        {
            return GenerateUnary(context, operation, context.Delegates.GlslExp2, null);
        }

        private static OperationResult GenerateFSIBegin(CodeGenContext context, AstOperation operation)
        {
            if (context.HostCapabilities.SupportsFragmentShaderInterlock)
            {
                context.BeginInvocationInterlockEXT();
            }

            return OperationResult.Invalid;
        }

        private static OperationResult GenerateFSIEnd(CodeGenContext context, AstOperation operation)
        {
            if (context.HostCapabilities.SupportsFragmentShaderInterlock)
            {
                context.EndInvocationInterlockEXT();
            }

            return OperationResult.Invalid;
        }

        private static OperationResult GenerateFindLSB(CodeGenContext context, AstOperation operation)
        {
            SpvInstruction source = context.GetU32(operation.GetSource(0));
            return new OperationResult(AggregateType.U32, context.GlslFindILsb(context.TypeU32(), source));
        }

        private static OperationResult GenerateFindMSBS32(CodeGenContext context, AstOperation operation)
        {
            SpvInstruction source = context.GetS32(operation.GetSource(0));
            return new OperationResult(AggregateType.U32, context.GlslFindSMsb(context.TypeU32(), source));
        }

        private static OperationResult GenerateFindMSBU32(CodeGenContext context, AstOperation operation)
        {
            SpvInstruction source = context.GetU32(operation.GetSource(0));
            return new OperationResult(AggregateType.U32, context.GlslFindUMsb(context.TypeU32(), source));
        }

        private static OperationResult GenerateFloor(CodeGenContext context, AstOperation operation)
        {
            return GenerateUnary(context, operation, context.Delegates.GlslFloor, null);
        }

        private static OperationResult GenerateFusedMultiplyAdd(CodeGenContext context, AstOperation operation)
        {
            return GenerateTernary(context, operation, context.Delegates.GlslFma, null);
        }

        private static OperationResult GenerateHalfFusedMultiplyAdd(CodeGenContext context, AstOperation operation)
        {
            context.AddCapability(Capability.Float16);
            SpvInstruction half = context.TypeFloat(16);
            SpvInstruction a = context.FConvert(half, context.GetFP32(operation.GetSource(0)));
            SpvInstruction b = context.FConvert(half, context.GetFP32(operation.GetSource(1)));
            SpvInstruction c = context.FConvert(half, context.GetFP32(operation.GetSource(2)));
            SpvInstruction result = context.GlslFma(half, a, b, c);

            // Widen the already rounded result exactly for the existing half-pair modifiers and packing.
            return new OperationResult(AggregateType.FP32, context.FConvert(context.TypeFP32(), result));
        }

        // Packed native FP16 (v2f16) arithmetic: keeps both lanes in packed 16-bit half2 without FP32 unpack/pack churn.
        // Flags layout:
        //   bits  0..3 : srcA (0..1 = swizzle 0:H0_H1 2:H0_H0 3:H1_H1, bit 2 = abs, bit 3 = neg)
        //   bits  4..7 : srcB
        //   bits  8..11: srcC (Half2Fma)
        //   bit  12    : SAT  (clamp [0, 1], NaN -> 0)
        //   bit  13    : RELU (NaN-preserving max(r, 0))
        //   bit  14    : H0_NH1 (Half2Fma: rotate B to half2(-B.y, B.x))
        //   bit  15    : NAN  (Half2MinMax: any NaN lane -> canonical 0x7fff)
        private static bool IsPlainFiniteHalf(ushort bits)
        {
            int exp = (bits >> 10) & 0x1f;
            return (exp > 0 && exp < 31) || bits == 0;
        }

        private static (ushort Lo, ushort Hi) EvalHalf2Const(uint raw, int mod)
        {
            ushort lo = (ushort)raw;
            ushort hi = (ushort)(raw >> 16);
            int swizzle = mod & 3;
            if (swizzle == 2)
            {
                hi = lo;
            }
            else if (swizzle == 3)
            {
                lo = hi;
            }

            if ((mod & 4) != 0)
            {
                lo &= 0x7fff;
                hi &= 0x7fff;
            }

            if ((mod & 8) != 0)
            {
                lo ^= 0x8000;
                hi ^= 0x8000;
            }

            return (lo, hi);
        }

        private static SpvInstruction GetHalf2Operand(CodeGenContext context, IAstNode node, int mod, SpvInstruction half, SpvInstruction v2half)
        {
            if (node is AstOperand { Type: OperandType.Constant } c)
            {
                (ushort lo, ushort hi) = EvalHalf2Const((uint)c.Value, mod);
                if (IsPlainFiniteHalf(lo) && IsPlainFiniteHalf(hi))
                {
                    return context.ConstantComposite(v2half, context.Constant(half, (uint)lo), context.Constant(half, (uint)hi));
                }

                uint packed = (uint)lo | ((uint)hi << 16);
                return context.Bitcast(v2half, context.Constant(context.TypeU32(), packed));
            }

            SpvInstruction v = context.Bitcast(v2half, context.GetU32(node));
            int swizzle = mod & 3;
            if (swizzle == 2)
            {
                v = context.VectorShuffle(v2half, v, v, 0, 0);
            }
            else if (swizzle == 3)
            {
                v = context.VectorShuffle(v2half, v, v, 1, 1);
            }

            if ((mod & 4) != 0)
            {
                v = context.GlslFAbs(v2half, v);
            }

            if ((mod & 8) != 0)
            {
                v = context.FNegate(v2half, v);
            }

            return v;
        }

        private static OperationResult ApplyHalf2ResultMods(CodeGenContext context, SpvInstruction result, int flags, SpvInstruction half, SpvInstruction v2half)
        {
            if ((flags & (1 << 13)) != 0)
            {
                SpvInstruction zero = context.ConstantComposite(v2half, context.Constant(half, 0u), context.Constant(half, 0u));
                SpvInstruction v2bool = context.TypeVector(context.TypeBool(), 2);
                result = context.Select(v2half, context.IsNan(v2bool, result), result, context.GlslNMax(v2half, result, zero));
            }

            if ((flags & (1 << 12)) != 0)
            {
                SpvInstruction zero = context.ConstantComposite(v2half, context.Constant(half, 0u), context.Constant(half, 0u));
                SpvInstruction one = context.ConstantComposite(v2half, context.Constant(half, 0x3c00u), context.Constant(half, 0x3c00u));
                result = context.GlslFClamp(v2half, result, zero, one);
            }

            return new OperationResult(AggregateType.U32, context.Bitcast(context.TypeU32(), result));
        }

        private static OperationResult GenerateHalf2Add(CodeGenContext context, AstOperation operation)
        {
            context.AddCapability(Capability.Float16);
            SpvInstruction half = context.TypeFloat(16);
            SpvInstruction v2half = context.TypeVector(half, 2);
            int flags = ((AstOperand)operation.GetSource(2)).Value;
            SpvInstruction a = GetHalf2Operand(context, operation.GetSource(0), flags & 0xf, half, v2half);
            SpvInstruction b = GetHalf2Operand(context, operation.GetSource(1), (flags >> 4) & 0xf, half, v2half);
            SpvInstruction result = context.FAdd(v2half, a, b);
            if (!context.HostCapabilities.ReducedPrecision || operation.ForcePrecise)
            {
                context.Decorate(result, Decoration.NoContraction);
            }

            return ApplyHalf2ResultMods(context, result, flags, half, v2half);
        }

        private static OperationResult GenerateHalf2Mul(CodeGenContext context, AstOperation operation)
        {
            context.AddCapability(Capability.Float16);
            SpvInstruction half = context.TypeFloat(16);
            SpvInstruction v2half = context.TypeVector(half, 2);
            int flags = ((AstOperand)operation.GetSource(2)).Value;
            SpvInstruction a = GetHalf2Operand(context, operation.GetSource(0), flags & 0xf, half, v2half);
            SpvInstruction b = GetHalf2Operand(context, operation.GetSource(1), (flags >> 4) & 0xf, half, v2half);
            SpvInstruction result = context.FMul(v2half, a, b);
            if (!context.HostCapabilities.ReducedPrecision || operation.ForcePrecise)
            {
                context.Decorate(result, Decoration.NoContraction);
            }

            return ApplyHalf2ResultMods(context, result, flags, half, v2half);
        }

        private static OperationResult GenerateHalf2Fma(CodeGenContext context, AstOperation operation)
        {
            context.AddCapability(Capability.Float16);
            SpvInstruction half = context.TypeFloat(16);
            SpvInstruction v2half = context.TypeVector(half, 2);
            int flags = ((AstOperand)operation.GetSource(3)).Value;
            SpvInstruction a = GetHalf2Operand(context, operation.GetSource(0), flags & 0xf, half, v2half);
            SpvInstruction b = GetHalf2Operand(context, operation.GetSource(1), (flags >> 4) & 0xf, half, v2half);
            SpvInstruction c = GetHalf2Operand(context, operation.GetSource(2), (flags >> 8) & 0xf, half, v2half);
            if ((flags & (1 << 14)) != 0)
            {
                b = context.VectorShuffle(v2half, context.FNegate(v2half, b), b, 1, 2);
            }

            SpvInstruction result = context.GlslFma(v2half, a, b, c);
            return ApplyHalf2ResultMods(context, result, flags, half, v2half);
        }

        private static bool IsNonZeroHalf2Const(IAstNode node, int mod)
        {
            if (node is not AstOperand { Type: OperandType.Constant } c)
            {
                return false;
            }

            (ushort lo, ushort hi) = EvalHalf2Const((uint)c.Value, mod);
            return (lo & 0x7fff) != 0 && (hi & 0x7fff) != 0;
        }

        private static bool IsExactHalf2Const(IAstNode node, int mod, ushort want)
        {
            if (node is not AstOperand { Type: OperandType.Constant } c)
            {
                return false;
            }

            (ushort lo, ushort hi) = EvalHalf2Const((uint)c.Value, mod);
            return lo == want && hi == want;
        }

        private static bool IsSameHalf2Source(IAstNode a, IAstNode b)
        {
            if (ReferenceEquals(a, b))
            {
                return true;
            }

            if (a is AstOperand oa && b is AstOperand ob && oa.Type == ob.Type)
            {
                return oa.Type is OperandType.Constant or OperandType.ConstantBuffer && oa.Value == ob.Value;
            }

            return false;
        }

        private static OperationResult GenerateHalf2MinMax(CodeGenContext context, AstOperation operation)
        {
            context.AddCapability(Capability.Float16);
            SpvInstruction half = context.TypeFloat(16);
            SpvInstruction v2half = context.TypeVector(half, 2);
            SpvInstruction v2bool = context.TypeVector(context.TypeBool(), 2);
            int flags = ((AstOperand)operation.GetSource(3)).Value;
            bool nanWins = (flags & (1 << 15)) != 0;
            IAstNode srcA = operation.GetSource(0);
            IAstNode srcB = operation.GetSource(1);
            IAstNode srcPred = operation.GetSource(2);
            int modA = flags & 0xf, modB = (flags >> 4) & 0xf;
            SpvInstruction a = GetHalf2Operand(context, srcA, modA, half, v2half);

            // Preserve issue #4093 short-circuits on packed half2:
            //   min/max(x, x) = x;  max(x, -x) = |x|;  min(x, -x) = -|x| (both satisfy -0 < +0 directly).
            bool sameSrc = IsSameHalf2Source(srcA, srcB);
            if (sameSrc && (modA == modB || ((modA & 7) == (modB & 7) && (modA ^ modB) == 8)))
            {
                SpvInstruction r;
                if (modA == modB)
                {
                    r = a;
                }
                else
                {
                    SpvInstruction absVal = context.GlslFAbs(v2half, a);
                    if (srcPred is AstOperand { Type: OperandType.Constant } cp0)
                    {
                        r = cp0.Value != 0 ? context.FNegate(v2half, absVal) : absVal;
                    }
                    else
                    {
                        SpvInstruction p0 = context.Get(AggregateType.Bool, srcPred);
                        SpvInstruction vp0 = context.CompositeConstruct(v2bool, p0, p0);
                        r = context.Select(v2half, vp0, context.FNegate(v2half, absVal), absVal);
                    }
                }

                if (nanWins)
                {
                    context.AddCapability(Capability.Int16);
                    SpvInstruction u16n = context.TypeInt(16, 0);
                    SpvInstruction v2u16n = context.TypeVector(u16n, 2);
                    SpvInstruction canon = context.ConstantComposite(v2u16n, context.Constant(u16n, 0x7fffu), context.Constant(u16n, 0x7fffu));
                    SpvInstruction ru = context.Select(v2u16n, context.IsNan(v2bool, a), canon, context.Bitcast(v2u16n, r));
                    return new OperationResult(AggregateType.U32, context.Bitcast(context.TypeU32(), ru));
                }

                return new OperationResult(AggregateType.U32, context.Bitcast(context.TypeU32(), r));
            }

            SpvInstruction b = GetHalf2Operand(context, srcB, modB, half, v2half);
            bool needSignedZero = !IsNonZeroHalf2Const(srcA, modA) && !IsNonZeroHalf2Const(srcB, modB);
            bool bPosZero = IsExactHalf2Const(srcB, modB, 0x0000);
            bool aPosZero = IsExactHalf2Const(srcA, modA, 0x0000);
            bool bNegZero = IsExactHalf2Const(srcB, modB, 0x8000);
            bool aNegZero = IsExactHalf2Const(srcA, modA, 0x8000);
            SpvInstruction u16 = null, v2u16 = null, ua = null, ub = null, bothZero = null;
            if (needSignedZero || nanWins)
            {
                context.AddCapability(Capability.Int16);
                u16 = context.TypeInt(16, 0);
                v2u16 = context.TypeVector(u16, 2);
                if (needSignedZero)
                {
                    SpvInstruction oneU16 = context.ConstantComposite(v2u16, context.Constant(u16, 1u), context.Constant(u16, 1u));
                    SpvInstruction zeroU16 = context.ConstantComposite(v2u16, context.Constant(u16, 0u), context.Constant(u16, 0u));
                    if (bPosZero || bNegZero)
                    {
                        ua = context.Bitcast(v2u16, a);
                        bothZero = context.IEqual(v2bool, context.ShiftLeftLogical(v2u16, ua, oneU16), zeroU16);
                    }
                    else if (aPosZero || aNegZero)
                    {
                        ub = context.Bitcast(v2u16, b);
                        bothZero = context.IEqual(v2bool, context.ShiftLeftLogical(v2u16, ub, oneU16), zeroU16);
                    }
                    else
                    {
                        ua = context.Bitcast(v2u16, a);
                        ub = context.Bitcast(v2u16, b);
                        bothZero = context.IEqual(v2bool, context.ShiftLeftLogical(v2u16, context.BitwiseOr(v2u16, ua, ub), oneU16), zeroU16);
                    }
                }
            }

            SpvInstruction EmitMin()
            {
                SpvInstruction r = context.GlslNMin(v2half, a, b);
                if (needSignedZero)
                {
                    SpvInstruction zMin;
                    if (bNegZero || aNegZero) zMin = context.Bitcast(v2half, context.Constant(context.TypeU32(), 0x80008000u));
                    else if (bPosZero) zMin = a;
                    else if (aPosZero) zMin = b;
                    else zMin = context.Bitcast(v2half, context.BitwiseOr(v2u16, ua, ub));
                    r = context.Select(v2half, bothZero, zMin, r);
                }

                return r;
            }

            SpvInstruction EmitMax()
            {
                SpvInstruction r = context.GlslNMax(v2half, a, b);
                if (needSignedZero)
                {
                    SpvInstruction zMax;
                    if (bPosZero || aPosZero) zMax = context.ConstantComposite(v2half, context.Constant(half, 0u), context.Constant(half, 0u));
                    else if (bNegZero) zMax = a;
                    else if (aNegZero) zMax = b;
                    else zMax = context.Bitcast(v2half, context.BitwiseAnd(v2u16, ua, ub));
                    r = context.Select(v2half, bothZero, zMax, r);
                }

                return r;
            }

            SpvInstruction result;
            if (srcPred is AstOperand { Type: OperandType.Constant } cp)
            {
                result = cp.Value != 0 ? EmitMin() : EmitMax();
            }
            else
            {
                SpvInstruction p = context.Get(AggregateType.Bool, srcPred);
                SpvInstruction vp = context.CompositeConstruct(v2bool, p, p);
                result = context.Select(v2half, vp, EmitMin(), EmitMax());
            }

            if (nanWins)
            {
                SpvInstruction anyNan = context.LogicalOr(v2bool, context.IsNan(v2bool, a), context.IsNan(v2bool, b));
                SpvInstruction canon = context.ConstantComposite(v2u16, context.Constant(u16, 0x7fffu), context.Constant(u16, 0x7fffu));
                SpvInstruction ru = context.Select(v2u16, anyNan, canon, context.Bitcast(v2u16, result));
                return new OperationResult(AggregateType.U32, context.Bitcast(context.TypeU32(), ru));
            }

            return new OperationResult(AggregateType.U32, context.Bitcast(context.TypeU32(), result));
        }

        private static OperationResult GenerateGroupMemoryBarrier(CodeGenContext context, AstOperation operation)
        {
            context.MemoryBarrier(context.Constant(context.TypeU32(), Scope.Workgroup), context.Constant(context.TypeU32(), DefaultMemorySemantics));
            return OperationResult.Invalid;
        }

        private static void MarkNonUniform(CodeGenContext context, SpvInstruction inst)
        {
            if (context.HostCapabilities.SupportsShaderNonUniformIndexing)
            {
                if (!context.WasNonUniformAccessDeclared)
                {
                    context.AddExtension("SPV_EXT_descriptor_indexing");
                    context.AddCapability(Capability.ShaderNonUniform);
                    context.AddCapability(Capability.SampledImageArrayNonUniformIndexing);
                    context.AddCapability(Capability.StorageImageArrayNonUniformIndexing);
                }

                context.Decorate(inst, Decoration.NonUniform);
                context.WasNonUniformAccessDeclared = true;
            }
        }

        // nxnative: buffer texture offsets (TranslationFlags.MetalBufferImageBias). Metal makes a buffer texture only at an offset of its buffer aligned as the device
        // asks (minimumTextureBufferAlignmentForPixelFormat: 16 bytes on an M4 Pro), and the GPU addresses a view made below it from the boundary below its offset, so
        // every access of an image at a pool offset 8 mod 16 landed two R32 elements early (Assassin's Creed II's occlusion culling marked object k - 2 visible, GitHub
        // PR #1399). The host makes each such buffer texture's view from that boundary, wider by the elements in between (nvn_mtl.m tex_mtl), and puts their count in the
        // offset table (Constants.NxBufferImageBiasBank); every coordinate of a buffer image or of a buffer texture read through a texture slot moves by it, and a size
        // query gives the view's width less it. A coordinate before the texture, -bias to -1, would move into the bytes in between: it keeps its value, past the view's
        // end as before, so a bounds check of the view's size (the atomics') and Metal's own drop it. An array of buffer textures has an entry per element, and an access
        // reads the entry of the element it indexes (its first source, as GenerateSampledImageLoad reads it). One without a table entry (an array of images, or past the
        // table) is accessed unchanged
        private static SpvInstruction BufferBias(CodeGenContext context, AstTextureOperation texOp, bool rowWidth = false)
        {
            bool isImage = texOp.Inst.IsImage();

            if (!(rowWidth ? context.Properties.BufferRowWidths : isImage ? context.Properties.BufferImageBiases : context.Properties.BufferTextureBiases).TryGetValue(texOp.GetTextureSetAndBinding(), out int index))
            {
                return null;
            }

            SpvInstruction u32 = context.TypeU32();
            SpvInstruction s32 = context.TypeS32();
            SpvInstruction element, component;

            if (!isImage && context.Samplers[texOp.GetTextureSetAndBinding()].IsIndexed)
            {
                SpvInstruction entry = context.IAdd(u32, context.Bitcast(u32, context.Get(AggregateType.S32, texOp.GetSource(0))), context.Constant(u32, index));
                element = context.ShiftRightLogical(u32, entry, context.Constant(u32, 2));
                component = context.BitwiseAnd(u32, entry, context.Constant(u32, 3));
            }
            else
            {
                element = context.Constant(s32, index >> 2);
                component = context.Constant(s32, index & 3);
            }

            SpvInstruction biasPointer = context.AccessChain(
                context.TypePointer(StorageClass.Uniform, u32),
                context.ConstantBuffers[context.Properties.BufferImageBiasBinding],
                context.Constant(s32, 0),
                element,
                component);

            return context.Load(u32, biasPointer);
        }

        private static SpvInstruction BiasBufferImageCoordinate(CodeGenContext context, AstTextureOperation texOp, SpvInstruction coordinate)
        {
            SpvInstruction bias = BufferBias(context, texOp);

            if (bias == null)
            {
                return coordinate;
            }

            SpvInstruction u32 = context.TypeU32();
            SpvInstruction s32 = context.TypeS32();
            SpvInstruction original = context.Bitcast(u32, coordinate);
            SpvInstruction moved = context.IAdd(u32, original, bias);
            SpvInstruction before = context.ULessThan(context.TypeBool(), moved, bias);

            return context.Bitcast(s32, context.Select(u32, before, original, moved));
        }

        private static OperationResult GenerateImageAtomic(CodeGenContext context, AstOperation operation)
        {
            AstTextureOperation texOp = (AstTextureOperation)operation;

            AggregateType componentType = texOp.Format.GetComponentType();

            bool isArray = (texOp.Type & SamplerType.Array) != 0;

            int srcIndex = 0;

            SpvInstruction Src(AggregateType type)
            {
                return context.Get(type, texOp.GetSource(srcIndex++));
            }

            ImageDeclaration declaration = context.Images[texOp.GetTextureSetAndBinding()];
            SpvInstruction image = declaration.Image;

            bool bounded = context.HostCapabilities.MetalImageAtomics;
            // CAS is a native texture compare-exchange on Metal (SPIRV-Cross loops
            // atomic_compare_exchange_weak into a strong one), so it takes the same guard.
            if (bounded && ((texOp.Flags & TextureFlags.AtomicBoundsMask) != 0 ||
                texOp.Flags.HasFlag(TextureFlags.AtomicPredicateResult)))
            {
                throw new NotSupportedException("Metal image atomics require IGN without a predicate result; TRAP semantics are not implemented.");
            }
            // Metal's texture atomics (MSL 3.1) cover buffer, 2D, 2D-array and 3D textures of
            // R32Uint / R32Sint; source 1D surfaces arrive here already normalized to 2D.
            // nxnative: a 64-bit max / min (InstEmitSurface.EmitSuatom, Ampere SURED.U64) on an rg32ui image, value low word then high word. SPIRV-Cross has no 64-bit
            // atomics ("MSL currently does not support 64-bit atomics"), so it is written as two 32-bit atomics of the same operation on the same texel pointer, low word
            // first; dmsh_atomic.wide_atomics turns that pair into one texture2d<ulong>::atomic_max / atomic_min on the RG32Uint texture and fails the shader on any other
            // access of the image. The pair is only ever a marker: it never runs as two 32-bit atomics. After uncraftablexd's PR #1801
            bool wide = bounded && texOp.Format == TextureFormat.R32G32Uint;
            if (wide && (!texOp.Flags.HasFlag(TextureFlags.AtomicDiscardResult) ||
                ((texOp.Flags & TextureFlags.AtomicMask) != TextureFlags.Minimum && (texOp.Flags & TextureFlags.AtomicMask) != TextureFlags.Maximum) ||
                texOp.Type == SamplerType.TextureBuffer))
            {
                throw new NotSupportedException("Metal 64-bit image atomics support a max or min with no result on 2D/2D-array/3D images only.");
            }
            // nxnative: an indexed declaration is an image pool array (BindlessElimination.GenerateBindlessAccess): SPIRV-Cross writes the atomic on the indexed element, and
            // dmsh_reflect.pool_arrays moves a buffer image's coordinate by the element's lead as it does for its reads and writes
            if (bounded && (
                (texOp.Type != SamplerType.TextureBuffer && texOp.Type != SamplerType.Texture2D &&
                 texOp.Type != (SamplerType.Texture2D | SamplerType.Array) && texOp.Type != SamplerType.Texture3D) ||
                (texOp.Format != TextureFormat.R32Uint && texOp.Format != TextureFormat.R32Sint && !wide)))
            {
                throw new NotSupportedException("Metal image atomics support 32-bit buffer/2D/2D-array/3D images only.");
            }

            SpvInstruction resultType = context.GetType(componentType);
            SpvInstruction imagePointerType = context.TypePointer(StorageClass.Image, resultType);

            if (declaration.IsIndexed)
            {
                SpvInstruction textureIndex = Src(AggregateType.S32);

                image = context.AccessChain(declaration.ImagePointerType, image, textureIndex);
                MarkNonUniform(context, image);
            }

            int coordsCount = texOp.Type.Dimensions;

            int pCount = coordsCount + (isArray ? 1 : 0);

            SpvInstruction pCoords;

            if (pCount > 1)
            {
                SpvInstruction[] elems = new SpvInstruction[pCount];

                for (int i = 0; i < pCount; i++)
                {
                    elems[i] = Src(AggregateType.S32);
                }

                SpvInstruction vectorType = context.TypeVector(context.TypeS32(), pCount);
                pCoords = context.CompositeConstruct(vectorType, elems);
            }
            else
            {
                pCoords = BiasBufferImageCoordinate(context, texOp, Src(AggregateType.S32));   // nxnative: a buffer image (see BiasBufferImageCoordinate)
            }

            SpvInstruction value = Src(componentType);
            SpvInstruction valueHigh = wide ? Src(componentType) : null;

            SpvInstruction merge = null;
            SpvInstruction valid = null;
            SpvInstruction validEnd = null;
            SpvInstruction invalid = null;
            SpvInstruction loaded = null;
            if (bounded)
            {
                // Test each original coordinate, including the array layer, before
                // constructing a raw pointer. Unsigned comparison also rejects
                // negative signed coordinates; a final linear-index check would not.
                SpvInstruction uintType = context.TypeU32();
                SpvInstruction coordType = pCount == 1 ? uintType : context.TypeVector(uintType, pCount);
                SpvInstruction boolType = context.TypeBool();
                SpvInstruction compareType = pCount == 1 ? boolType : context.TypeVector(boolType, pCount);
                SpvInstruction coords = context.Bitcast(coordType, pCoords);
                loaded = context.Load(declaration.ImageType, image);
                SpvInstruction extent = context.ImageQuerySize(coordType, loaded);
                SpvInstruction inside = context.ULessThan(compareType, coords, extent);
                if (pCount != 1)
                {
                    inside = context.All(boolType, inside);
                }

                valid = context.Label();
                validEnd = valid;
                merge = context.Label();
                invalid = texOp.Flags.HasFlag(TextureFlags.AtomicDiscardResult) ? merge : context.Label();
                context.SelectionMerge(merge, SelectionControlMask.MaskNone);
                context.BranchConditional(inside, valid, invalid);
                context.AddLabel(valid);


            }

            SpvInstruction pointer = context.ImageTexelPointer(imagePointerType, image, pCoords, context.Constant(context.TypeU32(), 0));
            SpvInstruction one = context.Constant(context.TypeU32(), 1);
            SpvInstruction zero = context.Constant(context.TypeU32(), 0);

            bool fp16x2 = bounded && texOp.Flags.HasFlag(TextureFlags.AtomicFloat16x2);
            bool fp32 = bounded && texOp.Flags.HasFlag(TextureFlags.AtomicFloat32);
            SpvInstruction result;
            if (fp16x2 || fp32)
            {
                // nxnative: float16x2 / float32 image atomic add (e.g. Monster Hunter Wilds' Ampere SURED.D.3D.ADD.F16x2.FTZ.RN) lowered as an in-bounds CAS loop on the R32Uint view
                // (host upgrades 32-bit RG16Float / R32Float storage to R32Uint + MTLTextureUsageShaderAtomic). Reuses the CAS result on retry to avoid redundant texture reads.
                SpvInstruction expVar = context.Variable(context.TypePointer(StorageClass.Function, resultType), StorageClass.Function);
                context.AddLocalVariable(expVar);
                SpvInstruction initTexel = context.ImageRead(context.TypeVector(resultType, 4), loaded, pCoords, ImageOperandsMask.MaskNone);
                context.Store(expVar, context.CompositeExtract(resultType, initTexel, 0));

                SpvInstruction f32 = context.TypeFP32();
                SpvInstruction vec2F32 = fp16x2 ? context.TypeVector(f32, 2) : null;
                SpvInstruction valVec = fp16x2 ? context.GlslUnpackHalf2x16(vec2F32, value) : null;
                SpvInstruction valF32 = fp32 ? context.Bitcast(f32, value) : null;

                SpvInstruction loopHeader = context.Label();
                SpvInstruction loopBody = context.Label();
                SpvInstruction loopContinue = context.Label();
                SpvInstruction loopMerge = context.Label();

                context.Branch(loopHeader);
                context.AddLabel(loopHeader);
                context.LoopMerge(loopMerge, loopContinue, LoopControlMask.MaskNone);
                context.Branch(loopBody);
                context.AddLabel(loopBody);

                SpvInstruction expected = context.Load(resultType, expVar);
                SpvInstruction next;
                if (fp16x2)
                {
                    SpvInstruction expVec = context.GlslUnpackHalf2x16(vec2F32, expected);
                    SpvInstruction sumVec = context.FAdd(vec2F32, expVec, valVec);
                    next = context.GlslPackHalf2x16(resultType, sumVec);
                }
                else
                {
                    SpvInstruction expF32 = context.Bitcast(f32, expected);
                    SpvInstruction sumF32 = context.FAdd(f32, expF32, valF32);
                    next = context.Bitcast(resultType, sumF32);
                }

                SpvInstruction found = context.AtomicCompareExchange(resultType, pointer, one, zero, zero, next, expected);
                context.Store(expVar, found);
                SpvInstruction retry = context.INotEqual(context.TypeBool(), found, expected);
                context.BranchConditional(retry, loopContinue, loopMerge);

                context.AddLabel(loopContinue);
                context.Branch(loopHeader);
                context.AddLabel(loopMerge);

                result = found;
                validEnd = loopMerge;
            }
            else
            {
                result = (texOp.Flags & TextureFlags.AtomicMask) switch
                {
                    TextureFlags.Add => context.AtomicIAdd(resultType, pointer, one, zero, value),
                    TextureFlags.Minimum => componentType == AggregateType.S32
                        ? context.AtomicSMin(resultType, pointer, one, zero, value)
                        : context.AtomicUMin(resultType, pointer, one, zero, value),
                    TextureFlags.Maximum => componentType == AggregateType.S32
                        ? context.AtomicSMax(resultType, pointer, one, zero, value)
                        : context.AtomicUMax(resultType, pointer, one, zero, value),
                    TextureFlags.Increment => context.AtomicIIncrement(resultType, pointer, one, zero),
                    TextureFlags.Decrement => context.AtomicIDecrement(resultType, pointer, one, zero),
                    TextureFlags.BitwiseAnd => context.AtomicAnd(resultType, pointer, one, zero, value),
                    TextureFlags.BitwiseOr => context.AtomicOr(resultType, pointer, one, zero, value),
                    TextureFlags.BitwiseXor => context.AtomicXor(resultType, pointer, one, zero, value),
                    TextureFlags.Swap => context.AtomicExchange(resultType, pointer, one, zero, value),
                    TextureFlags.CAS => context.AtomicCompareExchange(resultType, pointer, one, zero, zero, Src(componentType), value),
                    _ => context.AtomicIAdd(resultType, pointer, one, zero, value),
                };
            }

            if (wide)
            {
                result = (texOp.Flags & TextureFlags.AtomicMask) == TextureFlags.Minimum
                    ? context.AtomicUMin(resultType, pointer, one, zero, valueHigh)
                    : context.AtomicUMax(resultType, pointer, one, zero, valueHigh);
            }

            if (bounded)
            {
                context.Branch(merge);
                if (texOp.Flags.HasFlag(TextureFlags.AtomicDiscardResult))
                {
                    context.AddLabel(merge);
                    result = context.Constant(resultType, 0);
                }
                else
                {
                    // IGN image atomics leave memory alone and return zero outside
                    // the image (ARB_shader_image_load_store, issue 30). Inside it,
                    // return the actual old texel, as Unreal's particle counters need.
                    context.AddLabel(invalid);
                    context.Branch(merge);
                    context.AddLabel(merge);
                    result = context.Phi(resultType, result, validEnd, context.Constant(resultType, 0), invalid);
                }
            }
            return new OperationResult(componentType, result);
        }

        private static OperationResult GenerateImageLoad(CodeGenContext context, AstOperation operation)
        {
            AstTextureOperation texOp = (AstTextureOperation)operation;

            AggregateType componentType = texOp.Format.GetComponentType();

            bool isArray = (texOp.Type & SamplerType.Array) != 0;

            int srcIndex = 0;

            SpvInstruction Src(AggregateType type)
            {
                return context.Get(type, texOp.GetSource(srcIndex++));
            }

            ImageDeclaration declaration = context.Images[texOp.GetTextureSetAndBinding()];
            SpvInstruction image = declaration.Image;
            bool isIndexed = declaration.IsIndexed;

            if (isIndexed)
            {
                SpvInstruction textureIndex = Src(AggregateType.S32);

                image = context.AccessChain(declaration.ImagePointerType, image, textureIndex);
                MarkNonUniform(context, image);
            }

            image = context.Load(declaration.ImageType, image);
            if (isIndexed)
            {
                MarkNonUniform(context, image);
            }

            int coordsCount = texOp.Type.Dimensions;

            int pCount = coordsCount + (isArray ? 1 : 0);

            SpvInstruction pCoords;

            if (pCount > 1)
            {
                SpvInstruction[] elems = new SpvInstruction[pCount];

                for (int i = 0; i < pCount; i++)
                {
                    elems[i] = Src(AggregateType.S32);
                }

                SpvInstruction vectorType = context.TypeVector(context.TypeS32(), pCount);
                pCoords = context.CompositeConstruct(vectorType, elems);
            }
            else
            {
                pCoords = BiasBufferImageCoordinate(context, texOp, Src(AggregateType.S32));   // nxnative: a buffer image (see BiasBufferImageCoordinate)
            }

            SpvInstruction imageComponentType = context.GetType(componentType);
            AggregateType swizzledResultType = texOp.GetVectorType(componentType);

            SpvInstruction texel = context.ImageRead(context.TypeVector(imageComponentType, 4), image, pCoords, ImageOperandsMask.MaskNone);
            SpvInstruction result = GetSwizzledResult(context, texel, swizzledResultType, texOp.Index);

            return new OperationResult(componentType, result);
        }

        private static OperationResult GenerateImageStore(CodeGenContext context, AstOperation operation)
        {
            AstTextureOperation texOp = (AstTextureOperation)operation;

            bool isArray = (texOp.Type & SamplerType.Array) != 0;

            int srcIndex = 0;

            SpvInstruction Src(AggregateType type)
            {
                return context.Get(type, texOp.GetSource(srcIndex++));
            }

            ImageDeclaration declaration = context.Images[texOp.GetTextureSetAndBinding()];
            SpvInstruction image = declaration.Image;
            bool isIndexed = declaration.IsIndexed;

            if (isIndexed)
            {
                SpvInstruction textureIndex = Src(AggregateType.S32);

                image = context.AccessChain(declaration.ImagePointerType, image, textureIndex);
                MarkNonUniform(context, image);
            }

            image = context.Load(declaration.ImageType, image);
            if (isIndexed)
            {
                MarkNonUniform(context, image);
            }

            int coordsCount = texOp.Type.Dimensions;

            int pCount = coordsCount + (isArray ? 1 : 0);

            SpvInstruction pCoords;

            if (pCount > 1)
            {
                SpvInstruction[] elems = new SpvInstruction[pCount];

                for (int i = 0; i < pCount; i++)
                {
                    elems[i] = Src(AggregateType.S32);
                }

                SpvInstruction vectorType = context.TypeVector(context.TypeS32(), pCount);
                pCoords = context.CompositeConstruct(vectorType, elems);
            }
            else
            {
                pCoords = BiasBufferImageCoordinate(context, texOp, Src(AggregateType.S32));   // nxnative: a buffer image (see BiasBufferImageCoordinate)
            }

            AggregateType componentType = texOp.Format.GetComponentType();

            const int ComponentsCount = 4;

            SpvInstruction[] cElems = new SpvInstruction[ComponentsCount];

            for (int i = 0; i < ComponentsCount; i++)
            {
                if (srcIndex < texOp.SourcesCount)
                {
                    cElems[i] = Src(componentType);
                }
                else
                {
                    cElems[i] = componentType switch
                    {
                        AggregateType.S32 => context.Constant(context.TypeS32(), 0),
                        AggregateType.U32 => context.Constant(context.TypeU32(), 0u),
                        _ => context.Constant(context.TypeFP32(), 0f),
                    };
                }
            }

            SpvInstruction texel = context.CompositeConstruct(context.TypeVector(context.GetType(componentType), ComponentsCount), cElems);

            context.ImageWrite(image, pCoords, texel, ImageOperandsMask.MaskNone);

            return OperationResult.Invalid;
        }

        private static OperationResult GenerateIsNan(CodeGenContext context, AstOperation operation)
        {
            IAstNode source = operation.GetSource(0);

            SpvInstruction result;

            if (operation.Inst.HasFlag(Instruction.FP64))
            {
                result = context.IsNan(context.TypeBool(), context.GetFP64(source));
            }
            else
            {
                result = context.IsNan(context.TypeBool(), context.GetFP32(source));
            }

            return new OperationResult(AggregateType.Bool, result);
        }

        private static OperationResult GenerateLoad(CodeGenContext context, AstOperation operation)
        {
            return GenerateLoadOrStore(context, operation, isStore: false);
        }

        private static OperationResult GenerateLod(CodeGenContext context, AstOperation operation)
        {
            AstTextureOperation texOp = (AstTextureOperation)operation;

            int srcIndex = 0;

            SpvInstruction Src(AggregateType type)
            {
                return context.Get(type, texOp.GetSource(srcIndex++));
            }

            SamplerDeclaration declaration = context.Samplers[texOp.GetTextureSetAndBinding()];
            SpvInstruction image = GenerateSampledImageLoad(context, texOp, declaration, ref srcIndex);

            int pCount = texOp.Type.Dimensions;

            SpvInstruction pCoords;

            if (pCount > 1)
            {
                SpvInstruction[] elems = new SpvInstruction[pCount];

                for (int i = 0; i < pCount; i++)
                {
                    elems[i] = Src(AggregateType.FP32);
                }

                SpvInstruction vectorType = context.TypeVector(context.TypeFP32(), pCount);
                pCoords = context.CompositeConstruct(vectorType, elems);
            }
            else
            {
                pCoords = Src(AggregateType.FP32);
            }

            SpvInstruction resultType = context.TypeVector(context.TypeFP32(), 2);
            SpvInstruction packed = context.ImageQueryLod(resultType, image, pCoords);
            SpvInstruction result = context.CompositeExtract(context.TypeFP32(), packed, (SpvLiteralInteger)texOp.Index);

            return new OperationResult(AggregateType.FP32, result);
        }

        private static OperationResult GenerateLogarithmB2(CodeGenContext context, AstOperation operation)
        {
            return GenerateUnary(context, operation, context.Delegates.GlslLog2, null);
        }

        private static OperationResult GenerateLogicalAnd(CodeGenContext context, AstOperation operation)
        {
            return GenerateBinaryBool(context, operation, context.Delegates.LogicalAnd);
        }

        private static OperationResult GenerateLogicalExclusiveOr(CodeGenContext context, AstOperation operation)
        {
            return GenerateBinaryBool(context, operation, context.Delegates.LogicalNotEqual);
        }

        private static OperationResult GenerateLogicalNot(CodeGenContext context, AstOperation operation)
        {
            return GenerateUnaryBool(context, operation, context.Delegates.LogicalNot);
        }

        private static OperationResult GenerateLogicalOr(CodeGenContext context, AstOperation operation)
        {
            return GenerateBinaryBool(context, operation, context.Delegates.LogicalOr);
        }

        private static OperationResult GenerateLoopBreak(CodeGenContext context, AstOperation operation)
        {
            AstBlock loopBlock = context.CurrentBlock;
            while (loopBlock.Type != AstBlockType.DoWhile)
            {
                loopBlock = loopBlock.Parent;
            }

            context.Branch(context.GetNextLabel(loopBlock.Parent));

            return OperationResult.Invalid;
        }

        private static OperationResult GenerateLoopContinue(CodeGenContext context, AstOperation operation)
        {
            AstBlock loopBlock = context.CurrentBlock;
            while (loopBlock.Type != AstBlockType.DoWhile)
            {
                loopBlock = loopBlock.Parent;
            }

            (_, SpvInstruction continueTarget) = context.LoopTargets[loopBlock];

            context.Branch(continueTarget);

            return OperationResult.Invalid;
        }

        private static OperationResult GenerateMaximum(CodeGenContext context, AstOperation operation)
        {
            return GenerateBinary(context, operation, context.Delegates.GlslFMax, context.Delegates.GlslSMax);
        }

        private static OperationResult GenerateMaximumU32(CodeGenContext context, AstOperation operation)
        {
            return GenerateBinaryU32(context, operation, context.Delegates.GlslUMax);
        }

        private static OperationResult GenerateMemoryBarrier(CodeGenContext context, AstOperation operation)
        {
            context.MemoryBarrier(context.Constant(context.TypeU32(), Scope.Device), context.Constant(context.TypeU32(), DefaultMemorySemantics));
            return OperationResult.Invalid;
        }

        private static OperationResult GenerateMinimum(CodeGenContext context, AstOperation operation)
        {
            return GenerateBinary(context, operation, context.Delegates.GlslFMin, context.Delegates.GlslSMin);
        }

        private static OperationResult GenerateMinimumU32(CodeGenContext context, AstOperation operation)
        {
            return GenerateBinaryU32(context, operation, context.Delegates.GlslUMin);
        }

        private static OperationResult GenerateModulo(CodeGenContext context, AstOperation operation)
        {
            return GenerateBinary(context, operation, context.Delegates.FMod, null);
        }

        private static OperationResult GenerateMultiply(CodeGenContext context, AstOperation operation)
        {
            return GenerateBinary(context, operation, context.Delegates.FMul, context.Delegates.IMul);
        }

        private static OperationResult GenerateMultiplyHighS32(CodeGenContext context, AstOperation operation)
        {
            IAstNode src1 = operation.GetSource(0);
            IAstNode src2 = operation.GetSource(1);

            SpvInstruction resultType = context.TypeStruct(false, context.TypeS32(), context.TypeS32());
            SpvInstruction result = context.SMulExtended(resultType, context.GetS32(src1), context.GetS32(src2));
            result = context.CompositeExtract(context.TypeS32(), result, 1);

            return new OperationResult(AggregateType.S32, result);
        }

        private static OperationResult GenerateMultiplyHighU32(CodeGenContext context, AstOperation operation)
        {
            IAstNode src1 = operation.GetSource(0);
            IAstNode src2 = operation.GetSource(1);

            SpvInstruction resultType = context.TypeStruct(false, context.TypeU32(), context.TypeU32());
            SpvInstruction result = context.UMulExtended(resultType, context.GetU32(src1), context.GetU32(src2));
            result = context.CompositeExtract(context.TypeU32(), result, 1);

            return new OperationResult(AggregateType.U32, result);
        }

        private static OperationResult GenerateNegate(CodeGenContext context, AstOperation operation)
        {
            return GenerateUnary(context, operation, context.Delegates.FNegate, context.Delegates.SNegate);
        }

        private static OperationResult GeneratePackDouble2x32(CodeGenContext context, AstOperation operation)
        {
            SpvInstruction value0 = context.GetU32(operation.GetSource(0));
            SpvInstruction value1 = context.GetU32(operation.GetSource(1));
            SpvInstruction vector = context.CompositeConstruct(context.TypeVector(context.TypeU32(), 2), value0, value1);
            SpvInstruction result = context.GlslPackDouble2x32(context.TypeFP64(), vector);

            return new OperationResult(AggregateType.FP64, result);
        }

        private static OperationResult GeneratePackHalf2x16(CodeGenContext context, AstOperation operation)
        {
            SpvInstruction value0 = context.GetFP32(operation.GetSource(0));
            SpvInstruction value1 = context.GetFP32(operation.GetSource(1));
            SpvInstruction vector = context.CompositeConstruct(context.TypeVector(context.TypeFP32(), 2), value0, value1);
            SpvInstruction result = context.GlslPackHalf2x16(context.TypeU32(), vector);

            return new OperationResult(AggregateType.U32, result);
        }

        private static OperationResult GenerateReciprocalSquareRoot(CodeGenContext context, AstOperation operation)
        {
            return GenerateUnary(context, operation, context.Delegates.GlslInverseSqrt, null);
        }

        private static OperationResult GenerateReturn(CodeGenContext context, AstOperation operation)
        {
            context.MayHaveReturned = true;

            if (operation.SourcesCount != 0)
            {
                context.ReturnValue(context.Get(context.CurrentFunction.ReturnType, operation.GetSource(0)));
            }
            else
            {
                context.Return();
            }

            return OperationResult.Invalid;
        }

        private static OperationResult GenerateRound(CodeGenContext context, AstOperation operation)
        {
            return GenerateUnary(context, operation, context.Delegates.GlslRoundEven, null);
        }

        private static OperationResult GenerateShiftLeft(CodeGenContext context, AstOperation operation)
        {
            return GenerateBinaryS32(context, operation, context.Delegates.ShiftLeftLogical);
        }

        private static OperationResult GenerateShiftRightS32(CodeGenContext context, AstOperation operation)
        {
            return GenerateBinaryS32(context, operation, context.Delegates.ShiftRightArithmetic);
        }

        private static OperationResult GenerateShiftRightU32(CodeGenContext context, AstOperation operation)
        {
            return GenerateBinaryS32(context, operation, context.Delegates.ShiftRightLogical);
        }

        private static OperationResult GenerateShuffle(CodeGenContext context, AstOperation operation)
        {
            SpvInstruction value = context.GetFP32(operation.GetSource(0));
            SpvInstruction index = context.GetU32(operation.GetSource(1));

            SpvInstruction result = context.GroupNonUniformShuffle(context.TypeFP32(), context.Constant(context.TypeU32(), (int)Scope.Subgroup), value, index);

            return new OperationResult(AggregateType.FP32, result);
        }

        private static OperationResult GenerateShuffleDown(CodeGenContext context, AstOperation operation)
        {
            SpvInstruction value = context.GetFP32(operation.GetSource(0));
            SpvInstruction index = context.GetU32(operation.GetSource(1));

            SpvInstruction result = context.GroupNonUniformShuffleDown(context.TypeFP32(), context.Constant(context.TypeU32(), (int)Scope.Subgroup), value, index);

            return new OperationResult(AggregateType.FP32, result);
        }

        private static OperationResult GenerateShuffleUp(CodeGenContext context, AstOperation operation)
        {
            SpvInstruction value = context.GetFP32(operation.GetSource(0));
            SpvInstruction index = context.GetU32(operation.GetSource(1));

            SpvInstruction result = context.GroupNonUniformShuffleUp(context.TypeFP32(), context.Constant(context.TypeU32(), (int)Scope.Subgroup), value, index);

            return new OperationResult(AggregateType.FP32, result);
        }

        private static OperationResult GenerateShuffleXor(CodeGenContext context, AstOperation operation)
        {
            SpvInstruction value = context.GetFP32(operation.GetSource(0));
            SpvInstruction index = context.GetU32(operation.GetSource(1));

            SpvInstruction result = context.GroupNonUniformShuffleXor(context.TypeFP32(), context.Constant(context.TypeU32(), (int)Scope.Subgroup), value, index);

            return new OperationResult(AggregateType.FP32, result);
        }

        // nxnative: quad ops. The lane / direction source is a constant (SPIR-V requires it); the capability is declared only by a
        // shader that uses one, like Float16 in GenerateHalfFusedMultiplyAdd, so every other shader's SPIR-V is unchanged.
        private static OperationResult GenerateQuadBroadcast(CodeGenContext context, AstOperation operation)
        {
            context.AddCapability(Capability.GroupNonUniformQuad);

            SpvInstruction value = context.GetFP32(operation.GetSource(0));
            SpvInstruction index = context.GetU32(operation.GetSource(1));

            SpvInstruction result = context.GroupNonUniformQuadBroadcast(context.TypeFP32(), context.Constant(context.TypeU32(), (int)Scope.Subgroup), value, index);

            return new OperationResult(AggregateType.FP32, result);
        }

        private static OperationResult GenerateQuadSwap(CodeGenContext context, AstOperation operation)
        {
            context.AddCapability(Capability.GroupNonUniformQuad);

            SpvInstruction value = context.GetFP32(operation.GetSource(0));
            SpvInstruction direction = context.GetU32(operation.GetSource(1));

            SpvInstruction result = context.GroupNonUniformQuadSwap(context.TypeFP32(), context.Constant(context.TypeU32(), (int)Scope.Subgroup), value, direction);

            return new OperationResult(AggregateType.FP32, result);
        }

        private static OperationResult GenerateSine(CodeGenContext context, AstOperation operation)
        {
            return GenerateUnary(context, operation, context.Delegates.GlslSin, null);
        }

        // nxnative: Ampere MUFU.TANH
        private static OperationResult GenerateHyperbolicTangent(CodeGenContext context, AstOperation operation)
        {
            return GenerateUnary(context, operation, context.Delegates.GlslTanh, null);
        }

        private static OperationResult GenerateSquareRoot(CodeGenContext context, AstOperation operation)
        {
            return GenerateUnary(context, operation, context.Delegates.GlslSqrt, null);
        }

        private static OperationResult GenerateStore(CodeGenContext context, AstOperation operation)
        {
            return GenerateLoadOrStore(context, operation, isStore: true);
        }

        private static OperationResult GenerateSubtract(CodeGenContext context, AstOperation operation)
        {
            return GenerateBinary(context, operation, context.Delegates.FSub, context.Delegates.ISub);
        }

        private static OperationResult GenerateSwizzleAdd(CodeGenContext context, AstOperation operation)
        {
            SpvInstruction x = context.Get(AggregateType.FP32, operation.GetSource(0));
            SpvInstruction y = context.Get(AggregateType.FP32, operation.GetSource(1));
            SpvInstruction mask = context.Get(AggregateType.U32, operation.GetSource(2));

            SpvInstruction v4float = context.TypeVector(context.TypeFP32(), 4);
            SpvInstruction one = context.Constant(context.TypeFP32(), 1.0f);
            SpvInstruction minusOne = context.Constant(context.TypeFP32(), -1.0f);
            SpvInstruction zero = context.Constant(context.TypeFP32(), 0.0f);
            SpvInstruction xLut = context.ConstantComposite(v4float, one, minusOne, one, zero);
            SpvInstruction yLut = context.ConstantComposite(v4float, one, one, minusOne, one);

            SpvInstruction three = context.Constant(context.TypeU32(), 3);

            SpvInstruction threadId = GetScalarInput(context, IoVariable.SubgroupLaneId);
            SpvInstruction shift = context.BitwiseAnd(context.TypeU32(), threadId, three);
            shift = context.ShiftLeftLogical(context.TypeU32(), shift, context.Constant(context.TypeU32(), 1));
            SpvInstruction lutIdx = context.ShiftRightLogical(context.TypeU32(), mask, shift);
            lutIdx = context.BitwiseAnd(context.TypeU32(), lutIdx, three);

            SpvInstruction xLutValue = context.VectorExtractDynamic(context.TypeFP32(), xLut, lutIdx);
            SpvInstruction yLutValue = context.VectorExtractDynamic(context.TypeFP32(), yLut, lutIdx);

            SpvInstruction xResult = context.FMul(context.TypeFP32(), x, xLutValue);
            SpvInstruction yResult = context.FMul(context.TypeFP32(), y, yLutValue);
            SpvInstruction result = context.FAdd(context.TypeFP32(), xResult, yResult);

            return new OperationResult(AggregateType.FP32, result);
        }

        private static bool IsFiniteNonNanConstAst(IAstNode node, out float value)
        {
            if (node is AstOperand op && op.Type == OperandType.Constant)
            {
                value = BitConverter.Int32BitsToSingle(op.Value);
                return float.IsFinite(value);
            }

            value = 0f;
            return false;
        }

        public static bool IsProvablyNonNanAst(CodeGenContext context, IAstNode node, int depth = 0)
        {
            if (node == null || depth > 8)
            {
                return false;
            }

            if (node is AstOperand op)
            {
                if (op.Type == OperandType.Constant)
                {
                    return !float.IsNaN(BitConverter.Int32BitsToSingle(op.Value));
                }

                if (op.Type == OperandType.LocalVariable && op.VarType == AggregateType.FP32)
                {
                    return context.IsNonNanLocal(op);
                }

                return false;
            }

            if (node is AstOperation astOp)
            {
                switch (astOp.Inst)
                {
                    case Instruction.ConvertS32ToFP32:
                    case Instruction.ConvertU32ToFP32:
                        return true;

                    case Instruction.FP32 | Instruction.Clamp:
                        if (IsFiniteNonNanConstAst(astOp.GetSource(1), out float lo) &&
                            IsFiniteNonNanConstAst(astOp.GetSource(2), out float hi) &&
                            lo <= hi)
                        {
                            return true;
                        }
                        return IsProvablyNonNanAst(context, astOp.GetSource(0), depth + 1) &&
                               IsProvablyNonNanAst(context, astOp.GetSource(1), depth + 1) &&
                               IsProvablyNonNanAst(context, astOp.GetSource(2), depth + 1);

                    case Instruction.FP32 | Instruction.Floor:
                    case Instruction.FP32 | Instruction.Ceiling:
                    case Instruction.FP32 | Instruction.Truncate:
                    case Instruction.FP32 | Instruction.Round:
                    case Instruction.FP32 | Instruction.Absolute:
                    case Instruction.FP32 | Instruction.Negate:
                        return IsProvablyNonNanAst(context, astOp.GetSource(0), depth + 1);

                    case Instruction.FP32 | Instruction.Minimum:
                    case Instruction.FP32 | Instruction.Maximum:
                        return IsProvablyNonNanAst(context, astOp.GetSource(0), depth + 1) &&
                               IsProvablyNonNanAst(context, astOp.GetSource(1), depth + 1);

                    case Instruction.ConditionalSelect:
                        return IsProvablyNonNanAst(context, astOp.GetSource(1), depth + 1) &&
                               IsProvablyNonNanAst(context, astOp.GetSource(2), depth + 1);
                }
            }

            return false;
        }

        private static bool TryMakeTexCoordKey(AstTextureOperation texOp, int coordStart, int pCount, bool isArray, out (int, object, object, object, object) key)
        {
            key = default;
            if (pCount < 1 || pCount > 4)
            {
                return false;
            }

            object k0 = null, k1 = null, k2 = null, k3 = null;
            for (int i = 0; i < pCount; i++)
            {
                if (texOp.GetSource(coordStart + i) is not AstOperand op)
                {
                    return false;
                }

                object elem;
                if (op.Type == OperandType.LocalVariable)
                {
                    elem = op;
                }
                else if (op.Type == OperandType.Constant)
                {
                    elem = op.Value;
                }
                else
                {
                    return false;
                }

                switch (i)
                {
                    case 0: k0 = elem; break;
                    case 1: k1 = elem; break;
                    case 2: k2 = elem; break;
                    case 3: k3 = elem; break;
                }
            }

            key = (isArray ? (pCount | 0x10) : pCount, k0, k1, k2, k3);
            return true;
        }

        private static OperationResult GenerateTextureSample(CodeGenContext context, AstOperation operation)
        {
            AstTextureOperation texOp = (AstTextureOperation)operation;

            bool isGather = (texOp.Flags & TextureFlags.Gather) != 0;
            bool hasDerivatives = (texOp.Flags & TextureFlags.Derivatives) != 0;
            bool intCoords = (texOp.Flags & TextureFlags.IntCoords) != 0;
            bool hasLodBias = (texOp.Flags & TextureFlags.LodBias) != 0;
            bool hasLodLevel = (texOp.Flags & TextureFlags.LodLevel) != 0;
            bool hasOffset = (texOp.Flags & TextureFlags.Offset) != 0;
            bool hasOffsets = (texOp.Flags & TextureFlags.Offsets) != 0;

            bool isArray = (texOp.Type & SamplerType.Array) != 0;
            bool isMultisample = (texOp.Type & SamplerType.Multisample) != 0;
            bool isShadow = (texOp.Type & SamplerType.Shadow) != 0;

            int srcIndex = 0;

            SpvInstruction Src(AggregateType type)
            {
                return context.Get(type, texOp.GetSource(srcIndex++));
            }

            SamplerDeclaration declaration = context.Samplers[texOp.GetTextureSetAndBinding()];
            SpvInstruction image = GenerateSampledImageLoad(context, texOp, declaration, ref srcIndex);

            int coordsCount = texOp.Type.Dimensions;

            int pCount = coordsCount;

            int arrayIndexElem = -1;

            if (isArray)
            {
                arrayIndexElem = pCount++;
            }

            AggregateType coordType = intCoords ? AggregateType.S32 : AggregateType.FP32;

            SpvInstruction AssemblePVector(int count)
            {
                if (count > 1)
                {
                    SpvInstruction[] elems = new SpvInstruction[count];

                    for (int index = 0; index < count; index++)
                    {
                        if (arrayIndexElem == index)
                        {
                            elems[index] = Src(AggregateType.S32);

                            if (!intCoords)
                            {
                                elems[index] = context.ConvertSToF(context.TypeFP32(), elems[index]);
                            }
                        }
                        else
                        {
                            elems[index] = Src(coordType);
                        }
                    }

                    SpvInstruction vectorType = context.TypeVector(intCoords ? context.TypeS32() : context.TypeFP32(), count);
                    return context.CompositeConstruct(vectorType, elems);
                }
                else
                {
                    return Src(coordType);
                }
            }

            SpvInstruction pCoords;
            if (!intCoords)
            {
                int coordStart = srcIndex;
                bool allNonNan = true;
                for (int i = 0; i < pCount; i++)
                {
                    if (i != arrayIndexElem && !IsProvablyNonNanAst(context, texOp.GetSource(coordStart + i)))
                    {
                        allNonNan = false;
                        break;
                    }
                }

                // Keep plain 2D fragment sample coordinates inline as select(_N, float2(0.0), isnan(_N)) for dmsh_fetch.py / dmsh_rewrite.border_emu.
                bool isPlainFrag2D = context.Definitions.Stage == ShaderStage.Fragment &&
                                     !isGather && !isShadow && !isArray && !hasLodLevel &&
                                     !hasDerivatives && !hasLodBias && !hasOffset && !hasOffsets &&
                                     coordsCount == 2;
                (int, object, object, object, object) coordKey = default;
                bool canDedup = !allNonNan && !isPlainFrag2D && TryMakeTexCoordKey(texOp, coordStart, pCount, isArray, out coordKey);

                if (canDedup && context.TryGetSanitizedTexCoords(coordKey, out SpvInstruction cachedCoords))
                {
                    srcIndex += pCount;
                    pCoords = cachedCoords;
                }
                else
                {
                    int epochBefore = context.SpvBlockEpoch;
                    if (!allNonNan && isArray && coordsCount >= 1)
                    {
                        // Array layer is ConvertSToF(S32) and can never be NaN: sanitize only the float coordinates,
                        // leaving the layer component free of redundant isnan/select/rint overhead.
                        SpvInstruction[] elems = new SpvInstruction[pCount];
                        SpvInstruction[] coordElems = new SpvInstruction[coordsCount];
                        for (int index = 0; index < coordsCount; index++)
                        {
                            coordElems[index] = Src(AggregateType.FP32);
                        }
                        SpvInstruction layerF = context.ConvertSToF(context.TypeFP32(), Src(AggregateType.S32));
                        SpvInstruction nfFp32 = context.TypeFP32();
                        SpvInstruction nfType = coordsCount > 1 ? context.TypeVector(nfFp32, coordsCount) : nfFp32;
                        SpvInstruction rawCoord = coordsCount > 1 ? context.CompositeConstruct(nfType, coordElems) : coordElems[0];
                        SpvInstruction nfZero = context.Constant(nfFp32, 0f);
                        if (coordsCount > 1)
                        {
                            SpvInstruction[] nfElems = new SpvInstruction[coordsCount];
                            for (int nfI = 0; nfI < coordsCount; nfI++) { nfElems[nfI] = nfZero; }
                            nfZero = context.ConstantComposite(nfType, nfElems);
                        }
                        SpvInstruction nfBool = coordsCount > 1 ? context.TypeVector(context.TypeBool(), coordsCount) : context.TypeBool();
                        SpvInstruction cleanCoord = context.Select(nfType, context.IsNan(nfBool, rawCoord), nfZero, rawCoord);
                        for (int index = 0; index < coordsCount; index++)
                        {
                            elems[index] = coordsCount > 1 ? context.CompositeExtract(nfFp32, cleanCoord, index) : cleanCoord;
                        }
                        elems[coordsCount] = layerF;
                        pCoords = context.CompositeConstruct(context.TypeVector(nfFp32, pCount), elems);
                        if (canDedup && context.SpvBlockEpoch == epochBefore)
                        {
                            context.SetSanitizedTexCoords(coordKey, pCoords);
                        }
                    }
                    else
                    {
                        pCoords = AssemblePVector(pCount);

                        if (!allNonNan)
                        {
                            SpvInstruction nfFp32 = context.TypeFP32();
                            SpvInstruction nfType = pCount > 1 ? context.TypeVector(nfFp32, pCount) : nfFp32;
                            SpvInstruction nfZero = context.Constant(nfFp32, 0f);

                            if (pCount > 1)
                            {
                                SpvInstruction[] nfElems = new SpvInstruction[pCount];
                                for (int nfI = 0; nfI < pCount; nfI++) { nfElems[nfI] = nfZero; }
                                nfZero = context.ConstantComposite(nfType, nfElems);
                            }

                            SpvInstruction nfBool = pCount > 1 ? context.TypeVector(context.TypeBool(), pCount) : context.TypeBool();
                            pCoords = context.Select(nfType, context.IsNan(nfBool, pCoords), nfZero, pCoords);

                            if (canDedup && context.SpvBlockEpoch == epochBefore)
                            {
                                context.SetSanitizedTexCoords(coordKey, pCoords);
                            }
                        }
                    }
                }
            }
            else
            {
                pCoords = AssemblePVector(pCount);

                if (texOp.Type == SamplerType.TextureBuffer)
                {
                    pCoords = BiasBufferImageCoordinate(context, texOp, pCoords);   // nxnative: a buffer texture (see BiasBufferImageCoordinate)
                }

                if (texOp.Flags.HasFlag(TextureFlags.RowWrap))
                {
                    SpvInstruction u32 = context.TypeU32();
                    SpvInstruction x = context.CompositeExtract(context.TypeS32(), pCoords, 0);
                    SpvInstruction linear = context.Bitcast(u32, x);
                    SpvInstruction moved = context.Bitcast(u32, BiasBufferImageCoordinate(context, texOp, x));
                    if (BufferBias(context, texOp, true) is SpvInstruction width)
                    {
                        SpvInstruction valid = context.LogicalOr(context.TypeBool(), context.IEqual(context.TypeBool(), width, context.Constant(u32, 0)), context.ULessThan(context.TypeBool(), linear, width));
                        moved = context.Select(u32, valid, moved, context.Constant(u32, uint.MaxValue));
                    }
                    pCoords = context.CompositeConstruct(context.TypeVector(context.TypeS32(), 2),
                        context.Bitcast(context.TypeS32(), context.BitwiseAnd(u32, moved, context.Constant(u32, 0x3fff))),
                        context.Bitcast(context.TypeS32(), context.ShiftRightLogical(u32, moved, context.Constant(u32, 14))));
                }
            }

            SpvInstruction AssembleDerivativesVector(int count)
            {
                if (count > 1)
                {
                    SpvInstruction[] elems = new SpvInstruction[count];

                    for (int index = 0; index < count; index++)
                    {
                        elems[index] = Src(AggregateType.FP32);
                    }

                    SpvInstruction vectorType = context.TypeVector(context.TypeFP32(), count);
                    return context.CompositeConstruct(vectorType, elems);
                }
                else
                {
                    return Src(AggregateType.FP32);
                }
            }

            SpvInstruction dRef = null;

            if (isShadow)
            {
                dRef = Src(AggregateType.FP32);
            }

            SpvInstruction[] derivatives = null;

            if (hasDerivatives)
            {
                derivatives =
                [
                    AssembleDerivativesVector(coordsCount), // dPdx
                    AssembleDerivativesVector(coordsCount) // dPdy
                ];
            }

            SpvInstruction sample = null;
            SpvInstruction lod = null;

            if (isMultisample)
            {
                sample = Src(AggregateType.S32);
            }
            else if (hasLodLevel)
            {
                lod = Src(coordType);
            }

            // nxnative: texel offsets read from a register (Maxwell AOFFI / PTP from a non-immediate) are not constants. Upstream put them
            // into an OpConstantComposite and passed them as ConstOffset / ConstOffsets: invalid SPIR-V, on which SPIRV-Cross throws "nullptr"
            // (the shader never builds). Constant offsets keep the old form byte for byte; runtime ones use Offset (see the gather below)
            bool offsetsConst = true;

            SpvInstruction AssembleOffsetVector(int count)
            {
                if (count > 1)
                {
                    SpvInstruction[] elems = new SpvInstruction[count];

                    for (int index = 0; index < count; index++)
                    {
                        elems[index] = Src(AggregateType.S32);
                    }

                    SpvInstruction vectorType = context.TypeVector(context.TypeS32(), count);

                    if (Array.Exists(elems, e => e.Opcode != Op.OpConstant))
                    {
                        offsetsConst = false;

                        return context.CompositeConstruct(vectorType, elems);
                    }

                    return context.ConstantComposite(vectorType, elems);
                }
                else
                {
                    SpvInstruction elem = Src(AggregateType.S32);

                    if (elem.Opcode != Op.OpConstant)
                    {
                        offsetsConst = false;
                    }

                    return elem;
                }
            }

            SpvInstruction[] offsets = null;

            if (hasOffset)
            {
                offsets = [AssembleOffsetVector(coordsCount)];
            }
            else if (hasOffsets)
            {
                offsets =
                [
                    AssembleOffsetVector(coordsCount),
                    AssembleOffsetVector(coordsCount),
                    AssembleOffsetVector(coordsCount),
                    AssembleOffsetVector(coordsCount)
                ];
            }

            SpvInstruction lodBias = null;

            if (hasLodBias)
            {
                lodBias = Src(AggregateType.FP32);
            }

            if (!isGather && !intCoords && !isMultisample && !hasLodLevel && !hasDerivatives && context.Definitions.Stage != ShaderStage.Fragment)
            {
                // Implicit LOD is only valid on fragment.
                // Use the LOD bias as explicit LOD if available.

                lod = lodBias ?? context.Constant(context.TypeFP32(), 0f);

                lodBias = null;
                hasLodBias = false;
                hasLodLevel = true;
            }

            SpvInstruction compIdx = null;

            // textureGather* optional extra component index,
            // not needed for shadow samplers.
            if (isGather && !isShadow)
            {
                compIdx = Src(AggregateType.S32);
            }

            List<SpvInstruction> operandsList = [];
            ImageOperandsMask operandsMask = ImageOperandsMask.MaskNone;

            if (hasLodBias)
            {
                operandsMask |= ImageOperandsMask.Bias;
                operandsList.Add(lodBias);
            }

            if (!isMultisample && hasLodLevel)
            {
                operandsMask |= ImageOperandsMask.Lod;
                operandsList.Add(lod);
            }

            if (hasDerivatives)
            {
                operandsMask |= ImageOperandsMask.Grad;
                operandsList.Add(derivatives[0]);
                operandsList.Add(derivatives[1]);
            }

            if (hasOffset)
            {
                operandsMask |= offsetsConst ? ImageOperandsMask.ConstOffset : ImageOperandsMask.Offset;
                operandsList.Add(offsets[0]);
            }
            else if (hasOffsets && offsetsConst)
            {
                operandsMask |= ImageOperandsMask.ConstOffsets;
                SpvInstruction arrayv2 = context.TypeArray(context.TypeVector(context.TypeS32(), 2), context.Constant(context.TypeU32(), 4));
                operandsList.Add(context.ConstantComposite(arrayv2, offsets[0], offsets[1], offsets[2], offsets[3]));
            }

            if (isMultisample)
            {
                operandsMask |= ImageOperandsMask.Sample;
                operandsList.Add(sample);
            }

            bool colorIsVector = isGather || !isShadow;

            SpvInstruction resultType = colorIsVector ? context.TypeVector(context.TypeFP32(), 4) : context.TypeFP32();

            if (intCoords)
            {
                image = context.Image(declaration.ImageType, image);
            }

            SpvInstruction[] operands = operandsList.ToArray();

            SpvInstruction result;

            if (intCoords)
            {
                result = context.ImageFetch(resultType, image, pCoords, operandsMask, operands);
            }
            else if (isGather && hasOffsets && !offsetsConst)
            {
                // nxnative: ConstOffsets must be constant. Each texel of a four-offset gather is texel (i0, j0) of a gather at that one offset,
                // which is component w of its result (gather order: i0j1, i1j1, i1j0, i0j0)
                SpvInstruction[] texels = new SpvInstruction[4];

                for (int index = 0; index < 4; index++)
                {
                    SpvInstruction[] gatherOperands = [.. operands, offsets[index]];
                    ImageOperandsMask gatherMask = operandsMask | ImageOperandsMask.Offset;
                    SpvInstruction texel4 = isShadow
                        ? context.ImageDrefGather(resultType, image, pCoords, dRef, gatherMask, gatherOperands)
                        : context.ImageGather(resultType, image, pCoords, compIdx, gatherMask, gatherOperands);

                    texels[index] = context.CompositeExtract(context.TypeFP32(), texel4, 3);
                }

                result = context.CompositeConstruct(resultType, texels);
            }
            else if (isGather)
            {
                if (isShadow)
                {
                    result = context.ImageDrefGather(resultType, image, pCoords, dRef, operandsMask, operands);
                }
                else
                {
                    result = context.ImageGather(resultType, image, pCoords, compIdx, operandsMask, operands);
                }
            }
            else if (isShadow)
            {
                if (hasLodLevel)
                {
                    result = context.ImageSampleDrefExplicitLod(resultType, image, pCoords, dRef, operandsMask, operands);
                }
                else
                {
                    result = context.ImageSampleDrefImplicitLod(resultType, image, pCoords, dRef, operandsMask, operands);
                }
            }
            else if (hasDerivatives || hasLodLevel)
            {
                result = context.ImageSampleExplicitLod(resultType, image, pCoords, operandsMask, operands);
            }
            else
            {
                result = context.ImageSampleImplicitLod(resultType, image, pCoords, operandsMask, operands);
            }

            AggregateType swizzledResultType = AggregateType.FP32;

            if (colorIsVector)
            {
                swizzledResultType = texOp.GetVectorType(swizzledResultType);

                result = GetSwizzledResult(context, result, swizzledResultType, texOp.Index);
            }

            return new OperationResult(swizzledResultType, result);
        }

        private static SpvInstruction GenerateQueryImageLoad(CodeGenContext context, AstTextureOperation texOp, SamplerDeclaration declaration, ref int srcIndex)
        {
            if (texOp.IsSeparate)
            {
                SpvInstruction image = declaration.Image;
                bool imageIndexed = declaration.IsIndexed;

                if (imageIndexed)
                {
                    SpvInstruction textureIndex = context.Get(AggregateType.S32, texOp.GetSource(srcIndex++));

                    image = context.AccessChain(declaration.SampledImagePointerType, image, textureIndex);
                    MarkNonUniform(context, image);
                }

                image = context.Load(declaration.ImageType, image);
                if (imageIndexed)
                {
                    MarkNonUniform(context, image);
                }

                SamplerDeclaration samplerDeclaration = context.Samplers[texOp.GetSamplerSetAndBinding()];
                if (samplerDeclaration.IsIndexed)
                {
                    srcIndex++;
                }

                return image;
            }

            SpvInstruction sampled = GenerateSampledImageLoad(context, texOp, declaration, ref srcIndex);

            return context.Image(declaration.ImageType, sampled);
        }

        private static OperationResult GenerateTextureQuerySamples(CodeGenContext context, AstOperation operation)
        {
            AstTextureOperation texOp = (AstTextureOperation)operation;

            int srcIndex = 0;

            SamplerDeclaration declaration = context.Samplers[texOp.GetTextureSetAndBinding()];
            SpvInstruction image = GenerateQueryImageLoad(context, texOp, declaration, ref srcIndex);

            SpvInstruction result = context.ImageQuerySamples(context.TypeS32(), image);

            return new OperationResult(AggregateType.S32, result);
        }

        private static OperationResult GenerateTextureQuerySize(CodeGenContext context, AstOperation operation)
        {
            AstTextureOperation texOp = (AstTextureOperation)operation;

            int srcIndex = 0;

            SamplerDeclaration declaration = context.Samplers[texOp.GetTextureSetAndBinding()];
            SpvInstruction image = GenerateQueryImageLoad(context, texOp, declaration, ref srcIndex);

            if (texOp.Index == 3)
            {
                return new OperationResult(AggregateType.S32, context.ImageQueryLevels(context.TypeS32(), image));
            }
            else
            {
                SamplerType type = context.SamplersTypes[texOp.GetTextureSetAndBinding()];
                bool hasLod = !type.HasFlag(SamplerType.Multisample) && type != SamplerType.TextureBuffer;

                int dimensions = (type & SamplerType.Mask) == SamplerType.TextureCube ? 2 : type.Dimensions;

                if (type.HasFlag(SamplerType.Array))
                {
                    dimensions++;
                }

                SpvInstruction resultType = dimensions == 1 ? context.TypeS32() : context.TypeVector(context.TypeS32(), dimensions);

                SpvInstruction result;

                if (hasLod)
                {
                    SpvInstruction lod = context.GetS32(operation.GetSource(srcIndex));
                    result = context.ImageQuerySizeLod(resultType, image, lod);
                }
                else
                {
                    result = context.ImageQuerySize(resultType, image);

                    // nxnative: a buffer texture's view is wider by the elements before its offset (see BiasBufferImageCoordinate): its size leaves them out
                    if (type == SamplerType.TextureBuffer && BufferBias(context, texOp) is SpvInstruction bias)
                    {
                        result = context.ISub(context.TypeS32(), result, context.Bitcast(context.TypeS32(), bias));
                    }
                }

                if (dimensions != 1)
                {
                    result = context.CompositeExtract(context.TypeS32(), result, texOp.Index);
                }

                if (texOp.Index == 0 && BufferBias(context, texOp, true) is SpvInstruction logicalWidth)
                {
                    // Zero marks an ordinary 1D texture: keep Metal's width.
                    result = context.Select(context.TypeS32(), context.INotEqual(context.TypeBool(), logicalWidth, context.Constant(context.TypeU32(), 0)), context.Bitcast(context.TypeS32(), context.Select(context.TypeU32(), context.ULessThan(context.TypeBool(), logicalWidth, context.Constant(context.TypeU32(), 16384)), logicalWidth, context.Constant(context.TypeU32(), 16384))), result);
                }

                return new OperationResult(AggregateType.S32, result);
            }
        }

        private static OperationResult GenerateTruncate(CodeGenContext context, AstOperation operation)
        {
            return GenerateUnary(context, operation, context.Delegates.GlslTrunc, null);
        }

        private static OperationResult GenerateUnpackDouble2x32(CodeGenContext context, AstOperation operation)
        {
            SpvInstruction value = context.GetFP64(operation.GetSource(0));
            SpvInstruction vector = context.GlslUnpackDouble2x32(context.TypeVector(context.TypeU32(), 2), value);
            SpvInstruction result = context.CompositeExtract(context.TypeU32(), vector, operation.Index);

            return new OperationResult(AggregateType.U32, result);
        }

        private static OperationResult GenerateUnpackHalf2x16(CodeGenContext context, AstOperation operation)
        {
            SpvInstruction value = context.GetU32(operation.GetSource(0));
            SpvInstruction vector = context.GlslUnpackHalf2x16(context.TypeVector(context.TypeFP32(), 2), value);
            SpvInstruction result = context.CompositeExtract(context.TypeFP32(), vector, operation.Index);

            return new OperationResult(AggregateType.FP32, result);
        }

        private static OperationResult GenerateVectorExtract(CodeGenContext context, AstOperation operation)
        {
            SpvInstruction vector = context.GetWithType(operation.GetSource(0), out AggregateType vectorType);
            AggregateType scalarType = vectorType & ~AggregateType.ElementCountMask;
            SpvInstruction resultType = context.GetType(scalarType);
            SpvInstruction result;

            if (operation.GetSource(1) is AstOperand indexOperand && indexOperand.Type == OperandType.Constant)
            {
                result = context.CompositeExtract(resultType, vector, (SpvLiteralInteger)indexOperand.Value);
            }
            else
            {
                SpvInstruction index = context.Get(AggregateType.S32, operation.GetSource(1));
                result = context.VectorExtractDynamic(resultType, vector, index);
            }

            return new OperationResult(scalarType, result);
        }

        private static OperationResult GenerateVoteAll(CodeGenContext context, AstOperation operation)
        {
            SpvInstruction execution = context.Constant(context.TypeU32(), Scope.Subgroup);
            SpvInstruction result = context.GroupNonUniformAll(context.TypeBool(), execution, context.Get(AggregateType.Bool, operation.GetSource(0)));
            return new OperationResult(AggregateType.Bool, result);
        }

        private static OperationResult GenerateVoteAllEqual(CodeGenContext context, AstOperation operation)
        {
            SpvInstruction execution = context.Constant(context.TypeU32(), Scope.Subgroup);
            SpvInstruction result = context.GroupNonUniformAllEqual(context.TypeBool(), execution, context.Get(AggregateType.Bool, operation.GetSource(0)));
            return new OperationResult(AggregateType.Bool, result);
        }

        private static OperationResult GenerateVoteAny(CodeGenContext context, AstOperation operation)
        {
            SpvInstruction execution = context.Constant(context.TypeU32(), Scope.Subgroup);
            SpvInstruction result = context.GroupNonUniformAny(context.TypeBool(), execution, context.Get(AggregateType.Bool, operation.GetSource(0)));
            return new OperationResult(AggregateType.Bool, result);
        }

        private static OperationResult GenerateCompare(
            CodeGenContext context,
            AstOperation operation,
            Func<SpvInstruction, SpvInstruction, SpvInstruction, SpvInstruction> emitF,
            Func<SpvInstruction, SpvInstruction, SpvInstruction, SpvInstruction> emitI)
        {
            IAstNode src1 = operation.GetSource(0);
            IAstNode src2 = operation.GetSource(1);

            SpvInstruction result;

            if (operation.Inst.HasFlag(Instruction.FP64))
            {
                result = emitF(context.TypeBool(), context.GetFP64(src1), context.GetFP64(src2));
            }
            else if (operation.Inst.HasFlag(Instruction.FP32))
            {
                result = emitF(context.TypeBool(), context.GetFP32(src1), context.GetFP32(src2));
            }
            else
            {
                result = emitI(context.TypeBool(), context.GetS32(src1), context.GetS32(src2));
            }

            return new OperationResult(AggregateType.Bool, result);
        }

        private static OperationResult GenerateCompareU32(
            CodeGenContext context,
            AstOperation operation,
            Func<SpvInstruction, SpvInstruction, SpvInstruction, SpvInstruction> emitU)
        {
            IAstNode src1 = operation.GetSource(0);
            IAstNode src2 = operation.GetSource(1);

            SpvInstruction result = emitU(context.TypeBool(), context.GetU32(src1), context.GetU32(src2));

            return new OperationResult(AggregateType.Bool, result);
        }

        private static OperationResult GenerateAtomicMemoryBinary(
            CodeGenContext context,
            AstOperation operation,
            Func<SpvInstruction, SpvInstruction, SpvInstruction, SpvInstruction, SpvInstruction, SpvInstruction> emitU)
        {
            bool bounded = TryGetBoundedStoragePointer(context, operation, out SpvInstruction elemPointer, out AggregateType varType, out SpvInstruction inBounds, out var sparse);

            if (!bounded)
            {
                elemPointer = GetStoragePointer(context, operation, out varType);
            }

            SpvInstruction value = context.Get(varType, operation.GetSource(operation.SourcesCount - 1));

            SpvInstruction one = context.Constant(context.TypeU32(), 1);
            SpvInstruction zero = context.Constant(context.TypeU32(), 0);

            SpvInstruction type = context.GetType(varType);
            SpvInstruction Emit(SpvInstruction ptr) => emitU(type, ptr, one, zero, value);
            return BoundedAtomic(context, varType, inBounds, sparse, Emit, elemPointer);
        }

        private static OperationResult GenerateAtomicMemoryCas(CodeGenContext context, AstOperation operation)
        {
            bool bounded = TryGetBoundedStoragePointer(context, operation, out SpvInstruction elemPointer, out AggregateType varType, out SpvInstruction inBounds, out var sparse);

            if (!bounded)
            {
                elemPointer = GetStoragePointer(context, operation, out varType);
            }

            SpvInstruction value0 = context.Get(varType, operation.GetSource(operation.SourcesCount - 2));
            SpvInstruction value1 = context.Get(varType, operation.GetSource(operation.SourcesCount - 1));

            SpvInstruction one = context.Constant(context.TypeU32(), 1);
            SpvInstruction zero = context.Constant(context.TypeU32(), 0);

            SpvInstruction type = context.GetType(varType);
            SpvInstruction Emit(SpvInstruction ptr) => context.AtomicCompareExchange(type, ptr, one, zero, zero, value1, value0);
            return BoundedAtomic(context, varType, inBounds, sparse, Emit, elemPointer);
        }

        // nxnative: an atomic on a bounded storage buffer (TranslationFlags.MetalStorageBounds) runs only inside the memory the host bound, and outside it consults the sparse
        // page table when sized (giving 0 and leaving memory alone for unmapped holes). inBounds null: an ordinary atomic
        private static OperationResult BoundedAtomic(
            CodeGenContext context,
            AggregateType varType,
            SpvInstruction inBounds,
            (SpvInstruction Metadata, SpvInstruction Index) sparse,
            Func<SpvInstruction, SpvInstruction> emit,
            SpvInstruction elemPointer)
        {
            if (inBounds == null)
            {
                return new OperationResult(varType, emit(elemPointer));
            }

            SpvInstruction type = context.GetType(varType);
            SpvInstruction zero = varType == AggregateType.S32 ? context.Constant(type, 0) : context.Constant(type, 0u);

            SpvInstruction valid = context.Label();
            SpvInstruction invalid = context.Label();
            SpvInstruction merge = context.Label();
            context.SelectionMerge(merge, SelectionControlMask.MaskNone);
            context.BranchConditional(inBounds, valid, invalid);
            context.AddLabel(valid);
            SpvInstruction result = emit(elemPointer);
            context.Branch(merge);
            context.AddLabel(invalid);
            SpvInstruction fallbackResult = zero;
            SpvInstruction fallbackFrom = invalid;
            if (sparse.Metadata != null)
            {
                SpvInstruction u64 = context.TypeInt(64, 0);
                SpvInstruction address = context.FunctionCall(u64, GetSparseStorageLookup(context), sparse.Index, sparse.Metadata);
                SpvInstruction mapped = context.INotEqual(context.TypeBool(), address, context.Constant(u64, 0UL));
                SpvInstruction hit = context.Label(), miss = context.Label(), sparseMerge = context.Label();
                context.SelectionMerge(sparseMerge, SelectionControlMask.MaskNone);
                context.BranchConditional(mapped, hit, miss);
                context.AddLabel(hit);
                SpvInstruction sparseResult = emit(context.ConvertUToPtr(context.TypePointer(StorageClass.PhysicalStorageBuffer, type), address));
                context.Branch(sparseMerge);
                context.AddLabel(miss);
                context.Branch(sparseMerge);
                context.AddLabel(sparseMerge);
                fallbackResult = context.Phi(type, sparseResult, hit, zero, miss);
                fallbackFrom = sparseMerge;
            }
            context.Branch(merge);
            context.AddLabel(merge);

            return new OperationResult(varType, context.Phi(type, result, valid, fallbackResult, fallbackFrom));
        }

        // nxnative: a storage buffer whose address the shader takes from a game uniform slot or the push constants has no size (TranslationFlags.MetalStorageBounds). On the
        // console the shader reads the GPU's page table as far as it indexes from that address: the pages mapped there, and 0 for an unmapped one (a sparse pool's page the game
        // has not mapped; a write there is dropped). The host binds the memory pool, or a sparse pool's mapped run, that holds the address, and a Metal buffer has no bounds of
        // its own, so a read past the run reached whatever lay after it in the GPU's address space: PRAGMATA's GI voxeliser ef4ad01151918469 reads its surfel colours 0x150000
        // bytes and more from the base of a 1 GB sparse pool that has 0xc0000 bytes mapped there, and the other memory's bytes became hot colours that the GI spread through the
        // R53 hangar (GitHub issue #2618). So each access compares its word index with the bound memory, from the host's length table (Constants.NxStorageLengthsBank): the
        // words readable before the address B and B plus those from it on T, one unsigned comparison idx + B < T for both ends. Out of bounds a load reads word 0 and gives 0, and a
        // store or an atomic is skipped (BoundedAtomic). → false for another storage kind or an unbounded buffer; the pointer then comes from GetStoragePointer
        private static bool TryGetBoundedStoragePointer(CodeGenContext context, AstOperation operation, out SpvInstruction pointer, out AggregateType varType,
            out SpvInstruction inBounds, out (SpvInstruction Metadata, SpvInstruction Index) sparse)
        {
            pointer = null;
            inBounds = null;
            varType = AggregateType.Invalid;
            sparse = default;

            if (operation.StorageKind != StorageKind.StorageBuffer ||
                operation.GetSource(0) is not AstOperand { Type: OperandType.Constant } bindingIndex ||
                !context.Properties.BoundedStorageBuffers.TryGetValue(bindingIndex.Value, out int lengthIndex))
            {
                return false;
            }

            int values = operation.Inst == Instruction.AtomicCompareAndSwap ? 2 : operation.Inst == Instruction.Store || operation.Inst.IsAtomic() ? 1 : 0;

            if (operation.SourcesCount - values != 3 || operation.GetSource(1) is not AstOperand { Type: OperandType.Constant } fieldIndex)
            {
                throw new InvalidOperationException($"A storage buffer access with {operation.SourcesCount} sources cannot be bounded (binding {bindingIndex.Value}).");
            }

            if (context.Properties.StorageLengthsBinding < 0)
            {
                throw new InvalidOperationException($"A bounded storage buffer has no length table (binding {bindingIndex.Value}).");
            }

            SpvInstruction u32 = context.TypeU32();
            SpvInstruction s32 = context.TypeS32();
            SpvInstruction table = context.ConstantBuffers[context.Properties.StorageLengthsBinding];

            SpvInstruction Word(int k) => context.Load(u32, context.AccessChain(context.TypePointer(StorageClass.Uniform, u32), table,
                context.Constant(s32, 0), context.Constant(s32, k >> 2), context.Constant(s32, k & 3)));

            SpvInstruction before = Word(2 * lengthIndex);
            SpvInstruction total = Word(2 * lengthIndex + 1);
            SpvInstruction index = context.Get(AggregateType.S32, operation.GetSource(2));
            inBounds = context.ULessThan(context.TypeBool(), context.IAdd(u32, context.Bitcast(u32, index), before), total);

            StructureField field = context.Properties.StorageBuffers[bindingIndex.Value].Type.Fields[fieldIndex.Value];
            varType = field.Type & AggregateType.ElementTypeMask;
            pointer = context.AccessChain(context.TypePointer(StorageClass.Uniform, context.GetType(varType)), context.StorageBuffers[bindingIndex.Value],
                context.Get(AggregateType.S32, fieldIndex), context.Select(s32, inBounds, index, context.Constant(s32, 0)));

            if (context.Properties.SparseStorageBuffers.Contains(bindingIndex.Value))
            {
                SpvInstruction uvec4 = context.TypeVector(u32, 4);
                SpvInstruction metadata = context.Load(uvec4, context.AccessChain(context.TypePointer(StorageClass.Uniform, uvec4), table,
                    context.Constant(s32, 0), context.Constant(s32, Constants.NxStorageLengthSlots / 2 + lengthIndex)));
                sparse = (metadata, context.Bitcast(u32, index));
            }

            return true;
        }

        private static SpvInstruction GetSparseStorageLookup(CodeGenContext context)
        {
            if (context.SparseStorageLookup == null)
            {
                SpvInstruction u32 = context.TypeU32(), u64 = context.TypeInt(64, 0), uvec4 = context.TypeVector(u32, 4);
                context.SparseStorageLookup = context.Function(u64, FunctionControlMask.MaskNone, context.TypeFunction(u64, false, u32, uvec4));
                context.Name(context.SparseStorageLookup, "dmsh_sparse_storage_address");
            }
            return context.SparseStorageLookup;
        }

        private static SpvInstruction GetSparseStorageLoad(CodeGenContext context)
        {
            if (context.SparseStorageLoad == null)
            {
                SpvInstruction u32 = context.TypeU32(), boolean = context.TypeBool(), uvec4 = context.TypeVector(u32, 4);
                context.SparseStorageLoad = context.Function(u32, FunctionControlMask.MaskNone, context.TypeFunction(u32, false, boolean, u32, uvec4, u32));
                context.Name(context.SparseStorageLoad, "dmsh_sparse_storage_load");
            }
            return context.SparseStorageLoad;
        }

        private static SpvInstruction GetSparseStorageStore(CodeGenContext context)
        {
            if (context.SparseStorageStore == null)
            {
                SpvInstruction u32 = context.TypeU32(), uvec4 = context.TypeVector(u32, 4), voidType = context.TypeVoid();
                context.SparseStorageStore = context.Function(voidType, FunctionControlMask.MaskNone, context.TypeFunction(voidType, false, u32, uvec4, u32));
                context.Name(context.SparseStorageStore, "dmsh_sparse_storage_store");
            }
            return context.SparseStorageStore;
        }

        private static (SpvInstruction Page, SpvInstruction ByteOffset) EmitSparsePageLookup(CodeGenContext context, SpvInstruction index, SpvInstruction metadata)
        {
            SpvInstruction u32 = context.TypeU32(), u64 = context.TypeInt(64, 0);
            SpvInstruction Field(int field) => context.CompositeExtract(u32, metadata, (SpvLiteralInteger)field);
            SpvInstruction word = context.IAdd(u32, index, Field(2));
            SpvInstruction table = context.Bitcast(u64, context.CompositeConstruct(context.TypeVector(u32, 2), Field(0), Field(1)));
            SpvInstruction pageIndex = context.ShiftRightLogical(u32, word, context.Constant(u32, 10u));
            SpvInstruction pageOffset = context.ShiftLeftLogical(u64, context.UConvert(u64, pageIndex), context.Constant(u32, 3u));
            SpvInstruction pagePointer = context.ConvertUToPtr(context.TypePointer(StorageClass.PhysicalStorageBuffer, u64), context.IAdd(u64, table, pageOffset));
            SpvInstruction page = context.Load(u64, pagePointer, MemoryAccessMask.Aligned);
            page.AddOperand((SpvLiteralInteger)8);
            SpvInstruction byteOffset = context.ShiftLeftLogical(u32, context.BitwiseAnd(u32, word, context.Constant(u32, 1023u)), context.Constant(u32, 2u));
            return (page, byteOffset);
        }

        // Access another 4 KiB page only when the ordinary buffer could not reach the word. The table has zero entries for holes.
        // Keeping the fallback load/store inside dedicated helpers avoids emitting thousands of chained CFG diamonds in main0,
        // which triggers a severe LICMPass / MemorySSAUpdater compile-time blowup in Apple's Metal frontend (issue #3661).
        internal static void EmitSparseStorageHelpers(CodeGenContext context)
        {
            if (context.SparseStorageLookup == null && context.SparseStorageLoad == null && context.SparseStorageStore == null)
            {
                return;
            }

            SpvInstruction u32 = context.TypeU32(), u64 = context.TypeInt(64, 0), boolean = context.TypeBool();
            SpvInstruction uvec4 = context.TypeVector(u32, 4), zero64 = context.Constant(u64, 0UL);

            if (context.SparseStorageLookup != null)
            {
                context.AddFunction(context.SparseStorageLookup);
                SpvInstruction index = context.FunctionParameter(u32), metadata = context.FunctionParameter(uvec4);
                context.AddLabel(context.Label());
                SpvInstruction eligible = context.ULessThan(boolean, index, context.CompositeExtract(u32, metadata, (SpvLiteralInteger)3));
                SpvInstruction lookup = context.Label(), miss = context.Label();
                context.SelectionMerge(miss, SelectionControlMask.MaskNone);
                context.BranchConditional(eligible, lookup, miss);
                context.AddLabel(lookup);
                (SpvInstruction page, SpvInstruction byteOffset) = EmitSparsePageLookup(context, index, metadata);
                context.ReturnValue(context.Select(u64, context.INotEqual(boolean, page, zero64), context.IAdd(u64, page, context.UConvert(u64, byteOffset)), zero64));
                context.AddLabel(miss);
                context.ReturnValue(zero64);
                context.FunctionEnd();
            }

            if (context.SparseStorageLoad != null)
            {
                context.AddFunction(context.SparseStorageLoad);
                SpvInstruction inBounds = context.FunctionParameter(boolean), index = context.FunctionParameter(u32), metadata = context.FunctionParameter(uvec4), direct = context.FunctionParameter(u32);
                context.AddLabel(context.Label());
                SpvInstruction eligible = context.LogicalAnd(boolean, context.LogicalNot(boolean, inBounds), context.ULessThan(boolean, index, context.CompositeExtract(u32, metadata, (SpvLiteralInteger)3)));
                SpvInstruction lookup = context.Label(), hit = context.Label(), innerMerge = context.Label(), outerMerge = context.Label();
                context.SelectionMerge(outerMerge, SelectionControlMask.MaskNone);
                context.BranchConditional(eligible, lookup, outerMerge);
                context.AddLabel(lookup);
                (SpvInstruction page, SpvInstruction byteOffset) = EmitSparsePageLookup(context, index, metadata);
                SpvInstruction mapped = context.INotEqual(boolean, page, zero64);
                context.SelectionMerge(innerMerge, SelectionControlMask.MaskNone);
                context.BranchConditional(mapped, hit, innerMerge);
                context.AddLabel(hit);
                SpvInstruction ptr = context.ConvertUToPtr(context.TypePointer(StorageClass.PhysicalStorageBuffer, u32), context.IAdd(u64, page, context.UConvert(u64, byteOffset)));
                SpvInstruction loaded = context.Load(u32, ptr, MemoryAccessMask.Aligned);
                loaded.AddOperand((SpvLiteralInteger)4);
                context.ReturnValue(loaded);
                context.AddLabel(innerMerge);
                context.Branch(outerMerge);
                context.AddLabel(outerMerge);
                context.ReturnValue(direct);
                context.FunctionEnd();
            }

            if (context.SparseStorageStore != null)
            {
                context.AddFunction(context.SparseStorageStore);
                SpvInstruction index = context.FunctionParameter(u32), metadata = context.FunctionParameter(uvec4), value = context.FunctionParameter(u32);
                context.AddLabel(context.Label());
                SpvInstruction eligible = context.ULessThan(boolean, index, context.CompositeExtract(u32, metadata, (SpvLiteralInteger)3));
                SpvInstruction lookup = context.Label(), hit = context.Label(), innerMerge = context.Label(), outerMerge = context.Label();
                context.SelectionMerge(outerMerge, SelectionControlMask.MaskNone);
                context.BranchConditional(eligible, lookup, outerMerge);
                context.AddLabel(lookup);
                (SpvInstruction page, SpvInstruction byteOffset) = EmitSparsePageLookup(context, index, metadata);
                SpvInstruction mapped = context.INotEqual(boolean, page, zero64);
                context.SelectionMerge(innerMerge, SelectionControlMask.MaskNone);
                context.BranchConditional(mapped, hit, innerMerge);
                context.AddLabel(hit);
                SpvInstruction ptr = context.ConvertUToPtr(context.TypePointer(StorageClass.PhysicalStorageBuffer, u32), context.IAdd(u64, page, context.UConvert(u64, byteOffset)));
                SpvInstruction store = context.Store(ptr, value, MemoryAccessMask.Aligned);
                store.AddOperand((SpvLiteralInteger)4);
                context.Branch(innerMerge);
                context.AddLabel(innerMerge);
                context.Branch(outerMerge);
                context.AddLabel(outerMerge);
                context.Return();
                context.FunctionEnd();
            }
        }

        // nxnative: read indexed fragment inputs directly from per-location Input vec4 variables instead
        // of a 256-byte local array (avoids Apple AGX FB25954515: thread-stack allocas > 128 B read 0.0f
        // in fragment discard paths on both Metal 3 and Metal 4, void and colour-returning shaders).
        private static bool TryGenerateIndexedFragmentInputLoad(CodeGenContext context, AstOperation operation, out OperationResult result)
        {
            result = OperationResult.Invalid;

            if (context.IndexedFragmentInputs == null ||
                operation.SourcesCount < 2 ||
                operation.GetSource(0) is not AstOperand varId ||
                varId.Type != OperandType.Constant ||
                (IoVariable)varId.Value != IoVariable.UserDefined)
            {
                return false;
            }

            SpvInstruction[] inputs = context.IndexedFragmentInputs;
            AggregateType scalarType = context.IndexedFragmentInputScalarType;
            SpvInstruction scalarSpvType = context.GetType(scalarType);
            SpvInstruction vecSpvType = context.IndexedFragmentInputElemType;
            SpvInstruction s32 = context.TypeS32();

            bool hasComponent = operation.SourcesCount >= 3;
            bool constComponent = hasComponent &&
                operation.GetSource(2) is AstOperand compOp &&
                compOp.Type == OperandType.Constant;
            int constCompVal = constComponent ? ((AstOperand)operation.GetSource(2)).Value : 0;

            SpvInstruction ZeroScalar() => scalarType switch
            {
                AggregateType.FP32 => context.Constant(scalarSpvType, 0f),
                AggregateType.S32 => context.Constant(scalarSpvType, 0),
                _ => context.Constant(scalarSpvType, 0u),
            };

            SpvInstruction ZeroVec()
            {
                SpvInstruction z = ZeroScalar();
                return context.ConstantComposite(vecSpvType, z, z, z, z);
            }

            SpvInstruction LoadLoc(int loc, bool scalarOnly)
            {
                if (scalarOnly)
                {
                    if ((uint)constCompVal >= 4u)
                    {
                        return ZeroScalar();
                    }

                    SpvInstruction ptr = context.AccessChain(
                        context.TypePointer(StorageClass.Input, scalarSpvType),
                        inputs[loc],
                        context.Constant(s32, constCompVal));
                    return context.Load(scalarSpvType, ptr);
                }

                return context.Load(vecSpvType, inputs[loc]);
            }

            if (operation.GetSource(1) is AstOperand locOp && locOp.Type == OperandType.Constant)
            {
                int loc = locOp.Value;
                if ((uint)loc >= (uint)inputs.Length)
                {
                    result = hasComponent
                        ? new OperationResult(scalarType, ZeroScalar())
                        : new OperationResult(AggregateType.Vector4 | scalarType, ZeroVec());
                    return true;
                }

                if (constComponent)
                {
                    result = new OperationResult(scalarType, LoadLoc(loc, scalarOnly: true));
                }
                else if (hasComponent)
                {
                    SpvInstruction vec = LoadLoc(loc, scalarOnly: false);
                    SpvInstruction compIdx = context.Get(AggregateType.S32, operation.GetSource(2));
                    result = new OperationResult(scalarType, context.VectorExtractDynamic(scalarSpvType, vec, compIdx));
                }
                else
                {
                    result = new OperationResult(AggregateType.Vector4 | scalarType, LoadLoc(loc, scalarOnly: false));
                }

                return true;
            }

            SpvInstruction locIdx = context.Get(AggregateType.S32, operation.GetSource(1));
            SpvInstruction switchType = constComponent ? scalarSpvType : vecSpvType;
            SpvInstruction defaultLabel = context.Label();
            SpvInstruction mergeLabel = context.Label();
            SpvInstruction[] caseLabels = new SpvInstruction[inputs.Length];
            Spv.Generator.IOperand[] switchTargets = new Spv.Generator.IOperand[inputs.Length * 2];

            for (int i = 0; i < inputs.Length; i++)
            {
                caseLabels[i] = context.Label();
                switchTargets[i * 2] = (SpvLiteralInteger)i;
                switchTargets[i * 2 + 1] = caseLabels[i];
            }

            context.SelectionMerge(mergeLabel, SelectionControlMask.MaskNone);
            context.Switch(locIdx, defaultLabel, switchTargets);

            SpvInstruction[] phiParams = new SpvInstruction[(inputs.Length + 1) * 2];
            for (int i = 0; i < inputs.Length; i++)
            {
                context.AddLabel(caseLabels[i]);
                SpvInstruction val = LoadLoc(i, scalarOnly: constComponent);
                context.Branch(mergeLabel);
                phiParams[i * 2] = val;
                phiParams[i * 2 + 1] = caseLabels[i];
            }

            context.AddLabel(defaultLabel);
            SpvInstruction defaultVal = constComponent ? ZeroScalar() : ZeroVec();
            context.Branch(mergeLabel);
            phiParams[inputs.Length * 2] = defaultVal;
            phiParams[inputs.Length * 2 + 1] = defaultLabel;

            context.AddLabel(mergeLabel);
            SpvInstruction selected = context.Phi(switchType, phiParams);

            if (constComponent)
            {
                result = new OperationResult(scalarType, selected);
            }
            else if (hasComponent)
            {
                SpvInstruction compIdx = context.Get(AggregateType.S32, operation.GetSource(2));
                result = new OperationResult(scalarType, context.VectorExtractDynamic(scalarSpvType, selected, compIdx));
            }
            else
            {
                result = new OperationResult(AggregateType.Vector4 | scalarType, selected);
            }

            return true;
        }

        private static OperationResult GenerateLoadOrStore(CodeGenContext context, AstOperation operation, bool isStore)
        {
            if (!isStore && operation.StorageKind == StorageKind.GlobalMemoryVector)
            {
                return GenerateRawVectorLoad(context, operation);
            }

            if (!isStore && operation.StorageKind == StorageKind.ConstantBuffer && TryGenerateBoundedUniformLoad(context, operation, out OperationResult bounded))
            {
                return bounded;
            }

            if (!isStore && operation.StorageKind == StorageKind.Input && TryGenerateIndexedFragmentInputLoad(context, operation, out OperationResult indexedInput))
            {
                return indexedInput;
            }

            if (TryGetBoundedStoragePointer(context, operation, out SpvInstruction boundedPointer, out AggregateType boundedType, out SpvInstruction inBounds, out var sparse))
            {
                SpvInstruction boundedSpvType = context.GetType(boundedType);
                if (isStore)
                {
                    SpvInstruction value = context.Get(boundedType, operation.GetSource(operation.SourcesCount - 1));
                    SpvInstruction valid = context.Label();
                    SpvInstruction merge = context.Label();
                    if (sparse.Metadata != null)
                    {
                        SpvInstruction fallback = context.Label();
                        context.SelectionMerge(merge, SelectionControlMask.MaskNone);
                        context.BranchConditional(inBounds, valid, fallback);
                        context.AddLabel(valid);
                        context.Store(boundedPointer, value);
                        context.Branch(merge);
                        context.AddLabel(fallback);
                        SpvInstruction bits = boundedType == AggregateType.U32 ? value : context.Bitcast(context.TypeU32(), value);
                        context.FunctionCall(context.TypeVoid(), GetSparseStorageStore(context), sparse.Index, sparse.Metadata, bits);
                        context.Branch(merge);
                        context.AddLabel(merge);
                    }
                    else
                    {
                        context.SelectionMerge(merge, SelectionControlMask.MaskNone);
                        context.BranchConditional(inBounds, valid, merge);
                        context.AddLabel(valid);
                        context.Store(boundedPointer, value);
                        context.Branch(merge);
                        context.AddLabel(merge);
                    }

                    return OperationResult.Invalid;
                }

                SpvInstruction boundedZero = boundedType switch
                {
                    AggregateType.FP32 => context.Constant(boundedSpvType, 0f),
                    AggregateType.S32 => context.Constant(boundedSpvType, 0),
                    _ => context.Constant(boundedSpvType, 0u),
                };

                SpvInstruction direct = context.Select(boundedSpvType, inBounds, context.Load(boundedSpvType, boundedPointer), boundedZero);
                if (sparse.Metadata != null)
                {
                    SpvInstruction directBits = boundedType == AggregateType.U32 ? direct : context.Bitcast(context.TypeU32(), direct);
                    SpvInstruction loadedBits = context.FunctionCall(context.TypeU32(), GetSparseStorageLoad(context), inBounds, sparse.Index, sparse.Metadata, directBits);
                    direct = boundedType == AggregateType.U32 ? loadedBits : context.Bitcast(boundedSpvType, loadedBits);
                }
                return new OperationResult(boundedType, direct);
            }

            SpvInstruction pointer = GetStoragePointer(context, operation, out AggregateType varType);

            // nxnative: a load or store through a physical storage buffer pointer must state its alignment (a 32-bit word)
            bool physical = operation.StorageKind == StorageKind.GlobalMemory;

            if (isStore)
            {
                SpvInstruction store = context.Store(pointer, context.Get(varType, operation.GetSource(operation.SourcesCount - 1)), physical ? MemoryAccessMask.Aligned : (MemoryAccessMask)int.MaxValue);

                if (physical)
                {
                    store.AddOperand((SpvLiteralInteger)4);
                }

                return OperationResult.Invalid;
            }
            else
            {
                SpvInstruction result = context.Load(context.GetType(varType), pointer, physical ? MemoryAccessMask.Aligned : (MemoryAccessMask)int.MaxValue);

                if (physical)
                {
                    result.AddOperand((SpvLiteralInteger)4);
                }

                return new OperationResult(varType, result);
            }
        }

        // nxnative: a raw vector load (GlobalToStorage.TryGenerateRawStorageOp): low and high words of the host GPU address, the word count, the local memory for words 1 and up.
        // One load of a vector of 32-bit words through a physical storage buffer pointer (aligned as a word, as the scalar loads), word 0 returned, the others stored
        private static OperationResult GenerateRawVectorLoad(CodeGenContext context, AstOperation operation)
        {
            if (operation.GetSource(2) is not AstOperand { Type: OperandType.Constant } countOperand ||
                operation.GetSource(3) is not AstOperand { Type: OperandType.Constant } memoryOperand)
            {
                throw new InvalidOperationException($"The word count and local memory of a {operation.StorageKind} load must be constants.");
            }

            int count = countOperand.Value;
            SpvInstruction vectorType = context.TypeVector(context.TypeU32(), count);
            SpvInstruction u64 = context.TypeInt(64, 0);
            SpvInstruction addressWords = context.CompositeConstruct(
                context.TypeVector(context.TypeU32(), 2),
                context.Get(AggregateType.U32, operation.GetSource(0)),
                context.Get(AggregateType.U32, operation.GetSource(1)));
            SpvInstruction addr64 = context.Bitcast(u64, addressWords);
            if (operation.SourcesCount >= 5)
            {
                SpvInstruction off64 = context.UConvert(u64, context.Get(AggregateType.U32, operation.GetSource(4)));
                addr64 = context.IAdd(u64, addr64, off64);
            }
            SpvInstruction pointer = context.ConvertUToPtr(
                context.TypePointer(StorageClass.PhysicalStorageBuffer, vectorType),
                addr64);

            bool directVector = memoryOperand.Value < 0;
            SpvInstruction value = context.Load(vectorType, pointer, MemoryAccessMask.Aligned);
            value.AddOperand((SpvLiteralInteger)(directVector ? 16 : 4));

            if (directVector)
            {
                return new OperationResult(AggregateType.Vector4 | AggregateType.U32, value);
            }

            SpvInstruction wordPointerType = context.TypePointer(StorageClass.Private, context.TypeU32());

            for (int word = 1; word < count; word++)
            {
                SpvInstruction element = context.AccessChain(wordPointerType, context.LocalMemories[memoryOperand.Value], context.Constant(context.TypeS32(), word - 1));
                context.Store(element, context.CompositeExtract(context.TypeU32(), value, (SpvLiteralInteger)word));
            }

            return new OperationResult(AggregateType.U32, context.CompositeExtract(context.TypeU32(), value, (SpvLiteralInteger)0));
        }

        // nxnative: a read of a game uniform slot (TranslationFlags.MetalUniformBounds) gives 0 past the size the game bound, as Maxwell's constant buffers do. Metal has no
        // bounds of its own: the read reached the guest memory past the binding. Paper Mario: The Thousand-Year Door binds 16 bytes to a slot whose shader reads its light
        // count at byte 0x900 and loops over that many lights, and the GPU hung on what lay there (GitHub issue #1860).
        // A read at a fixed offset is an ordinary load: the host knows how far such reads of the slot go (BufferDescriptor.FixedSize) and gives a binding shorter than that
        // zeros up to there, once a binding instead of a comparison at every read (Donkey Kong Bananza's material shaders have 95 fixed reads in 100 and lost a fifth of the
        // GPU's time to the comparisons, GitHub issue #2066). Only a read at a computed offset is bounded here: its word index is compared with the slot's size in words, the
        // u32 the host puts in the size table (Constants.NxUniformSizesBank), and out of bounds it reads row 0 and gives 0, so it reaches no memory past the binding
        private static bool TryGenerateBoundedUniformLoad(CodeGenContext context, AstOperation operation, out OperationResult result)
        {
            result = OperationResult.Invalid;

            if (operation.GetSource(0) is not AstOperand { Type: OperandType.Constant } bindingIndex ||
                !context.Properties.BoundedConstantBuffers.TryGetValue(bindingIndex.Value, out int sizeIndex))
            {
                return false;
            }

            if (operation.SourcesCount != 4 || operation.GetSource(1) is not AstOperand { Type: OperandType.Constant } fieldIndex)
            {
                throw new InvalidOperationException($"A uniform slot read with {operation.SourcesCount} sources cannot be bounded (binding {bindingIndex.Value}).");
            }

            IAstNode vecNode = operation.GetSource(2);
            IAstNode elemNode = operation.GetSource(3);

            if (vecNode is AstOperand { Type: OperandType.Constant } fixedVec && elemNode is AstOperand { Type: OperandType.Constant } fixedElem)
            {
                // The host's zeros reach as far as the structured program saw fixed reads (ResourceManager.NoteUniformRead): a read it did not count would be unbounded
                if (fixedVec.Value * 4 + fixedElem.Value >= context.Properties.FixedUniformWords[sizeIndex])
                {
                    throw new InvalidOperationException($"A uniform slot read at fixed word {fixedVec.Value * 4 + fixedElem.Value} is past the slot's fixed extent of {context.Properties.FixedUniformWords[sizeIndex]} words (binding {bindingIndex.Value}).");
                }

                return false;
            }

            if (context.Properties.UniformSizesBinding < 0)
            {
                throw new InvalidOperationException($"A uniform slot read at a computed offset has no size table (binding {bindingIndex.Value}).");
            }

            StructureField field = context.Properties.ConstantBuffers[bindingIndex.Value].Type.Fields[fieldIndex.Value];
            AggregateType varType = field.Type & AggregateType.ElementTypeMask;
            SpvInstruction type = context.GetType(varType);
            SpvInstruction u32 = context.TypeU32();
            SpvInstruction s32 = context.TypeS32();

            SpvInstruction sizePointer = context.AccessChain(
                context.TypePointer(StorageClass.Uniform, u32),
                context.ConstantBuffers[context.Properties.UniformSizesBinding],
                context.Constant(s32, 0),
                context.Constant(s32, sizeIndex >> 2),
                context.Constant(s32, sizeIndex & 3));
            SpvInstruction size = context.Load(u32, sizePointer);
            SpvInstruction vec = context.Get(AggregateType.S32, vecNode);
            SpvInstruction elem = context.Get(AggregateType.S32, elemNode);
            SpvInstruction row = context.Bitcast(u32, vec);
            SpvInstruction inBounds;

            if (UniformElementInRow(elemNode))
            {
                // The host's size table is rounded to 256 bytes, so every
                // row is entirely in or out of bounds. The direct comparison
                // also prevents the word calculation from wrapping.
                SpvInstruction sizeRows = context.ShiftRightLogical(u32, size, context.Constant(u32, 4u));
                inBounds = context.ULessThan(context.TypeBool(), row, sizeRows);
            }
            else
            {
                SpvInstruction sizeWords = context.ShiftRightLogical(u32, size, context.Constant(u32, 2u));
                SpvInstruction word = context.BitwiseOr(u32, context.ShiftLeftLogical(u32, row, context.Constant(u32, 2u)), context.Bitcast(u32, elem));
                inBounds = context.ULessThan(context.TypeBool(), word, sizeWords);
            }

            SpvInstruction pointer = context.AccessChain(
                context.TypePointer(StorageClass.Uniform, type),
                context.ConstantBuffers[bindingIndex.Value],
                context.Get(AggregateType.S32, fieldIndex),
                context.Select(s32, inBounds, vec, context.Constant(s32, 0)),
                elem);
            SpvInstruction zero = varType switch
            {
                AggregateType.FP32 => context.Constant(type, 0f),
                AggregateType.U32 => context.Constant(type, 0u),
                AggregateType.S32 => context.Constant(type, 0),
                _ => throw new InvalidOperationException($"A uniform slot read of type {varType} cannot be bounded."),
            };

            result = new OperationResult(varType, context.Select(type, inBounds, context.Load(type, pointer), zero));
            return true;
        }

        private static bool UniformElementInRow(IAstNode elem)
        {
            if (elem is AstOperand { Type: OperandType.Constant } constant)
            {
                return (uint)constant.Value < 4;
            }

            if (elem is AstOperand { Type: OperandType.LocalVariable, AddressTaken: false } local &&
                local.Defs.Count == 1 && local.Defs.First() is AstAssignment assignment)
            {
                elem = assignment.Source;
            }

            return elem is AstOperation { Inst: Instruction.BitwiseAnd, SourcesCount: 2 } mask &&
                (mask.GetSource(0) is AstOperand { Type: OperandType.Constant, Value: >= 0 and <= 3 } ||
                 mask.GetSource(1) is AstOperand { Type: OperandType.Constant, Value: >= 0 and <= 3 });
        }

        private static SpvInstruction GetStoragePointer(CodeGenContext context, AstOperation operation, out AggregateType varType)
        {
            StorageKind storageKind = operation.StorageKind;

            StorageClass storageClass;
            SpvInstruction baseObj;
            int srcIndex = 0;
            IoVariable? perVertexBuiltIn = null;

            switch (storageKind)
            {
                case StorageKind.GlobalMemory:
                    // nxnative: an address traced to no storage buffer, already moved to the host's GPU address (GlobalToStorage.TryGenerateRawStorageOp):
                    // a physical storage buffer pointer to its 32-bit word, from the address's low and high words (plus optional byte offset and 4-byte word mask for coalesced loads)
                    SpvInstruction u64 = context.TypeInt(64, 0);
                    SpvInstruction addressWords = context.CompositeConstruct(
                        context.TypeVector(context.TypeU32(), 2),
                        context.Get(AggregateType.U32, operation.GetSource(0)),
                        context.Get(AggregateType.U32, operation.GetSource(1)));
                    SpvInstruction addr64 = context.Bitcast(u64, addressWords);
                    if (operation.Inst == Instruction.Load && operation.SourcesCount >= 3)
                    {
                        SpvInstruction off64 = context.UConvert(u64, context.Get(AggregateType.U32, operation.GetSource(2)));
                        addr64 = context.IAdd(u64, addr64, off64);
                        if (operation.SourcesCount >= 4 && operation.GetSource(3) is AstOperand { Type: OperandType.Constant, Value: not 0 })
                        {
                            addr64 = context.BitwiseAnd(u64, addr64, context.Constant(u64, ~3UL));
                        }
                    }

                    varType = AggregateType.U32;

                    return context.ConvertUToPtr(
                        context.TypePointer(StorageClass.PhysicalStorageBuffer, context.TypeU32()),
                        addr64);

                case StorageKind.ConstantBuffer:
                case StorageKind.StorageBuffer:
                    if (operation.GetSource(srcIndex++) is not AstOperand bindingIndex || bindingIndex.Type != OperandType.Constant)
                    {
                        throw new InvalidOperationException($"First input of {operation.Inst} with {storageKind} storage must be a constant operand.");
                    }

                    if (operation.GetSource(srcIndex) is not AstOperand fieldIndex || fieldIndex.Type != OperandType.Constant)
                    {
                        throw new InvalidOperationException($"Second input of {operation.Inst} with {storageKind} storage must be a constant operand.");
                    }

                    BufferDefinition buffer = storageKind == StorageKind.ConstantBuffer
                        ? context.Properties.ConstantBuffers[bindingIndex.Value]
                        : context.Properties.StorageBuffers[bindingIndex.Value];
                    StructureField field = buffer.Type.Fields[fieldIndex.Value];

                    storageClass = StorageClass.Uniform;
                    varType = field.Type & AggregateType.ElementTypeMask;
                    baseObj = storageKind == StorageKind.ConstantBuffer
                        ? context.ConstantBuffers[bindingIndex.Value]
                        : context.StorageBuffers[bindingIndex.Value];
                    break;

                case StorageKind.LocalMemory:
                case StorageKind.SharedMemory:
                    if (operation.GetSource(srcIndex++) is not AstOperand { Type: OperandType.Constant } bindingId)
                    {
                        throw new InvalidOperationException($"First input of {operation.Inst} with {storageKind} storage must be a constant operand.");
                    }

                    if (storageKind == StorageKind.LocalMemory)
                    {
                        storageClass = StorageClass.Private;
                        varType = context.Properties.LocalMemories[bindingId.Value].Type & AggregateType.ElementTypeMask;
                        baseObj = context.LocalMemories[bindingId.Value];
                    }
                    else
                    {
                        storageClass = StorageClass.Workgroup;
                        varType = context.Properties.SharedMemories[bindingId.Value].Type & AggregateType.ElementTypeMask;
                        baseObj = context.SharedMemories[bindingId.Value];
                    }

                    break;

                case StorageKind.Input:
                case StorageKind.InputPerPatch:
                case StorageKind.Output:
                case StorageKind.OutputPerPatch:
                    if (operation.GetSource(srcIndex++) is not AstOperand varId || varId.Type != OperandType.Constant)
                    {
                        throw new InvalidOperationException($"First input of {operation.Inst} with {storageKind} storage must be a constant operand.");
                    }

                    IoVariable ioVariable = (IoVariable)varId.Value;
                    bool isOutput = storageKind.IsOutput();
                    bool isPerPatch = storageKind.IsPerPatch();
                    int location = 0;
                    int component = 0;

                    if (context.Definitions.HasPerLocationInputOrOutput(ioVariable, isOutput))
                    {
                        if (operation.GetSource(srcIndex++) is not AstOperand vecIndex || vecIndex.Type != OperandType.Constant)
                        {
                            throw new InvalidOperationException($"Second input of {operation.Inst} with {storageKind} storage must be a constant operand.");
                        }

                        location = vecIndex.Value;

                        if (operation.SourcesCount > srcIndex &&
                            operation.GetSource(srcIndex) is AstOperand elemIndex &&
                            elemIndex.Type == OperandType.Constant &&
                            context.Definitions.HasPerLocationInputOrOutputComponent(ioVariable, location, elemIndex.Value, isOutput))
                        {
                            component = elemIndex.Value;
                            srcIndex++;
                        }
                    }

                    if (ioVariable == IoVariable.UserDefined)
                    {
                        varType = context.Definitions.GetUserDefinedType(location, isOutput);
                    }
                    else if (ioVariable == IoVariable.UserDefinedPerVertex)
                    {
                        varType = AggregateType.Vector4 | AggregateType.FP32;   // nxnative: LDTRAM's inputs (Declarations.DeclareInputOrOutput)
                    }
                    else if (ioVariable == IoVariable.FragmentOutputColor)
                    {
                        varType = context.Definitions.GetFragmentOutputColorType(location);
                    }
                    else
                    {
                        (_, varType) = IoMap.GetSpirvBuiltIn(ioVariable);

                        if (IoMap.IsPerVertexBuiltIn(ioVariable))
                        {
                            perVertexBuiltIn = ioVariable;
                            ioVariable = IoVariable.Position;
                        }
                    }

                    varType &= AggregateType.ElementTypeMask;

                    storageClass = isOutput ? StorageClass.Output : StorageClass.Input;

                    IoDefinition ioDefinition = new(storageKind, ioVariable, location, component);
                    Dictionary<IoDefinition, SpvInstruction> dict = isPerPatch
                        ? (isOutput ? context.OutputsPerPatch : context.InputsPerPatch)
                        : (isOutput ? context.Outputs : context.Inputs);

                    baseObj = dict[ioDefinition];
                    break;

                default:
                    throw new InvalidOperationException($"Invalid storage kind {storageKind}.");
            }

            bool isStoreOrAtomic = operation.Inst == Instruction.Store || operation.Inst.IsAtomic();
            int inputsCount = (isStoreOrAtomic ? operation.SourcesCount - 1 : operation.SourcesCount) - srcIndex;

            if (perVertexBuiltIn.HasValue)
            {
                int fieldIndex = IoMap.GetPerVertexStructFieldIndex(perVertexBuiltIn.Value);

                SpvInstruction[] indexes = new SpvInstruction[inputsCount + 1];
                int index = 0;

                if (IoMap.IsPerVertexArrayBuiltIn(storageKind, context.Definitions.Stage))
                {
                    indexes[index++] = context.Get(AggregateType.S32, operation.GetSource(srcIndex++));
                    indexes[index++] = context.Constant(context.TypeS32(), fieldIndex);
                }
                else
                {
                    indexes[index++] = context.Constant(context.TypeS32(), fieldIndex);
                }

                for (; index < inputsCount + 1; srcIndex++, index++)
                {
                    indexes[index] = context.Get(AggregateType.S32, operation.GetSource(srcIndex));
                }

                return context.AccessChain(context.TypePointer(storageClass, context.GetType(varType)), baseObj, indexes);
            }

            if (operation.Inst == Instruction.AtomicCompareAndSwap)
            {
                inputsCount--;
            }

            SpvInstruction e0, e1, e2;
            SpvInstruction pointer;

            switch (inputsCount)
            {
                case 0:
                    pointer = baseObj;
                    break;
                case 1:
                    e0 = context.Get(AggregateType.S32, operation.GetSource(srcIndex++));
                    pointer = context.AccessChain(context.TypePointer(storageClass, context.GetType(varType)), baseObj, e0);
                    break;
                case 2:
                    e0 = context.Get(AggregateType.S32, operation.GetSource(srcIndex++));
                    e1 = context.Get(AggregateType.S32, operation.GetSource(srcIndex++));
                    pointer = context.AccessChain(context.TypePointer(storageClass, context.GetType(varType)), baseObj, e0, e1);
                    break;
                case 3:
                    e0 = context.Get(AggregateType.S32, operation.GetSource(srcIndex++));
                    e1 = context.Get(AggregateType.S32, operation.GetSource(srcIndex++));
                    e2 = context.Get(AggregateType.S32, operation.GetSource(srcIndex++));
                    pointer = context.AccessChain(context.TypePointer(storageClass, context.GetType(varType)), baseObj, e0, e1, e2);
                    break;
                default:
                    SpvInstruction[] indexes = new SpvInstruction[inputsCount];
                    int index = 0;

                    for (; index < inputsCount; srcIndex++, index++)
                    {
                        indexes[index] = context.Get(AggregateType.S32, operation.GetSource(srcIndex));
                    }

                    pointer = context.AccessChain(context.TypePointer(storageClass, context.GetType(varType)), baseObj, indexes);
                    break;
            }

            return pointer;
        }

        private static SpvInstruction GetScalarInput(CodeGenContext context, IoVariable ioVariable)
        {
            (_, AggregateType varType) = IoMap.GetSpirvBuiltIn(ioVariable);
            varType &= AggregateType.ElementTypeMask;

            IoDefinition ioDefinition = new(StorageKind.Input, ioVariable);

            return context.Load(context.GetType(varType), context.Inputs[ioDefinition]);
        }

        private static SpvInstruction GetSwizzledResult(CodeGenContext context, SpvInstruction vector, AggregateType swizzledResultType, int mask)
        {
            if ((swizzledResultType & AggregateType.ElementCountMask) != 0)
            {
                SpvLiteralInteger[] components = new SpvLiteralInteger[BitOperations.PopCount((uint)mask)];

                int componentIndex = 0;

                for (int i = 0; i < 4; i++)
                {
                    if ((mask & (1 << i)) != 0)
                    {
                        components[componentIndex++] = i;
                    }
                }

                return context.VectorShuffle(context.GetType(swizzledResultType), vector, vector, components);
            }
            else
            {
                int componentIndex = (int)BitOperations.TrailingZeroCount(mask);

                return context.CompositeExtract(context.GetType(swizzledResultType), vector, (SpvLiteralInteger)componentIndex);
            }
        }

        private static SpvInstruction GenerateSampledImageLoad(CodeGenContext context, AstTextureOperation texOp, SamplerDeclaration declaration, ref int srcIndex)
        {
            SpvInstruction image = declaration.Image;
            bool imageIndexed = declaration.IsIndexed;

            if (imageIndexed)
            {
                SpvInstruction textureIndex = context.Get(AggregateType.S32, texOp.GetSource(srcIndex++));

                image = context.AccessChain(declaration.SampledImagePointerType, image, textureIndex);
                MarkNonUniform(context, image);
            }

            if (texOp.IsSeparate)
            {
                image = context.Load(declaration.ImageType, image);
                if (imageIndexed)
                {
                    MarkNonUniform(context, image);
                }

                SamplerDeclaration samplerDeclaration = context.Samplers[texOp.GetSamplerSetAndBinding()];

                SpvInstruction sampler = samplerDeclaration.Image;
                bool samplerIndexed = samplerDeclaration.IsIndexed;

                if (samplerIndexed)
                {
                    SpvInstruction samplerIndex = context.Get(AggregateType.S32, texOp.GetSource(srcIndex++));

                    sampler = context.AccessChain(samplerDeclaration.SampledImagePointerType, sampler, samplerIndex);
                    MarkNonUniform(context, sampler);
                }

                sampler = context.Load(samplerDeclaration.ImageType, sampler);
                if (samplerIndexed)
                {
                    MarkNonUniform(context, sampler);
                }

                image = context.SampledImage(declaration.SampledImageType, image, sampler);
                if (imageIndexed || samplerIndexed)
                {
                    MarkNonUniform(context, image);
                }
            }
            else
            {
                image = context.Load(declaration.SampledImageType, image);
                if (imageIndexed)
                {
                    MarkNonUniform(context, image);
                }
            }

            return image;
        }

        private static OperationResult GenerateUnary(
            CodeGenContext context,
            AstOperation operation,
            Func<SpvInstruction, SpvInstruction, SpvInstruction> emitF,
            Func<SpvInstruction, SpvInstruction, SpvInstruction> emitI)
        {
            IAstNode source = operation.GetSource(0);

            if (operation.Inst.HasFlag(Instruction.FP64))
            {
                return new OperationResult(AggregateType.FP64, emitF(context.TypeFP64(), context.GetFP64(source)));
            }
            else if (operation.Inst.HasFlag(Instruction.FP32))
            {
                return new OperationResult(AggregateType.FP32, emitF(context.TypeFP32(), context.GetFP32(source)));
            }
            else
            {
                return new OperationResult(AggregateType.S32, emitI(context.TypeS32(), context.GetS32(source)));
            }
        }

        private static OperationResult GenerateUnaryBool(
            CodeGenContext context,
            AstOperation operation,
            Func<SpvInstruction, SpvInstruction, SpvInstruction> emitB)
        {
            IAstNode source = operation.GetSource(0);
            return new OperationResult(AggregateType.Bool, emitB(context.TypeBool(), context.Get(AggregateType.Bool, source)));
        }

        private static OperationResult GenerateUnaryFP32(
           CodeGenContext context,
           AstOperation operation,
           Func<SpvInstruction, SpvInstruction, SpvInstruction> emit)
        {
            IAstNode source = operation.GetSource(0);
            return new OperationResult(AggregateType.FP32, emit(context.TypeFP32(), context.GetFP32(source)));
        }

        private static OperationResult GenerateUnaryS32(
            CodeGenContext context,
            AstOperation operation,
            Func<SpvInstruction, SpvInstruction, SpvInstruction> emitS)
        {
            IAstNode source = operation.GetSource(0);
            return new OperationResult(AggregateType.S32, emitS(context.TypeS32(), context.GetS32(source)));
        }

        private static OperationResult GenerateBinary(
            CodeGenContext context,
            AstOperation operation,
            Func<SpvInstruction, SpvInstruction, SpvInstruction, SpvInstruction> emitF,
            Func<SpvInstruction, SpvInstruction, SpvInstruction, SpvInstruction> emitI)
        {
            IAstNode src1 = operation.GetSource(0);
            IAstNode src2 = operation.GetSource(1);

            if (operation.Inst.HasFlag(Instruction.FP64))
            {
                SpvInstruction result = emitF(context.TypeFP64(), context.GetFP64(src1), context.GetFP64(src2));

                if (!context.HostCapabilities.ReducedPrecision || operation.ForcePrecise)
                {
                    context.Decorate(result, Decoration.NoContraction);
                }

                return new OperationResult(AggregateType.FP64, result);
            }
            else if (operation.Inst.HasFlag(Instruction.FP32))
            {
                SpvInstruction result = emitF(context.TypeFP32(), context.GetFP32(src1), context.GetFP32(src2));

                if (!context.HostCapabilities.ReducedPrecision || operation.ForcePrecise)
                {
                    context.Decorate(result, Decoration.NoContraction);
                }

                return new OperationResult(AggregateType.FP32, result);
            }
            else
            {
                return new OperationResult(AggregateType.S32, emitI(context.TypeS32(), context.GetS32(src1), context.GetS32(src2)));
            }
        }

        private static OperationResult GenerateBinaryBool(
            CodeGenContext context,
            AstOperation operation,
            Func<SpvInstruction, SpvInstruction, SpvInstruction, SpvInstruction> emitB)
        {
            IAstNode src1 = operation.GetSource(0);
            IAstNode src2 = operation.GetSource(1);

            return new OperationResult(AggregateType.Bool, emitB(context.TypeBool(), context.Get(AggregateType.Bool, src1), context.Get(AggregateType.Bool, src2)));
        }

        private static OperationResult GenerateBinaryS32(
            CodeGenContext context,
            AstOperation operation,
            Func<SpvInstruction, SpvInstruction, SpvInstruction, SpvInstruction> emitS)
        {
            IAstNode src1 = operation.GetSource(0);
            IAstNode src2 = operation.GetSource(1);

            return new OperationResult(AggregateType.S32, emitS(context.TypeS32(), context.GetS32(src1), context.GetS32(src2)));
        }

        private static OperationResult GenerateBinaryU32(
            CodeGenContext context,
            AstOperation operation,
            Func<SpvInstruction, SpvInstruction, SpvInstruction, SpvInstruction> emitU)
        {
            IAstNode src1 = operation.GetSource(0);
            IAstNode src2 = operation.GetSource(1);

            return new OperationResult(AggregateType.U32, emitU(context.TypeU32(), context.GetU32(src1), context.GetU32(src2)));
        }

        private static OperationResult GenerateTernary(
            CodeGenContext context,
            AstOperation operation,
            Func<SpvInstruction, SpvInstruction, SpvInstruction, SpvInstruction, SpvInstruction> emitF,
            Func<SpvInstruction, SpvInstruction, SpvInstruction, SpvInstruction, SpvInstruction> emitI)
        {
            IAstNode src1 = operation.GetSource(0);
            IAstNode src2 = operation.GetSource(1);
            IAstNode src3 = operation.GetSource(2);

            if (operation.Inst.HasFlag(Instruction.FP64))
            {
                SpvInstruction result = emitF(context.TypeFP64(), context.GetFP64(src1), context.GetFP64(src2), context.GetFP64(src3));

                if (!context.HostCapabilities.ReducedPrecision || operation.ForcePrecise)
                {
                    context.Decorate(result, Decoration.NoContraction);
                }

                return new OperationResult(AggregateType.FP64, result);
            }
            else if (operation.Inst.HasFlag(Instruction.FP32))
            {
                SpvInstruction result = emitF(context.TypeFP32(), context.GetFP32(src1), context.GetFP32(src2), context.GetFP32(src3));

                if (!context.HostCapabilities.ReducedPrecision || operation.ForcePrecise)
                {
                    context.Decorate(result, Decoration.NoContraction);
                }

                return new OperationResult(AggregateType.FP32, result);
            }
            else
            {
                return new OperationResult(AggregateType.S32, emitI(context.TypeS32(), context.GetS32(src1), context.GetS32(src2), context.GetS32(src3)));
            }
        }

        private static OperationResult GenerateTernaryU32(
            CodeGenContext context,
            AstOperation operation,
            Func<SpvInstruction, SpvInstruction, SpvInstruction, SpvInstruction, SpvInstruction> emitU)
        {
            IAstNode src1 = operation.GetSource(0);
            IAstNode src2 = operation.GetSource(1);
            IAstNode src3 = operation.GetSource(2);

            return new OperationResult(AggregateType.U32, emitU(
                context.TypeU32(),
                context.GetU32(src1),
                context.GetU32(src2),
                context.GetU32(src3)));
        }

        private static OperationResult GenerateBitfieldExtractS32(
            CodeGenContext context,
            AstOperation operation,
            Func<SpvInstruction, SpvInstruction, SpvInstruction, SpvInstruction, SpvInstruction> emitS)
        {
            IAstNode src1 = operation.GetSource(0);
            IAstNode src2 = operation.GetSource(1);
            IAstNode src3 = operation.GetSource(2);

            return new OperationResult(AggregateType.S32, emitS(
                context.TypeS32(),
                context.GetS32(src1),
                context.GetU32(src2),
                context.GetU32(src3)));
        }

        private static OperationResult GenerateBitfieldInsert(
            CodeGenContext context,
            AstOperation operation,
            Func<SpvInstruction, SpvInstruction, SpvInstruction, SpvInstruction, SpvInstruction, SpvInstruction> emitS)
        {
            IAstNode src1 = operation.GetSource(0);
            IAstNode src2 = operation.GetSource(1);
            IAstNode src3 = operation.GetSource(2);
            IAstNode src4 = operation.GetSource(3);

            return new OperationResult(AggregateType.U32, emitS(
                context.TypeU32(),
                context.GetU32(src1),
                context.GetU32(src2),
                context.GetU32(src3),
                context.GetU32(src4)));
        }
    }
}
