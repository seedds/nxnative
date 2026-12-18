using Ryujinx.Graphics.Shader.Decoders;
using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using Ryujinx.Graphics.Shader.Translation;
using System;
using static Ryujinx.Graphics.Shader.IntermediateRepresentation.OperandHelper;

namespace Ryujinx.Graphics.Shader.Instructions
{
    // Ampere (SM86) hardware Tree Traversal Unit (TTU) instructions used by NVN2 inline RayQuery shaders.
    // Opcodes (12-bit):
    //   0x3d0 TTUOPEN   - opens a TTU transaction (resets per-transaction init/position-fetch flags)
    //   0x9d4 TTUMACRO  - scheduler hint giving the count of TTU ops following it (no-op)
    //   0x3d1 TTUST     - stores 4 x u32 (Rc, Rc+1, Rb, Rb+1) into TTU input slot lo[40:64]
    //   0x3d3 TTUGO     - executes the queued traversal step (initial 0x200 or resumed 0x100)
    //   0x3d2 TTULD     - loads 4 x u32 (Rd, Rd+1, Rc, Rc+1) from TTU output slot lo[40:64] (hi bit 10 = .CLOSE)
    //
    // Private state array layout (48 x u32 in ResourceManager.GetTtuStateMemoryId()):
    //    0.. 3: slot 0x000 (flags0, flags1_masked, cullMask<<16, 0)
    //    4.. 7: slot 0x040 (origin.x, origin.y, origin.z, tmin)
    //    8..11: slot 0x050 (dir.x, dir.y, dir.z, tmax)
    //   12..15: slot 0x080 (flags0+0x200, triStateFlags, cullMask<<16, 0)
    //   16..19: slot 0x200 (tlasRootLo, tlasRootHi, init2, init3)
    //   20..21: slot 0x280 (posFetchLeafLo, posFetchLeafHi)
    //   22:     has_init (1 if 0x200 was written in this transaction, 0 otherwise)
    //   23:     has_pos  (1 if 0x280 was written in this transaction, 0 otherwise)
    //   24:     prev_was_candidate (1 if last RayQueryProceedKHR paused on a non-opaque triangle candidate)
    //   25:     prev_cand_t (float bits of last candidate hitT, used to detect ConfirmIntersection via tmax <= cand_t)
    //   26..29: output slot 0x300 (Rd+0=packedGeomPrim, Rd+1=hitT|(nonOpaque<<31), Rc+0=baryU|(backFace<<31), Rc+1=baryV or status<0)
    //   30..31: output slot 0x320 (Rd+0=flags, Rd+1=instanceID+1)
    //   32..35: output slot 0x380 (Rd+0=0, Rd+1=stackNonEmpty, Rc+0=0, Rc+1=0)
    //   36..44: output slots 0x340..0x360 (9 floats: v0.xyz, v1.xyz, v2.xyz for position fetch 0x280)
    static partial class InstEmit
    {
        internal const int TtuSlot000 = 0;
        internal const int TtuSlot040 = 4;
        internal const int TtuSlot050 = 8;
        internal const int TtuSlot080 = 12;
        internal const int TtuSlot200 = 16;
        internal const int TtuSlot280 = 20;
        internal const int TtuHasInit = 22;
        internal const int TtuHasPos = 23;
        internal const int TtuPrevCandidate = 24;
        internal const int TtuPrevCandT = 25;
        internal const int TtuOut300 = 26;
        internal const int TtuOut320 = 30;
        internal const int TtuOut380 = 32;
        internal const int TtuOutPos = 36;

        public static void RegisterAmpereTtu(AmpereRegistrar x)
        {
            const InstProps N = InstProps.None;

            x(0x3d0, InstName.Nop, ATtuOpen, N, writesRd: false);
            x(0x9d4, InstName.Nop, ANop, N, writesRd: false);
            x(0x3d1, InstName.Nop, ATtuSt, N, writesRd: false);
            x(0x3d3, InstName.Nop, ATtuGo, N, writesRd: false);
            x(0x3d2, InstName.Nop, ATtuLd, N, writesRd: true);
        }

        private static Operand ATtuReadGpr(int reg)
        {
            return reg >= RegisterConsts.RegisterZeroIndex ? Const(0) : Register(reg, RegisterType.Gpr);
        }

        private static void ATtuWriteGpr(EmitterContext context, int reg, Operand value)
        {
            if (reg < RegisterConsts.RegisterZeroIndex)
            {
                context.Copy(Register(reg, RegisterType.Gpr), value);
            }
        }

        private static void ATtuStorePair(EmitterContext context, int memId, int baseWord, int rc, int rb)
        {
            context.Store(StorageKind.LocalMemory, memId, Const(baseWord + 0), ATtuReadGpr(rc));
            context.Store(StorageKind.LocalMemory, memId, Const(baseWord + 1), ATtuReadGpr(rc == RegisterConsts.RegisterZeroIndex ? rc : rc + 1));
            context.Store(StorageKind.LocalMemory, memId, Const(baseWord + 2), ATtuReadGpr(rb));
            context.Store(StorageKind.LocalMemory, memId, Const(baseWord + 3), ATtuReadGpr(rb == RegisterConsts.RegisterZeroIndex ? rb : rb + 1));
        }

        public static void ATtuOpen(EmitterContext context)
        {
            int memId = context.ResourceManager.GetTtuStateMemoryId();
            context.Store(StorageKind.LocalMemory, memId, Const(TtuHasInit), Const(0));
            context.Store(StorageKind.LocalMemory, memId, Const(TtuHasPos), Const(0));
        }

        public static void ATtuSt(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            int slot = x.Bits(40, 64);
            int rb = x.Rb;
            int rc = x.Rc;
            int memId = context.ResourceManager.GetTtuStateMemoryId();

            switch (slot)
            {
                case 0x000:
                    ATtuStorePair(context, memId, TtuSlot000, rc, rb);
                    break;
                case 0x040:
                    ATtuStorePair(context, memId, TtuSlot040, rc, rb);
                    break;
                case 0x050:
                    ATtuStorePair(context, memId, TtuSlot050, rc, rb);
                    break;
                case 0x080:
                    ATtuStorePair(context, memId, TtuSlot080, rc, rb);
                    break;
                case 0x100:
                case 0x180:
                case 0x190:
                    // Resume traversal stack state: Metal's intersection_query retains its live traversal state across Proceed() steps.
                    break;
                case 0x200:
                    ATtuStorePair(context, memId, TtuSlot200, rc, rb);
                    context.Store(StorageKind.LocalMemory, memId, Const(TtuHasInit), Const(1));
                    break;
                case 0x280:
                {
                    // Triangle position fetch handle (GL_EXT_ray_tracing_position_fetch):
                    // Rc+0 = leaf_addr[31:0], Rc+1 = leaf_addr[52:32] | (tri_in_block[3:0] << 21).
                    // Each 128-byte leaf block in the host-populated BLAS guest storage holds 3 triangles x 36 bytes (float3 v0, v1, v2).
                    Operand leafLo = ATtuReadGpr(rc);
                    Operand leafWord1 = ATtuReadGpr(rc == RegisterConsts.RegisterZeroIndex ? rc : rc + 1);
                    context.Store(StorageKind.LocalMemory, memId, Const(TtuSlot280 + 0), leafLo);
                    context.Store(StorageKind.LocalMemory, memId, Const(TtuSlot280 + 1), leafWord1);
                    context.Store(StorageKind.LocalMemory, memId, Const(TtuHasPos), Const(1));

                    Operand leafHi = context.BitwiseAnd(leafWord1, Const(0x1fffff));
                    Operand triInBlock = context.BitwiseAnd(context.ShiftRightU32(leafWord1, Const(21)), Const(0xf));
                    Operand byteOff = context.IMultiply(triInBlock, Const(36));

                    // Compute base = leaf_addr + triInBlock * 36 and load 9 x u32 (2 x vec4 + 1 x scalar) via GlobalMemory.
                    (Operand baseLo, Operand baseHi) = AAdd64(context, leafLo, leafHi, byteOff);

                    for (int chunk = 0; chunk < 2; chunk++)
                    {
                        int group = ++context.GlobalVectorGroups;
                        for (int w = 0; w < 4; w++)
                        {
                            int wordIdx = chunk * 4 + w;
                            (Operand lo, Operand hi) = wordIdx == 0 ? (baseLo, baseHi) : AAdd64(context, baseLo, baseHi, Const(wordIdx * 4));
                            Operand val = context.Load(StorageKind.GlobalMemory, lo, hi);
                            if (val.AsgOp is Operation loadOp)
                            {
                                loadOp.GlobalVectorCount = 4;
                                loadOp.GlobalVectorWord = w;
                                loadOp.GlobalVectorGroup = group;
                            }
                            context.Store(StorageKind.LocalMemory, memId, Const(TtuOutPos + wordIdx), val);
                        }
                    }

                    (Operand lastLo, Operand lastHi) = AAdd64(context, baseLo, baseHi, Const(32));
                    Operand lastVal = context.Load(StorageKind.GlobalMemory, lastLo, lastHi);
                    context.Store(StorageKind.LocalMemory, memId, Const(TtuOutPos + 8), lastVal);
                    break;
                }
                default:
                    throw AFail(context, $"unsupported TTUST slot 0x{slot:x}");
            }
        }

        private static (Operand Lo, Operand Hi) AAdd64(EmitterContext context, Operand lo, Operand hi, Operand addLo)
        {
            Operand sumLo = context.IAdd(lo, addLo);
            Operand carry = context.ConditionalSelect(context.ICompareLessUnsigned(sumLo, lo), Const(1), Const(0));
            Operand sumHi = context.IAdd(hi, carry);
            return (sumLo, sumHi);
        }

        public static void ATtuGo(EmitterContext context)
        {
            int memId = context.ResourceManager.GetTtuStateMemoryId();
            // Ensure c[0] exists if multi-AS address matching needs to read c[0][0x900 + 8*slot].
            int c0Binding = context.ResourceManager.GetConstantBufferBinding(0);
            context.ResourceManager.SetUsedConstantBufferBinding(c0Binding);

            Operand hasPos = context.Load(StorageKind.LocalMemory, memId, Const(TtuHasPos));
            Operand skipTraverse = Label();
            context.BranchIfTrue(skipTraverse, context.ICompareNotEqual(hasPos, Const(0)));
            context.Add(new Operation(Instruction.TtuStep, null, Const(memId), Const(c0Binding)));
            context.MarkLabel(skipTraverse);
        }

        public static void ATtuLd(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            int slot = x.Bits(40, 64);
            int rd = x.Rd;
            int rc = x.Rc;
            int memId = context.ResourceManager.GetTtuStateMemoryId();

            void Load4(int baseWord)
            {
                ATtuWriteGpr(context, rd, context.Load(StorageKind.LocalMemory, memId, Const(baseWord + 0)));
                ATtuWriteGpr(context, rd == RegisterConsts.RegisterZeroIndex ? rd : rd + 1, context.Load(StorageKind.LocalMemory, memId, Const(baseWord + 1)));
                ATtuWriteGpr(context, rc, context.Load(StorageKind.LocalMemory, memId, Const(baseWord + 2)));
                ATtuWriteGpr(context, rc == RegisterConsts.RegisterZeroIndex ? rc : rc + 1, context.Load(StorageKind.LocalMemory, memId, Const(baseWord + 3)));
            }

            void WriteZero4()
            {
                ATtuWriteGpr(context, rd, Const(0));
                ATtuWriteGpr(context, rd == RegisterConsts.RegisterZeroIndex ? rd : rd + 1, Const(0));
                ATtuWriteGpr(context, rc, Const(0));
                ATtuWriteGpr(context, rc == RegisterConsts.RegisterZeroIndex ? rc : rc + 1, Const(0));
            }

            switch (slot)
            {
                case 0x300:
                    Load4(TtuOut300);
                    break;
                case 0x320:
                    ATtuWriteGpr(context, rd, context.Load(StorageKind.LocalMemory, memId, Const(TtuOut320 + 0)));
                    ATtuWriteGpr(context, rd == RegisterConsts.RegisterZeroIndex ? rd : rd + 1, context.Load(StorageKind.LocalMemory, memId, Const(TtuOut320 + 1)));
                    ATtuWriteGpr(context, rc, Const(0));
                    ATtuWriteGpr(context, rc == RegisterConsts.RegisterZeroIndex ? rc : rc + 1, Const(0));
                    break;
                case 0x380:
                    Load4(TtuOut380);
                    break;
                case 0x3c0:
                case 0x3d0:
                    // Traversal stack words saved by the shader for resume; unused because Metal's intersection_query retains its own stack.
                    WriteZero4();
                    break;
                case 0x340:
                    Load4(TtuOutPos + 0);
                    break;
                case 0x350:
                    Load4(TtuOutPos + 4);
                    break;
                case 0x360:
                    ATtuWriteGpr(context, rd, context.Load(StorageKind.LocalMemory, memId, Const(TtuOutPos + 8)));
                    ATtuWriteGpr(context, rd == RegisterConsts.RegisterZeroIndex ? rd : rd + 1, Const(0));
                    ATtuWriteGpr(context, rc, Const(0));
                    ATtuWriteGpr(context, rc == RegisterConsts.RegisterZeroIndex ? rc : rc + 1, Const(0));
                    break;
                default:
                    throw AFail(context, $"unsupported TTULD slot 0x{slot:x}");
            }
        }
    }
}
