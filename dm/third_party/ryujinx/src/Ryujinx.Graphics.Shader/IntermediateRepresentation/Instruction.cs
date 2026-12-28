using System;

namespace Ryujinx.Graphics.Shader.IntermediateRepresentation
{
    [Flags]
    enum Instruction
    {
        Absolute = 1,
        Add,
        AtomicAdd,
        AtomicAnd,
        AtomicCompareAndSwap,
        AtomicMinS32,
        AtomicMinU32,
        AtomicMaxS32,
        AtomicMaxU32,
        AtomicOr,
        AtomicSwap,
        AtomicXor,
        Ballot,
        Barrier,
        BitCount,
        BitfieldExtractS32,
        BitfieldExtractU32,
        BitfieldInsert,
        BitfieldReverse,
        BitwiseAnd,
        BitwiseExclusiveOr,
        BitwiseNot,
        BitwiseOr,
        Branch,
        BranchIfFalse,
        BranchIfTrue,
        Call,
        Ceiling,
        Clamp,
        ClampU32,
        Comment,
        CompareEqual,
        CompareGreater,
        CompareGreaterOrEqual,
        CompareGreaterOrEqualU32,
        CompareGreaterU32,
        CompareLess,
        CompareLessOrEqual,
        CompareLessOrEqualU32,
        CompareLessU32,
        CompareNotEqual,
        ConditionalSelect,
        ConvertFP32ToFP64,
        ConvertFP64ToFP32,
        ConvertFP32ToS32,
        ConvertFP32ToU32,
        ConvertFP64ToS32,
        ConvertFP64ToU32,
        ConvertS32ToFP32,
        ConvertS32ToFP64,
        ConvertU32ToFP32,
        ConvertU32ToFP64,
        Copy,
        Cosine,
        Ddx,
        Ddy,
        Discard,
        Divide,
        EmitVertex,
        EndPrimitive,
        ExponentB2,
        FSIBegin,
        FSIEnd,
        FindLSB,
        FindMSBS32,
        FindMSBU32,
        Floor,
        FusedMultiplyAdd,
        HalfFusedMultiplyAdd,
        Half2Add,
        Half2Mul,
        Half2Fma,
        Half2MinMax,
        GroupMemoryBarrier,
        ImageLoad,
        ImageStore,
        ImageAtomic,
        IsNan,
        Load,
        Lod,
        LogarithmB2,
        LogicalAnd,
        LogicalExclusiveOr,
        LogicalNot,
        LogicalOr,
        LoopBreak,
        LoopContinue,
        MarkLabel,
        Maximum,
        MaximumU32,
        MemoryBarrier,
        Minimum,
        MinimumU32,
        Modulo,
        Multiply,
        MultiplyHighS32,
        MultiplyHighU32,
        Negate,
        PackDouble2x32,
        PackHalf2x16,
        ReciprocalSquareRoot,
        Return,
        Round,
        ShiftLeft,
        ShiftRightS32,
        ShiftRightU32,
        Shuffle,
        ShuffleDown,
        ShuffleUp,
        ShuffleXor,
        Sine,
        SquareRoot,
        Store,
        Subtract,
        SwizzleAdd,
        TextureSample,
        TextureQuerySamples,
        TextureQuerySize,
        Truncate,
        UnpackDouble2x32,
        UnpackHalf2x16,
        VectorExtract,
        VoteAll,
        VoteAllEqual,
        VoteAny,
        // nxnative: Ampere HMMA.16816 with an f16 accumulator, lowered to a call by TensorPass, and a barrier for the lanes of one subgroup
        MatrixMultiplyAdd,
        SubgroupBarrier,
        // nxnative: Ampere LDSM in a compute shader (InstEmitAmpereTensor.ALdsm), lowered to its per-lane emulation by TensorPass once the HMMAs it feeds are known
        MatrixLoad,
        // nxnative: Ampere MOVM.16.MT88 in a compute shader (InstEmitAmpereTensor.AMovm), lowered to its per-lane emulation by TensorPass once the HMMAs whose B it is are known
        MatrixMove,
        // nxnative: opaque-triangle traversal for a software continuation
        // scheduler. Writes a typed private hit context; never reads BVH bytes.
        RayQueryTrace,
        Sam,
        Ram,
        // nxnative: Ampere MUFU.TANH (InstEmitAmpereAlu.AMufu)
        HyperbolicTangent,
        // nxnative: SHFL with a constant lane inside a quad segment (ShufflePass), as SPIR-V quad ops. QuadBroadcast(value, lane 0-3);
        // QuadSwap(value, direction 0 horizontal = xor 1, 1 vertical = xor 2, 2 diagonal = xor 3). Appended so earlier values keep their numbers.
        QuadBroadcast,
        QuadSwap,
        // nxnative: Ampere TTU inline RayQuery step (InstEmitAmpereTtu): reads/writes private ttu_state memory and advances SPIR-V RayQueryKHR.
        TtuStep,
        // nxnative: fine-grained RayQuery ops for RT pipelines with any-hit and multi-SBT traversal.
        RayQueryInit,
        RayQueryProceed,
        RayQueryReadHit,
        RayQueryConfirm,
        RayQueryTerminate,

        Count,

        FP32 = 1 << 16,
        FP64 = 1 << 17,

        Mask = 0xffff,
    }

    static class InstructionExtensions
    {
        public static bool IsAtomic(this Instruction inst)
        {
            switch (inst & Instruction.Mask)
            {
                case Instruction.AtomicAdd:
                case Instruction.AtomicAnd:
                case Instruction.AtomicCompareAndSwap:
                case Instruction.AtomicMaxS32:
                case Instruction.AtomicMaxU32:
                case Instruction.AtomicMinS32:
                case Instruction.AtomicMinU32:
                case Instruction.AtomicOr:
                case Instruction.AtomicSwap:
                case Instruction.AtomicXor:
                    return true;
            }

            return false;
        }

        public static bool IsComparison(this Instruction inst)
        {
            switch (inst & Instruction.Mask)
            {
                case Instruction.CompareEqual:
                case Instruction.CompareGreater:
                case Instruction.CompareGreaterOrEqual:
                case Instruction.CompareGreaterOrEqualU32:
                case Instruction.CompareGreaterU32:
                case Instruction.CompareLess:
                case Instruction.CompareLessOrEqual:
                case Instruction.CompareLessOrEqualU32:
                case Instruction.CompareLessU32:
                case Instruction.CompareNotEqual:
                    return true;
            }

            return false;
        }

        public static bool IsTextureQuery(this Instruction inst)
        {
            inst &= Instruction.Mask;
            return inst is Instruction.Lod or Instruction.TextureQuerySamples or Instruction.TextureQuerySize;
        }

        public static bool IsImage(this Instruction inst)
        {
            inst &= Instruction.Mask;
            return inst is Instruction.ImageAtomic or Instruction.ImageLoad or Instruction.ImageStore;
        }

        public static bool IsImageStore(this Instruction inst)
        {
            inst &= Instruction.Mask;
            return inst is Instruction.ImageAtomic or Instruction.ImageStore;
        }
    }
}
