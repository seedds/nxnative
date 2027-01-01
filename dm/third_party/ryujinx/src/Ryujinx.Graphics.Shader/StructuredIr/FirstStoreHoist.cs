using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using Ryujinx.Graphics.Shader.Translation;
using System;
using System.Collections.Generic;

using static Ryujinx.Graphics.Shader.StructuredIr.AstHelper;

namespace Ryujinx.Graphics.Shader.StructuredIr
{
    // nxnative: A store only a compute dispatch's very first invocation makes in the shader preamble (e.g. `if (-local.x == workgroup.x << log2(local_x)) buffer[k] = value`).
    // On Switch the first workgroup starts ahead of the rest; Apple GPUs start workgroups in arbitrary order, so workgroups that append before the reset lose their entries
    // (Splatoon Raiders' Hoian_Proc 029d9c3ec1fcb39f, Mario Kart World's scenery lists 2ce9071c2f22d74f, 5fea9b7ddb30e8a8 and 0823b08c2027a38d).
    // Recognising and removing these stores on StructuredIr before SPIR-V emission avoids coupling to MetalStorageBounds, sparse fallback helpers, or SPIRV-Cross temporaries:
    // the host performs the recorded stores in order before the dispatch (nvn_mtl.m storage_initial_store, up to MaxFirstStores words on compute c[0] SSBOs).
    static class FirstStoreHoist
    {
        private const int MaxFirstStores = 4;   // matches nvn_refl.h first[4]
        private const int MaxDepth = 32;

        private const int CtaX = 1 << 0;
        private const int CtaY = 1 << 1;
        private const int CtaZ = 1 << 2;
        private const int TidX = 1 << 3;
        private const int TidY = 1 << 4;
        private const int TidZ = 1 << 5;

        private readonly struct Cb1Reader
        {
            public readonly int Binding;
            public readonly IGpuAccessor GpuAccessor;

            public Cb1Reader(BufferDescriptor[] cBuffers, IGpuAccessor gpuAccessor)
            {
                Binding = -1;
                GpuAccessor = gpuAccessor;

                if (gpuAccessor != null && gpuAccessor.QueryConstantBuffer1Size() > 0 && cBuffers != null)
                {
                    foreach (BufferDescriptor b in cBuffers)
                    {
                        if (b.Slot == 1)
                        {
                            Binding = b.Binding;
                            break;
                        }
                    }
                }
            }

            public bool IsAvailable => Binding >= 0 && GpuAccessor != null;
        }

        public static ShaderFirstStore[] Extract(
            StructuredProgramInfo sInfo,
            ShaderDefinitions definitions,
            BufferDescriptor[] cBuffers,
            BufferDescriptor[] sBuffers,
            IGpuAccessor gpuAccessor)
        {
            if (definitions.Stage != ShaderStage.Compute || sInfo.Functions.Count == 0)
            {
                return Array.Empty<ShaderFirstStore>();
            }

            int lx = definitions.ComputeLocalSizeX;
            int ly = definitions.ComputeLocalSizeY;
            int lz = definitions.ComputeLocalSizeZ;

            if (lx < 1 || ly < 1 || lz < 1)
            {
                return Array.Empty<ShaderFirstStore>();
            }

            int required;
            if (ly == 1 && lz == 1)
            {
                if (lx <= 1)
                {
                    return Array.Empty<ShaderFirstStore>();
                }
                required = CtaX | TidX;
            }
            else if (lz == 1)
            {
                required = CtaX | (lx > 1 ? TidX : 0) | CtaY | TidY | CtaZ;
            }
            else
            {
                required = CtaX | (lx > 1 ? TidX : 0) | CtaY | (ly > 1 ? TidY : 0) | CtaZ | TidZ;
            }

            Dictionary<int, int> bindingToReg = new();
            foreach (BufferDescriptor b in sBuffers)
            {
                if (b.SbCbSlot != 0)
                {
                    continue;
                }

                int byteOff = b.SbCbOffset * 4;
                int rel = byteOff - Constants.NxComputeStorageBase;
                if (rel >= 0 &&
                    rel < Constants.NxComputeStorageStride * Constants.NxComputeStorageSlots &&
                    rel % Constants.NxComputeStorageStride == 0)
                {
                    bindingToReg[b.Binding] = rel / Constants.NxComputeStorageStride;
                }
            }

            if (bindingToReg.Count == 0)
            {
                return Array.Empty<ShaderFirstStore>();
            }

            int[] localSizes = [lx, ly, lz];
            Cb1Reader cb1 = new(cBuffers, gpuAccessor);
            AstBlock mainBlock = sInfo.Functions[0].MainBlock;

            Dictionary<AstOperand, IAstNode> singleDef = new();
            Dictionary<AstOperand, int> firstValues = new();
            List<ShaderFirstStore> stores = new();
            List<AstBlock> blocksToRemove = new();

            IAstNode stopNode = null;
            IAstNode cur = mainBlock.First;
            while (cur != null)
            {
                if (cur is AstComment)
                {
                    cur = Next(cur);
                    continue;
                }

                if (cur is AstAssignment asg)
                {
                    if (asg.Destination is not AstOperand dest ||
                        dest.Type != OperandType.LocalVariable ||
                        dest.AddressTaken ||
                        !IsPreamblePure(asg.Source, 0))
                    {
                        stopNode = cur;
                        break;
                    }

                    if (dest.Defs.Count == 1)
                    {
                        singleDef[dest] = asg.Source;
                    }

                    if (TryEvalUnderFirst(asg.Source, singleDef, firstValues, localSizes, required, cb1, 0, out int val))
                    {
                        firstValues[dest] = val;
                    }
                    else
                    {
                        firstValues.Remove(dest);
                    }

                    cur = Next(cur);
                    continue;
                }

                if (cur is AstBlock blk && blk.Type == AstBlockType.If)
                {
                    bool isFirst = IsFirstCond(blk.Condition, false, singleDef, localSizes, required, cb1);
                    bool isNotFirst = !isFirst && IsFirstCond(blk.Condition, true, singleDef, localSizes, required, cb1);
                    AstBlock nextBlk = Next(blk) as AstBlock;
                    bool hasElse = nextBlk != null && nextBlk.Type == AstBlockType.Else;
                    bool hasElseIf = nextBlk != null && nextBlk.Type == AstBlockType.ElseIf;

                    if (isFirst)
                    {
                        if (hasElseIf)
                        {
                            return Array.Empty<ShaderFirstStore>();
                        }

                        if (hasElse)
                        {
                            if (!IsPureLocalAssignBlock(blk) || !IsPureLocalAssignBlock(nextBlk))
                            {
                                return Array.Empty<ShaderFirstStore>();
                            }

                            ApplyLocalAssignBlock(blk, singleDef, firstValues, localSizes, required, cb1);
                            cur = Next(nextBlk);
                            continue;
                        }

                        if (blk.Count > 0 && IsPureLocalAssignBlock(blk))
                        {
                            ApplyLocalAssignBlock(blk, singleDef, firstValues, localSizes, required, cb1);
                            cur = Next(blk);
                            continue;
                        }

                        if (TryExtractStoreBlock(blk, bindingToReg, singleDef, firstValues, localSizes, required, cb1, out List<ShaderFirstStore> bstores))
                        {
                            stores.AddRange(bstores);
                            blocksToRemove.Add(blk);
                            cur = Next(blk);
                            continue;
                        }

                        return Array.Empty<ShaderFirstStore>();
                    }

                    if (isNotFirst)
                    {
                        if (hasElseIf)
                        {
                            stopNode = cur;
                            break;
                        }

                        if (hasElse && IsPureLocalAssignBlock(blk) && IsPureLocalAssignBlock(nextBlk))
                        {
                            ApplyLocalAssignBlock(nextBlk, singleDef, firstValues, localSizes, required, cb1);
                            cur = Next(nextBlk);
                            continue;
                        }

                        if (!hasElse && IsPureLocalAssignBlock(blk))
                        {
                            cur = Next(blk);
                            continue;
                        }
                    }
                }

                stopNode = cur;
                break;
            }

            if (stores.Count == 0 || stores.Count > MaxFirstStores)
            {
                return Array.Empty<ShaderFirstStore>();
            }

            if (stopNode != null)
            {
                Dictionary<AstOperand, IAstNode> allSingleDef = new(singleDef);
                CollectSingleDefs(stopNode, allSingleDef);
                if (HasLaterFirstGuard(stopNode, allSingleDef, localSizes, required, cb1))
                {
                    return Array.Empty<ShaderFirstStore>();
                }
            }

            foreach (AstBlock blk in blocksToRemove)
            {
                DetachUses(blk);
                mainBlock.Remove(blk);
            }

            return stores.ToArray();
        }

        private static bool IsPureLocalAssignBlock(AstBlock block)
        {
            foreach (IAstNode node in block)
            {
                if (node is AstComment)
                {
                    continue;
                }

                if (node is not AstAssignment asg ||
                    asg.Destination is not AstOperand dest ||
                    dest.Type != OperandType.LocalVariable ||
                    dest.AddressTaken ||
                    !IsPreamblePure(asg.Source, 0))
                {
                    return false;
                }
            }

            return true;
        }

        private static void ApplyLocalAssignBlock(
            AstBlock block,
            Dictionary<AstOperand, IAstNode> singleDef,
            Dictionary<AstOperand, int> firstValues,
            int[] localSizes,
            int required,
            Cb1Reader cb1)
        {
            foreach (IAstNode node in block)
            {
                if (node is AstAssignment asg && asg.Destination is AstOperand dest)
                {
                    if (TryEvalUnderFirst(asg.Source, singleDef, firstValues, localSizes, required, cb1, 0, out int val))
                    {
                        firstValues[dest] = val;
                    }
                    else
                    {
                        firstValues.Remove(dest);
                    }
                }
            }
        }

        private static void CollectBlockNodes(IAstNode node, HashSet<IAstNode> nodes)
        {
            if (node == null || !nodes.Add(node))
            {
                return;
            }

            if (node is AstAssignment asg)
            {
                CollectBlockNodes(asg.Source, nodes);
            }
            else if (node is AstOperation op)
            {
                for (int i = 0; i < op.SourcesCount; i++)
                {
                    CollectBlockNodes(op.GetSource(i), nodes);
                }
            }
        }

        private static bool TryExtractStoreBlock(
            AstBlock block,
            Dictionary<int, int> bindingToReg,
            Dictionary<AstOperand, IAstNode> singleDef,
            Dictionary<AstOperand, int> firstValues,
            int[] localSizes,
            int required,
            Cb1Reader cb1,
            out List<ShaderFirstStore> stores)
        {
            stores = new List<ShaderFirstStore>();
            Dictionary<AstOperand, IAstNode> localDefs = singleDef;
            Dictionary<AstOperand, int> localFirst = firstValues;
            HashSet<IAstNode> blockNodes = null;

            foreach (IAstNode node in block)
            {
                if (node is AstComment)
                {
                    continue;
                }

                // Pure single-def temporaries (e.g. a c[1] word-offset calculation emitted as a local under DebugMode)
                // stay safe to remove with the store block only when none of their uses escape the block.
                if (node is AstAssignment asg)
                {
                    if (asg.Destination is not AstOperand dest ||
                        dest.Type != OperandType.LocalVariable ||
                        dest.AddressTaken ||
                        dest.Defs.Count != 1 ||
                        !IsPreamblePure(asg.Source, 0))
                    {
                        return false;
                    }

                    if (blockNodes == null)
                    {
                        blockNodes = new HashSet<IAstNode>();
                        foreach (IAstNode child in block)
                        {
                            CollectBlockNodes(child, blockNodes);
                        }
                    }

                    foreach (IAstNode use in dest.Uses)
                    {
                        if (!blockNodes.Contains(use))
                        {
                            return false;
                        }
                    }

                    if (ReferenceEquals(localDefs, singleDef))
                    {
                        localDefs = new Dictionary<AstOperand, IAstNode>(singleDef);
                        localFirst = new Dictionary<AstOperand, int>(firstValues);
                    }

                    localDefs[dest] = asg.Source;
                    if (TryEvalUnderFirst(asg.Source, localDefs, localFirst, localSizes, required, cb1, 0, out int localVal))
                    {
                        localFirst[dest] = localVal;
                    }
                    else
                    {
                        localFirst.Remove(dest);
                    }

                    continue;
                }

                if (node is not AstOperation op ||
                    op.Inst != Instruction.Store ||
                    op.StorageKind != StorageKind.StorageBuffer ||
                    op.SourcesCount != 4)
                {
                    return false;
                }

                if (op.GetSource(0) is not AstOperand { Type: OperandType.Constant } bindOp ||
                    !bindingToReg.TryGetValue(bindOp.Value, out int reg))
                {
                    return false;
                }

                if (op.GetSource(1) is not AstOperand { Type: OperandType.Constant, Value: 0 })
                {
                    return false;
                }

                if (!TryEvalUnderFirst(op.GetSource(2), localDefs, localFirst, localSizes, required, cb1, 0, out int word) ||
                    word < 0 ||
                    word > ushort.MaxValue)
                {
                    return false;
                }

                if (!TryEvalUnderFirst(op.GetSource(3), localDefs, localFirst, localSizes, required, cb1, 0, out int val))
                {
                    return false;
                }

                stores.Add(new ShaderFirstStore(reg, word, (uint)val));
            }

            return stores.Count > 0;
        }

        private static void CollectSingleDefs(IAstNode start, Dictionary<AstOperand, IAstNode> singleDef)
        {
            for (IAstNode n = start; n != null; n = Next(n))
            {
                if (n is AstAssignment asg &&
                    asg.Destination is AstOperand dest &&
                    dest.Type == OperandType.LocalVariable &&
                    !dest.AddressTaken &&
                    dest.Defs.Count == 1)
                {
                    singleDef[dest] = asg.Source;
                }
                else if (n is AstBlock blk && blk.First != null)
                {
                    CollectSingleDefs(blk.First, singleDef);
                }
            }
        }

        private static bool HasLaterFirstGuard(
            IAstNode start,
            Dictionary<AstOperand, IAstNode> singleDef,
            int[] localSizes,
            int required,
            Cb1Reader cb1)
        {
            for (IAstNode n = start; n != null; n = Next(n))
            {
                if (n is not AstBlock blk)
                {
                    continue;
                }

                if (blk.Type is AstBlockType.If or AstBlockType.ElseIf)
                {
                    if (IsFirstCond(blk.Condition, false, singleDef, localSizes, required, cb1))
                    {
                        return true;
                    }

                    if (IsFirstCond(blk.Condition, true, singleDef, localSizes, required, cb1) &&
                        Next(blk) is AstBlock { Type: AstBlockType.Else })
                    {
                        return true;
                    }
                }

                if (blk.First != null && HasLaterFirstGuard(blk.First, singleDef, localSizes, required, cb1))
                {
                    return true;
                }
            }

            return false;
        }

        private static bool IsFirstCond(
            IAstNode cond,
            bool negated,
            Dictionary<AstOperand, IAstNode> singleDef,
            int[] localSizes,
            int required,
            Cb1Reader cb1)
        {
            int mask = CollectZeroMask(cond, negated, singleDef, localSizes, cb1, 0);
            return mask >= 0 && (mask & required) == required;
        }

        private static IAstNode Unwrap(IAstNode node, Dictionary<AstOperand, IAstNode> singleDef, int depth)
        {
            while (depth++ < MaxDepth)
            {
                if (node is AstOperand op && singleDef.TryGetValue(op, out IAstNode def))
                {
                    node = def;
                    continue;
                }

                if (node is AstOperation expr && (expr.Inst & Instruction.Mask) == Instruction.Copy && expr.SourcesCount == 1)
                {
                    node = expr.GetSource(0);
                    continue;
                }

                break;
            }

            return node;
        }

        private static int CollectZeroMask(
            IAstNode node,
            bool negated,
            Dictionary<AstOperand, IAstNode> singleDef,
            int[] localSizes,
            Cb1Reader cb1,
            int depth)
        {
            if (depth >= MaxDepth || node == null)
            {
                return -1;
            }

            node = Unwrap(node, singleDef, depth);
            if (node is not AstOperation expr)
            {
                return -1;
            }

            Instruction inst = expr.Inst;
            if (inst == Instruction.LogicalNot && expr.SourcesCount == 1)
            {
                return CollectZeroMask(expr.GetSource(0), !negated, singleDef, localSizes, cb1, depth + 1);
            }

            if (!negated && inst == Instruction.LogicalAnd && expr.SourcesCount == 2)
            {
                int a = CollectZeroMask(expr.GetSource(0), false, singleDef, localSizes, cb1, depth + 1);
                int b = CollectZeroMask(expr.GetSource(1), false, singleDef, localSizes, cb1, depth + 1);
                return a >= 0 && b >= 0 ? (a | b) : -1;
            }

            if (negated && inst == Instruction.LogicalOr && expr.SourcesCount == 2)
            {
                int a = CollectZeroMask(expr.GetSource(0), true, singleDef, localSizes, cb1, depth + 1);
                int b = CollectZeroMask(expr.GetSource(1), true, singleDef, localSizes, cb1, depth + 1);
                return a >= 0 && b >= 0 ? (a | b) : -1;
            }

            if (((!negated && inst == Instruction.CompareEqual) || (negated && inst == Instruction.CompareNotEqual)) && expr.SourcesCount == 2)
            {
                IAstNode lhs = expr.GetSource(0);
                IAstNode rhs = expr.GetSource(1);

                if (TryEvalConst(lhs, singleDef, cb1, depth + 1, out int lc) && lc == 0)
                {
                    return ZeroExprMask(rhs, singleDef, localSizes, cb1, depth + 1);
                }

                if (TryEvalConst(rhs, singleDef, cb1, depth + 1, out int rc) && rc == 0)
                {
                    return ZeroExprMask(lhs, singleDef, localSizes, cb1, depth + 1);
                }

                if (TryMatchNegThreadId(lhs, singleDef, cb1, depth + 1, out int axisL) &&
                    IsScaledCtaId(rhs, axisL, localSizes[axisL], singleDef, cb1, depth + 1))
                {
                    return (1 << axisL) | (1 << (axisL + 3));
                }

                if (TryMatchNegThreadId(rhs, singleDef, cb1, depth + 1, out int axisR) &&
                    IsScaledCtaId(lhs, axisR, localSizes[axisR], singleDef, cb1, depth + 1))
                {
                    return (1 << axisR) | (1 << (axisR + 3));
                }
            }

            return -1;
        }

        private static int ZeroExprMask(
            IAstNode node,
            Dictionary<AstOperand, IAstNode> singleDef,
            int[] localSizes,
            Cb1Reader cb1,
            int depth)
        {
            if (depth >= MaxDepth || node == null)
            {
                return -1;
            }

            node = Unwrap(node, singleDef, depth);

            if (TryMatchInput(node, IoVariable.CtaId, out int ctaAxis))
            {
                return 1 << ctaAxis;
            }

            if (TryMatchInput(node, IoVariable.ThreadId, out int tidAxis))
            {
                return 1 << (tidAxis + 3);
            }

            if (TryMatchInput(node, IoVariable.GlobalId, out int globAxis))
            {
                return (1 << globAxis) | (1 << (globAxis + 3));
            }

            if (node is not AstOperation expr || expr.SourcesCount != 2)
            {
                return -1;
            }

            if (expr.Inst == Instruction.BitwiseOr)
            {
                int a = ZeroExprMask(expr.GetSource(0), singleDef, localSizes, cb1, depth + 1);
                int b = ZeroExprMask(expr.GetSource(1), singleDef, localSizes, cb1, depth + 1);
                return a >= 0 && b >= 0 ? (a | b) : -1;
            }

            if (expr.Inst == Instruction.Add)
            {
                IAstNode a = Unwrap(expr.GetSource(0), singleDef, depth + 1);
                IAstNode b = Unwrap(expr.GetSource(1), singleDef, depth + 1);

                if (TryMatchInput(a, IoVariable.ThreadId, out int axA) &&
                    IsScaledCtaId(b, axA, localSizes[axA], singleDef, cb1, depth + 1))
                {
                    return (1 << axA) | (1 << (axA + 3));
                }

                if (TryMatchInput(b, IoVariable.ThreadId, out int axB) &&
                    IsScaledCtaId(a, axB, localSizes[axB], singleDef, cb1, depth + 1))
                {
                    return (1 << axB) | (1 << (axB + 3));
                }
            }

            for (int axis = 0; axis < 3; axis++)
            {
                if (IsScaledCtaId(expr, axis, localSizes[axis], singleDef, cb1, depth + 1))
                {
                    return 1 << axis;
                }
            }

            return -1;
        }

        private static bool TryMatchNegThreadId(IAstNode node, Dictionary<AstOperand, IAstNode> singleDef, Cb1Reader cb1, int depth, out int axis)
        {
            axis = -1;
            if (depth >= MaxDepth || node == null)
            {
                return false;
            }

            node = Unwrap(node, singleDef, depth);
            if (node is not AstOperation expr)
            {
                return false;
            }

            if (expr.Inst == Instruction.Negate && expr.SourcesCount == 1)
            {
                return TryMatchInput(Unwrap(expr.GetSource(0), singleDef, depth + 1), IoVariable.ThreadId, out axis);
            }

            if (expr.Inst == Instruction.Subtract && expr.SourcesCount == 2 &&
                TryEvalConst(expr.GetSource(0), singleDef, cb1, depth + 1, out int zero) && zero == 0)
            {
                return TryMatchInput(Unwrap(expr.GetSource(1), singleDef, depth + 1), IoVariable.ThreadId, out axis);
            }

            if (expr.Inst == Instruction.Add && expr.SourcesCount == 2)
            {
                IAstNode s0 = expr.GetSource(0);
                IAstNode s1 = expr.GetSource(1);

                if (TryEvalConst(s1, singleDef, cb1, depth + 1, out int c1) && c1 == 1 &&
                    Unwrap(s0, singleDef, depth + 1) is AstOperation { Inst: Instruction.BitwiseNot, SourcesCount: 1 } not0)
                {
                    return TryMatchInput(Unwrap(not0.GetSource(0), singleDef, depth + 1), IoVariable.ThreadId, out axis);
                }

                if (TryEvalConst(s0, singleDef, cb1, depth + 1, out int c0) && c0 == 1 &&
                    Unwrap(s1, singleDef, depth + 1) is AstOperation { Inst: Instruction.BitwiseNot, SourcesCount: 1 } not1)
                {
                    return TryMatchInput(Unwrap(not1.GetSource(0), singleDef, depth + 1), IoVariable.ThreadId, out axis);
                }
            }

            return false;
        }

        private static bool IsScaledCtaId(IAstNode node, int axis, int localSize, Dictionary<AstOperand, IAstNode> singleDef, Cb1Reader cb1, int depth)
        {
            if (depth >= MaxDepth || node == null || localSize < 1)
            {
                return false;
            }

            node = Unwrap(node, singleDef, depth);

            if (localSize == 1 && TryMatchInput(node, IoVariable.CtaId, out int directAxis) && directAxis == axis)
            {
                return true;
            }

            if (node is not AstOperation expr || expr.SourcesCount != 2)
            {
                return false;
            }

            if (expr.Inst == Instruction.ShiftLeft)
            {
                return TryMatchInput(Unwrap(expr.GetSource(0), singleDef, depth + 1), IoVariable.CtaId, out int shiftAxis) &&
                       shiftAxis == axis &&
                       TryEvalConst(expr.GetSource(1), singleDef, cb1, depth + 1, out int shift) &&
                       shift >= 0 && shift < 31 && (1 << shift) == localSize;
            }

            if (expr.Inst == Instruction.Multiply)
            {
                IAstNode s0 = expr.GetSource(0);
                IAstNode s1 = expr.GetSource(1);
                if (TryMatchInput(Unwrap(s0, singleDef, depth + 1), IoVariable.CtaId, out int ax0) && ax0 == axis &&
                    TryEvalConst(s1, singleDef, cb1, depth + 1, out int k1) && k1 == localSize)
                {
                    return true;
                }

                if (TryMatchInput(Unwrap(s1, singleDef, depth + 1), IoVariable.CtaId, out int ax1) && ax1 == axis &&
                    TryEvalConst(s0, singleDef, cb1, depth + 1, out int k0) && k0 == localSize)
                {
                    return true;
                }
            }

            return false;
        }

        private static bool TryMatchInput(IAstNode node, IoVariable variable, out int axis)
        {
            axis = -1;
            if (node is AstOperation { Inst: Instruction.Load, StorageKind: StorageKind.Input, SourcesCount: 2 } load &&
                load.GetSource(0) is AstOperand { Type: OperandType.Constant } varOp &&
                (IoVariable)varOp.Value == variable &&
                load.GetSource(1) is AstOperand { Type: OperandType.Constant } axisOp &&
                axisOp.Value is >= 0 and <= 2)
            {
                axis = axisOp.Value;
                return true;
            }

            return false;
        }

        // NVN embeds c[1] in the shader binary as immutable compiler literals (e.g. a storage-buffer byte offset in
        // Mario Kart World's GrassCullGrid shaders a52144763f3f4d33 / 9d65b36d2c14177f), so a constant-indexed c[1]
        // load evaluates to its literal word at translation time.
        private static bool TryEvalCb1Load(
            AstOperation op,
            Dictionary<AstOperand, IAstNode> singleDef,
            Cb1Reader cb1,
            int depth,
            out int value)
        {
            value = 0;
            if (!cb1.IsAvailable ||
                op.Inst != Instruction.Load ||
                op.StorageKind != StorageKind.ConstantBuffer ||
                op.SourcesCount != 4)
            {
                return false;
            }

            if (op.GetSource(0) is not AstOperand { Type: OperandType.Constant } bindOp ||
                bindOp.Value != cb1.Binding ||
                op.GetSource(1) is not AstOperand { Type: OperandType.Constant, Value: 0 })
            {
                return false;
            }

            if (!TryEvalConst(op.GetSource(2), singleDef, cb1, depth + 1, out int vecIdx) ||
                !TryEvalConst(op.GetSource(3), singleDef, cb1, depth + 1, out int elemIdx) ||
                vecIdx < 0 ||
                elemIdx is < 0 or > 3)
            {
                return false;
            }

            long byteOff = ((long)vecIdx * 4 + elemIdx) * 4;
            if (byteOff < 0 || byteOff + 4 > cb1.GpuAccessor.QueryConstantBuffer1Size())
            {
                return false;
            }

            value = (int)cb1.GpuAccessor.ConstantBuffer1Read((int)byteOff);
            return true;
        }

        private static bool TryEvalConst(IAstNode node, Dictionary<AstOperand, IAstNode> singleDef, Cb1Reader cb1, int depth, out int value)
        {
            value = 0;
            if (depth >= MaxDepth || node == null)
            {
                return false;
            }

            node = Unwrap(node, singleDef, depth);
            if (node is AstOperand { Type: OperandType.Constant } c)
            {
                value = c.Value;
                return true;
            }

            if (node is AstOperation op)
            {
                if (TryEvalCb1Load(op, singleDef, cb1, depth, out value))
                {
                    return true;
                }

                return TryEvalIntOp(op, (IAstNode n, out int v) => TryEvalConst(n, singleDef, cb1, depth + 1, out v), out value);
            }

            return false;
        }

        private static bool TryEvalUnderFirst(
            IAstNode node,
            Dictionary<AstOperand, IAstNode> singleDef,
            Dictionary<AstOperand, int> firstValues,
            int[] localSizes,
            int required,
            Cb1Reader cb1,
            int depth,
            out int value)
        {
            value = 0;
            if (depth >= MaxDepth || node == null)
            {
                return false;
            }

            if (node is AstOperand op)
            {
                if (op.Type == OperandType.Constant)
                {
                    value = op.Value;
                    return true;
                }

                if (firstValues.TryGetValue(op, out value))
                {
                    return true;
                }

                if (singleDef.TryGetValue(op, out IAstNode def))
                {
                    return TryEvalUnderFirst(def, singleDef, firstValues, localSizes, required, cb1, depth + 1, out value);
                }

                return false;
            }

            if (node is not AstOperation expr)
            {
                return false;
            }

            Instruction baseInst = expr.Inst & Instruction.Mask;
            if (baseInst == Instruction.Copy && expr.SourcesCount == 1)
            {
                return TryEvalUnderFirst(expr.GetSource(0), singleDef, firstValues, localSizes, required, cb1, depth + 1, out value);
            }

            if (baseInst == Instruction.ConditionalSelect && expr.SourcesCount == 3)
            {
                if (IsFirstCond(expr.GetSource(0), false, singleDef, localSizes, required, cb1))
                {
                    return TryEvalUnderFirst(expr.GetSource(1), singleDef, firstValues, localSizes, required, cb1, depth + 1, out value);
                }

                if (IsFirstCond(expr.GetSource(0), true, singleDef, localSizes, required, cb1))
                {
                    return TryEvalUnderFirst(expr.GetSource(2), singleDef, firstValues, localSizes, required, cb1, depth + 1, out value);
                }

                return false;
            }

            if (TryEvalCb1Load(expr, singleDef, cb1, depth, out value))
            {
                return true;
            }

            return TryEvalIntOp(
                expr,
                (IAstNode n, out int v) => TryEvalUnderFirst(n, singleDef, firstValues, localSizes, required, cb1, depth + 1, out v),
                out value);
        }

        private delegate bool IntEval(IAstNode node, out int value);

        private static bool TryEvalIntOp(AstOperation op, IntEval eval, out int value)
        {
            value = 0;

            if (op.SourcesCount == 1)
            {
                if (!eval(op.GetSource(0), out int a))
                {
                    return false;
                }

                switch (op.Inst)
                {
                    case Instruction.BitwiseNot: value = ~a; return true;
                    case Instruction.Negate: value = -a; return true;
                    default: return false;
                }
            }

            if (op.SourcesCount == 2)
            {
                if (!eval(op.GetSource(0), out int a) || !eval(op.GetSource(1), out int b))
                {
                    return false;
                }

                switch (op.Inst)
                {
                    case Instruction.Add: value = a + b; return true;
                    case Instruction.Subtract: value = a - b; return true;
                    case Instruction.Multiply: value = a * b; return true;
                    case Instruction.BitwiseAnd: value = a & b; return true;
                    case Instruction.BitwiseOr: value = a | b; return true;
                    case Instruction.BitwiseExclusiveOr: value = a ^ b; return true;
                    case Instruction.ShiftLeft: value = a << b; return true;
                    case Instruction.ShiftRightS32: value = a >> b; return true;
                    case Instruction.ShiftRightU32: value = (int)((uint)a >> b); return true;
                    default: return false;
                }
            }

            return false;
        }

        private static bool IsPreamblePure(IAstNode node, int depth)
        {
            if (depth >= MaxDepth)
            {
                return false;
            }

            if (node is AstOperand)
            {
                return true;
            }

            if (node is not AstOperation op)
            {
                return false;
            }

            Instruction baseInst = op.Inst & Instruction.Mask;
            if (baseInst == Instruction.Load)
            {
                if (op.StorageKind is not (StorageKind.Input or StorageKind.ConstantBuffer))
                {
                    return false;
                }
            }
            else
            {
                switch (baseInst)
                {
                    case Instruction.Absolute:
                    case Instruction.Add:
                    case Instruction.BitCount:
                    case Instruction.BitfieldExtractS32:
                    case Instruction.BitfieldExtractU32:
                    case Instruction.BitfieldInsert:
                    case Instruction.BitfieldReverse:
                    case Instruction.BitwiseAnd:
                    case Instruction.BitwiseExclusiveOr:
                    case Instruction.BitwiseNot:
                    case Instruction.BitwiseOr:
                    case Instruction.Ceiling:
                    case Instruction.Clamp:
                    case Instruction.ClampU32:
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
                    case Instruction.ConditionalSelect:
                    case Instruction.ConvertFP32ToFP64:
                    case Instruction.ConvertFP64ToFP32:
                    case Instruction.ConvertFP32ToS32:
                    case Instruction.ConvertFP32ToU32:
                    case Instruction.ConvertFP64ToS32:
                    case Instruction.ConvertFP64ToU32:
                    case Instruction.ConvertS32ToFP32:
                    case Instruction.ConvertS32ToFP64:
                    case Instruction.ConvertU32ToFP32:
                    case Instruction.ConvertU32ToFP64:
                    case Instruction.Copy:
                    case Instruction.Cosine:
                    case Instruction.Divide:
                    case Instruction.ExponentB2:
                    case Instruction.FindLSB:
                    case Instruction.FindMSBS32:
                    case Instruction.FindMSBU32:
                    case Instruction.Floor:
                    case Instruction.FusedMultiplyAdd:
                    case Instruction.HalfFusedMultiplyAdd:
                    case Instruction.Half2Add:
                    case Instruction.Half2Mul:
                    case Instruction.Half2Fma:
                    case Instruction.Half2MinMax:
                    case Instruction.HyperbolicTangent:
                    case Instruction.IsNan:
                    case Instruction.LogarithmB2:
                    case Instruction.LogicalAnd:
                    case Instruction.LogicalExclusiveOr:
                    case Instruction.LogicalNot:
                    case Instruction.LogicalOr:
                    case Instruction.Maximum:
                    case Instruction.MaximumU32:
                    case Instruction.Minimum:
                    case Instruction.MinimumU32:
                    case Instruction.Modulo:
                    case Instruction.Multiply:
                    case Instruction.MultiplyHighS32:
                    case Instruction.MultiplyHighU32:
                    case Instruction.Negate:
                    case Instruction.PackDouble2x32:
                    case Instruction.PackHalf2x16:
                    case Instruction.ReciprocalSquareRoot:
                    case Instruction.Round:
                    case Instruction.ShiftLeft:
                    case Instruction.ShiftRightS32:
                    case Instruction.ShiftRightU32:
                    case Instruction.Sine:
                    case Instruction.SquareRoot:
                    case Instruction.Subtract:
                    case Instruction.Truncate:
                    case Instruction.UnpackDouble2x32:
                    case Instruction.UnpackHalf2x16:
                    case Instruction.VectorExtract:
                        break;
                    default:
                        return false;
                }
            }

            for (int i = 0; i < op.SourcesCount; i++)
            {
                if (!IsPreamblePure(op.GetSource(i), depth + 1))
                {
                    return false;
                }
            }

            return true;
        }

        private static void DetachUses(AstBlock block)
        {
            DetachExprUses(block.Condition, block);
            block.Condition = null;
            foreach (IAstNode node in block)
            {
                if (node is AstAssignment asg)
                {
                    RemoveDef(asg.Destination, asg);
                    DetachExprUses(asg.Source, asg);
                }
                else if (node is AstOperation op)
                {
                    for (int i = 0; i < op.SourcesCount; i++)
                    {
                        DetachExprUses(op.GetSource(i), op);
                    }
                }
            }
        }

        private static void DetachExprUses(IAstNode node, IAstNode parent)
        {
            if (node == null)
            {
                return;
            }

            RemoveUse(node, parent);
            if (node is AstOperation op)
            {
                for (int i = 0; i < op.SourcesCount; i++)
                {
                    DetachExprUses(op.GetSource(i), op);
                }
            }
        }
    }
}
