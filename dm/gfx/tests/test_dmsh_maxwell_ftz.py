#!/usr/bin/env python3
"""Maxwell float comparisons with .FTZ through the offline translator: a denormal operand compares as zero, as on NVIDIA, where Apple's GPUs keep denormals (test_dmsh_ampere_alu.py has
Ampere's). The flag is FSETP's bit 47 (the decoder also calls it WriteCC; NAK's sm50.rs has .FTZ there), FSET's bit 55 and FCMP's bit 47. FCMP compares only its third source: the two it
chooses between pass through. Needs DMSH_TEST_XLATE (the translator) like the other translator tests."""
import json, os, shutil, struct, subprocess, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent / 'tools'
sys.path.insert(0, str(TOOLS)); import dmsh_chain   # noqa: E402  (the chain's MSL version)
FLUSH = '1.1754943508222875'   # FLT_MIN, the bound under which an operand is flushed
PT, RZ, NEU = 7, 255, 0xd
SCHED = 0x001f8000fc0007e0     # the scheduling word before each three instructions
NOP = 0x50b0000000070f00
EXIT = 0xe30000000007000f
SR_TID_X = 0x21


def op(top, shift, **fields):
    bit = dict(rd=0, a=8, b=20, guard=16)
    v = top << shift | PT << 16
    for k, value in fields.items(): v |= value << bit[k]
    return v


def s2r_tid(rd): return op(0xf0c8, 48) | SR_TID_X << 20 | rd
def mov_r(rd, a): return op(0x5c98, 48, rd=rd, b=a) | 0xf << 39                                                         # MOV rd, a
def fsetp(a, b, ftz=True, cmp_op=NEU): return op(0x5bb, 52, a=a, b=b) | cmp_op << 48 | int(ftz) << 47 | PT << 39 | 0 << 3 | PT   # FSETP.<cmp>.AND P0, PT, a, b, PT
def fset(rd, a, b, ftz=True, cmp_op=NEU): return op(0x58, 56, rd=rd, a=a, b=b) | int(ftz) << 55 | 1 << 52 | cmp_op << 48 | PT << 39   # FSET.BF.<cmp>.AND rd, a, b, PT
def fcmp(rd, a, b, c, ftz=True): return op(0x5ba, 52, rd=rd, a=a, b=b) | NEU << 48 | int(ftz) << 47 | c << 39           # FCMP.NEU rd, a, b, c
def sel(rd, a, b): return op(0x5ca, 52, rd=rd, a=a, b=b)                                                                 # SEL rd, a, b, P0: keeps the predicate
def i2f_s32(rd, b): return op(0x5cb8, 48, rd=rd, b=b) | 2 << 8 | 2 << 10 | 1 << 13                                       # I2F.F32.S32 rd, b
def sts(rd, offset): return op(0xef58, 48, rd=rd, a=RZ) | 4 << 48 | offset << 20                                         # STS.B32 [RZ + offset], rd: keeps the result


def code(*insts):
    out = b''
    for k in range(0, len(insts), 3):
        out += struct.pack('<4Q', SCHED, *(tuple(insts[k:k + 3]) + (NOP, NOP))[:3])
    return out


def gpu_program_self(*body):
    """Shared-memory Maxwell compute harness matching test_dmsh_ampere_orin.run_op: loads R1..R3, runs body writing R4, stores R4."""
    return code(
        s2r_tid(9),
        0x3848000000070008 | 9 << 8 | 4 << 20,      # SHL R8, R9, 4
        0xEF4C000000070000 | 1 | 8 << 8 | 0 << 20,  # LDS R1, [R8 + 0]
        0xEF4C000000070000 | 2 | 8 << 8 | 4 << 20,  # LDS R2, [R8 + 4]
        0xEF4C000000070000 | 3 | 8 << 8 | 8 << 20,  # LDS R3, [R8 + 8]
        *body,
        0xEF5C000000070000 | 4 | 8 << 8 | 12 << 20,  # STS [R8 + 12], R4
        EXIT,
    )


@unittest.skipUnless(os.environ.get('DMSH_TEST_XLATE'), 'set DMSH_TEST_XLATE to the offline translator')
class MaxwellCompareFtz(unittest.TestCase):
    def msl(self, *body):
        """body between S2R R1, R2, R3 = the thread index (nothing to fold) and the store of R3"""
        with tempfile.TemporaryDirectory(prefix='maxwell_ftz_') as d:
            work = Path(d); (work / 'k.bin').write_bytes(code(s2r_tid(1), s2r_tid(2), s2r_tid(3), *body, sts(3, 8), EXIT))
            (work / 'jobs.json').write_text(json.dumps([dict(key='k', stage='cs', code=str(work / 'k.bin'), tex={}, img={}, attr={}, fout={}, local=[32, 1, 1], debug=True, shared=0x1000)]))
            r = subprocess.run([os.environ['DMSH_TEST_XLATE'], str(work / 'jobs.json'), d], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue((work / 'k.spv').exists(), r.stdout + r.stderr)
            sys.path.insert(0, str(TOOLS)); import dmsh_geometry
            dmsh_geometry.flatten_sets(work / 'k.spv')
            r = subprocess.run([str(TOOLS / 'spirv_cross_bin/spirv-cross'), '--msl', '--msl-version', dmsh_chain.MSL_VERSION, '--msl-argument-buffers', str(work / 'k.spv')], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout

    def test_fsetp_flushes_both_operands(self):
        self.assertEqual(self.msl(fsetp(1, 2), sel(3, 1, 2)).count(FLUSH), 2)

    def test_fsetp_without_ftz_compares_as_is(self):
        self.assertNotIn(FLUSH, self.msl(fsetp(1, 2, ftz=False), sel(3, 1, 2)))

    def test_fsetp_against_zero_flushes_one(self):
        self.assertEqual(self.msl(fsetp(1, RZ), sel(3, 1, 2)).count(FLUSH), 1)

    def test_fset_flushes_both_operands(self):
        self.assertEqual(self.msl(fset(3, 1, 2)).count(FLUSH), 2)

    def test_fset_without_ftz_compares_as_is(self):
        self.assertNotIn(FLUSH, self.msl(fset(3, 1, 2, ftz=False)))

    def test_fcmp_flushes_only_what_it_compares(self):
        self.assertEqual(self.msl(fcmp(3, 1, 2, 3)).count(FLUSH), 1)

    def test_fcmp_without_ftz_compares_as_is(self):
        self.assertNotIn(FLUSH, self.msl(fcmp(3, 1, 2, 3, ftz=False)))

    def test_self_compare_folds_to_isnan_and_skips_ftz(self):
        # All 16 Maxwell FSETP.<cmp>.FTZ R1, R1 modes: never emit FTZ flush or self-compare (which Metal relaxed miscompiles on NaN).
        for cmp_op in (0x2, 0x3, 0x6, 0x7, 0x8, 0x9, 0xc, 0xd):  # EQ, LE, GE, NUM, NAN, LTU, GTU, NEU
            msl = self.msl(fsetp(1, 1, ftz=True, cmp_op=cmp_op), sel(3, 1, 2))
            self.assertNotIn(FLUSH, msl, f'cmp_op=0x{cmp_op:x}')
            self.assertIn('isnan(', msl, f'cmp_op=0x{cmp_op:x}')
            self.assertNotIn('==', msl, f'cmp_op=0x{cmp_op:x}')
        for cmp_op in (0x0, 0x1, 0x4, 0x5, 0xa, 0xb, 0xe, 0xf):  # F, LT, GT, NE, EQU, LEU, GEU, T
            msl = self.msl(fsetp(1, 1, ftz=True, cmp_op=cmp_op), sel(3, 1, 2))
            self.assertNotIn(FLUSH, msl, f'cmp_op=0x{cmp_op:x}')
            self.assertNotIn('isnan(', msl, f'cmp_op=0x{cmp_op:x}')
            self.assertNotIn('==', msl, f'cmp_op=0x{cmp_op:x}')

    def test_copy_propagated_self_compare_folds_in_ssa(self):
        # MOV R2, R1; FSETP.NEU.FTZ R1, R2: distinct registers at emit time, identical in SSA -> folded by Simplification.
        msl = self.msl(mov_r(2, 1), fsetp(1, 2, ftz=True, cmp_op=NEU), sel(3, 1, 2))
        self.assertNotIn(FLUSH, msl)
        self.assertIn('isnan(', msl)
        self.assertNotIn('==', msl)

    def test_ftz_cse_deduplicates_same_operand_across_comparisons(self):
        # Two FSET.FTZ comparing R1 against R2 and R1 against R3: R1 is flushed once (CSE), R2 and R3 once each -> 3 flushes instead of 4.
        msl = self.msl(fset(4, 1, 2, ftz=True), fset(5, 1, 3, ftz=True), sts(4, 16), mov_r(3, 5))
        self.assertEqual(msl.count(FLUSH), 3, msl)

    def test_provably_non_subnormal_i2f_skips_ftz(self):
        # I2F.F32.S32 produces 0 or |n| >= 1.0 (never a subnormal) -> comparing it against 0.0 skips FTZ completely.
        msl = self.msl(i2f_s32(4, 1), fsetp(4, RZ, ftz=True), sel(3, 1, 2))
        self.assertNotIn(FLUSH, msl)

    @unittest.skipUnless(os.environ.get('DMSH_TEST_GPU') and sys.platform == 'darwin' and shutil.which('xcrun'), 'set DMSH_TEST_GPU=1 on Mac')
    def test_self_compare_gpu_relaxed(self):
        # Execute all 16 Maxwell FSETP.<cmp>.FTZ R1, R1 modes plus copy-propagated MOV R2, R1; FSETP.NEU.FTZ R1, R2
        # on the Mac GPU under -fmetal-math-mode=relaxed (Apple AGX miscompiles fcmp nsz arcp afn ord/uno on NaN).
        sys.path.insert(0, str(HERE))
        from test_dmsh_ampere_orin import RUNNER, chain_rewrites, run_op  # noqa: E402

        # Inputs: qNaN, -qNaN, sNaN, +Inf, -Inf, +0.0, -0.0, subnormal, 1.0, -2.5
        vals = [0x7FC00000, 0xFFC00000, 0x7F800001, 0x7F800000, 0xFF800000, 0x00000000, 0x80000000, 0x00000001, 0x3F800000, 0xC0200000]
        is_nan = [True, True, True, False, False, False, False, False, False, False]
        rows = [[v, 1, 0] for v in vals]
        # Expected truth for each of the 16 FComp modes on (x, x):
        # F=0, LT=1, GT=4, NE=5 -> False; T=15, EQU=10, LEU=11, GEU=14 -> True;
        # NAN=8, LTU=9, GTU=12, NEU=13 -> isnan(x); EQ=2, LE=3, GE=6, NUM=7 -> !isnan(x).
        expect_fn = {
            0x0: lambda n: 0, 0x1: lambda n: 0, 0x4: lambda n: 0, 0x5: lambda n: 0,
            0xa: lambda n: 1, 0xb: lambda n: 1, 0xe: lambda n: 1, 0xf: lambda n: 1,
            0x8: lambda n: int(n), 0x9: lambda n: int(n), 0xc: lambda n: int(n), 0xd: lambda n: int(n),
            0x2: lambda n: int(not n), 0x3: lambda n: int(not n), 0x6: lambda n: int(not n), 0x7: lambda n: int(not n),
        }
        with tempfile.TemporaryDirectory(prefix='maxwell_self_cmp_gpu_') as tmp:
            work = Path(tmp)
            (work / 'run.m').write_text(RUNNER)
            subprocess.run(['clang', '-fobjc-arc', '-O1', str(work / 'run.m'), '-framework', 'Metal', '-framework', 'Foundation', '-o', str(work / 'run')], check=True, capture_output=True)
            steps, xc = chain_rewrites()
            env = dict(os.environ)

            for cmp_op, fn in expect_fn.items():
                prog = gpu_program_self(fsetp(1, 1, ftz=True, cmp_op=cmp_op), sel(4, 2, RZ))
                spec = dict(name=f'self_cmp_{cmp_op:x}', arch='sm50', program=prog, ins=['u', 'u', 'u'], outs=['u'], rows_in=rows)
                stage, got = run_op(spec, work, work / 'run', steps, xc, env)
                self.assertEqual(stage, 'ok', got)
                self.assertEqual([r[0] for r in got], [fn(n) for n in is_nan], f'FSETP.0x{cmp_op:x}.FTZ R1, R1 failed on GPU')

            # Copy-propagated self-compare: MOV R3, R1; FSETP.NEU.FTZ R1, R3
            prog = gpu_program_self(mov_r(3, 1), fsetp(1, 3, ftz=True, cmp_op=NEU), sel(4, 2, RZ))
            spec = dict(name='self_cmp_mov_neu', arch='sm50', program=prog, ins=['u', 'u', 'u'], outs=['u'], rows_in=rows)
            stage, got = run_op(spec, work, work / 'run', steps, xc, env)
            self.assertEqual(stage, 'ok', got)
            self.assertEqual([r[0] for r in got], [int(n) for n in is_nan], 'MOV R3, R1; FSETP.NEU.FTZ R1, R3 failed on GPU')


if __name__ == '__main__':
    unittest.main()
