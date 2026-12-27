using Ryujinx.Graphics.Shader.Decoders;
using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using Ryujinx.Graphics.Shader.Translation;
using static Ryujinx.Graphics.Shader.Instructions.InstEmitAluHelper;
using static Ryujinx.Graphics.Shader.Instructions.InstEmitHelper;
using static Ryujinx.Graphics.Shader.IntermediateRepresentation.OperandHelper;

namespace Ryujinx.Graphics.Shader.Instructions
{
    // Ampere warp-cooperative matrix instructions (HMMA, IMMA, LDSM, MOVM) and packed-half compares, translated per thread. A matrix fragment is spread over the warp's 32
    // lanes in NVIDIA's documented layouts (PTX mma.m16n8k16 / mma.m16n8k32 / ldmatrix / movmatrix): lane L holds rows L / 4 (and L / 4 + 8) at columns 2 (L % 4) and + 1. Each lane
    // gathers what it needs from the lanes that hold it with subgroup shuffles (Metal SIMD-groups are 32 wide, as the warp), and computes its own part. Field
    // positions: Mesa NAK sm70_encode.rs (OpHmma, OpImma, OpLdsm, OpMovm, OpHSetP2, OpHSet2, OpHMnMx2).
    static partial class InstEmit
    {
        public static void RegisterAmpereTensor(AmpereRegistrar x)
        {
            const InstProps N = InstProps.None;

            x(0x23c, InstName.Hfma2, AHmma, N);
            x(0x237, InstName.Imad, AImma, N);
            x(0x83b, InstName.Lds, ALdsm, N);
            x(0x23a, InstName.Mov, AMovm, N);
            x(0x3a1, InstName.Vote, AMatch, N);
            x(0x3c4, InstName.Vote, ARedux, N, uniformRd: true);
        }

        // REDUX URd, Ra (Mesa NAK OpRedux): Ra of the warp's active lanes reduced into a uniform register; 78..81: and, or, xor, sum, min, max; 73: signed min / max
        public static void ARedux(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            int op = x.Bits(78, 81);
            bool signed = x.Bit(73);

            if (op > 5)
            {
                throw AFail(context, $"REDUX operation {op}");
            }

            Operand src = AGpr(x.Ra);
            Operand active = context.Ballot(Const(IrConsts.True), 0);
            Operand acc = null;

            for (int lane = 0; lane < 32; lane++)
            {
                Operand v = context.Shuffle(src, Const(lane));
                Operand r = acc == null ? v : op switch
                {
                    0 => context.BitwiseAnd(acc, v),
                    1 => context.BitwiseOr(acc, v),
                    2 => context.BitwiseExclusiveOr(acc, v),
                    3 => context.IAdd(acc, v),
                    4 => signed ? context.IMinimumS32(acc, v) : context.IMinimumU32(acc, v),
                    _ => signed ? context.IMaximumS32(acc, v) : context.IMaximumU32(acc, v),
                };
                Operand on = context.ICompareNotEqual(context.BitwiseAnd(context.ShiftRightU32(active, Const(lane)), Const(1)), Const(0));

                // The first active lane starts the reduction; lanes that are not active leave it as it is
                acc = acc == null ? context.ConditionalSelect(on, v, Const(op == 0 ? -1 : op == 4 ? (signed ? int.MaxValue : -1) : op == 5 ? (signed ? int.MinValue : 0) : 0))
                                  : context.ConditionalSelect(on, r, acc);
            }

            if (x.Rd != RegisterConsts.UniformZeroIndex)
            {
                context.Copy(Register(x.Rd, RegisterType.Uniform), acc);
            }
        }

        // MATCH.ANY / .ALL Rd, Ra (Mesa NAK OpMatch: .U64 73, .ANY 79, the predicate of .ALL 81..84): the active lanes whose value (Ra, or Ra and Ra + 1) equals this lane's,
        // as a lane mask; .ALL gives the active mask only when every active lane agrees, and 0 otherwise, and sets the predicate to whether they do
        public static void AMatch(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            bool u64 = x.Bit(73), any = x.Bit(79);
            Operand lo = AGpr(x.Ra), hi = u64 ? AGpr(x.Ra + 1) : null;
            Operand active = context.Ballot(Const(IrConsts.True), 0);
            Operand same = Const(0);

            for (int lane = 0; lane < 32; lane++)
            {
                Operand eq = context.ICompareEqual(context.Shuffle(lo, Const(lane)), lo);

                if (u64)
                {
                    eq = context.BitwiseAnd(eq, context.ICompareEqual(context.Shuffle(hi, Const(lane)), hi));
                }

                same = context.BitwiseOr(same, context.ConditionalSelect(eq, Const(1 << lane), Const(0)));
            }

            same = context.BitwiseAnd(same, active);
            Operand all = context.ICompareEqual(same, active);
            Operand res = any ? same : context.ConditionalSelect(all, active, Const(0));

            if (x.Rd < RegisterConsts.RegisterZeroIndex)
            {
                context.Copy(Register(x.Rd, RegisterType.Gpr), res);
            }

            if (!any)
            {
                ASetPred(context, x.Bits(81, 84), all);
            }
        }

        public static void RegisterAmpereHalfCompare(AmpereAluRegistrar alu)
        {
            alu(0x034, InstName.Hsetp2, AHsetp2, writesRd: false);
            alu(0x033, InstName.Hset2, AHset2);
            alu(0x040, InstName.Hadd2, AHmnmx2);
        }

        private static Operand ALaneId(EmitterContext context) => EmitLoadSubgroupLaneId(context);

        private static Operand AGpr(int r) => r >= RegisterConsts.RegisterZeroIndex ? Const(0) : Register(r, RegisterType.Gpr);

        // The low (0) or high (1) half of a packed pair, as a float
        private static Operand AHalf(EmitterContext context, Operand packed, int half)
        {
            return half == 0 ? context.UnpackHalf2x16Low(packed) : context.UnpackHalf2x16High(packed);
        }

        // HMMA.16816 / .1688 Rd, Ra, Rb, Rc: D (16 x 8) = A (16 x 16, or 16 x 8) * B (16 x 8, or 8 x 8) + C. Size 75 / 78 (0 m16n8k8, 1 m16n8k16), F32 accumulator and result
        // (76; else packed halves), source type 82..84 (0 f16). Lane L, g = L / 4, t = L % 4: A regs (row g / g + 8) x (columns 2t, 2t + 1; + 8 in the second half of k), B regs
        // (k 2t, 2t + 1; + 8) x (column g), C / D (row g / g + 8) x (columns 2t, 2t + 1).
        public static void AHmma(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            int size = x.Bits(75, 76) | (x.Bits(78, 79) << 1);
            bool f32 = x.Bit(76);

            if (size > 1 || x.Bits(82, 84) != 0)
            {
                throw AFail(context, $"HMMA size {size} source type {x.Bits(82, 84)}");
            }

            // nxnative: HMMA.16816 with an f16 accumulator in a compute shader (agl's upscaler networks: every HMMA of Donkey Kong Bananza's agl_ndsr.pck) becomes
            // MatrixMultiplyAdd, then a call of dmsh_hmma16816_f16 (TensorPass), which the shader build turns into simdgroup_matrix code. Emulated per lane, it took 32
            // shuffles and 64 FMAs a lane per HMMA, 2.3-6.5 ms a frame for the upscaler's dispatch on an M4 Pro, five times the simdgroup_matrix version's cost
            ShaderDefinitions defs = context.TranslatorContext.Definitions;

            if (size == 1 && !f32 && defs.Stage == ShaderStage.Compute)
            {
                int threads = defs.ComputeLocalSizeX * defs.ComputeLocalSizeY * defs.ComputeLocalSizeZ;
                int memoryId = context.ResourceManager.GetHmmaScratchMemoryId(System.Math.Max(1, (threads + 31) / 32));

                Operand tidX = context.Load(StorageKind.Input, IoVariable.ThreadId, null, Const(0));
                Operand tidY = context.Load(StorageKind.Input, IoVariable.ThreadId, null, Const(1));
                Operand tidZ = context.Load(StorageKind.Input, IoVariable.ThreadId, null, Const(2));
                Operand flat = context.IAdd(tidX, context.IAdd(context.IMultiply(tidY, Const(defs.ComputeLocalSizeX)),
                                                              context.IMultiply(tidZ, Const(defs.ComputeLocalSizeX * defs.ComputeLocalSizeY))));
                Operand block = context.ShiftLeft(context.ShiftRightU32(flat, Const(5)), Const(8));   // the subgroup's 256 words (Metal SIMD-groups are 32 wide, as the warp)

                (Operand d0, Operand d1) = context.Add(Instruction.MatrixMultiplyAdd, (Local(), Local()), Const(memoryId), ALaneId(context), block,
                    AGpr(x.Ra), AGpr(x.Ra + 1), AGpr(x.Ra + 2), AGpr(x.Ra + 3), AGpr(x.Rb), AGpr(x.Rb + 1), AGpr(x.Rc), AGpr(x.Rc + 1));

                if (x.Rd < RegisterConsts.RegisterZeroIndex)
                {
                    context.Copy(Register(x.Rd, RegisterType.Gpr), d0);
                }

                if (x.Rd + 1 < RegisterConsts.RegisterZeroIndex)
                {
                    context.Copy(Register(x.Rd + 1, RegisterType.Gpr), d1);
                }

                return;
            }

            int k = size == 1 ? 16 : 8;
            int aRegs = k / 4;   // 4 (k16) or 2 (k8): (row g, k lo), (row g + 8, k lo), (row g, k hi), (row g + 8, k hi)
            int bRegs = k / 8;   // 2 or 1

            Operand lane = ALaneId(context);
            Operand g = context.ShiftRightU32(lane, Const(2));
            Operand t = context.BitwiseAnd(lane, Const(3));

            // A rows g and g + 8, every k: from lanes 4g + j (j = 0..3), which hold k = 2j, 2j + 1 (+ 8)
            Operand[,] a = new Operand[2, 16];

            for (int j = 0; j < 4; j++)
            {
                Operand src = context.IAdd(context.ShiftLeft(g, Const(2)), Const(j));

                for (int r = 0; r < aRegs; r++)
                {
                    Operand v = context.Shuffle(AGpr(x.Ra + r), src);
                    int row = r & 1, kb = (r >> 1) * 8 + 2 * j;
                    a[row, kb] = AHalf(context, v, 0);
                    a[row, kb + 1] = AHalf(context, v, 1);
                }
            }

            // B columns 2t and 2t + 1, every k: from lanes 4 col + j, which hold k = 2j, 2j + 1 (+ 8)
            Operand[,] b = new Operand[2, 16];

            for (int c = 0; c < 2; c++)
            {
                Operand col = context.IAdd(context.ShiftLeft(t, Const(1)), Const(c));

                for (int j = 0; j < 4; j++)
                {
                    Operand src = context.IAdd(context.ShiftLeft(col, Const(2)), Const(j));

                    for (int r = 0; r < bRegs; r++)
                    {
                        Operand v = context.Shuffle(AGpr(x.Rb + r), src);
                        int kb = r * 8 + 2 * j;
                        b[c, kb] = AHalf(context, v, 0);
                        b[c, kb + 1] = AHalf(context, v, 1);
                    }
                }
            }

            // C: (row, column) of this lane's four outputs
            Operand[] acc = new Operand[4];

            for (int i = 0; i < 4; i++)
            {
                int row = i >> 1, c = i & 1;
                acc[i] = f32 ? AGpr(x.Rc + i) : AHalf(context, AGpr(x.Rc + row), c);

                for (int kk = 0; kk < k; kk++)
                {
                    acc[i] = context.FPFusedMultiplyAdd(a[row, kk], b[c, kk], acc[i]);

                    // nxnative: Ampere's f16-accumulator HMMA rounds after each block of 8 products (matching compute's simdgroup_matrix path in dmsh_rewrite.py).
                    // Mask the packed half so Optimizer.PropagatePack does not fold UnpackHalf2x16(PackHalf2x16(x)) back to the unrounded f32 (as InstEmitAmpereAlu.AF2f does)
                    if (!f32 && kk == 7 && k == 16)
                    {
                        acc[i] = context.UnpackHalf2x16Low(context.BitwiseAnd(context.PackHalf2x16(acc[i], ConstF(0f)), Const(0xffff)));
                    }
                }
            }

            if (f32)
            {
                for (int i = 0; i < 4 && x.Rd + i < RegisterConsts.RegisterZeroIndex; i++)
                {
                    context.Copy(Register(x.Rd + i, RegisterType.Gpr), acc[i]);
                }
            }
            else
            {
                for (int row = 0; row < 2 && x.Rd + row < RegisterConsts.RegisterZeroIndex; row++)
                {
                    context.Copy(Register(x.Rd + row, RegisterType.Gpr), context.PackHalf2x16(acc[row * 2], acc[row * 2 + 1]));
                }
            }
        }

        // nxnative: IMMA.16832 / .16816 / .8816 Rd, Ra.ROW, Rb.COL, Rc (opcode 0x237, PTX mma.sync with 8-bit integer sources and 32-bit accumulator):
        // D = A * B + C in 32-bit integers, wrapping or saturating (.SAT).
        // Encoding (Mesa NAK sm70_encode.rs OpImma and CuAssembler sm_75/sm_80/sm_86):
        //   size = bit 75 | (bits 85..86 << 1): 0 = m8n8k16, 4 = m16n8k16, 5 = m16n8k32 (2 m8n8k32 and 6 m16n8k64 are 4-bit only);
        //   bit 72 = sparse (.SP, metadata in 40..63), bit 73 = A.COL, bit 74 = B.COL (must be 1), bit 76 = A signed, bit 78 = B signed,
        //   bit 82 = .SAT, bits 83..84 = 4-bit A / B sources. Fail closed on sparse, 4-bit, non-ROW/COL layouts, and nonzero reserved fields.
        // Fragment layout (lane L, g = L / 4, t = L % 4): each A register packs 4 bytes along k (4t..4t+3, + 16 in chunk 1; odd registers hold row g + 8
        // for m16); each B register packs 4 bytes of column g along k; C / D hold (row g, then g + 8 for m16) x (col 2t, 2t + 1). The dot product of at
        // most 32 products of 8-bit integers lies in [-1,044,480, +2,080,800], so it never overflows int32; only adding C can wrap (or clamp with .SAT).
        public static void AImma(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            int size = x.Bits(75, 76) | (x.Bits(85, 87) << 1);

            if ((size != 0 && size != 4 && size != 5) || x.Bit(83) || x.Bit(84))
            {
                throw AFail(context, $"IMMA size {size} 4-bit sources {x.Bits(83, 85)}");
            }

            if (x.Bits(40, 64) != 0 || x.Bit(72) || x.Bit(73) || !x.Bit(74) || x.Bit(77) || x.Bits(79, 82) != 0 || x.Bits(87, 92) != 0)
            {
                throw AFail(context, $"IMMA with fields 40..63 = 0x{x.Bits(40, 64):x}, 72..74 = {x.Bits(72, 75)}, 77 = {(x.Bit(77) ? 1 : 0)}, 79..81 = {x.Bits(79, 82)}, 87..91 = 0x{x.Bits(87, 92):x}");
            }

            if (x.Rd >= RegisterConsts.RegisterZeroIndex)
            {
                return;
            }

            bool aSigned = x.Bit(76), bSigned = x.Bit(78), sat = x.Bit(82);
            int rows = size == 0 ? 1 : 2;
            int chunks = size == 5 ? 2 : 1;
            int k = chunks * 16;

            Operand lane = ALaneId(context);
            Operand gBase = context.BitwiseAnd(lane, Const(~3));
            Operand colBase = context.ShiftLeft(context.BitwiseAnd(lane, Const(3)), Const(3));   // 4 * (2 * t) = 8 * t

            Operand Byte(Operand word, int i, bool signed) => signed ? context.BitfieldExtractS32(word, Const(8 * i), Const(8))
                                                                     : context.BitfieldExtractU32(word, Const(8 * i), Const(8));

            // A rows g (and g + 8), k = 0..k-1: lanes 4g + j hold k = 4j..4j+3 (+ 16 for chunk 1).
            Operand[,] a = new Operand[rows, k];

            for (int j = 0; j < 4; j++)
            {
                Operand src = context.BitwiseOr(gBase, Const(j));

                for (int chunk = 0; chunk < chunks; chunk++)
                {
                    for (int row = 0; row < rows; row++)
                    {
                        Operand v = context.Shuffle(AGpr(x.Ra + chunk * rows + row), src);

                        for (int i = 0; i < 4; i++)
                        {
                            a[row, chunk * 16 + 4 * j + i] = Byte(v, i, aSigned);
                        }
                    }
                }
            }

            // B columns 2t and 2t + 1, k = 0..k-1: lanes 4*(2t + c) + j = 8t + 4c + j hold k = 4j..4j+3 (+ 16 for chunk 1).
            Operand[,] b = new Operand[2, k];

            for (int c = 0; c < 2; c++)
            {
                for (int j = 0; j < 4; j++)
                {
                    Operand src = context.BitwiseOr(colBase, Const(4 * c + j));

                    for (int chunk = 0; chunk < chunks; chunk++)
                    {
                        Operand v = context.Shuffle(AGpr(x.Rb + chunk), src);

                        for (int i = 0; i < 4; i++)
                        {
                            b[c, chunk * 16 + 4 * j + i] = Byte(v, i, bSigned);
                        }
                    }
                }
            }

            Operand[] res = new Operand[rows * 2];

            for (int i = 0; i < res.Length; i++)
            {
                int row = i >> 1, c = i & 1;
                Operand sum = context.IMultiply(a[row, 0], b[c, 0]);

                for (int kk = 1; kk < k; kk++)
                {
                    sum = context.IAdd(sum, context.IMultiply(a[row, kk], b[c, kk]));
                }

                if (x.Rc + i >= RegisterConsts.RegisterZeroIndex)
                {
                    res[i] = sum;
                }
                else
                {
                    Operand acc = Register(x.Rc + i, RegisterType.Gpr);
                    Operand d = context.IAdd(acc, sum);

                    if (sat)
                    {
                        // Signed 32-bit overflow occurs iff acc and sum share a sign that differs from d's.
                        Operand over = context.ICompareLess(context.BitwiseAnd(context.BitwiseNot(context.BitwiseExclusiveOr(acc, sum)), context.BitwiseExclusiveOr(acc, d)), Const(0));
                        Operand clamp = context.ConditionalSelect(context.ICompareLess(acc, Const(0)), Const(int.MinValue), Const(int.MaxValue));
                        d = context.ConditionalSelect(over, clamp, d);
                    }

                    res[i] = d;
                }
            }

            for (int i = 0; i < res.Length && x.Rd + i < RegisterConsts.RegisterZeroIndex; i++)
            {
                context.Copy(Register(x.Rd + i, RegisterType.Gpr), res[i]);
            }
        }

        // LDSM.16.M88.n / .MT88.n Rd, [Ra + UR + offset]: n (72..74: 1, 2, 4) 8 x 8 matrices of halves from shared memory; lanes 8i .. 8i + 7 give the addresses of
        // matrix i's rows. Lane L receives, of each matrix, row L / 4 at columns 2 (L % 4), + 1 (one register); transposed (78..80 = 1), column L / 4 at rows 2 (L % 4), + 1.
        public static void ALdsm(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            int count = 1 << x.Bits(72, 74);
            int mode = x.Bits(78, 80);

            if (count > 4 || mode > 1)
            {
                throw AFail(context, $"LDSM mode {mode} count {count}");
            }

            Operand addr = context.IAdd(ALocalAddress(context, x, 32, stride: false), Const((int)x.SignedField(40, 64)));
            int id = context.ResourceManager.SharedMemoryId;
            bool compute = context.TranslatorContext.Definitions.Stage == ShaderStage.Compute;
            Operand lane = compute ? null : ALaneId(context);
            Operand g = compute ? null : context.ShiftRightU32(lane, Const(2));
            Operand t = compute ? null : context.BitwiseAnd(lane, Const(3));

            // nxnative: LDSM reads rows that other lanes of the warp stored (STS) just before, often with no BAR between them (Ocarina of Time's NDVE movie networks and its
            // scene's compute). On the Switch a warp's shared memory accesses are in order; Metal orders another lane's threadgroup store and this lane's load only through a
            // barrier, and its compiler moves them past each other: dotted rows, every other pixel of a few rows wrong (the high halves of packed pairs), in other places each run.
            // LDSM is warp-collective (the whole warp runs it), so a subgroup barrier before its reads (the stores have landed) and one after (no lane's next store reaches the
            // rows before every lane has read them) is safe. In a compute shader the barriers bracket the MatrixLoads, so they bracket the per-lane code TensorPass puts in their
            // place; TensorPass does not count a subgroup barrier as a shared memory write, so an HMMA still reads its A straight from where the LDSM read it
            context.SubgroupBarrier();

            // nxnative: in a compute shader, one MatrixLoad a matrix (sources: shared memory id, mode, row address, matrix), which TensorPass lowers to the same per-lane code
            // (LdsmLane) once it knows whether the HMMAs it feeds read their A straight from where it reads (Ampere HMMA through simdgroup_matrix). One destination each:
            // the optimizer's dead code removal takes an operation whose destination nothing reads as dead, sources included
            for (int m = 0; m < count && x.Rd + m < RegisterConsts.RegisterZeroIndex; m++)
            {
                Operand result = compute ? context.Add(Instruction.MatrixLoad, Local(), Const(id), Const(mode), addr, Const(m)) : LdsmLane(context, g, t, addr, id, m, mode);

                context.Copy(Register(x.Rd + m, RegisterType.Gpr), result);
            }

            context.SubgroupBarrier();
        }

        // LDSM per lane: lane L's register of matrix m (g = L / 4, t = L % 4), from the row addresses (bytes in shared memory `id`) the lanes hold in addr
        public static Operand LdsmLane(EmitterContext context, Operand g, Operand t, Operand addr, int id, int m, int mode)
        {
            if (mode == 0)
            {
                Operand rowAddr = context.Shuffle(addr, context.IAdd(g, Const(8 * m)));
                Operand byteOffset = context.IAdd(rowAddr, context.ShiftLeft(t, Const(2)));

                return context.Load(StorageKind.SharedMemory, id, context.ShiftRightU32(byteOffset, Const(2)));
            }

            Operand[] h = new Operand[2];

            for (int j = 0; j < 2; j++)
            {
                Operand row = context.IAdd(context.ShiftLeft(t, Const(1)), Const(j));
                Operand rowAddr = context.Shuffle(addr, context.IAdd(row, Const(8 * m)));
                Operand byteOffset = context.IAdd(rowAddr, context.ShiftLeft(g, Const(1)));
                Operand word = context.Load(StorageKind.SharedMemory, id, context.ShiftRightU32(byteOffset, Const(2)));
                h[j] = context.BitfieldExtractU32(word, context.ShiftLeft(context.BitwiseAnd(byteOffset, Const(2)), Const(3)), Const(16));
            }

            return context.BitwiseOr(h[0], context.ShiftLeft(h[1], Const(16)));
        }

        // MOVM.16.MT88 Rd, Ra: the 8 x 8 matrix of halves the warp holds (lane L: row L / 4, columns 2 (L % 4), + 1), transposed into the same layout
        public static void AMovm(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);

            if (x.Bits(78, 80) != 0)
            {
                throw AFail(context, $"MOVM mode {x.Bits(78, 80)}");
            }

            // nxnative: in a compute shader a MatrixMove (source: the matrix), which TensorPass lowers to the same per-lane code (MovmLane) once it knows whether the HMMAs whose
            // B it is take B from the matrix before the move instead (FlagBMovm: the move is a transpose, which the Metal body's load of B undoes)
            Operand src = AGpr(x.Ra);
            Operand result = context.TranslatorContext.Definitions.Stage == ShaderStage.Compute ? context.Add(Instruction.MatrixMove, Local(), src) : MovmLane(context, ALaneId(context), src);

            if (x.Rd < RegisterConsts.RegisterZeroIndex)
            {
                context.Copy(Register(x.Rd, RegisterType.Gpr), result);
            }
        }

        // MOVM per lane: lane L's register of the transpose of the 8 x 8 matrix the warp holds in src
        public static Operand MovmLane(EmitterContext context, Operand lane, Operand src)
        {
            Operand r = context.ShiftRightU32(lane, Const(2));
            Operand t = context.BitwiseAnd(lane, Const(3));
            Operand[] h = new Operand[2];

            for (int j = 0; j < 2; j++)
            {
                // out (r, c = 2t + j) = in (c, r): held by lane 4c + r / 2, half r % 2
                Operand c = context.IAdd(context.ShiftLeft(t, Const(1)), Const(j));
                Operand v = context.Shuffle(src, context.IAdd(context.ShiftLeft(c, Const(2)), context.ShiftRightU32(r, Const(1))));
                h[j] = context.BitfieldExtractU32(v, context.ShiftLeft(context.BitwiseAnd(r, Const(1)), Const(4)), Const(16));
            }

            return context.BitwiseOr(h[0], context.ShiftLeft(h[1], Const(16)));
        }

        // HSETP2 Pd0, Pd1, a, b, P: each half's comparison (76..80) combined with P (87..90) by the operation at 69..71; with .H_AND (71) the two halves' results ANDed
        // into Pd0 and its negation into Pd1
        public static void AHsetp2(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            (Operand[] a, Operand[] b) = AHalfFtz(context, x, AHalfSecond(context, x));

            Operand lo = GetFPComparison(context, (FComp)x.Bits(76, 80), a[0], b[0]);
            Operand hi = GetFPComparison(context, (FComp)x.Bits(76, 80), a[1], b[1]);

            if (x.Bit(71))
            {
                lo = context.BitwiseAnd(lo, hi);
                hi = context.BitwiseNot(lo);
            }

            Operand p = APred(context, x, 87, 90);
            BoolOp bop = (BoolOp)x.Bits(69, 71);

            ASetPred(context, x.Bits(81, 84), GetPredLogicalOp(context, bop, lo, p));
            ASetPred(context, x.Bits(84, 87), GetPredLogicalOp(context, bop, hi, p));
        }

        // HSET2 Rd, a, b, P: each half 1.0 (.BF, 71) or all ones where (comparison bop P) holds, else 0
        public static void AHset2(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            (Operand[] a, Operand[] b) = AHalfFtz(context, x, AHalfSecond(context, x));
            Operand p = APred(context, x, 87, 90);
            BoolOp bop = (BoolOp)x.Bits(69, 71);
            Operand res = Const(0);

            for (int i = 0; i < 2; i++)
            {
                Operand cond = GetPredLogicalOp(context, bop, GetFPComparison(context, (FComp)x.Bits(76, 80), a[i], b[i]), p);
                Operand v = context.ConditionalSelect(cond, Const(x.Bit(71) ? 0x3c00 : 0xffff), Const(0));
                res = context.BitwiseOr(res, i == 0 ? v : context.ShiftLeft(v, Const(16)));
            }

            ASet(context, x, res);
        }

        // HMNMX2 Rd, a, b, P: each half's minimum where P (87..90) holds, else maximum.
        // .NAN (81): a NaN in a lane gives canonical NaN (0x7fff) there, not the other operand.
        // .BF16_V2 (85): bf16 lanes, compared as ordered integers (ABf16MinMax) so Metal cannot flush subnormals or reorder -0 / +0.
        public static void AHmnmx2(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            bool nan = x.Bit(81);
            bool bf16 = x.Bit(85);

            if (x.Bit(78) || x.Bit(82))
            {
                throw AFail(context, "HMNMX2 .F32 / .XORSIGN");
            }

            if (bf16 && x.Bit(80))
            {
                throw AFail(context, "HMNMX2 .BF16 .FTZ");
            }

            Operand p = APred(context, x, 87, 90);

            if (bf16)
            {
                (Operand[] fa, Operand[] fb) = AHalfSecond(context, x, bf16: true);
                Operand lo = ABf16MinMax(context, fa[0], fb[0], p, nan);
                Operand hi = ABf16MinMax(context, fa[1], fb[1], p, nan);

                ASet(context, x, context.BitwiseOr(context.ShiftRightU32(lo, Const(16)), context.BitwiseAnd(hi, Const(unchecked((int)0xffff0000)))));
                return;
            }

            if (!x.Bit(80))
            {
                (ASrc sa, ASrc sb, ASrc sc) = AAluSrcs(context, x, abs: false, neg: false);
                sa = sa.WithMods(x.Bit(72), x.Bit(73));
                ASrc slot32 = x.Form is 1 or 4 or 5 or 6 ? sb : sc;
                slot32 = slot32.Kind == AKind.Imm ? slot32 : slot32.WithMods(x.Bit(63), x.Bit(62));
                int swA = x.Bits(74, 76);
                int swB = slot32.Kind == AKind.Imm ? 0 : x.Bits(60, 62);
                if (swA != 1 && swB != 1)
                {
                    Operand oa = AGet(context, sa);
                    Operand ob = AGet(context, slot32);
                    if (!(oa.Type == OperandType.Constant && ob.Type == OperandType.Constant))
                    {
                        int flags = AHalf2Mod(sa, swA) | (AHalf2Mod(slot32, swB) << 4) | (nan ? (1 << 15) : 0);
                        ASet(context, x, context.Add(Instruction.Half2MinMax, Local(), oa, ob, p, Const(flags)));
                        return;
                    }
                }
            }

            (Operand[] a, Operand[] b) = AHalfFtz(context, x, AHalfSecond(context, x));
            Operand[] r = new Operand[2];

            for (int i = 0; i < 2; i++)
            {
                r[i] = FPMinMax(context, p, a[i], b[i]);
            }

            Operand res = context.PackHalf2x16(r[0], r[1]);

            if (nan)
            {
                // isnan survives Metal's relaxed math; set the lane's bits as integers so PackHalf2x16 does not rewrite 0x7fff to Metal's 0x7e00.
                for (int i = 0; i < 2; i++)
                {
                    Operand any = context.BitwiseOr(context.IsNan(a[i]), context.IsNan(b[i]));
                    Operand keep = Const(i == 0 ? unchecked((int)0xffff0000) : 0xffff);
                    res = context.ConditionalSelect(any, context.BitwiseOr(context.BitwiseAnd(res, keep), Const(0x7fff << (16 * i))), res);
                }
            }

            ASet(context, x, res);
        }

        // Minimum (P) or maximum of two bf16 lanes held as f32 bits (low half zero), in integer arithmetic so Metal cannot flush subnormals or reorder signed zeros:
        // flipping the magnitude bits of negative values orders all non-NaN floats as signed 32-bit integers, with -0 below +0 as on Orin.
        // Without .NAN a NaN operand gives the other operand and two give 0x7fff; with .NAN any NaN gives 0x7fff.
        private static Operand ABf16MinMax(EmitterContext context, Operand a, Operand b, Operand p, bool nanWins)
        {
            Operand Key(Operand v) => context.BitwiseExclusiveOr(v, context.ShiftRightU32(context.ShiftRightS32(v, Const(31)), Const(1)));
            Operand IsNan(Operand v) => context.ICompareGreaterUnsigned(context.BitwiseAnd(v, Const(0x7fffffff)), Const(0x7f800000));

            Operand ka = Key(a);
            Operand kb = Key(b);
            Operand pickA = p.Type == OperandType.Constant
                ? (p.Value != 0 ? context.ICompareLess(ka, kb) : context.ICompareGreater(ka, kb))
                : context.BitwiseExclusiveOr(context.ICompareLess(ka, kb), context.BitwiseNot(p));
            Operand r = context.ConditionalSelect(pickA, a, b);
            Operand aNan = IsNan(a);
            Operand bNan = IsNan(b);
            Operand canon = Const(0x7fff0000);

            if (nanWins)
            {
                return context.ConditionalSelect(context.BitwiseOr(aNan, bNan), canon, r);
            }

            r = context.ConditionalSelect(aNan, b, context.ConditionalSelect(bNan, a, r));

            return context.ConditionalSelect(context.BitwiseAnd(aNan, bNan), canon, r);
        }
    }
}
