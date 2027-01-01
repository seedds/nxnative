using System;
using Ryujinx.Graphics.Shader.Decoders;
using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using Ryujinx.Graphics.Shader.Translation;
using static Ryujinx.Graphics.Shader.Instructions.InstEmitAluHelper;
using static Ryujinx.Graphics.Shader.Instructions.InstEmitHelper;
using static Ryujinx.Graphics.Shader.IntermediateRepresentation.OperandHelper;

namespace Ryujinx.Graphics.Shader.Instructions
{
    delegate void AmpereAluRegistrar(int op9, InstName name, InstEmitter emitter, bool uniform = false, bool writesRd = true);
    delegate void AmpereRegistrar(int opcode, InstName name, InstEmitter emitter, InstProps props, bool uniform = false, bool writesRd = true, bool? uniformRd = null);

    // Ampere ALU, conversion, move and predicate instructions. Field positions: Mesa NAK sm70_encode.rs. The uniform-datapath forms (UIADD3, ULOP3, ...)
    // share the vector forms' code with uniform registers and predicates.
    static partial class InstEmit
    {
        public static void RegisterAmpereAlu(AmpereAluRegistrar alu, AmpereRegistrar x)
        {
            const InstProps N = InstProps.None;

            alu(0x021, InstName.Fadd, AFadd);
            alu(0x020, InstName.Fmul, AFmul);
            alu(0x023, InstName.Ffma, AFfma);
            alu(0x029, InstName.Dadd, ADadd);
            alu(0x028, InstName.Dmul, ADmul);
            alu(0x02b, InstName.Dfma, ADfma);
            alu(0x02a, InstName.Dsetp, ADsetp, writesRd: false);
            alu(0x009, InstName.Fmnmx, AFmnmx);
            alu(0x00a, InstName.Fset, AFset);
            alu(0x00b, InstName.Fsetp, AFsetp, writesRd: false);
            alu(0x008, InstName.Sel, AFsel);
            alu(0x108, InstName.Mufu, AMufu);
            alu(0x105, InstName.F2i, AF2i);
            alu(0x106, InstName.I2f, AI2f);
            alu(0x111, InstName.F2i, AF2i64);
            alu(0x112, InstName.I2f, AI2f64);
            alu(0x045, InstName.I2f, AI2fp);
            alu(0x107, InstName.F2f, AFrnd);
            alu(0x113, InstName.F2f, AFrnd);
            alu(0x104, InstName.F2f, AF2f);
            alu(0x110, InstName.F2f, AF2f);
            alu(0x03e, InstName.F2f, AF2fp);
            alu(0x043, InstName.F2i, AF2ip);
            alu(0x030, InstName.Hadd2, AHadd2);
            alu(0x032, InstName.Hmul2, AHmul2);
            alu(0x031, InstName.Hfma2, AHfma2);
            // HFMA2.MMA uses HFMA2's fields on the tensor pipe (opcode bit 2 differs). ptxas also uses -RZ * RZ + imm to load constants.
            alu(0x035, InstName.Hfma2, AHfma2);
            alu(0x002, InstName.Mov, AMov);
            alu(0x007, InstName.Sel, ASel);
            alu(0x087, InstName.Sel, ASel, uniform: true);
            alu(0x00c, InstName.Isetp, AIsetp, writesRd: false);
            alu(0x08c, InstName.Isetp, AIsetp, uniform: true, writesRd: false);
            alu(0x010, InstName.Iadd3, AIadd3);
            alu(0x090, InstName.Iadd3, AIadd3, uniform: true);
            alu(0x024, InstName.Imad, AImad);
            alu(0x0a4, InstName.Imad, AImad, uniform: true);
            alu(0x025, InstName.Imad, AImadWide);
            alu(0x027, InstName.Imad, AImadHi);
            alu(0x026, InstName.Idp, AIdp);
            alu(0x0a5, InstName.Imad, AImadWide, uniform: true);
            alu(0x012, InstName.Lop3, ALop3);
            alu(0x092, InstName.Lop3, ALop3, uniform: true);
            alu(0x019, InstName.Shf, AShf);
            alu(0x099, InstName.Shf, AShf, uniform: true);
            alu(0x011, InstName.Lea, ALea);
            alu(0x091, InstName.Lea, ALea, uniform: true);
            alu(0x017, InstName.Imnmx, AImnmx);
            alu(0x085, InstName.Imnmx, AImnmx, uniform: true);
            alu(0x013, InstName.I2i, AIabs);
            alu(0x038, InstName.I2i, AI2i);
            alu(0x016, InstName.Prmt, APrmt);
            alu(0x096, InstName.Prmt, APrmt, uniform: true);
            alu(0x109, InstName.Popc, APopc);
            alu(0x0bf, InstName.Popc, APopc, uniform: true);
            alu(0x100, InstName.Flo, AFlo);
            alu(0x0bd, InstName.Flo, AFlo, uniform: true);
            alu(0x101, InstName.Flo, ABrev);
            alu(0x0be, InstName.Flo, ABrev, uniform: true);
            alu(0x01a, InstName.Bfe, ASgxt);
            alu(0x09a, InstName.Bfe, ASgxt, uniform: true);
            alu(0x01b, InstName.Bfe, ABmsk);
            // UBMSK has register and immediate forms. Both use the uniform predicate and destination.
            x(0x29b, InstName.Bfe, ABmsk, N, uniform: true);
            x(0x89b, InstName.Bfe, ABmsk, N, uniform: true);
            alu(0x014, InstName.Vabsdiff, AVabsdiff);

            x(0x882, InstName.Mov, AUMov, N, uniform: true);
            x(0x883, InstName.P2r, AUp2ur, N, uniform: true);
            x(0xc82, InstName.Mov, AUMov, N, uniform: true);
            x(0x805, InstName.Cs2r, ACs2r, N);
            x(0x919, InstName.S2r, AS2r, N);
            x(0x925, InstName.Pixld, APixelCovered, N);
            x(0x9c3, InstName.S2r, AS2r, N, uniform: true);
            x(0x3c2, InstName.Mov, AR2ur, N, uniformRd: true);
            x(0xab9, InstName.Ldc, AUldc, N, uniform: true);
            x(0xabb, InstName.Ldc, AUldc, N, uniform: true);
            x(AmpereOpcodes.Ldc, InstName.Ldc, ALdc, N);
            x(0x582, InstName.Ldc, ALdcBindless, N);
            x(0x822, InstName.Fswzadd, AFswzadd, N);
            x(0x804, InstName.R2p, AR2p, N, writesRd: false);
            x(0x204, InstName.R2p, AR2p, N, writesRd: false);
            x(0x803, InstName.P2r, AP2r, N);
            x(0x203, InstName.P2r, AP2r, N);
            x(0x81c, InstName.Psetp, APlop3, N, writesRd: false);
            x(0x89c, InstName.Psetp, APlop3, N, uniform: true, writesRd: false);
            x(0x21f, InstName.Psetp, APlop3Sign, N, writesRd: false);
            x(0x80d, InstName.Isetp, AGuardCull, N, writesRd: false);
            x(0x806, InstName.Vote, AVote, N);
            x(0x886, InstName.Vote, AVote, N, uniformRd: true);
            x(0x389, InstName.Shfl, AShfl, N);
            x(0x589, InstName.Shfl, AShfl, N);
            x(0x989, InstName.Shfl, AShfl, N);
            x(0xf89, InstName.Shfl, AShfl, N);
        }

        private static bool AUniform(EmitterContext context) => AmpereTable.HasUniformGuard(new AmpereOp(context.CurrOp).Opcode);

        // ---- float ----

        public static void AFadd(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            (ASrc a, ASrc b) = ASecond(context, x);

            RoundMode mode = ARound(x);
            bool ftz = mode != RoundMode.Rn && x.Bit(80);
            Operand fa = FPFlushSigned(context, AFloat(context, a), ftz);
            Operand fb = FPFlushSigned(context, AFloat(context, b), ftz);
            Operand res = FPFlushSigned(context, FPAddRounded(context, mode, fa, fb), ftz);

            ASet(context, x, context.FPSaturate(res, x.Bit(77)));
        }

        public static void AFmul(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            (ASrc a, ASrc b) = ASecond(context, x);

            Operand fa = AFloat(context, a), fb = AFloat(context, b);
            RoundMode mode = ARound(x);

            // Bits 84..86: the product times 2^(v - 4) (4: no scale)
            int scale = x.Bits(84, 87);

            if (scale == 0)
            {
                throw AFail(context, "FMUL scale 0");
            }

            Operand scaleF = scale == 4 ? null : ConstF(scale > 4 ? (float)(1 << (scale - 4)) : 1f / (1 << (4 - scale)));
            Operand res;
            if (mode == RoundMode.Rn)
            {
                res = AFmz(context, x, fa, fb, context.FPMultiply(fa, fb), ConstF(0));
                if (scaleF != null)
                {
                    res = context.FPMultiply(res, scaleF);
                }
            }
            else if (mode == RoundMode.Rz && scaleF == null)
            {
                // Defer unscaled f32 FMUL.RZ until SSA so fragment-shader IPA perspective divides
                // can drop software .RZ emulation without affecting general sites.
                res = context.FPMultiply(fa, fb);
                if (res.AsgOp is Operation mulOp)
                {
                    mulOp.FmulRzFlags = FmulRzFlags.Deferred
                        | (x.Bit(80) ? FmulRzFlags.Ftz : FmulRzFlags.None)
                        | (x.Bit(76) ? FmulRzFlags.Fmz : FmulRzFlags.None);
                }
            }
            else
            {
                bool ftz = x.Bit(80);
                fa = FPFlushSigned(context, fa, ftz);
                fb = FPFlushSigned(context, fb, ftz);
                res = AFmz(context, x, fa, fb, FPMultiplyRounded(context, mode, fa, fb, scaleF), ConstF(0));
                res = FPFlushSigned(context, res, ftz);
            }

            ASet(context, x, context.FPSaturate(res, x.Bit(77)));
        }

        public static void AFfma(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            (ASrc a, ASrc b, ASrc c) = AAluSrcs(context, x);

            RoundMode mode = ARound(x);
            bool ftz = mode != RoundMode.Rn && x.Bit(80);
            Operand fa = FPFlushSigned(context, AFloat(context, a), ftz);
            Operand fb = FPFlushSigned(context, AFloat(context, b), ftz);
            Operand fc = FPFlushSigned(context, AFloat(context, c), ftz);
            Operand res = AFmz(context, x, fa, fb, FPFusedMultiplyAddRounded(context, mode, fa, fb, fc), fc);
            res = FPFlushSigned(context, res, ftz);

            ASet(context, x, context.FPSaturate(res, x.Bit(77)));
        }

        // ---- double ----
        // SM70+ FP64 ALU (Mesa NAK sm70_encode.rs: OpDMul 0x028, OpDAdd 0x029, OpDSetP 0x02a, OpDFma 0x02b).
        // Emits FP64 IR as Maxwell's Dadd / Dmul / Dfma / Dsetp do; dmsh_xlate lowers shaders declaring OpTypeFloat 64 to FP32 via DoubleToFloat for Metal.

        // DADD Rd, a, c: on SM70+ the second addend sits in slot C (Rc in form 1, imm/cbuf/ureg in forms 2/3/7; forms 4/5/6 use slot B if emitted).
        public static void ADadd(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            (ASrc a, ASrc b, ASrc c) = AAluSrcs(context, x);
            ASrc rhs = x.Form is 4 or 5 or 6 ? b : c;

            SetDest(context, context.FPAdd(ADouble(context, a), ADouble(context, rhs), Instruction.FP64), x.Rd, isFP64: true);
        }

        public static void ADmul(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            (ASrc a, ASrc b) = ASecond(context, x);

            SetDest(context, context.FPMultiply(ADouble(context, a), ADouble(context, b), Instruction.FP64), x.Rd, isFP64: true);
        }

        public static void ADfma(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            (ASrc a, ASrc b, ASrc c) = AAluSrcs(context, x);

            SetDest(context, context.FPFusedMultiplyAdd(ADouble(context, a), ADouble(context, b), ADouble(context, c), Instruction.FP64), x.Rd, isFP64: true);
        }

        // DSETP Pd0, Pd1, a, b, P: Pd0 = (a cmp b) bop P, Pd1 = !(a cmp b) bop P (bits 74..75 BoolOp, 76..79 FComp, 81..86 dest preds, 87..90 accum pred).
        public static void ADsetp(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            (ASrc a, ASrc b) = ASecond(context, x);

            Operand cmp = GetFPComparison(context, (FComp)x.Bits(76, 80), ADouble(context, a), ADouble(context, b), Instruction.FP64);
            Operand p = APred(context, x, 87, 90);
            BoolOp bop = (BoolOp)x.Bits(74, 76);

            ASetPredPair(context, x, GetPredLogicalOp(context, bop, cmp, p), GetPredLogicalOp(context, bop, context.BitwiseNot(cmp), p));
        }

        // FADD, FMUL, FFMA and 64-bit F2I / I2F use bits 78..79 for RN, RM, RP and RZ.
        private static RoundMode ARound(AmpereOp x) => (RoundMode)x.Bits(78, 80);

        // .FMZ (bit 76 of FMUL and FFMA, NAK's dnz): a product with a zero factor is zero, whatever the other factor (Direct3D 9's rule; Inf or NaN times 0 is 0, not NaN)
        private static Operand AFmz(EmitterContext context, AmpereOp x, Operand a, Operand b, Operand res, Operand zeroProduct) =>
            FPApplyFmz(context, x.Bit(76), a, b, res, zeroProduct);

        public static void AFmnmx(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            (ASrc a, ASrc b) = ASecond(context, x);

            Operand srcA = AFloat(context, a);
            Operand srcB = AFloat(context, b);

            // The predicate (87..90) picks the minimum where it holds
            Operand res = FPMinMax(context, APred(context, x, 87, 90), srcA, srcB);

            ASet(context, x, res);
        }

        // .FTZ (bit 80 of FSET and FSETP, after the comparison's 76..80, Mesa NAK's layout). Without it a sum of weights that NVIDIA flushes to zero passes a "!= 0" guard and its reciprocal
        // overflows: Mario Kart World's deferred lighting (635061c90d75a8d1) normalises its four depth-weighted half-resolution samples by 1 / sum only where sum != 0, and the NaN came out
        // of a min(x, 1.0) as a fully lit dot. The arithmetic's own .FTZ stays dropped: Metal has no denormal mode, and a flush on every FADD, FMUL and FFMA would cost far more than it can show.
        // Comparing against a normal non-zero constant skips the flush via FlushDenormalForCompare (every denormal compares identically to 0.0 against |c| >= FLT_MIN).

        // FSET Rd, a, b: 1.0 where (a cmp b) bop P (87..90) holds, else 0.0
        public static void AFset(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            (ASrc a, ASrc b) = ASecond(context, x);
            (Operand fa, Operand fb) = FlushDenormalForCompare(context, AFloat(context, a), AFloat(context, b), x.Bit(80));

            Operand res = GetFPComparison(context, (FComp)x.Bits(76, 80), fa, fb);
            res = GetPredLogicalOp(context, (BoolOp)x.Bits(74, 76), res, APred(context, x, 87, 90));

            ASet(context, x, context.ConditionalSelect(res, ConstF(1), Const(0)));
        }

        // FSETP Pd0, Pd1, a, b, P: Pd0 = (a cmp b) bop P, Pd1 = !(a cmp b) bop P
        public static void AFsetp(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            (ASrc a, ASrc b) = ASecond(context, x);
            (Operand fa, Operand fb) = FlushDenormalForCompare(context, AFloat(context, a), AFloat(context, b), x.Bit(80));

            Operand cmp = GetFPComparison(context, (FComp)x.Bits(76, 80), fa, fb);
            Operand p = APred(context, x, 87, 90);
            BoolOp bop = (BoolOp)x.Bits(74, 76);

            ASetPredPair(context, x, GetPredLogicalOp(context, bop, cmp, p), GetPredLogicalOp(context, bop, context.BitwiseNot(cmp), p));
        }

        public static void AFsel(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            (ASrc a, ASrc b) = ASecond(context, x);

            ASet(context, x, context.ConditionalSelect(APred(context, x, 87, 90), AFloat(context, a), AFloat(context, b)));
        }

        public static void AMufu(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);

            // .F16 (73): the source is the half 60..62 selects, and the result lands in the low 16 bits, as F2F's (the operation itself is computed in 32 bits, and the pack rounds it).
            // Splatoon Raiders' upscaler network (agl_ndsr.pck) takes powers of its packed halves with LOG2 and EXP2, then joins the results with PRMT 0x5410
            bool half = x.Bit(73);
            ASrc s = AOne(context, x);
            // MUFU.F16's bits 60..61 pick one half (nvdisasm: 0 .H0, 1 .H1), not a pair's swizzle (where 1 is .F32): the odd values read the high half, as they did
            Operand res = half ? AHalfLanes(context, s, (x.Bits(60, 62) & 1) != 0 ? 3 : 2)[0] : AFloat(context, s);

            if (half && x.Bits(74, 80) is 6 or 7)
            {
                throw AFail(context, "MUFU.F16 RCP64H / RSQ64H");
            }

            res = x.Bits(74, 80) switch
            {
                0 => context.FPCosine(ATurnsToRadians(context, res)),   // Volta and later: the argument is in turns (the compiler multiplies by 1 / 2pi first,
                1 => context.FPSine(ATurnsToRadians(context, res)),     // NAK lowers fsin / fcos the same way); Maxwell's came through RRO instead
                2 => context.FPExponentB2(res),
                3 => context.FPLogarithmB2(res),
                4 => context.FPReciprocal(res),
                5 => context.FPReciprocalSquareRoot(res),
                6 => context.UnpackDouble2x32High(context.FPReciprocal(context.PackDouble2x32(Const(0), res), Instruction.FP64)),
                7 => context.UnpackDouble2x32High(context.FPReciprocalSquareRoot(context.PackDouble2x32(Const(0), res), Instruction.FP64)),
                8 => context.FPSquareRoot(res),
                9 => context.FPHyperbolicTangent(res),
                int op => throw AFail(context, $"MUFU op {op}"),
            };

            ASet(context, x, half ? context.PackHalf2x16(res, ConstF(0f)) : res);
        }

        // MUFU.SIN / COS take turns and use only their fraction, so a large argument keeps an exact angle. t * 2pi in float rounds away that fraction (at 2^20 turns a step of 0.4 rad), and
        // Metal's fast sin / cos return 0 from about 2^20 turns on (both, so a rotation (cos, sin) collapses to the origin): Donkey Kong Bananza's SSAO (a6f04605183d9915) rotates its kernel by
        // 10 (3 (x mod y) + x y) / 2pi turns, past 2^20 where x y > 659,000, which at its full-size effects is a corner of the screen with no ambient occlusion. t - rint(t) is exact for
        // every float (|t| < 2^23 has the same exponent or a smaller one; at and past 2^23 every float is an integer and the fraction is 0) and lies in [-0.5, 0.5]: the angle is in [-pi, pi],
        // where fast sin / cos are accurate, and a small t stays itself (sin of a small angle is not moved to near 2pi). Infinity and NaN give NaN, as the hardware
        private static Operand ATurnsToRadians(EmitterContext context, Operand turns)
        {
            return context.FPMultiply(context.FPSubtract(turns, context.FPRound(turns)), ConstF(2f * MathF.PI));
        }

        // F2I: destination signed (72) and size (75..77, log2 bytes), rounding (78..80), source size (84..86); a half source is the half 60..62 selects, as F2F's (Pokemon Pokopia: 1,067 shaders)
        public static void AF2i(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            ASrc s = AOne(context, x);

            int srcSize = x.Bits(84, 86);

            if (srcSize is not (1 or 2))
            {
                throw AFail(context, "F2I from a float that is neither 16-bit nor 32-bit");
            }

            int size = x.Bits(75, 77);
            bool signed = x.Bit(72);

            if (size > 2)
            {
                throw AFail(context, $"F2I to a {8 << size}-bit integer");
            }

            IDstFmt dst = (IDstFmt)((signed ? 4 : 0) | System.Math.Max(size, 1));

            Operand src = AGet(context, s);

            if (srcSize == 1)
            {
                src = x.Bits(60, 62) is 1 or 3 ? context.UnpackHalf2x16High(src) : context.UnpackHalf2x16Low(src);
            }

            EmitF2I(context, DstFmt.F32, dst, (RoundMode2)x.Bits(78, 80), src, x.Rd, s.Abs, s.Neg);

            if (size == 0 && x.Rd != RegisterConsts.RegisterZeroIndex)
            {
                // 8 bits: the 16-bit conversion's result saturated to the byte's range
                Operand r = Register(x.Rd, RegisterType.Gpr);
                context.Copy(r, signed ? context.IClampS32(r, Const(-128), Const(127)) : context.IClampU32(r, Const(0), Const(255)));
            }
        }

        // I2F: source signed (74) and size (84..86), destination size (75..77), byte / half select of a narrow source (60..62)
        public static void AI2f(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            int srcSize = x.Bits(84, 86);
            int dstSize = x.Bits(75, 77);

            if (srcSize > 2 || dstSize is not 1 and not 2)
            {
                throw AFail(context, "I2F size");
            }

            // An immediate (form 4) fills 32..63, so it has no select: I2F.F16.S32 of -2 read the immediate's top bits as one (PRAGMATA: 3 compute shaders)
            int select = x.Form == 4 ? 0 : x.Bits(60, 62);

            if (select != 0 && srcSize == 2)
            {
                throw AFail(context, "I2F byte select of a 32-bit source");
            }

            ISrcFmt src = (ISrcFmt)((x.Bit(74) ? 4 : 0) | srcSize);
            int rnd = x.Bits(78, 80);

            // A 32-bit integer to a float with .RM / .RP / .RZ (78..79): the compiler's 32-bit division starts with I2F.U32.RP, so that its reciprocal estimate stays on
            // the side its correction step expects. Rounded to nearest, a value above 2^24 came out one ulp off in about half the cases
            if (srcSize == 2 && dstSize == 2 && rnd != 0)
            {
                bool signed = x.Bit(74);
                Operand v = AGet(context, AOne(context, x, neg: false, abs: false));
                Operand f = signed ? context.IConvertS32ToFP32(v) : context.IConvertU32ToFP32(v);
                // f is an integer value, exact back in 32 bits unless it rounded up to 2^31 (signed) or 2^32, where it is above v anyway
                Operand limit = ConstF(signed ? 2147483648f : 4294967296f);
                Operand big = context.BitwiseNot(context.FPCompareLess(f, limit));
                Operand back = signed ? context.FP32ConvertToS32(f) : context.FP32ConvertToU32(f);
                Operand gt = context.BitwiseOr(big, signed ? context.ICompareGreater(back, v) : context.ICompareGreaterUnsigned(back, v));
                Operand lt = context.BitwiseAnd(context.BitwiseNot(big), signed ? context.ICompareLess(back, v) : context.ICompareLessUnsigned(back, v));
                ASet(context, x, ADirected(context, rnd, f, gt, lt, signed ? context.ICompareLess(v, Const(0)) : null));
                return;
            }

            EmitI2F(context, src, (DstFmt)dstSize, AGet(context, AOne(context, x, neg: false, abs: false)), (ByteSel)(select * (srcSize == 1 ? 2 : 1)), x.Rd, false, false);
        }

        // A result r rounded to nearest, moved to the directed rounding .RM (1), .RP (2) or .RZ (3) asks for, from how it compares with the exact value: gt (r is above it),
        // lt (r is below it), neg (the value is negative; null: never). One step of a float's bits moves it to its neighbour of the same sign: + 1 away from zero, - 1 toward it.
        // An overflow rounded to infinity steps back to the largest finite value (NAK's hardware test: F2F.F16.F32.RZ of 65536 is 0x7bff)
        private static Operand ADirected(EmitterContext context, int rnd, Operand r, Operand gt, Operand lt, Operand neg)
        {
            Operand pos = neg == null ? null : context.BitwiseNot(neg);
            Operand And(Operand a, Operand b) => a == null || b == null ? null : context.BitwiseAnd(a, b);
            Operand away, toward;

            switch (rnd)
            {
                case 2: away = neg == null ? lt : And(lt, pos); toward = And(lt, neg); break;   // RP: below the value, step up
                case 1: away = And(gt, neg); toward = neg == null ? gt : And(gt, pos); break;   // RM: above the value, step down
                default: away = null; toward = neg == null ? gt : context.BitwiseOr(And(gt, pos), And(lt, neg)); break;   // RZ: larger in magnitude, step toward zero
            }

            if (away != null)
            {
                r = context.ConditionalSelect(away, context.IAdd(r, Const(1)), r);
            }

            if (toward != null)
            {
                r = context.ConditionalSelect(toward, context.IAdd(r, Const(-1)), r);
            }

            return r;
        }

        // F2I.S64 / .U64 Rd:Rd+1, b (F32): signed at 72, destination size at 75..76 (3 = 64-bit), .NTZ (NaN -> 0) at 77,
        // rounding at 78..79 (RN, RM, RP, RZ), .FTZ at 80, source size at 84..85 (2 = F32).
        // The compiler's 32-bit division takes its reciprocal through F2I.U64.TRUNC (Fire Emblem Fortune's Weave's
        // Lighting compute shaders), and cvt.rzi.s64.f32 emits F2I.S64.TRUNC. The IR has 32-bit integers and Metal's
        // fast math assumes no NaN or infinity, so build both result words from the float's bits: shift the 24-bit
        // significand into {hi, lo} for e >= 150, or round the dropped fraction below 2^23 per the encoded mode.
        // Out-of-range values (including +/-inf) saturate; NaN gives 0 with .NTZ and 0x8000000000000000 otherwise
        // (NVIDIA PTX ISA cvt rule, matching the Orin on F2I.S64.TRUNC).
        public static void AF2i64(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            ASrc s = AOne(context, x);
            int srcSize = x.Bits(84, 86);
            int dstSize = x.Bits(75, 77);

            if (srcSize == 3 && dstSize <= 2)
            {
                bool dstSigned = x.Bit(72);
                IDstFmt dst = (IDstFmt)((dstSigned ? 4 : 0) | System.Math.Max(dstSize, 1));
                EmitF2I(context, DstFmt.F64, dst, (RoundMode2)x.Bits(78, 80), ADouble(context, s), x.Rd, false, false);

                if (dstSize == 0 && x.Rd != RegisterConsts.RegisterZeroIndex)
                {
                    Operand r = Register(x.Rd, RegisterType.Gpr);
                    context.Copy(r, dstSigned ? context.IClampS32(r, Const(-128), Const(127)) : context.IClampU32(r, Const(0), Const(255)));
                }

                return;
            }

            if (srcSize is not (2 or 3) || dstSize != 3)
            {
                throw AFail(context, "F2I 64-bit size");
            }

            bool signed = x.Bit(72);
            bool ntz = x.Bit(77);
            bool ftz = srcSize == 2 && x.Bit(80);
            RoundMode mode = ARound(x);
            Operand Sel(Operand c, Operand t, Operand f) => context.ConditionalSelect(c, t, f);

            Operand bits;
            if (srcSize == 3)
            {
                bits = context.FP64ConvertToFP32(ADouble(context, s));
            }
            else
            {
                bits = AGet(context, s);
                if (s.Abs)
                {
                    bits = context.BitwiseAnd(bits, Const(0x7fffffff));
                }

                if (s.Neg)
                {
                    bits = context.BitwiseExclusiveOr(bits, Const(int.MinValue));
                }
            }

            Operand neg = context.ICompareLess(bits, Const(0));
            Operand e = context.BitwiseAnd(context.ShiftRightU32(bits, Const(23)), Const(0xff));
            Operand m = context.BitwiseAnd(bits, Const(0x7fffff));
            Operand zeroExp = context.ICompareEqual(e, Const(0));
            Operand nan = context.BitwiseAnd(context.ICompareEqual(e, Const(0xff)), context.ICompareNotEqual(m, Const(0)));
            Operand sig = Sel(zeroExp, ftz ? Const(0) : m, context.BitwiseOr(m, Const(0x800000)));

            // Magnitude is sig * 2^(max(e, 1) - 150). For e >= 150 it is an exact integer: shift sig left by
            // clamp(e - 150, 0, 40) across the two words while keeping every shift count in [0, 31].
            Operand left = context.IMinimumS32(context.IMaximumS32(context.ISubtract(e, Const(150)), Const(0)), Const(40));
            Operand leftLo = context.IMinimumS32(left, Const(31));
            Operand wide = context.ICompareGreaterOrEqual(left, Const(32));
            Operand bigLo = Sel(wide, Const(0), context.ShiftLeft(sig, leftLo));
            Operand bigHi = Sel(wide, context.ShiftLeft(sig, context.BitwiseAnd(left, Const(31))),
                context.ShiftRightU32(context.ShiftRightU32(sig, Const(1)), context.ISubtract(Const(31), leftLo)));

            // For e < 150, right = clamp(150 - e, 1, 31) splits sig into integer part ip and remainder rem of 2^right.
            // When 150 - e > 31 (including subnormals at e == 0), ip is 0 and rem == sig < 2^24 < half (2^30).
            Operand right = context.IMinimumS32(context.IMaximumS32(context.ISubtract(Const(150), e), Const(1)), Const(31));
            Operand ip = context.ShiftRightU32(sig, right);
            Operand smallLo = ip;
            if (mode != RoundMode.Rz)
            {
                Operand rem = context.ISubtract(sig, context.ShiftLeft(ip, right));
                Operand up;
                if (mode == RoundMode.Rn)
                {
                    Operand half = context.ShiftLeft(Const(1), context.ISubtract(right, Const(1)));
                    up = context.BitwiseOr(
                        context.ICompareGreaterUnsigned(rem, half),
                        context.BitwiseAnd(context.ICompareEqual(rem, half), context.ICompareNotEqual(context.BitwiseAnd(ip, Const(1)), Const(0))));
                }
                else
                {
                    Operand inexact = context.ICompareNotEqual(rem, Const(0));
                    up = context.BitwiseAnd(inexact, mode == RoundMode.Rm ? neg : context.BitwiseNot(neg));
                }

                smallLo = context.IAdd(ip, Sel(up, Const(1), Const(0)));
            }

            Operand big = context.ICompareGreaterOrEqual(e, Const(150));
            Operand lo = Sel(big, bigLo, smallLo);
            Operand hi = Sel(big, bigHi, Const(0));

            if (signed)
            {
                // Two's-complement negation of {hi, lo}; |x| >= 2^63 (e >= 190) saturates
                // (-2^63 itself equals the saturated minimum 0x8000000000000000).
                Operand nlo = context.INegate(lo);
                Operand nhi = Sel(context.ICompareEqual(lo, Const(0)), context.INegate(hi), context.BitwiseNot(hi));
                Operand over = context.ICompareGreaterOrEqual(e, Const(190));
                lo = Sel(over, Sel(neg, Const(0), Const(-1)), Sel(neg, nlo, lo));
                hi = Sel(over, Sel(neg, Const(int.MinValue), Const(int.MaxValue)), Sel(neg, nhi, hi));
            }
            else
            {
                // Negatives saturate to 0; >= 2^64 (e >= 191) saturates to all ones.
                Operand over = context.ICompareGreaterOrEqual(e, Const(191));
                lo = Sel(neg, Const(0), Sel(over, Const(-1), lo));
                hi = Sel(neg, Const(0), Sel(over, Const(-1), hi));
            }

            lo = Sel(nan, Const(0), lo);
            hi = Sel(nan, ntz ? Const(0) : Const(int.MinValue), hi);

            if (x.Rd < RegisterConsts.RegisterZeroIndex)
            {
                context.Copy(Register(x.Rd, RegisterType.Gpr), lo);
            }

            if (x.Rd + 1 < RegisterConsts.RegisterZeroIndex)
            {
                context.Copy(Register(x.Rd + 1, RegisterType.Gpr), hi);
            }
        }

        // I2F.F32 Rd, b takes a 64-bit integer source (a register pair b:b+1, a uniform register pair, or two words of a constant buffer), low word first.
        // Bit 74 selects a signed source.
        // Normalize its magnitude using 32-bit integer operations, then round once using the 24 retained
        // bits, the round bit and the sticky bits. Converting each word to float loses information before
        // the sum, especially when the words nearly cancel for a negative source.
        public static void AI2f64(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            int srcSize = x.Bits(84, 86);
            int dstSize = x.Bits(75, 77);

            if (srcSize <= 2 && dstSize == 3)
            {
                int select = x.Form == 4 ? 0 : x.Bits(60, 62);

                if (select != 0 && srcSize == 2)
                {
                    throw AFail(context, "I2F byte select of a 32-bit source");
                }

                ISrcFmt src = (ISrcFmt)((x.Bit(74) ? 4 : 0) | srcSize);
                EmitI2F(context, src, DstFmt.F64, AGet(context, AOne(context, x, neg: false, abs: false)), (ByteSel)(select * (srcSize == 1 ? 2 : 1)), x.Rd, false, false);
                return;
            }

            RoundMode mode = ARound(x);

            if (srcSize != 3 || dstSize is not (2 or 3))
            {
                throw AFail(context, "I2F from 64 bits to something other than an F32 or F64");
            }

            // The source as the other 64-bit operands take theirs: a register pair, a uniform register pair, or two words of a constant buffer, low word first
            // (Tears of the Kingdom Switch 2 Edition's movie upscaler f5aa4f8bf92f407b +0x900: I2F.F32.U64.RP R3, c[1][0]). A 32-bit immediate as a 64-bit integer
            // source is not seen (the compiler moves a 64-bit constant through a register pair or a buffer), so its meaning is not guessed.
            ASrc source = AOne(context, x, neg: false, abs: false);

            if (source.Kind == AKind.Imm)
            {
                throw AFail(context, "I2F from a 64-bit immediate");
            }

            Operand lo = AGet(context, source);
            Operand hi = AGetHigh(context, source);
            Operand neg = null;

            if (x.Bit(74))
            {
                // The magnitude of a negative value: the 64-bit two's complement, with the carry out of the low word when it is zero. -2^63 stays 2^63 read unsigned
                neg = context.ICompareLess(hi, Const(0));
                Operand nhi = context.ConditionalSelect(context.ICompareEqual(lo, Const(0)), context.INegate(hi), context.BitwiseNot(hi));
                hi = context.ConditionalSelect(neg, nhi, hi);
                lo = context.ConditionalSelect(neg, context.INegate(lo), lo);
            }

            Operand highIsZero = context.ICompareEqual(hi, Const(0));
            Operand top = context.ConditionalSelect(highIsZero, lo, hi);
            Operand bottom = context.ConditionalSelect(highIsZero, Const(0), lo);

            // Setting bit 0 keeps both shift counts in [0, 31] even for zero and leaves
            // the leading bit of nonzero values in place. Split the cross-word shift into
            // two parts so a shift of 32 at the word boundary is also avoided.
            Operand leadingBit = context.FindMSBU32(context.BitwiseOr(top, Const(1)));
            Operand shift = context.ISubtract(Const(31), leadingBit);
            Operand normalizedHigh = context.BitwiseOr(
                context.ShiftLeft(top, shift), context.ShiftRightU32(context.ShiftRightU32(bottom, Const(1)), leadingBit));
            Operand normalizedLow = context.ShiftLeft(bottom, shift);

            // The retained leading one adds one to the exponent field, so start the
            // bias at 126. A carry from rounding increments the exponent as well.
            Operand exponent = context.IAdd(leadingBit, context.ConditionalSelect(highIsZero, Const(126), Const(126 + 32)));
            Operand bits = context.IAdd(context.ShiftLeft(exponent, Const(23)), context.ShiftRightU32(normalizedHigh, Const(8)));
            Operand lowIsNonzero = context.ICompareNotEqual(normalizedLow, Const(0));
            Operand increment = null;

            if (mode == RoundMode.Rn)
            {
                // Round up when bit 7 is set and either a sticky bit is set or bit 8 is odd.
                Operand roundBit = context.ICompareNotEqual(context.BitwiseAnd(normalizedHigh, Const(0x80)), Const(0));
                Operand rest = context.BitwiseOr(
                    context.ICompareNotEqual(context.BitwiseAnd(normalizedHigh, Const(0x17f)), Const(0)), lowIsNonzero);
                increment = context.BitwiseAnd(roundBit, rest);
            }
            else if (mode != RoundMode.Rz)
            {
                // RM rounds the magnitude up for a negative value, RP for a positive one.
                Operand inexact = context.BitwiseOr(
                    context.ICompareNotEqual(context.BitwiseAnd(normalizedHigh, Const(0xff)), Const(0)), lowIsNonzero);
                increment = mode == RoundMode.Rm
                    ? (neg == null ? null : context.BitwiseAnd(inexact, neg))
                    : (neg == null ? inexact : context.BitwiseAnd(inexact, context.BitwiseNot(neg)));
            }

            if (increment != null)
            {
                bits = context.ConditionalSelect(increment, context.IAdd(bits, Const(1)), bits);
            }

            if (neg != null)
            {
                bits = context.BitwiseOr(bits, context.ConditionalSelect(neg, Const(unchecked((int)0x80000000)), Const(0)));
            }

            // Zero has no leading one and must bypass the assembled exponent.
            Operand result = context.ConditionalSelect(context.ICompareEqual(top, Const(0)), Const(0), bits);

            if (dstSize == 3)
            {
                SetDest(context, context.FP32ConvertToFP64(result), x.Rd, isFP64: true);
            }
            else
            {
                ASet(context, x, result);
            }
        }

        // I2FP.F32.S32 / .U32: signed at 74
        public static void AI2fp(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            Operand src = AGet(context, AOne(context, x, neg: false, abs: false));

            ASet(context, x, x.Bit(74) ? context.IConvertS32ToFP32(src) : context.IConvertU32ToFP32(src));
        }

        // FRND: a float rounded to an integer value (78..80: nearest even, floor, ceiling, truncation).
        // SM70+ uses 0x107 for <= 32-bit and 0x113 for 64-bit (Mesa NAK OpFRnd).
        // FRND.F16 (both sizes 1): the half 60..62 selects, as F2F's, and the result in the low 16 bits. The rounding is done in 32 bits and packed: an integer value of a half's
        // range is a half (every half from 2^10 up is an integer, and an integer below 2^11 has 11 significant bits), so the pack is exact (PRAGMATA: 65 shaders)
        public static void AFrnd(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            int size = x.Bits(84, 86);

            if (size is not (1 or 2 or 3) || x.Bits(75, 77) != size)
            {
                throw AFail(context, "FRND of a float that is not 16-bit, 32-bit or 64-bit, or to another size");
            }

            ASrc s = AOne(context, x);
            Operand src;
            Instruction fpType = size == 3 ? Instruction.FP64 : Instruction.FP32;

            if (size == 1)
            {
                src = AGet(context, s);
                src = context.FPAbsNeg(x.Bits(60, 62) is 1 or 3 ? context.UnpackHalf2x16High(src) : context.UnpackHalf2x16Low(src), s.Abs, s.Neg);
            }
            else if (size == 3)
            {
                src = ADouble(context, s);
            }
            else
            {
                src = AFloat(context, s);
            }

            Operand res = x.Bits(78, 80) switch
            {
                0 => context.FPRound(src, fpType),
                1 => context.FPFloor(src, fpType),
                2 => context.FPCeiling(src, fpType),
                _ => context.FPTruncate(src, fpType),
            };

            if (size == 3)
            {
                SetDest(context, res, x.Rd, isFP64: true);
            }
            else
            {
                ASet(context, x, size == 1 ? context.PackHalf2x16(res, ConstF(0f)) : res);
            }
        }

        // F2F: between half, single and double precision (sizes as F2I); a half lands in the low 16 bits.
        // SM70+ uses 0x104 when both sizes are <= 32-bit and 0x110 when either is 64-bit (Mesa NAK OpF2F; TotK Switch 2 Edition 0400F2C0115B6001: 185 shaders).
        public static void AF2f(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            ASrc s = AOne(context, x);
            int srcSize = x.Bits(84, 86);
            int dstSize = x.Bits(75, 77);

            if (srcSize is < 1 or > 3 || dstSize is < 1 or > 3)
            {
                throw AFail(context, "F2F size");
            }

            Operand src;
            bool abs = s.Abs, neg = s.Neg;

            if (srcSize == 1)
            {
                src = AGet(context, s);
                src = x.Bits(60, 62) is 1 or 3 ? context.UnpackHalf2x16High(src) : context.UnpackHalf2x16Low(src);
                srcSize = 2;
            }
            else if (srcSize == 3)
            {
                src = ADouble(context, s);
                abs = false;
                neg = false;

                if (dstSize == 1)
                {
                    src = context.FP64ConvertToFP32(src);
                    srcSize = 2;
                }
            }
            else
            {
                src = AGet(context, s);
            }

            EmitF2F(context, (DstFmt)srcSize, (DstFmt)dstSize, IntegerRound.Pass, src, x.Rd, abs, neg, false);

            // F2F.F16.F32 .RM / .RP / .RZ (78..79): the pack rounds to nearest; the half read back (exact in 32 bits) tells which side of the float it fell.
            // The read goes through a mask: the optimizer takes an unpack of a pack for the packed float itself (PropagatePack), which would skip the rounding
            int rnd = x.Bits(78, 80);

            if (srcSize == 2 && dstSize == 1 && rnd != 0 && x.Rd != RegisterConsts.RegisterZeroIndex)
            {
                Operand f = context.FPAbsNeg(src, abs, neg);
                Operand rd = Register(x.Rd, RegisterType.Gpr);
                Operand back = context.UnpackHalf2x16Low(context.BitwiseAnd(rd, Const(0xffff)));
                Operand res = ADirected(context, rnd, rd, context.FPCompareLess(f, back), context.FPCompareLess(back, f), context.FPCompareLess(f, ConstF(0f)));
                context.Copy(rd, res);
            }
        }

        // F2FP.F16.F32.PACK_AB Rd, a, b: a to the high half, b to the low one.
        // .MERGE_C (78): a is not read; b to the low half, the low half of c to the high one. The compiler builds a half pair in two steps, high component first: Pokemon Pokopia's 22,886
        // shaders have F2FP.MERGE_C Rd, RZ, c[3][word + 1], RZ then F2FP.MERGE_C Rd, RZ, c[3][word], Rd, with RZ in a every time (Mesa's NAK documents the same behaviour for OpF2FP)
        public static void AF2fp(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);

            if (x.Bit(72))
            {
                throw AFail(context, "F2FP bit 72");
            }

            (ASrc a, ASrc b) = ASecond(context, x, abs: false);

            if (x.Bit(78))
            {
                Operand low = context.PackHalf2x16(AFloat(context, b), ConstF(0f));
                Operand high = context.ShiftLeft(Register(x.Rc, RegisterType.Gpr), Const(16));

                ASet(context, x, context.BitwiseOr(high, low), AUniform(context));
                return;
            }

            // Keep the original operand order for the plain half pack.
            Operand fb = AFloat(context, b);
            Operand fa = AFloat(context, a);
            bool relu = x.Bit(75);
            bool towardZero = x.Bits(79, 81) == (int)RoundMode.Rz;

            if (relu)
            {
                fb = AF2fpRelu(context, fb);
                fa = AF2fpRelu(context, fa);
            }

            if (x.Bit(76))
            {
                Operand high = context.ShiftLeft(AF2fpBf16(context, fa, towardZero), Const(16));

                ASet(context, x, context.BitwiseOr(high, AF2fpBf16(context, fb, towardZero)), AUniform(context));
                return;
            }

            Operand packed = context.PackHalf2x16(fb, fa);

            if (towardZero || relu)
            {
                Operand low = AF2fpHalf(context, fb, context.BitwiseAnd(packed, Const(0xffff)), towardZero, relu);
                Operand high = AF2fpHalf(context, fa, context.ShiftRightU32(packed, Const(16)), towardZero, relu);
                packed = context.BitwiseOr(context.ShiftLeft(high, Const(16)), low);
            }

            ASet(context, x, packed, AUniform(context));
        }

        private static Operand AF2fpRelu(EmitterContext context, Operand f)
        {
            // Clamp -0 through -inf to +0 and leave a NaN for the packer to canonicalize.
            Operand neg = context.ICompareGreaterOrEqualUnsigned(f, Const(unchecked((int)0x80000000)));
            Operand notNan = context.ICompareLessOrEqualUnsigned(f, Const(unchecked((int)0xff800000)));

            return context.ConditionalSelect(context.BitwiseAnd(neg, notNan), Const(0), f);
        }

        private static Operand AF2fpBf16(EmitterContext context, Operand f, bool towardZero)
        {
            Operand nan = context.ICompareGreaterUnsigned(context.BitwiseAnd(f, Const(0x7fffffff)), Const(0x7f800000));

            if (!towardZero)
            {
                // The retained low bit lets a midpoint increment exactly when it is odd.
                Operand odd = context.BitwiseAnd(context.ShiftRightU32(f, Const(16)), Const(1));
                f = context.IAdd(f, context.IAdd(odd, Const(0x7fff)));
            }

            return context.ConditionalSelect(nan, Const(0x7fff), context.ShiftRightU32(f, Const(16)));
        }

        private static Operand AF2fpHalf(EmitterContext context, Operand f, Operand half, bool towardZero, bool relu)
        {
            Operand magnitude = context.BitwiseAnd(f, Const(0x7fffffff));

            if (towardZero)
            {
                // Widen the rounded magnitude exactly and compare float bits as unsigned
                // integers. Step back only if a finite input rounded away from zero.
                // The mask also prevents the pack/unpack optimizer from skipping the rounding.
                Operand nearest = context.UnpackHalf2x16Low(context.BitwiseAnd(half, Const(0x7fff)));
                Operand away = context.BitwiseAnd(context.ICompareLessUnsigned(magnitude, Const(0x7f800000)),
                    context.ICompareGreaterUnsigned(nearest, magnitude));
                half = context.ConditionalSelect(away, context.IAdd(half, Const(-1)), half);
            }

            if (relu)
            {
                Operand nan = context.ICompareGreaterUnsigned(magnitude, Const(0x7f800000));
                half = context.ConditionalSelect(nan, Const(0x7fff), half);
            }

            return half;
        }

        // F2IP.U8 Rd, a, b: a and b to saturated bytes, a in byte 1 and b in byte 0, like F2FP's halves; bits 78..79 the rounding, as F2I's. Ocarina of Time's FoliageShader writes colour with it
        // (x * 255 for two pairs, then PRMT.5410 into one word), and its foliage mesh shaders take one byte at a time (RZ, x, truncating), then shift it into place. Bits 72..77 other than 4 and a
        // register in c have not been met
        public static void AF2ip(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);

            if (x.Bits(72, 78) != 4 || x.Rc != RegisterConsts.RegisterZeroIndex)
            {
                throw AFail(context, "F2IP form");
            }

            (ASrc a, ASrc b) = ASecond(context, x, abs: false);
            RoundMode2 mode = (RoundMode2)x.Bits(78, 80);

            Operand Byte(Operand f)
            {
                f = mode switch
                {
                    RoundMode2.Round => context.FPRound(f, Instruction.FP32),
                    RoundMode2.Floor => context.FPFloor(f, Instruction.FP32),
                    RoundMode2.Ceil => context.FPCeiling(f, Instruction.FP32),
                    _ => context.FPTruncate(f, Instruction.FP32),
                };

                return context.FP32ConvertToU32(context.FPMinimum(context.FPMaximum(f, ConstF(0f)), ConstF(255f)));
            }

            ASet(context, x, context.BitwiseOr(context.ShiftLeft(Byte(AFloat(context, a)), Const(8)), Byte(AFloat(context, b))), AUniform(context));
        }

        // ---- packed halves ----

        // A half-pair operand's two lanes after its swizzle (0 as is, 1 .F32: the 32-bit float itself in both lanes, 2 low twice, 3 high twice), abs / neg applied.
        // A constant has its swizzle too (bits 60..61 in the 32 slot, nvdisasm: c[0x0] [0x168].H0_H0); only an immediate has none (those bits are its own).
        // A bf16 lane (.BF16_V2) is the high half of an f32, so it unpacks with a shift (low) or a mask (high), and applies abs / neg on integer bits so Metal cannot flush subnormals.
        private static Operand[] AHalfLanes(EmitterContext context, ASrc s, int swizzle, bool bf16 = false)
        {
            Operand v = AGet(context, s);
            Operand lo, hi;

            Operand Low() => bf16 ? context.ShiftLeft(v, Const(16)) : context.UnpackHalf2x16Low(v);
            Operand High() => bf16 ? context.BitwiseAnd(v, Const(unchecked((int)0xffff0000))) : context.UnpackHalf2x16High(v);

            if (s.Kind == AKind.Imm || swizzle == 0)
            {
                lo = Low();
                hi = High();
            }
            else if (swizzle == 1)
            {
                if (bf16)
                {
                    throw AFail(context, "BF16 .F32 source swizzle");
                }

                lo = hi = v;
            }
            else if (swizzle == 3)
            {
                lo = hi = High();
            }
            else
            {
                lo = hi = Low();
            }

            if (bf16)
            {
                Operand AbsNeg(Operand lane)
                {
                    if (s.Abs && s.Neg)
                    {
                        return context.BitwiseOr(lane, Const(unchecked((int)0x80000000)));
                    }

                    if (s.Abs)
                    {
                        return context.BitwiseAnd(lane, Const(0x7fffffff));
                    }

                    if (s.Neg)
                    {
                        return context.BitwiseExclusiveOr(lane, Const(unchecked((int)0x80000000)));
                    }

                    return lane;
                }

                return [AbsNeg(lo), AbsNeg(hi)];
            }

            return [context.FPAbsNeg(lo, s.Abs, s.Neg), context.FPAbsNeg(hi, s.Abs, s.Neg)];
        }

        // The swizzle fields: A 74..76, B (in the 32 slot) 60..62, C (in the 64 slot) 81..83. Half-pair ops keep A's abs / neg at 73 / 72, C's at 83 / 84.
        private static (Operand[] A, Operand[] B, Operand[] C, bool AllHalf) AHalfSrcs(EmitterContext context, AmpereOp x)
        {
            (ASrc a, ASrc b, ASrc c) = AAluSrcs(context, x, abs: false, neg: false);

            a = a.WithMods(x.Bit(72), x.Bit(73));
            bool bIn32 = x.Form is 1 or 4 or 5 or 6;
            ASrc slot32 = bIn32 ? b : c;
            ASrc slot64 = bIn32 ? c : b;
            // An immediate has no modifiers: bits 62 and 63 are its own, and they would flip the sign of a negative constant
            slot32 = slot32.Kind == AKind.Imm ? slot32 : slot32.WithMods(x.Bit(63), x.Bit(62));
            slot64 = slot64.WithMods(x.Bit(84), x.Bit(83));

            int swizzleA = x.Bits(74, 76);
            int swizzle32 = x.Bits(60, 62);
            int swizzle64 = x.Bits(81, 83);
            Operand[] ha = AHalfLanes(context, a, swizzleA);
            Operand[] h32 = AHalfLanes(context, slot32, swizzle32);
            Operand[] h64 = AHalfLanes(context, slot64, swizzle64);
            bool allHalf = swizzleA != 1 && (slot32.Kind == AKind.Imm || swizzle32 != 1) && swizzle64 != 1;

            return bIn32 ? (ha, h32, h64, allHalf) : (ha, h64, h32, allHalf);
        }

        // The sources of a two-source half-pair operation, as ASecond: the second is B in forms 1, 4, 5, 6 and C in forms 2, 3, 7, where B would be the unused register field at 64.
        // Decode only A and the 32-bit slot so unused bits 81..83 (which HMNMX2 uses for .NAN / .XORSIGN) are not read as a third-operand swizzle.
        // Pokemon Pokopia's bilateral blur steps its loop with HADD2 Rd, Rd, imm: reading that field instead stepped by the bits of whatever R0 held, and hung the GPU
        private static (Operand[] A, Operand[] B) AHalfSecond(EmitterContext context, AmpereOp x, bool bf16 = false)
        {
            (ASrc a, ASrc b, ASrc c) = AAluSrcs(context, x, abs: false, neg: false);

            a = a.WithMods(x.Bit(72), x.Bit(73));
            ASrc slot32 = x.Form is 1 or 4 or 5 or 6 ? b : c;
            slot32 = slot32.Kind == AKind.Imm ? slot32 : slot32.WithMods(x.Bit(63), x.Bit(62));

            return (AHalfLanes(context, a, x.Bits(74, 76), bf16), AHalfLanes(context, slot32, x.Bits(60, 62), bf16));
        }

        // .FTZ (80) of the half-pair arithmetic (HADD2, HMUL2, HFMA2), compares (HSETP2, HSET2) and HMNMX2: a subnormal half reads as a zero of its own sign. The lanes are unpacked to 32 bits,
        // where a half's subnormals are normal floats, so FlushDenormal's bound would never flush them: the half's own bound is 2^-14. Unlike f32 (AFtz), Metal keeps f16 subnormals and
        // so does its half conversion: HMUL2.FTZ of the subnormal 0x03ff and +Inf is NaN on NVIDIA (0 * Inf), not Inf
        private static Operand[] AHalfFlush(EmitterContext context, Operand[] v)
        {
            Operand[] r = new Operand[v.Length];

            for (int i = 0; i < v.Length; i++)
            {
                Operand l = v[i];

                if (l.Type == OperandType.Constant)
                {
                    r[i] = Math.Abs(l.AsFloat()) < 6.1035156e-05f ? Const(l.Value & int.MinValue) : l;
                }
                else
                {
                    r[i] = context.ConditionalSelect(context.FPCompareLess(context.FPAbsolute(l), ConstF(6.1035156e-05f)), context.BitwiseAnd(l, Const(int.MinValue)), l);
                }
            }

            return r;
        }

        private static (Operand[] A, Operand[] B) AHalfFtz(EmitterContext context, AmpereOp x, (Operand[] A, Operand[] B) src)
        {
            return x.Bit(80) ? (AHalfFlush(context, src.A), AHalfFlush(context, src.B)) : src;
        }

        // The result: two halves packed, or with .F32 (78) the low lane as one float. HFMA2 / HFMA2.MMA / HMUL2 (sm_86): .RELU (79) clamps negatives but keeps NaN; .BF16_V2 (85)
        // is not handled. .FTZ (80) flushes a subnormal result lane to a zero of its sign after rounding to half, as the Orin does (HMUL2.FTZ of 0x3555 and 0x8608 is -0, not 0x8203);
        // the .F32 result is a float, whose subnormals Metal flushes itself
        private static void AHalfResult(EmitterContext context, AmpereOp x, Operand lo, Operand hi)
        {
            bool sat = x.Bit(77);

            if (x.Bit(85))
            {
                throw AFail(context, "BF16 half pair");
            }

            if (x.Bit(79) && (x.Opcode & 0x1ff) is 0x031 or 0x032 or 0x035)
            {
                // RELU retains NaN, unlike SAT. Metal's plain maximum with zero would discard it.
                lo = context.ConditionalSelect(context.IsNan(lo), lo, context.FPMaximum(lo, ConstF(0)));
                hi = context.ConditionalSelect(context.IsNan(hi), hi, context.FPMaximum(hi, ConstF(0)));
            }

            if (x.Bit(78))
            {
                ASet(context, x, context.FPSaturate(lo, sat));
                return;
            }

            Operand res = context.PackHalf2x16(context.FPSaturate(lo, sat), context.FPSaturate(hi, sat));

            if (x.Bit(80))
            {
                // A lane whose exponent field is zero keeps only its sign
                Operand loSub = context.ICompareEqual(context.BitwiseAnd(res, Const(0x7c00)), Const(0));
                Operand hiSub = context.ICompareEqual(context.BitwiseAnd(res, Const(0x7c000000)), Const(0));
                Operand keep = context.BitwiseAnd(context.ConditionalSelect(loSub, Const(unchecked((int)0xfffffc00)), Const(-1)), context.ConditionalSelect(hiSub, Const(unchecked((int)0xfc00ffff)), Const(-1)));
                res = context.BitwiseAnd(res, keep);
            }

            ASet(context, x, res);
        }

        private static int AHalf2Mod(ASrc s, int swizzle)
        {
            int sw = s.Kind == AKind.Imm ? 0 : swizzle;
            return (sw & 3) | (s.Abs ? 4 : 0) | (s.Neg ? 8 : 0);
        }

        private static bool ATryHalf2Binary(EmitterContext context, AmpereOp x, Instruction inst)
        {
            if (x.Bit(85) || x.Bit(80) || x.Bit(78))
            {
                return false;
            }

            (ASrc a, ASrc b, ASrc c) = AAluSrcs(context, x, abs: false, neg: false);
            a = a.WithMods(x.Bit(72), x.Bit(73));
            ASrc slot32 = x.Form is 1 or 4 or 5 or 6 ? b : c;
            slot32 = slot32.Kind == AKind.Imm ? slot32 : slot32.WithMods(x.Bit(63), x.Bit(62));
            int swA = x.Bits(74, 76);
            int swB = slot32.Kind == AKind.Imm ? 0 : x.Bits(60, 62);
            if (swA == 1 || swB == 1)
            {
                return false;
            }

            Operand oa = AGet(context, a);
            Operand ob = AGet(context, slot32);
            if (oa.Type == OperandType.Constant && ob.Type == OperandType.Constant)
            {
                return false;
            }

            int flags = AHalf2Mod(a, swA) | (AHalf2Mod(slot32, swB) << 4);
            if (x.Bit(77))
            {
                flags |= 1 << 12;
            }

            if (x.Bit(79) && (x.Opcode & 0x1ff) is 0x031 or 0x032 or 0x035)
            {
                flags |= 1 << 13;
            }

            ASet(context, x, context.Add(inst, Local(), oa, ob, Const(flags)));
            return true;
        }

        public static void AHadd2(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            if (ATryHalf2Binary(context, x, Instruction.Half2Add))
            {
                return;
            }

            (Operand[] a, Operand[] b) = AHalfFtz(context, x, AHalfSecond(context, x));

            AHalfResult(context, x, context.FPAdd(a[0], b[0]), context.FPAdd(a[1], b[1]));
        }

        public static void AHmul2(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            if (ATryHalf2Binary(context, x, Instruction.Half2Mul))
            {
                return;
            }

            (Operand[] a, Operand[] b) = AHalfFtz(context, x, AHalfSecond(context, x));

            AHalfResult(context, x, context.FPMultiply(a[0], b[0]), context.FPMultiply(a[1], b[1]));
        }

        public static void AHfma2(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            if (!x.Bit(85) && !x.Bit(80) && !x.Bit(78))
            {
                (ASrc a, ASrc b, ASrc c) = AAluSrcs(context, x, abs: false, neg: false);
                a = a.WithMods(x.Bit(72), x.Bit(73));
                bool bIn32 = x.Form is 1 or 4 or 5 or 6;
                ASrc slot32 = bIn32 ? b : c;
                ASrc slot64 = bIn32 ? c : b;
                slot32 = slot32.Kind == AKind.Imm ? slot32 : slot32.WithMods(x.Bit(63), x.Bit(62));
                slot64 = slot64.WithMods(x.Bit(84), x.Bit(83));
                int swA = x.Bits(74, 76);
                int sw32 = slot32.Kind == AKind.Imm ? 0 : x.Bits(60, 62);
                int sw64 = x.Bits(81, 83);
                if (swA != 1 && sw32 != 1 && sw64 != 1)
                {
                    (ASrc sb, int swB, ASrc sc, int swC) = bIn32 ? (slot32, sw32, slot64, sw64) : (slot64, sw64, slot32, sw32);
                    Operand oa = AGet(context, a);
                    Operand ob = AGet(context, sb);
                    Operand oc = AGet(context, sc);
                    if (!(oa.Type == OperandType.Constant && ob.Type == OperandType.Constant && oc.Type == OperandType.Constant))
                    {
                        int flags = AHalf2Mod(a, swA) | (AHalf2Mod(sb, swB) << 4) | (AHalf2Mod(sc, swC) << 8);
                        if (x.Bit(77))
                        {
                            flags |= 1 << 12;
                        }

                        if (x.Bit(79))
                        {
                            flags |= 1 << 13;
                        }

                        if (x.Bit(86))
                        {
                            flags |= 1 << 14;
                        }

                        ASet(context, x, context.Add(Instruction.Half2Fma, Local(), oa, ob, oc, Const(flags)));
                        return;
                    }
                }
            }

            (Operand[] a2, Operand[] b2, Operand[] c2, bool allHalf) = AHalfSrcs(context, x);

            if (x.Bit(80))
            {
                (a2, b2, c2) = (AHalfFlush(context, a2), AHalfFlush(context, b2), AHalfFlush(context, c2));
            }

            // .H0_NH1 (86), named high lane first: the high lane reads B's low half, the low lane B's high half negated (a rotation by 90 degrees, what cross products and 2D rotations need).
            // Pokemon Pokopia's sun shadow mask crosses its two lanes without it (the shadow against the cloud map rather than the cascade fade), which lights cave floors and drops cloud shadows
            if (x.Bit(86))
            {
                b2 = [context.FPNegate(b2[1]), b2[0]];
            }

            // For packed half operands and results, round the exact FMA straight to half.
            // A .F32 operand or destination goes through the full-width path.
            bool roundToHalf = allHalf && !x.Bit(78);
            Operand Fma(int lane) => roundToHalf
                ? context.Add(Instruction.HalfFusedMultiplyAdd, Local(), a2[lane], b2[lane], c2[lane])
                : context.FPFusedMultiplyAdd(a2[lane], b2[lane], c2[lane]);

            AHalfResult(context, x, Fma(0), Fma(1));
        }

        // ---- moves ----

        private static Operand ALogicalMoveSource(EmitterContext context)
        {
            if (context.TranslatorContext.RayTracingProgram is RayTracingProgram program)
            {
                if (program.LogicalMoves.TryGetValue(context.CurrOp.Address, out RayTracingLogicalMove move))
                {
                    if (context.CurrOp.RawOpCode != move.OriginalLowWord)
                        throw AFail(context, "logical-ID MOV template differs from metadata plan");
                    return Const(move.LogicalId);
                }
                if (program.RodataMoves.TryGetValue(context.CurrOp.Address, out RayTracingRodataMove roMove))
                {
                    if (context.CurrOp.RawOpCode != roMove.OriginalLowWord)
                        throw AFail(context, "rodata MOV template differs from metadata plan");
                    int word = program.RodataBase + roMove.TargetIndex * 2 + (roMove.IsHigh ? 1 : 0);
                    return context.Load(StorageKind.ConstantBuffer, RayTracingResources.ParametersBinding,
                        Const(0), Const(word / 4), Const(word & 3));
                }
            }
            return null;
        }

        public static void AMov(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            Operand src = ALogicalMoveSource(context) ?? AGet(context, AOne(context, x, neg: false, abs: false));

            ASet(context, x, src);
        }

        // UMOV URd, imm (form 4) or URb (form 6)
        public static void AUMov(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            Operand src = ALogicalMoveSource(context) ??
                (x.Form == 4 ? Const((int)x.Imm32) : Register(x.Bits(32, 38), RegisterType.Uniform));

            ASet(context, x, src, uniform: true);
        }

        // R2UR URd, Ra
        public static void AR2ur(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);

            ASet(context, x, Register(x.Ra, RegisterType.Gpr), uniform: true);
        }

        public static void ASel(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            bool u = AUniform(context);
            (ASrc a, ASrc b) = ASecond(context, x, u, neg: false, abs: false);

            ASet(context, x, context.ConditionalSelect(APred(context, x, 87, 90, u), AGet(context, a), AGet(context, b)), u);
        }

        // CS2R Rd, SR (72..80; 255 = zero), .64 (80) two registers
        public static void ACs2r(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            int sr = x.Bits(72, 80);

            for (int k = 0; k < (x.Bit(80) ? 2 : 1); k++)
            {
                if (x.Rd + k >= RegisterConsts.RegisterZeroIndex)
                {
                    break;
                }

                context.Copy(Register(x.Rd + k, RegisterType.Gpr), sr == 255 ? Const(0) : EmitSReg(context, (SReg)(sr + k)));
            }
        }

        // S2R Rd, SR / S2UR URd, SR (72..80)
        public static void AS2r(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);

            ASet(context, x, EmitSReg(context, (SReg)x.Bits(72, 80)), AUniform(context));
        }

        // ULDC URd, c[bank][offset] (0xab9) or c[bank][URa + offset] (0xabb, URa at 24..30): a byte, short, word or word pair (size 73..76)
        public static void AUldc(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);

            if (x.Opcode == 0xab9 && x.Bit(91))
            {
                // ULDC URd, cx[URa][offset]: URa (at 24, where the indexed form has its index) holds a bindless constant buffer's handle (ABindlessConstant)
                int size = x.Bits(73, 76);

                if (size > 5)
                {
                    throw AFail(context, $"constant load size {size}");
                }

                int offset = (int)x.SignedField(38, 54);
                int rd = ARd(x, uniform: true);

                if (rd == RegisterConsts.UniformZeroIndex)
                {
                    return;
                }

                // ULDC.64 can write either half of its own handle. Read both words before overwriting URa or URa+1.
                int ur = x.Bits(24, 30);
                Operand low = ABindlessConstant(context, ur, Const(0), offset & ~3);
                Operand high = size == 5 && rd + 1 < RegisterConsts.UniformZeroIndex
                    ? ABindlessConstant(context, ur, Const(0), (offset & ~3) + 4)
                    : null;

                if (size < 4)
                {
                    low = ExtractSmallInt(context, (LsSize)size, Const((offset & 3) * 8), low);
                }

                context.Copy(ADestReg(rd, uniform: true), low);
                if (high != null)
                {
                    context.Copy(ADestReg(rd + 1, uniform: true), high);
                }

                return;
            }

            if (x.Opcode == 0xabb)
            {
                (int bank, int offset) = AIndexedBank(context, x.Bits(54, 59), (int)x.SignedField(38, 54));
                ALoadConstant(context, x, bank, Register(x.Bits(24, 30), RegisterType.Uniform), offset, uniform: true);
            }
            else
            {
                // nxnative: a fixed read's address is its immediate as it is; an indexed one adds it signed (InstEmitMemory.Ldc)
                (int bank, int offset) = AMapC0(context, x.Bits(54, 59), x.Bits(38, 54));
                ALoadConstant(context, x, bank, Const(0), offset, uniform: true);
            }
        }

        // LDC Rd, cx[URa][Rb + offset] (0x582): URa (at 24, where LDC has Ra) holds a bindless constant buffer's handle, Rb (at 64) the index; a byte, short, word or word
        // pair (size 73..76) read through ABindlessConstant. PRAGMATA's pixel shaders read a material's parameters so, from a handle they load with LDG.64 (19 of 116 failures
        // in a sample of its shaders were this instruction)
        public static void ALdcBindless(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            int size = x.Bits(73, 76);

            if (!x.Bit(91) || size > 5)
            {
                throw AFail(context, $"0x582 form (bindless bit {(x.Bit(91) ? 1 : 0)}, size {size})");
            }

            int rb = x.Bits(64, 72);
            Operand index = rb == RegisterConsts.RegisterZeroIndex ? Const(0) : Register(rb, RegisterType.Gpr);
            Operand addr = context.IAdd(index, Const((int)x.SignedField(38, 54)));
            Operand word = context.BitwiseAnd(addr, Const(~3));

            for (int k = 0; k < (size == 5 ? 2 : 1) && x.Rd + k < RegisterConsts.RegisterZeroIndex; k++)
            {
                Operand value = ABindlessConstant(context, x.Bits(24, 30), context.IAdd(word, Const(4 * k)), 0);

                if (size < 4)
                {
                    value = ExtractSmallInt(context, (LsSize)size, GetBitOffset(context, addr), value);
                }

                context.Copy(Register(x.Rd + k, RegisterType.Gpr), value);
            }
        }

        // LDC Rd, c[bank][Ra + offset]
        public static void ALdc(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);

            int mode = x.Bits(78, 80);

            if (x.Bit(91) || mode == 1)
            {
                throw AFail(context, "LDC with a bindless bank or the .IL address mode");
            }

            if (mode != 0)
            {
                // .IS / .ISL, as Maxwell's (InstEmitMemory.Ldc): the bank is the instruction's plus Ra's upper half, the offset Ra's lower half plus the instruction's.
                // Hyrule Warriors: Age of Imprisonment's vertex shader cc679c7b4d3e703c reads c[1][(vertex index % 5) * stride] this way, and its pixel shader
                // 059a0a910ff87a26 c[1][0x60 + R12 * scale]: the compiler adds 0x10000 to the offset. The bank is chosen at run time among the banks the shader
                // can reach (ARuntimeBanks); a run-time bank 0 in a compute shader is not remapped (AMapC0).
                Operand ra = Register(x.Ra, RegisterType.Gpr);
                Operand slot = context.IAdd(Const(x.Bits(54, 59)), context.ShiftRightU32(ra, Const(16)));

                ALoadConstant(context, x, slot, context.BitwiseAnd(ra, Const(0xffff)), (int)x.SignedField(38, 54), uniform: false, ARuntimeBanks(context, x.Bits(54, 59)));
                return;
            }

            if (x.Ra == RegisterConsts.RegisterZeroIndex)
            {
                (int bank, int offset) = AMapC0(context, x.Bits(54, 59), x.Bits(38, 54));   // fixed: the immediate as it is, as ULDC's
                ALoadConstant(context, x, bank, Const(0), offset, uniform: false);
            }
            else
            {
                (int bank, int offset) = AIndexedBank(context, x.Bits(54, 59), (int)x.SignedField(38, 54));
                ALoadConstant(context, x, bank, Register(x.Ra, RegisterType.Gpr), offset, uniform: false);
            }
        }

        // An indexed constant read's bank and immediate offset: a push block's bank moves to c[24] by the block's base (AMapC0, APushBlock)
        private static (int Bank, int Offset) AIndexedBank(EmitterContext context, int bank, int offset)
        {
            return bank > 24 ? (24, APushBlock(bank) * 0x100 + offset) : (bank, offset);
        }

        private static void ALoadConstant(EmitterContext context, AmpereOp x, int bank, Operand index, int offset, bool uniform)
        {
            ALoadConstant(context, x, Const(bank), index, offset, uniform, null);
        }

        // The banks a run-time bank of LDC .IS can be: the shader's own constant segment (c1, which every shader has), the instruction's bank and every bank the
        // shader's other constant reads name. A bank outside them reads 0, as in Ryujinx's Maxwell path for an unbound one. c0 is left out: the host fills the
        // driver segment only at offsets known when the shader is built, and a shader indexing it at run time is not loaded (dmsh_build.py unfillable), which
        // took pixel shader 059a0a910ff87a26 (it reads c0 elsewhere) out with its indexed c1 read
        private static uint ARuntimeBanks(EmitterContext context, int bank)
        {
            uint banks = 1u << 1 | 1u << bank;

            foreach (DecodedFunction function in context.Program)
            {
                foreach (Block block in function.Blocks)
                {
                    foreach (InstOp op in block.OpCodes)
                    {
                        AmpereOp y = new(op);

                        if (AmpereTable.ReadsConstantBank(y) && !y.Bit(91))
                        {
                            banks |= 1u << AMapC0(context, y.Bits(54, 59), (int)y.SignedField(38, 54)).Bank;
                        }
                    }
                }
            }

            return banks & ~1u;
        }

        // slot: a constant bank, or one chosen at run time among banks (EmitLoadConstant)
        private static void ALoadConstant(EmitterContext context, AmpereOp x, Operand slot, Operand index, int offset, bool uniform, uint? banks)
        {
            int size = x.Bits(73, 76);

            if (size > 5)
            {
                throw AFail(context, $"constant load size {size}");
            }

            Operand addr = context.IAdd(index, Const(offset));
            Operand wordOffset = context.ShiftRightU32(addr, Const(2));
            int rd = ARd(x, uniform);
            int zero = uniform ? RegisterConsts.UniformZeroIndex : RegisterConsts.RegisterZeroIndex;

            for (int k = 0; k < (size == 5 ? 2 : 1) && rd + k < zero; k++)
            {
                Operand value = EmitLoadConstant(context, slot, context.IAdd(wordOffset, Const(k)), banks);

                if (size < 4)
                {
                    value = ExtractSmallInt(context, (LsSize)size, GetBitOffset(context, addr), value);
                }

                context.Copy(ADestReg(rd + k, uniform), value);
            }
        }

        public static void AFswzadd(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);

            ASet(context, x, context.FPSwizzleAdd(Register(x.Ra, RegisterType.Gpr), Register(x.Rc, RegisterType.Gpr), x.Bits(32, 40)));
        }

        // ---- integer ----

        // ISETP / UISETP Pd0, Pd1, a, b, P: as FSETP with an integer comparison (76..79, signed 73). .EX (72): the high words of a 64-bit comparison, whose
        // low words' result is the predicate at 68..71.
        public static void AIsetp(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            bool u = AUniform(context);
            (ASrc a, ASrc b) = ASecond(context, x, u, neg: false, abs: false);

            IComp cmpOp = (IComp)x.Bits(76, 79);
            bool signed = x.Bit(73);
            Operand srcA = AGet(context, a);
            Operand srcB = AGet(context, b);
            Operand cmp;

            if (x.Bit(72))
            {
                Operand low = APred(context, x, 68, 71, u);
                Operand eq = context.ICompareEqual(srcA, srcB);

                cmp = cmpOp switch
                {
                    IComp.F => Const(IrConsts.False),
                    IComp.T => Const(IrConsts.True),
                    IComp.Eq => context.BitwiseAnd(eq, low),
                    IComp.Ne => context.BitwiseOr(context.ICompareNotEqual(srcA, srcB), low),
                    IComp.Lt or IComp.Le => context.BitwiseOr(GetIntComparison(context, IComp.Lt, srcA, srcB, signed), context.BitwiseAnd(eq, low)),
                    _ => context.BitwiseOr(GetIntComparison(context, IComp.Gt, srcA, srcB, signed), context.BitwiseAnd(eq, low)),
                };
            }
            else
            {
                cmp = GetIntComparison(context, cmpOp, srcA, srcB, signed);
            }

            Operand p = APred(context, x, 87, 90, u);
            BoolOp bop = (BoolOp)x.Bits(74, 76);

            ASetPredPair(context, x, GetPredLogicalOp(context, bop, cmp, p), GetPredLogicalOp(context, bop, context.BitwiseNot(cmp), p), u);
        }

        // The two predicate results of a SETP (FSETP, ISETP and the like): Pd0 (81..84) and Pd1 (84..87), both computed (the callers' arguments) before either is
        // written. A predicate register is read where an operation uses it, so computing Pd1 after writing Pd0 gave it the new value when Pd0 is the accumulator P
        // (ISETP.GE.AND P0, P1, R2, R3, P0: Pd1 = !cmp AND the new P0, not the P0 given), as PLOP3 already does. Found by uncraftablexd's offline per-instruction tester
        // against Mesa NAK's OpISetP::fold (PR #1800): 3 to 69 of 128 cases wrong per such encoding
        private static void ASetPredPair(EmitterContext context, AmpereOp x, Operand r0, Operand r1, bool uniform = false)
        {
            ASetPred(context, x.Bits(81, 84), r0, uniform);
            ASetPred(context, x.Bits(84, 87), r1, uniform);
        }

        // 0x80d: what the compiler puts at the end of a vertex shader's position in Kirby Air Riders (all 6,319 of them, no other game's), its meaning inferred from what surrounds it. Before it, FSETP sets P0..P5 where x, y or z lies
        // beyond +/- w times the two system registers 30 and 31, which no other instruction reads: a guard band test. Then this twice: immediate 0xc4321111 with no predicate result, then immediate 0x80000000
        // whose result is the guard of an EXIT before the shader writes the position and its other outputs (P0 in 6,177, P1 in 142; no other instruction reads it). So a vertex is dropped early when the GPU knows its
        // primitive cannot be seen. How it knows is not known, so the host never drops one: the result is false, the vertex writes its outputs, and clipping does the rest, as for a shader without this. Any other form stops the shader.
        public static void AGuardCull(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            uint imm = (uint)x.Imm32;
            int pd = x.Bits(81, 84), pd2 = x.Bits(84, 87), ps = x.Bits(87, 90), cmp = x.Bits(76, 79);
            bool plain = pd2 == RegisterConsts.PredicateTrueIndex && ps == RegisterConsts.PredicateTrueIndex;

            // With no predicate result it writes nothing the shader can read: PRAGMATA's shaders have it with immediate 0x80000007 (8 of 116 failures in a sample of them)
            if (plain && pd == RegisterConsts.PredicateTrueIndex)
            {
                return;
            }

            if (!plain || context.TranslatorContext.Definitions.Stage != ShaderStage.Vertex || !(imm == 0x80000000 && cmp == 6))
            {
                throw AFail(context, "a 0x80d not of the guard band cull");
            }

            ASetPred(context, pd, Const(IrConsts.False), false);
        }

        // IADD3 Rd, Pc0, Pc1, a, b, c: a + b + c. A negated source is its two's complement; with .X (74) its bitwise not, and the carry predicates (87..90,
        // 77..80) are added. The carries out of the 32-bit sum go to the predicates at 81..84 (the first) and 84..87 (the second).
        public static void AIadd3(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            bool u = AUniform(context);
            (ASrc a, ASrc b, ASrc c) = AAluSrcs(context, x, u, abs: false);
            bool ex = x.Bit(74);

            Operand[] terms = new Operand[5];
            int n = 0;
            int plusOne = 0;

            foreach (ASrc s in new[] { a, b, c })
            {
                Operand v = AGet(context, s);

                if (s.Neg)
                {
                    v = context.BitwiseNot(v);

                    if (!ex)
                    {
                        plusOne++;
                    }
                }

                terms[n++] = v;
            }

            if (ex)
            {
                foreach ((int lo, int notBit) in new[] { (87, 90), (77, 80) })
                {
                    if (x.Bits(lo, lo + 3) == RegisterConsts.PredicateTrueIndex && x.Bit(notBit))
                    {
                        continue;
                    }

                    terms[n++] = context.ConditionalSelect(APred(context, x, lo, notBit, u), Const(1), Const(0));
                }
            }

            if (plusOne != 0)
            {
                terms[n++] = Const(plusOne);
            }

            int o0 = x.Bits(81, 84);
            int o1 = x.Bits(84, 87);
            bool carries = o0 != RegisterConsts.PredicateTrueIndex || o1 != RegisterConsts.PredicateTrueIndex;

            Operand sum = terms[0];
            Operand carryCount = Const(0);

            for (int i = 1; i < n; i++)
            {
                Operand next = context.IAdd(sum, terms[i]);

                if (carries)
                {
                    carryCount = context.IAdd(carryCount, context.ConditionalSelect(context.ICompareLessUnsigned(next, sum), Const(1), Const(0)));
                }

                sum = next;
            }

            ASet(context, x, sum, u);

            if (carries)
            {
                // The first predicate is sum >= 2^32, the second sum >= 2 * 2^32 (Mesa NAK's OpIAdd3 fold, checked on hardware): the IADD3.X of the
                // high word adds both, so a carry of 2 must set both, not only the second
                ASetPred(context, o0, context.ICompareNotEqual(carryCount, Const(0)), u);
                ASetPred(context, o1, context.ICompareLessUnsigned(Const(1), carryCount), u);
            }
        }

        // IMAD's carry in (.X, bit 74, from the predicate at 87..90), 1 or 0; null without one. As IADD3.X: with it a negated addend is its bitwise not, as the compiler subtracts across words
        // (Fire Emblem Fortune's Weave's 64-bit division: R6 = RZ * RZ + ~R7 + P0. Dropped, the division gave 2 for 340 / 1)
        private static Operand AImadCarryIn(EmitterContext context, AmpereOp x, bool u = false)
        {
            if (!x.Bit(74) || (x.Bits(87, 90) == RegisterConsts.PredicateTrueIndex && x.Bit(90)))
            {
                return null;
            }

            return context.ConditionalSelect(APred(context, x, 87, 90, u), Const(1), Const(0));
        }

        // IMAD's sources: only C has a negation (75 where C is the 64-slot register, forms 1, 4, 5, 6; 63 where it is the immediate, constant or uniform register, forms 2, 3, 7).
        // The other slot's bit is no modifier of B: nvdisasm prints IMAD R4, R8, R9, R10 with bit 63 set in form 1, and IMAD R4, R8, R9, UR4 with bit 75 set in form 7 (Mesa NAK's OpIMad
        // takes no source modifiers at all). Negating B there made a * -b (found by uncraftablexd's per-instruction tester, PR #1800)
        private static (ASrc A, ASrc B, ASrc C) AImadSrcs(EmitterContext context, AmpereOp x, bool u = false)
        {
            (ASrc a, ASrc b, ASrc c) = AAluSrcs(context, x, u, abs: false);

            return (a.WithMods(false, false), b.WithMods(false, false), c);
        }

        // IMAD Rd, a, b, c: the low word of a * b + c (C may be negated)
        public static void AImad(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            bool u = AUniform(context);
            (ASrc a, ASrc b, ASrc c) = AImadSrcs(context, x, u);

            if (x.Bits(81, 84) != RegisterConsts.PredicateTrueIndex)
            {
                throw AFail(context, "IMAD predicate output");
            }

            Operand res = context.IMultiply(AGet(context, a), AInt(context, b));

            if (x.Bit(74) && c.Neg)
            {
                res = context.IAdd(res, context.BitwiseNot(AGet(context, c)));
            }
            else if (!c.IsZeroReg)
            {
                res = context.IAdd(res, AInt(context, c));
            }

            Operand carryIn = AImadCarryIn(context, x, u);

            if (carryIn != null)
            {
                res = context.IAdd(res, carryIn);
            }

            ASet(context, x, res, u);
        }

        // IDP Rd, a, b, c (PTX dp4a / dp2a): c plus a dot product, the low 32 bits. Bit 73: a's parts signed, 74: b's bytes signed, 76: .2A, 77: .2A.HI.
        // .4A sums the four products of a's bytes and b's bytes; .2A sums a's two 16-bit halves times b's bytes 0 and 1 (.LO) or 2 and 3 (.HI).
        public static void AIdp(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            (ASrc a, ASrc b, ASrc c) = AAluSrcs(context, x, neg: false, abs: false);

            if (x.Bit(72) || x.Bit(75) || x.Bits(78, 81) != 0 || (!x.Bit(76) && x.Bit(77)))
            {
                throw AFail(context, "IDP modifiers");
            }

            bool signedA = x.Bit(73), signedB = x.Bit(74), two = x.Bit(76);
            int aBits = two ? 16 : 8, bFirst = x.Bit(77) ? 2 : 0;
            Operand va = AGet(context, a), vb = AGet(context, b);
            Operand res = AGet(context, c);

            Operand Part(Operand v, int pos, int width, bool signed)
            {
                return signed ? context.BitfieldExtractS32(v, Const(pos), Const(width)) : context.BitfieldExtractU32(v, Const(pos), Const(width));
            }

            for (int i = 0; i < (two ? 2 : 4); i++)
            {
                Operand pa = Part(va, i * aBits, aBits, signedA);
                Operand pb = Part(vb, (bFirst + i) * 8, 8, signedB);

                res = context.IAdd(res, context.IMultiply(pa, pb));
            }

            ASet(context, x, res);
        }

        // IMAD.WIDE Rd, a, b, c: the 64-bit a * b (signed 73) + the pair {c + 1:c}, to the pair {Rd + 1:Rd}
        public static void AImadWide(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            bool u = AUniform(context);
            (ASrc a, ASrc b, ASrc c) = AImadSrcs(context, x, u);

            if (c.Neg)
            {
                throw AFail(context, "IMAD.WIDE negation");
            }

            Operand srcA = AGet(context, a);
            Operand srcB = AGet(context, b);
            bool signed = x.Bit(73);

            Operand lo = context.IMultiply(srcA, srcB);
            Operand hi = signed ? context.MultiplyHighS32(srcA, srcB) : context.MultiplyHighU32(srcA, srcB);
            Operand carryOut = Const(0);
            Operand carryIn = AImadCarryIn(context, x, u);

            if (!c.IsZeroReg || carryIn != null)
            {
                Operand cLo = AGet(context, c);
                Operand sum = context.IAdd(lo, cLo);
                Operand carry = context.ConditionalSelect(context.ICompareLessUnsigned(sum, lo), Const(1), Const(0));

                if (carryIn != null)
                {
                    Operand next = context.IAdd(sum, carryIn);

                    carry = context.BitwiseOr(carry, context.ConditionalSelect(context.ICompareLessUnsigned(next, sum), Const(1), Const(0)));
                    sum = next;
                }

                Operand hi1 = context.IAdd(hi, AGetHigh(context, c));
                Operand hi2 = context.IAdd(hi1, carry);

                carryOut = context.BitwiseOr(
                    context.ConditionalSelect(context.ICompareLessUnsigned(hi1, hi), Const(1), Const(0)),
                    context.ConditionalSelect(context.ICompareLessUnsigned(hi2, hi1), Const(1), Const(0)));
                hi = hi2;
                lo = sum;
            }

            // The carry out of the 64-bit addition, to the predicate at 81..84: the 64-bit division in Fire Emblem Fortune's Weave's Lighting compute shaders chains it into its next addition.
            // UIMAD.WIDE (0x0a5) writes it to the uniform predicate UPd, as it reads its carry in from one (AImadCarryIn): written to the lane predicate, UPd stayed unwritten (false)
            ASetPred(context, x.Bits(81, 84), context.ICompareNotEqual(carryOut, Const(0)), u);

            int rd = ARd(x, u);
            int zero = u ? RegisterConsts.UniformZeroIndex : RegisterConsts.RegisterZeroIndex;

            if (rd < zero)
            {
                context.Copy(ADestReg(rd, u), lo);

                if (rd + 1 < zero)
                {
                    context.Copy(ADestReg(rd + 1, u), hi);
                }
            }
        }

        // IMAD.HI Rd, a, b, c: the high word of the 64-bit a * b (signed 73) + the pair {c + 1:c}, as IMAD.WIDE without its low word. Not the high word of a * b plus c alone: the compiler's 64-bit multiply
        // feeds it IMAD.WIDE's whole result, r9:r8 = r6 * r13 + {r9:r8} then r8 = high(r7 * r11 + {r9:r8}), so the upper word and the low word's carry count
        public static void AImadHi(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            (ASrc a, ASrc b, ASrc c) = AImadSrcs(context, x);

            if (c.Neg)
            {
                throw AFail(context, "IMAD.HI negation");
            }

            Operand srcA = AGet(context, a);
            Operand srcB = AInt(context, b);
            Operand res = x.Bit(73) ? context.MultiplyHighS32(srcA, srcB) : context.MultiplyHighU32(srcA, srcB);
            Operand carryOut = Const(0);
            Operand carryIn = AImadCarryIn(context, x);

            if (!c.IsZeroReg || carryIn != null)
            {
                Operand lo = context.IMultiply(srcA, srcB);
                Operand sum = context.IAdd(lo, AGet(context, c));
                Operand carry = context.ConditionalSelect(context.ICompareLessUnsigned(sum, lo), Const(1), Const(0));

                if (carryIn != null)
                {
                    Operand next = context.IAdd(sum, carryIn);

                    carry = context.BitwiseOr(carry, context.ConditionalSelect(context.ICompareLessUnsigned(next, sum), Const(1), Const(0)));
                    sum = next;
                }

                Operand hi1 = context.IAdd(res, AGetHigh(context, c));
                Operand hi2 = context.IAdd(hi1, carry);

                carryOut = context.BitwiseOr(
                    context.ConditionalSelect(context.ICompareLessUnsigned(hi1, res), Const(1), Const(0)),
                    context.ConditionalSelect(context.ICompareLessUnsigned(hi2, hi1), Const(1), Const(0)));
                res = hi2;
            }

            ASetPred(context, x.Bits(81, 84), context.ICompareNotEqual(carryOut, Const(0)));   // the carry out of the 64-bit addition, as IMAD.WIDE's
            ASet(context, x, res);
        }

        // LOP3 Rd, Pd, a, b, c, lut (72..80): Pd = (result != 0) OR P (87..90), AND with .PAND (80)
        public static void ALop3(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            bool u = AUniform(context);
            (ASrc a, ASrc b, ASrc c) = AAluSrcs(context, x, u, neg: false, abs: false);

            Operand res = Lop3Expression.GetFromTruthTable(context, AGet(context, a), AGet(context, b), AGet(context, c), x.Bits(72, 80));

            ASet(context, x, res, u);

            int pd = x.Bits(81, 84);

            if (pd != RegisterConsts.PredicateTrueIndex)
            {
                Operand nz = context.ICompareNotEqual(res, Const(0));
                Operand q = APred(context, x, 87, 90, u);

                ASetPred(context, pd, x.Bit(80) ? context.BitwiseAnd(nz, q) : context.BitwiseOr(nz, q), u);
            }
        }

        // SHF Rd, lo, shift, hi: a funnel shift of {hi:lo}. Type (73..75: I64, U64, I32, U32), .W (75) wraps the shift instead of clamping it, .R (76),
        // .HI (80) the high word of the result.
        public static void AShf(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            bool u = AUniform(context);
            (ASrc a, ASrc b, ASrc c) = AAluSrcs(context, x, u, neg: false, abs: false);

            int type = x.Bits(73, 75);
            bool wide = type <= 1;
            bool signed = type is 0 or 2;
            bool wrap = x.Bit(75);
            bool right = x.Bit(76);
            bool high = x.Bit(80);
            int max = wide ? 64 : 32;

            Operand lo = AGet(context, a);
            Operand sh = AGet(context, b);
            Operand hi = AGet(context, c);

            if (wrap)
            {
                sh = context.BitwiseAnd(sh, Const(max - 1));
            }
            else
            {
                sh = context.IMinimumU32(sh, Const(max));
            }

            Operand res;

            if (!right && !high)
            {
                // the low word of {hi:lo} << sh
                res = context.ConditionalSelect(context.ICompareLessUnsigned(sh, Const(32)), context.ShiftLeft(lo, sh), Const(0));
            }
            else if (right && high)
            {
                // the high word of {hi:lo} >> sh
                Operand shr = signed ? context.ShiftRightS32(hi, context.IMinimumU32(sh, Const(31))) : context.ShiftRightU32(hi, sh);
                res = signed ? shr : context.ConditionalSelect(context.ICompareLessUnsigned(sh, Const(32)), shr, Const(0));
            }
            else
            {
                // the other word of the funnel: left .HI, or right low
                Operand inner = context.ICompareEqual(sh, Const(0));
                Operand under32 = context.ICompareLessUnsigned(sh, Const(32));
                Operand back = context.ISubtract(Const(32), sh);
                Operand over = context.ISubtract(sh, Const(32));

                if (!right)
                {
                    Operand v = context.BitwiseOr(context.ShiftLeft(hi, sh), context.ShiftRightU32(lo, back));
                    v = context.ConditionalSelect(inner, hi, v);
                    Operand big = context.ConditionalSelect(context.ICompareLessUnsigned(over, Const(32)), context.ShiftLeft(lo, over), Const(0));
                    res = context.ConditionalSelect(under32, v, big);
                }
                else
                {
                    Operand v = context.BitwiseOr(context.ShiftRightU32(lo, sh), context.ShiftLeft(hi, back));
                    v = context.ConditionalSelect(inner, lo, v);
                    Operand shiftedHi = signed ? context.ShiftRightS32(hi, context.IMinimumU32(over, Const(31))) : context.ShiftRightU32(hi, over);
                    Operand big = signed ? shiftedHi : context.ConditionalSelect(context.ICompareLessUnsigned(over, Const(32)), shiftedHi, Const(0));
                    res = context.ConditionalSelect(under32, v, big);
                }
            }

            ASet(context, x, res, u);
        }

        // LEA Rd, Pd, a, b, a_hi, shift (75..80): (a << shift) + b, or with .HI (80) the high word of ({a_hi:a} << shift) + b. The intermediate is negated
        // (72; with .X bitwise not). .X (74) adds the carry predicate (87..90); Pd (81..84) is the carry out.
        public static void ALea(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            bool u = AUniform(context);
            (ASrc a, ASrc b, ASrc c) = AAluSrcs(context, x, u, neg: false, abs: false);

            int shift = x.Bits(75, 80);
            bool high = x.Bit(80);
            bool ex = x.Bit(74);
            bool negInter = x.Bit(72);
            // B's negation (63) exists where B is a register, uniform register or constant in the 32 slot (forms 1, 5, 6)
            Operand srcB = AGet(context, b);
            // As the intermediate: with .X the bitwise not, otherwise the two's complement ~B + 1, whose + 1 counts in the carry out (B = 0 carries;
            // Mesa NAK's OpLea / OpLeaX folds, checked on hardware)
            bool negB = x.Form is 1 or 5 or 6 && x.Bit(63);

            if (negB)
            {
                srcB = context.BitwiseNot(srcB);
            }

            Operand lo = AGet(context, a);
            Operand t;

            if (!high)
            {
                t = context.ShiftLeft(lo, Const(shift));
            }
            else
            {
                // .SX32 (73): the high word is a's sign extension, not a source (LEA.HI.X.SX32 adds a sign-extended 32-bit index to a 64-bit address)
                Operand hi = x.Bit(73) ? context.ShiftRightS32(lo, Const(31)) : AGet(context, c);
                t = shift == 0 ? hi : context.BitwiseOr(context.ShiftLeft(hi, Const(shift)), context.ShiftRightU32(lo, Const(32 - shift)));
            }

            int plusOne = negB && !ex ? 1 : 0;

            if (negInter)
            {
                t = context.BitwiseNot(t);

                if (!ex)
                {
                    plusOne++;
                }
            }

            Operand sum = context.IAdd(t, srcB);
            Operand carry = context.ICompareLessUnsigned(sum, t);

            for (int k = 0; k < plusOne; k++)
            {
                Operand next = context.IAdd(sum, Const(1));
                carry = context.BitwiseOr(carry, context.ICompareLessUnsigned(next, sum));
                sum = next;
            }

            if (ex && !(x.Bits(87, 90) == RegisterConsts.PredicateTrueIndex && x.Bit(90)))
            {
                Operand next = context.IAdd(sum, context.ConditionalSelect(APred(context, x, 87, 90, u), Const(1), Const(0)));
                carry = context.BitwiseOr(carry, context.ICompareLessUnsigned(next, sum));
                sum = next;
            }

            ASet(context, x, sum, u);
            ASetPred(context, x.Bits(81, 84), carry, u);
        }

        public static void AImnmx(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            bool u = AUniform(context);
            (ASrc a, ASrc b) = ASecond(context, x, u, neg: false, abs: false);

            Operand srcA = AGet(context, a);
            Operand srcB = AGet(context, b);
            bool signed = x.Bit(73);

            Operand min = signed ? context.IMinimumS32(srcA, srcB) : context.IMinimumU32(srcA, srcB);
            Operand max = signed ? context.IMaximumS32(srcA, srcB) : context.IMaximumU32(srcA, srcB);

            ASet(context, x, context.ConditionalSelect(APred(context, x, 87, 90, u), min, max), u);
        }

        // VABSDIFF Rd, a, b, c (PTX sad) computes |a - b| + c with 32-bit wraparound.
        // Bit 73 selects signed comparison. The recorded encoding uses PT in the
        // Pu predicate field (bits 81..83). Other predicate values and modifiers are unverified.
        public static void AVabsdiff(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            (ASrc a, ASrc b, ASrc c) = AAluSrcs(context, x, neg: false, abs: false);

            if (x.Bits(81, 84) != RegisterConsts.PredicateTrueIndex || x.Bit(72) || x.Bits(74, 81) != 0 || x.Bits(84, 91) != 0)
            {
                throw AFail(context, "VABSDIFF predicate field or modifiers");
            }

            Operand srcA = AGet(context, a);
            Operand srcB = AGet(context, b);
            bool signed = x.Bit(73);

            Operand min = signed ? context.IMinimumS32(srcA, srcB) : context.IMinimumU32(srcA, srcB);
            Operand max = signed ? context.IMaximumS32(srcA, srcB) : context.IMaximumU32(srcA, srcB);

            ASet(context, x, context.IAdd(context.ISubtract(max, min), AGet(context, c)));
        }

        public static void AIabs(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);

            ASet(context, x, context.IAbsolute(AGet(context, AOne(context, x, neg: false, abs: false))));
        }

        // I2I.<dst>.S32.SAT: signed 32-bit source clamped to the destination's range, destination type in bits 76..77 (0 U8, 1 S8, 2 U16, 3 S16);
        // signed results come out sign-extended in the 32-bit register and unsigned results zero-extended. NVIDIA's compiler emits it only with an
        // S32 source and .SAT, with all other modifier bits zero; reject non-B-slot forms and any nonzero modifier field rather than guessing.
        public static void AI2i(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);

            if (x.Form is not (1 or 4 or 5 or 6))
            {
                throw AFail(context, $"I2I form {x.Form}");
            }

            if (x.Bits(72, 76) != 0 || x.Bits(78, 91) != 0 || (x.Form != 4 && x.Bits(60, 64) != 0))
            {
                throw AFail(context, $"I2I with fields 60..63 = {(x.Form != 4 ? x.Bits(60, 64) : 0)}, 72..75 = {x.Bits(72, 76)}, 78..90 = {x.Bits(78, 91)}");
            }

            Operand src = AGet(context, AOne(context, x, neg: false, abs: false));

            ASet(context, x, x.Bits(76, 78) switch
            {
                0 => context.IClampS32(src, Const(0), Const(byte.MaxValue)),
                1 => context.IClampS32(src, Const(sbyte.MinValue), Const(sbyte.MaxValue)),
                2 => context.IClampS32(src, Const(0), Const(ushort.MaxValue)),
                _ => context.IClampS32(src, Const(short.MinValue), Const(short.MaxValue)),
            });
        }

        // PRMT Rd, a, sel, c: byte permutation over {c:a}; mode in bits 72..74 (0 index, 1 F4E, 2 B4E, 3 RC8, 4 ECL, 5 ECR, 6 RC16; shared with Maxwell in InstEmitPermute.cs)
        public static void APrmt(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            bool u = AUniform(context);
            (ASrc a, ASrc b, ASrc c) = AAluSrcs(context, x, u, neg: false, abs: false);
            int mode = x.Bits(72, 75);

            if ((uint)mode > (uint)PMode.Rc16)
            {
                throw AFail(context, $"PRMT mode {mode}");
            }

            ASet(context, x, EmitPrmtValue(context, AGet(context, a), AGet(context, b), AGet(context, c), (PMode)mode), u);
        }

        // POPC Rd, b: bit count (63: of the bitwise not)
        public static void APopc(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            bool u = AUniform(context);
            Operand src = AGet(context, AOne(context, x, u, neg: false, abs: false));

            // Bit 63 is the bitwise not only where B is a register, uniform register or constant (forms 1, 5, 6); in the immediate form it is the immediate's top bit
            if (x.Bit(63) && x.Form is 1 or 5 or 6)
            {
                src = context.BitwiseNot(src);
            }

            ASet(context, x, context.BitCount(src), u);
        }

        // FLO Rd, b: the index of the most significant set bit (signed 73: of the first bit unlike the sign), .SH (74) as a shift amount; 63 negates the input
        public static void AFlo(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            bool u = AUniform(context);

            if (x.Bits(81, 84) != RegisterConsts.PredicateTrueIndex)
            {
                throw AFail(context, "FLO predicate output");
            }

            Operand src = AGet(context, AOne(context, x, u, neg: false, abs: false));

            // As POPC: bit 63 is the bitwise not only in forms 1, 5, 6 (the immediate's top bit in form 4)
            if (x.Bit(63) && x.Form is 1 or 5 or 6)
            {
                src = context.BitwiseNot(src);
            }

            Operand res = x.Bit(73) ? context.FindMSBS32(src) : context.FindMSBU32(src);

            if (x.Bit(74))
            {
                Operand isValid = context.ICompareNotEqual(res, Const(-1));
                res = context.ConditionalSelect(isValid, context.BitwiseExclusiveOr(res, Const(31)), res);
            }

            ASet(context, x, res, u);
        }

        // BREV Rd, b: the bits reversed. The compiler's find-lowest-set-bit is BREV, then FLO.SH, then a compare with -1 (Fire Emblem Fortune's Weave's light loops: 3,057 of them)
        public static void ABrev(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            bool u = AUniform(context);

            ASet(context, x, context.BitfieldReverse(AGet(context, AOne(context, x, u, neg: false, abs: false))), u);
        }

        // SGXT Rd, a, n: the low n bits of a, sign-extended (73) or zero-extended; .W (75) wraps n, else it is clamped to 32
        public static void ASgxt(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            bool u = AUniform(context);
            (ASrc a, ASrc b) = ASecond(context, x, u, neg: false, abs: false);

            Operand n = AGet(context, b);
            n = x.Bit(75) ? context.BitwiseAnd(n, Const(31)) : context.IMinimumU32(n, Const(32));

            Operand src = AGet(context, a);
            Operand res = x.Bit(73) ? context.BitfieldExtractS32(src, Const(0), n) : context.BitfieldExtractU32(src, Const(0), n);
            res = context.ConditionalSelect(context.ICompareEqual(n, Const(0)), Const(0), res);

            ASet(context, x, res, u);
        }

        // BMSK Rd, a, b: a mask of b bits from bit a (Star Fox's 58046f286de779e1: BMSK R5, R4, R5, then R9 << R4, the two ANDed and handed to an atomic, a bit field written into a word).
        // The semantics are PTX's bmsk: .W (75, as SGXT's; only the clamping form has been seen) takes both operands modulo 32; else a >= 32 gives 0 and b >= 32 reaches bit 31
        public static void ABmsk(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            bool u = AUniform(context);
            (ASrc sa, ASrc sb) = ASecond(context, x, u, neg: false, abs: false);

            Operand a = AGet(context, sa), b = AGet(context, sb);
            Operand a1 = context.BitwiseAnd(a, Const(31)), b1 = context.BitwiseAnd(b, Const(31)), sum = context.IAdd(a1, b1);
            Operand mask0 = context.ShiftLeft(Const(-1), a1);
            Operand reachesTop = context.ICompareGreaterOrEqualUnsigned(sum, Const(32));

            if (!x.Bit(75))
            {
                Operand aOver = context.ICompareGreaterOrEqualUnsigned(a, Const(32));

                mask0 = context.ConditionalSelect(aOver, Const(0), mask0);
                reachesTop = context.BitwiseOr(reachesTop, context.BitwiseOr(aOver, context.ICompareGreaterOrEqualUnsigned(b, Const(32))));
            }

            // the bits above the field: none when it reaches the top, all when it is empty (a1 + b1 < 32 in the shift, so it is defined)
            Operand above = context.ConditionalSelect(context.ICompareEqual(b1, Const(0)), Const(-1), context.ShiftLeft(Const(-1), context.BitwiseAnd(sum, Const(31))));

            above = context.ConditionalSelect(reachesTop, Const(0), above);

            ASet(context, x, context.BitwiseAnd(mask0, context.BitwiseNot(above)), u);
        }

        // 0x925 Rd (78..80 = 1, no predicate result): 1 for a covered pixel, 0 for a helper invocation. No table at hand names it (PIXLD.COVERED, perhaps). What it reads comes from the two shaders
        // that use it, Star Fox's quad efficiency views 46040940ce0fd49b and 826168691af2e211, which add it up over the quad through SHFL and FSWZADD: one takes sum - 1 as the index of a
        // 4-entry palette, so a shaded pixel's sum is at least 1; the other draws 0.03125 + 0.15625 sum in red.
        // Form 3 is the index of the sample the fragment runs for (Maxwell's PIXLD.MY_INDEX, numbered 5 there): PRAGMATA's pixel shaders (154) read it first and index the driver's sample
        // position table with it (LDC c[0][R + 0x620], a byte of x and y nibbles), as GLSLC's Maxwell code does with MY_INDEX (InstEmitMove.Pixld). Any other form stays refused
        public static void APixelCovered(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            int form = x.Bits(78, 81);

            if ((form != 1 && form != 3) || x.Bits(81, 84) != 7 || x.Bits(24, 32) != 0 || x.Bits(32, 48) != 0 || context.TranslatorContext.Definitions.Stage != ShaderStage.Fragment)
            {
                throw AFail(context, $"0x925 form {form} outside a covered pixel's or sample index read in a pixel shader");
            }

            if (form == 3)
            {
                ASet(context, x, context.Load(StorageKind.Input, IoVariable.SampleId), false);
                return;
            }

            Operand helper = context.Load(StorageKind.Input, IoVariable.HelperInvocation);

            ASet(context, x, context.ConditionalSelect(helper, Const(0), Const(1)), false);
        }

        // ---- predicates ----

        // R2P PR, Ra, mask: predicates from one byte of Ra (76..78), the mask an immediate (0x804) or a register (0x204)
        public static void AR2p(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            Operand mask = x.Opcode == 0x804 ? Const((int)x.Imm32) : Register(x.Rb, RegisterType.Gpr);

            EmitR2p(context, Register(x.Ra, RegisterType.Gpr), mask, (ByteSel)x.Bits(76, 78), false);
        }

        // P2R Rd, PR, Ra, mask: the predicates into one byte of Ra's value
        public static void AP2r(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            Operand mask = x.Opcode == 0x803 ? Const((int)x.Imm32) : Register(x.Rb, RegisterType.Gpr);

            EmitP2r(context, Register(x.Ra, RegisterType.Gpr), Register(x.Rd, RegisterType.Gpr), mask, (ByteSel)x.Bits(76, 78), false);
        }

        // UP2UR URd, URZ, mask: bit k of URd is the uniform predicate UPk where bit k of the mask is set, as P2R does for the general predicates (7 is the always-true UPT).
        // Pokemon Pokopia's compute shaders use mask 1. Mario Kart World's pixel shaders save one predicate with mask 8 or 0x40 and test the register against URZ later
        public static void AUp2ur(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);

            if (x.Bits(24, 30) != RegisterConsts.UniformZeroIndex || (x.Imm32 & ~0xffu) != 0)
            {
                throw AFail(context, "UP2UR with a merge source or a mask past the predicates");
            }

            Operand res = Const(0);

            for (int k = 0; k < 8; k++)
            {
                if ((x.Imm32 >> k & 1) != 0)
                {
                    res = context.BitwiseOr(res, context.ConditionalSelect(APredReg(k, uniform: true), Const(1 << k), Const(0)));
                }
            }

            ASet(context, x, res, uniform: true);
        }

        // PLOP3 Pd0, Pd1, a (87..90), b (77..80), c (68..71; uniform with bit 67), lut0 (64..67 | 72..77 << 3), lut1 (16..24)
        public static void APlop3(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            bool u = AUniform(context);

            Operand a = APred(context, x, 87, 90, u);
            Operand b = APred(context, x, 77, 80, u);
            Operand c = APred(context, x, 68, 71, u || x.Bit(67));

            int lut0 = x.Bits(64, 67) | (x.Bits(72, 77) << 3);
            int lut1 = x.Bits(16, 24);

            // Both results from the sources as they were: the first destination may be one of the sources (PLOP3.LUT P2, P0, P2, P0, P6, ...)
            Operand r0 = APredLut(context, a, b, c, lut0);
            Operand r1 = APredLut(context, a, b, c, lut1);
            ASetPred(context, x.Bits(81, 84), r0, u);
            ASetPred(context, x.Bits(84, 87), r1, u);
        }

        // PLOP3.LUT Pd0, PT, Ra.SIGN, Rb.SIGN, Rc.SIGN, lut0 (72..79), 0x0 (opcode 0x21f): PLOP3 on the sign bits
        // of three general registers, a (24..31), b (32..39), c (64..71), writing Pd0 (81..83). ptxas emits it for
        // add.sat.s32 / sub.sat.s32 overflow detection. Mesa NAK has no encoding for this form, and every observed
        // Orin encoding has Pd1 = PT (84..86 = 7) and bits 16..23, 40..63, 80, 87..90 zero; reject other values
        // rather than guessing unverified modifier or second-LUT fields.
        public static void APlop3Sign(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);

            if (x.Bits(16, 24) != 0 || x.Bits(40, 64) != 0 || x.Bit(80)
                || x.Bits(84, 87) != RegisterConsts.PredicateTrueIndex || x.Bits(87, 91) != 0)
            {
                throw AFail(context, $"PLOP3.SIGN with fields 16..23 = 0x{x.Bits(16, 24):x}, 40..63 = 0x{x.Bits(40, 64):x}, 80 = {(x.Bit(80) ? 1 : 0)}, pd1 = {x.Bits(84, 87)}, 87..90 = 0x{x.Bits(87, 91):x}");
            }

            int pd0 = x.Bits(81, 84);

            if (pd0 == RegisterConsts.PredicateTrueIndex)
            {
                return;
            }

            (ASrc ra, ASrc rb, ASrc rc) = AAluSrcs(context, x, neg: false, abs: false);

            Operand a = context.ICompareLess(AGet(context, ra), Const(0));
            Operand b = context.ICompareLess(AGet(context, rb), Const(0));
            Operand c = context.ICompareLess(AGet(context, rc), Const(0));

            ASetPred(context, pd0, APredLut(context, a, b, c, x.Bits(72, 80)));
        }

        // A three-input boolean function by its truth table (bit (a << 2 | b << 1 | c) ... as LOP3: a = 0xf0, b = 0xcc, c = 0xaa)
        private static Operand APredLut(EmitterContext context, Operand a, Operand b, Operand c, int lut)
        {
            lut &= 0xff;

            if (lut == 0)
            {
                return Const(IrConsts.False);
            }

            if (lut == 0xff)
            {
                return Const(IrConsts.True);
            }

            Operand res = null;

            for (int m = 0; m < 8; m++)
            {
                int bit = ((m & 4) != 0 ? 0xf0 : 0x0f) & ((m & 2) != 0 ? 0xcc : 0x33) & ((m & 1) != 0 ? 0xaa : 0x55);

                if ((lut & bit) == 0)
                {
                    continue;
                }

                Operand term = context.BitwiseAnd(context.BitwiseAnd((m & 4) != 0 ? a : context.BitwiseNot(a), (m & 2) != 0 ? b : context.BitwiseNot(b)),
                    (m & 1) != 0 ? c : context.BitwiseNot(c));
                res = res == null ? term : context.BitwiseOr(res, term);
            }

            return res;
        }

        // VOTE Rd, Pd, P / VOTEU URd, UPd, P: Pd (81..84) = the vote (72..74: all, any, equal) of P (87..90), Rd the ballot; VOTEU writes the uniform register and the
        // uniform predicate. P and the guard are lane predicates in both.
        public static void AVote(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            bool toUniform = x.Opcode == 0x886;
            Operand pred = APred(context, x, 87, 90);

            Operand vote = EmitVote(context, (VoteMode)x.Bits(72, 74), pred);

            if (vote != null)
            {
                ASetPred(context, x.Bits(81, 84), vote, toUniform);
            }

            int rd = ARd(x, toUniform);

            if (rd != (toUniform ? RegisterConsts.UniformZeroIndex : RegisterConsts.RegisterZeroIndex))
            {
                context.Copy(ADestReg(rd, toUniform), EmitBallot(context, pred));
            }
        }

        // SHFL Rd, Pd, a, lane, c: lane a register (32..40) or an immediate (53..58; 0x989, 0xf89); c a register (64..72) or an immediate (40..53; 0x589,
        // 0xf89); mode 58..60
        public static void AShfl(EmitterContext context)
        {
            AmpereOp x = new(context.CurrOp);
            bool laneImm = x.Opcode is 0x989 or 0xf89;
            bool cImm = x.Opcode is 0x589 or 0xf89;

            Operand srcA = Register(x.Ra, RegisterType.Gpr);
            Operand lane = laneImm ? Const(x.Bits(53, 58)) : Register(x.Rb, RegisterType.Gpr);
            Operand c = cImm ? Const(x.Bits(40, 53)) : Register(x.Rc, RegisterType.Gpr);

            (Operand res, Operand valid) = (ShflMode)x.Bits(58, 60) switch
            {
                ShflMode.Idx => context.Shuffle(srcA, lane, c),
                ShflMode.Up => context.ShuffleUp(srcA, lane, c),
                ShflMode.Down => context.ShuffleDown(srcA, lane, c),
                _ => context.ShuffleXor(srcA, lane, c),
            };

            ASet(context, x, res);
            ASetPred(context, x.Bits(81, 84), valid);
        }
    }
}
