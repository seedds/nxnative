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
def sel(rd, a, b, pred=0): return op(0x5ca, 52, rd=rd, a=a, b=b) | pred << 39                                           # SEL rd, a, b, P<pred>: keeps the predicate
def sts(rd, offset): return op(0xef58, 48, rd=rd, a=RZ) | 4 << 48 | offset << 20                                         # STS.B32 [RZ + offset], rd: keeps the result
def maddr(index): return 8 * (index + index // 3 + 1)
def bra(index, target_index, pred=PT): return 0xe24 << 52 | ((maddr(target_index) - (maddr(index) + 8)) & 0xffffff) << 20 | pred << 16 | 0xf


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

    def test_ftz_cse_and_i2f_elision(self):
        # Two dominated FSETP.NEU.FTZ compares against RZ on R1 share one FLT_MIN flush
        fsetp_p1 = op(0x5bb, 52, a=1, b=RZ) | NEU << 48 | 1 << 47 | PT << 39 | 1 << 3 | PT
        sel_p1 = op(0x5ca, 52, rd=2, a=1, b=2) | 1 << 39
        iadd_3 = op(0x5c10, 48, rd=3, a=3, b=2)
        msl = self.msl(fsetp(1, RZ), fsetp_p1, sel(3, 1, 2), sel_p1, iadd_3)
        self.assertEqual(msl.count(FLUSH), 1, msl)
        # I2F.F32.S32 cannot produce a subnormal f32 -> no FLT_MIN flush
        i2f_s32 = 0x5cb8000000070000 | (1 << 13) | (2 << 8) | (2 << 10) | (1 << 20) | 2
        self.assertNotIn(FLUSH, self.msl(i2f_s32, fsetp(2, RZ), sel(3, 1, 2)))

    def test_ftz_cse_dominator_scoping_and_deep_chain(self):
        # Sibling branches must not share activeFlushes entries across exit: both branches keep their own flush of R1.
        fsetp_p1 = op(0x5bb, 52, a=1, b=RZ) | NEU << 48 | 1 << 47 | PT << 39 | 1 << 3 | PT
        sibling = [
            fsetp(2, RZ, ftz=False),     # idx 3 (after 3 S2Rs)
            bra(4, 8, pred=0),           # idx 4 -> else at idx 8
            fsetp_p1,                    # idx 5 (then)
            sel(3, 1, 3, pred=1),        # idx 6
            bra(7, 10, pred=PT),         # idx 7 -> merge at idx 10
            fsetp_p1,                    # idx 8 (else)
            sel(3, 2, 3, pred=1),        # idx 9
        ]
        self.assertEqual(self.msl(*sibling).count(FLUSH), 2)

        # Deep dominator chain (PR #4676): iterative DFS must not overflow a 512 KB stack and still CSEs root -> leaf.
        iadd_r2 = op(0x5c10, 48, rd=2, a=2, b=1)
        def deep_chain(n):
            insts = [s2r_tid(1), s2r_tid(2), s2r_tid(3), fsetp_p1, sel(3, 1, 3, pred=1)]
            for _ in range(n):
                idx = len(insts)
                insts.extend([iadd_r2, fsetp(2, RZ, ftz=False), bra(idx + 2, idx + 4, pred=0), sts(3, 16)])
            insts.extend([fsetp_p1, sel(3, 1, 3, pred=1), sts(3, 8), EXIT])
            return code(*insts)

        # Dominator CSE across 64 nested merge blocks folds the bottom flush into the entry block's flush.
        with tempfile.TemporaryDirectory(prefix='maxwell_ftz_chain_') as d:
            work = Path(d)
            (work / 'k.bin').write_bytes(deep_chain(64))
            (work / 'jobs.json').write_text(json.dumps([dict(key='k', stage='cs', code=str(work / 'k.bin'), tex={}, img={}, attr={}, fout={}, local=[32, 1, 1], debug=True, shared=0x1000)]))
            r = subprocess.run([os.environ['DMSH_TEST_XLATE'], str(work / 'jobs.json'), d], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            sys.path.insert(0, str(TOOLS)); import dmsh_geometry
            dmsh_geometry.flatten_sets(work / 'k.spv')
            r = subprocess.run([str(TOOLS / 'spirv_cross_bin/spirv-cross'), '--msl', '--msl-version', dmsh_chain.MSL_VERSION, '--msl-argument-buffers', str(work / 'k.spv')], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.count(FLUSH), 1)

        # 6,000-block dominator chain under a 512 KB stack (overflows recursive VisitBlock with SIGSEGV).
        with tempfile.TemporaryDirectory(prefix='maxwell_ftz_deep_') as d:
            work = Path(d)
            (work / 'k.bin').write_bytes(deep_chain(6000))
            (work / 'jobs.json').write_text(json.dumps([dict(key='k', stage='cs', code=str(work / 'k.bin'), tex={}, img={}, attr={}, fout={}, local=[32, 1, 1], debug=True, shared=0x1000)]))
            preexec = None
            if sys.platform != 'win32':
                import resource
                _, hard = resource.getrlimit(resource.RLIMIT_STACK)
                limit = min(512 * 1024, hard) if hard > 0 else 512 * 1024
                preexec = lambda: resource.setrlimit(resource.RLIMIT_STACK, (limit, hard))
            r = subprocess.run([os.environ['DMSH_TEST_XLATE'], str(work / 'jobs.json'), d], capture_output=True, text=True, preexec_fn=preexec)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue((work / 'k.spv').exists(), r.stdout + r.stderr)

    def test_maxwell_native_half2_and_stg128_vector_store(self):
        # Maxwell HADD2_R (0x5d10) / HMUL2_R (0x5d08) / HFMA2_R (0x5d00) emit packed half2 arithmetic (HFMA2 uses single-rounded fma(half2)).
        hadd2_r = 0x5d10000000070000 | (1 << 8) | (2 << 20) | 3             # HADD2 R3, R1, R2
        hmul2_r = 0x5d08000000070000 | (1 << 8) | (2 << 20) | 3             # HMUL2 R3, R1, R2
        hfma2_r = 0x5d00000000070000 | (1 << 8) | (2 << 20) | (3 << 39) | 3 # HFMA2 R3, R1, R2, R3
        self.assertIn('as_type<half2>(', self.msl(hadd2_r))
        self.assertIn('as_type<half2>(', self.msl(hmul2_r))
        msl_fma = self.msl(hfma2_r)
        self.assertIn('fma(as_type<half2>(', msl_fma)
        # Maxwell STG.E.128 [R2], R4 (size=6 at bits 48..50, E=1 at bit 45) coalesces into one vector store helper.
        stg128 = 0xeed8000000070000 | (6 << 48) | (1 << 45) | (2 << 8) | 4
        with tempfile.TemporaryDirectory(prefix='maxwell_stg128_') as d:
            work = Path(d)
            (work / 'k.bin').write_bytes(code(s2r_tid(2), s2r_tid(3), s2r_tid(4), s2r_tid(5), s2r_tid(6), s2r_tid(7), stg128, EXIT))
            (work / 'jobs.json').write_text(json.dumps([dict(key='k', stage='cs', code=str(work / 'k.bin'), tex={}, img={}, attr={}, fout={}, local=[32, 1, 1], debug=True)]))
            r = subprocess.run([os.environ['DMSH_TEST_XLATE'], str(work / 'jobs.json'), d], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            sys.path.insert(0, str(TOOLS)); import dmsh_geometry
            dmsh_geometry.flatten_sets(work / 'k.spv')
            r = subprocess.run([str(TOOLS / 'spirv_cross_bin/spirv-cross'), '--msl', '--msl-version', dmsh_chain.MSL_VERSION, '--msl-argument-buffers', str(work / 'k.spv')], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            msl = r.stdout
            self.assertEqual(msl.count('atomic_fetch_or_explicit('), 1, msl)
            self.assertEqual(msl.count('*(reinterpret_cast<device uint*>'), 4, msl)


if __name__ == '__main__':
    unittest.main()
