#!/usr/bin/env python3
"""Maxwell FMUL / FFMA with .FMZ through the offline translator: a product with a zero factor is zero whatever the other
factor (0 times Inf or NaN gives 0, not NaN), the rule the translator already follows for Ampere (AFmz). The flag is the
two-bit field 1 = .FTZ, 2 = .FMZ: bits 44..45 of FMUL (register, immediate and constant forms), bits 53..54 of FFMA and
of FMUL32I / FFMA32I. On Maxwell .FMZ also implies .FTZ, which directed rounding honors. Needs DMSH_TEST_XLATE (the
translator); set DMSH_TEST_GPU=1 on Mac to also execute the translated kernels on the Metal GPU."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent / 'tools'
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(TOOLS))
import dmsh_chain  # noqa: E402
import dmsh_geometry  # noqa: E402
from test_dmsh_ampere_orin import RUNNER, chain_rewrites, run_op  # noqa: E402
from test_dmsh_maxwell_ftz import EXIT, RZ, code, op, s2r_tid, sts  # noqa: E402

ZERO_TEST = re.compile(r'== 0\.0')
FTZ, FMZ = 1, 2
RN, RM, RZ_MODE = 0, 1, 3
SCALE_D2, SCALE_M8 = 1, 4
TWO = 0x40000000       # 2.0f
POS_INF = 0x7F800000   # +Inf
NEG_INF = 0xFF800000   # -Inf
QNAN = 0x7FC00000      # quiet NaN
POS_ZERO = 0x00000000
NEG_ZERO = 0x80000000
DENORM = 0x00000001    # smallest positive FP32 subnormal
FLT_MIN = 0x00800000   # smallest positive FP32 normal
HUGE = 0x7E967699      # 1e38f (huge * 8 overflows to +Inf)
THREE_HALF = 0x40600000  # 3.5f
NEG_225 = 0xC0100000   # -2.25f
SEVEN = 0x40E00000     # 7.0f
ONE = 0x3F800000       # 1.0f
THREE = 0x40400000     # 3.0f
FOUR = 0x40800000      # 4.0f
SIX = 0x40C00000       # 6.0f
TEN = 0x41200000       # 10.0f


def imm20_bits(f32_bits):
    imm20 = (f32_bits >> 12) & 0xFFFFF
    return (imm20 & 0x7FFFF) << 20 | ((imm20 >> 19) & 1) << 56


def fmul_r(rd, a, b, mode=FMZ, scale=0, rnd=RN):
    return op(0xB8D, 51, rd=rd, a=a, b=b) | rnd << 39 | scale << 41 | mode << 44


def fmul_i(rd, a, f32_bits, mode=FMZ, scale=0, rnd=RN):
    return op(0x1C, 57, rd=rd, a=a) | 0xD << 51 | imm20_bits(f32_bits) | rnd << 39 | scale << 41 | mode << 44


def fmul_c(rd, a, slot, word, mode=FMZ, scale=0, rnd=RN):
    return op(0x98D, 51, rd=rd, a=a) | slot << 34 | word << 20 | rnd << 39 | scale << 41 | mode << 44


def fmul32i(rd, a, imm, mode=FMZ):
    return op(0x1E, 56, rd=rd, a=a) | (imm & 0xFFFFFFFF) << 20 | mode << 53


def ffma_r(rd, a, b, c, mode=FMZ, rnd=RN):
    return op(0xB3, 55, rd=rd, a=a, b=b) | c << 39 | rnd << 51 | mode << 53


def ffma_i(rd, a, f32_bits, c, mode=FMZ, rnd=RN):
    return op(0x19, 57, rd=rd, a=a) | 1 << 55 | imm20_bits(f32_bits) | c << 39 | rnd << 51 | mode << 53


def ffma_c(rd, a, slot, word, c, mode=FMZ, rnd=RN):
    return op(0x93, 55, rd=rd, a=a) | slot << 34 | word << 20 | c << 39 | rnd << 51 | mode << 53


def ffma_rc(rd, a, b, slot, word, mode=FMZ, rnd=RN):
    return op(0xA3, 55, rd=rd, a=a) | slot << 34 | word << 20 | b << 39 | rnd << 51 | mode << 53


def ffma32i(rd, a, imm, mode=FMZ):
    return op(0x3, 58, rd=rd, a=a) | (imm & 0xFFFFFFFF) << 20 | mode << 53


def gpu_program(*insts):
    # Shared-memory harness matching test_dmsh_ampere_orin.run_op: loads R1..R3 (and R4 = R3 for FFMA32I), stores R4.
    body = [
        s2r_tid(9),
        0x3848000000070008 | 9 << 8 | 4 << 20,  # SHL R8, R9, 4
        0xEF4C000000070000 | 1 | 8 << 8 | 0 << 20,
        0xEF4C000000070000 | 2 | 8 << 8 | 4 << 20,
        0xEF4C000000070000 | 3 | 8 << 8 | 8 << 20,
        0xEF4C000000070000 | 4 | 8 << 8 | 8 << 20,
        *insts,
        0xEF5C000000070000 | 4 | 8 << 8 | 12 << 20,
        EXIT,
    ]
    return code(*body)


def is_nan_bits(bits):
    return (bits & 0x7FFFFFFF) > 0x7F800000


@unittest.skipUnless(os.environ.get('DMSH_TEST_XLATE'), 'set DMSH_TEST_XLATE to the offline translator')
class MaxwellMultiplyFmz(unittest.TestCase):
    def msl(self, *body):
        """Translate body between S2R R1..R3 = thread index (nothing folds) and STS R3."""
        spirv_cross = dmsh_chain.SPIRV_CROSS if Path(dmsh_chain.SPIRV_CROSS).is_file() else shutil.which('spirv-cross')
        self.assertIsNotNone(spirv_cross, 'needs spirv-cross')
        assert spirv_cross is not None
        with tempfile.TemporaryDirectory(prefix='maxwell_fmz_') as d:
            work = Path(d)
            (work / 'k.bin').write_bytes(code(s2r_tid(1), s2r_tid(2), s2r_tid(3), *body, sts(3, 8), EXIT))
            (work / 'jobs.json').write_text(json.dumps([dict(
                key='k', stage='cs', arch='sm50', code=str(work / 'k.bin'),
                tex={}, img={}, attr={}, fout={}, local=[32, 1, 1], debug=True, shared=0x1000,
            )]))
            r = subprocess.run([os.environ['DMSH_TEST_XLATE'], str(work / 'jobs.json'), d], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue((work / 'k.spv').exists(), r.stdout + r.stderr)
            spirv_val = shutil.which('spirv-val')
            if spirv_val:
                v = subprocess.run([spirv_val, '--target-env', 'vulkan1.2', str(work / 'k.spv')], capture_output=True, text=True)
                self.assertEqual(v.returncode, 0, v.stdout + v.stderr)
            dmsh_geometry.flatten_sets(work / 'k.spv')
            r = subprocess.run([spirv_cross, *dmsh_chain.CROSS_MSL, str(work / 'k.spv')], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout

    def zero_tests(self, *body):
        return len(ZERO_TEST.findall(self.msl(*body)))

    def test_fmul_forms(self):
        fmul_r_msl = self.msl(fmul_r(3, 1, 2, mode=FMZ))
        self.assertEqual(len(ZERO_TEST.findall(fmul_r_msl)), 2)
        self.assertRegex(fmul_r_msl, r'\?\s*(?:0\.0|0)\s*:', 'FMUL.FMZ must select zero when a factor is zero')
        self.assertEqual(self.zero_tests(fmul_r(3, 1, 2, mode=FTZ)), 0)
        self.assertEqual(self.zero_tests(fmul_r(3, 1, 2, mode=0)), 0)
        self.assertEqual(self.zero_tests(fmul_i(3, 1, TWO, mode=FMZ)), 1)
        self.assertEqual(self.zero_tests(fmul_i(3, 1, TWO, mode=0)), 0)
        self.assertEqual(self.zero_tests(fmul_c(3, 1, 3, 4, mode=FMZ)), 2)
        self.assertEqual(self.zero_tests(fmul_c(3, 1, 3, 4, mode=FTZ)), 0)
        self.assertEqual(self.zero_tests(fmul32i(3, 1, TWO, mode=FMZ)), 1)
        self.assertEqual(self.zero_tests(fmul32i(3, 1, TWO, mode=0)), 0)

    def test_ffma_forms(self):
        ffma_r_msl = self.msl(ffma_r(3, 1, 2, 3, mode=FMZ))
        self.assertEqual(len(ZERO_TEST.findall(ffma_r_msl)), 2)
        m = re.search(r'fma\((_\d+),\s*(_\d+),\s*(_\d+)\)', ffma_r_msl)
        self.assertIsNotNone(m, ffma_r_msl)
        assert m is not None
        self.assertRegex(ffma_r_msl, rf'\?\s*(?:as_type<int>\({m.group(3)}\)|{m.group(3)})\s*:', 'FFMA.FMZ must select its addend when a factor is zero')
        self.assertEqual(self.zero_tests(ffma_r(3, 1, 2, 3, mode=FTZ)), 0)
        self.assertEqual(self.zero_tests(ffma_r(3, 1, 2, 3, mode=0)), 0)
        self.assertEqual(self.zero_tests(ffma_i(3, 1, TWO, 3, mode=FMZ)), 1)
        self.assertEqual(self.zero_tests(ffma_i(3, 1, TWO, 3, mode=0)), 0)
        self.assertEqual(self.zero_tests(ffma_c(3, 1, 3, 4, 3, mode=FMZ)), 2)
        self.assertEqual(self.zero_tests(ffma_c(3, 1, 3, 4, 3, mode=0)), 0)
        self.assertEqual(self.zero_tests(ffma_rc(3, 1, 2, 3, 4, mode=FMZ)), 2)
        self.assertEqual(self.zero_tests(ffma_rc(3, 1, 2, 3, 4, mode=0)), 0)
        self.assertEqual(self.zero_tests(ffma32i(3, 1, TWO, mode=FMZ)), 1)
        self.assertEqual(self.zero_tests(ffma32i(3, 1, TWO, mode=0)), 0)

    def test_fmul_scale_and_directed_rounding_ftz(self):
        m8_msl = self.msl(fmul_r(3, 1, 2, mode=FMZ, scale=SCALE_M8))
        self.assertEqual(len(ZERO_TEST.findall(m8_msl)), 2)
        # Factors must be tested before folding the multiply scale (8.0) into srcA.
        scale_m = re.search(r'(?:spvFMul\((_\d+),\s*8\.0\)|(_\d+)\s*\*\s*8\.0)', m8_msl)
        self.assertIsNotNone(scale_m, m8_msl)
        assert scale_m is not None
        scaled_src = scale_m.group(1) or scale_m.group(2)
        self.assertIn(f'{scaled_src} == 0.0', m8_msl)
        self.assertLess(m8_msl.index(f'{scaled_src} == 0.0'), scale_m.start(), m8_msl)
        # Directed rounding with .FMZ implies .FTZ on Maxwell, so inputs are flushed via the 0x00800000 subnormal mask.
        rm_msl = self.msl(fmul_r(3, 1, 2, mode=FMZ, rnd=RM))
        self.assertEqual(len(ZERO_TEST.findall(rm_msl)), 2)
        self.assertIn('8388608u', rm_msl)
        rz_msl = self.msl(ffma_r(3, 1, 2, 3, mode=FMZ, rnd=RZ_MODE))
        self.assertEqual(len(ZERO_TEST.findall(rz_msl)), 2)
        self.assertIn('8388608u', rz_msl)

    @unittest.skipUnless(os.environ.get('DMSH_TEST_GPU') and sys.platform == 'darwin' and shutil.which('xcrun'), 'set DMSH_TEST_GPU=1 on Mac')
    def test_gpu_runtime_semantics(self):
        with tempfile.TemporaryDirectory(prefix='maxwell_fmz_gpu_') as tmp:
            work = Path(tmp)
            (work / 'run.m').write_text(RUNNER)
            subprocess.run(['clang', '-fobjc-arc', '-O1', str(work / 'run.m'), '-framework', 'Metal', '-framework', 'Foundation', '-o', str(work / 'run')], check=True, capture_output=True)
            steps, xc = chain_rewrites()
            env = dict(os.environ)

            def run_case(name, inst, rows, cbuf=None):
                spec: dict = dict(name=name, arch='sm50', program=gpu_program(inst), ins=['u', 'u', 'u'], outs=['u'], rows_in=rows)
                if cbuf is not None:
                    spec['cbuf'] = cbuf
                stage, got = run_op(spec, work, work / 'run', steps, xc, env)
                self.assertEqual(stage, 'ok', got)
                return [row[0] for row in got]

            # FMUL.FMZ: 0 * Inf and 0 * NaN give +0.0; non-zero products stay IEEE.
            fmul_rows = [
                [POS_ZERO, POS_INF, 0], [POS_INF, POS_ZERO, 0], [NEG_ZERO, POS_INF, 0], [POS_ZERO, NEG_INF, 0],
                [POS_ZERO, QNAN, 0], [QNAN, NEG_ZERO, 0], [TWO, THREE, 0], [TWO, POS_INF, 0],
            ]
            self.assertEqual(
                run_case('fmul_fmz', fmul_r(4, 1, 2, mode=FMZ), fmul_rows),
                [POS_ZERO, POS_ZERO, POS_ZERO, POS_ZERO, POS_ZERO, POS_ZERO, SIX, POS_INF],
            )
            # Plain FMUL control: 0 * Inf gives NaN under -fmetal-math-mode=relaxed.
            plain_got = run_case('fmul_plain', fmul_r(4, 1, 2, mode=0), [[POS_ZERO, POS_INF, 0], [TWO, THREE, 0]])
            self.assertTrue(is_nan_bits(plain_got[0]), hex(plain_got[0]))
            self.assertEqual(plain_got[1], SIX)

            # FMUL.FMZ with scale: M8 overflowing srcA still yields 0 against 0; D2 on FLT_MIN does not falsely trigger .FMZ zero
            # (Apple AGX flushes subnormal fmul output FLT_MIN * 0.5 -> 0.0 so the IEEE product with +Inf is NaN, not +0.0; 2 * FLT_MIN stays normal and yields +Inf).
            self.assertEqual(
                run_case('fmul_fmz_m8', fmul_r(4, 1, 2, mode=FMZ, scale=SCALE_M8), [[HUGE, POS_ZERO, 0], [POS_ZERO, POS_INF, 0]]),
                [POS_ZERO, POS_ZERO],
            )
            d2_got = run_case('fmul_fmz_d2', fmul_r(4, 1, 2, mode=FMZ, scale=SCALE_D2), [[FLT_MIN, POS_INF, 0], [0x01000000, POS_INF, 0], [POS_ZERO, POS_INF, 0]])
            self.assertTrue(is_nan_bits(d2_got[0]), hex(d2_got[0]))
            self.assertEqual(d2_got[1:], [POS_INF, POS_ZERO])

            # FFMA.FMZ: 0 * Inf + c and 0 * NaN + c yield c unchanged.
            ffma_rows = [
                [POS_ZERO, POS_INF, THREE_HALF], [POS_INF, POS_ZERO, NEG_225],
                [POS_ZERO, QNAN, SEVEN], [QNAN, NEG_ZERO, ONE], [TWO, THREE, FOUR],
            ]
            self.assertEqual(
                run_case('ffma_fmz', ffma_r(4, 1, 2, 3, mode=FMZ), ffma_rows),
                [THREE_HALF, NEG_225, SEVEN, ONE, TEN],
            )

            # FMUL32I.FMZ and FFMA32I.FMZ against +Inf immediate.
            self.assertEqual(
                run_case('fmul32i_fmz', fmul32i(4, 1, POS_INF, mode=FMZ), [[POS_ZERO, 0, 0], [TWO, 0, 0]]),
                [POS_ZERO, POS_INF],
            )
            self.assertEqual(
                run_case('ffma32i_fmz', ffma32i(4, 1, POS_INF, mode=FMZ), [[POS_ZERO, 0, THREE_HALF], [NEG_ZERO, 0, NEG_225]]),
                [THREE_HALF, NEG_225],
            )

            # Directed rounding + .FMZ implies .FTZ: subnormal factor flushes to 0 before the .FMZ zero test.
            self.assertEqual(
                run_case('fmul_fmz_rm', fmul_r(4, 1, 2, mode=FMZ, rnd=RM), [[DENORM, POS_INF, 0], [POS_ZERO, QNAN, 0]]),
                [POS_ZERO, POS_ZERO],
            )
            self.assertEqual(
                run_case('ffma_fmz_rz', ffma_r(4, 1, 2, 3, mode=FMZ, rnd=RZ_MODE), [[DENORM, POS_INF, THREE_HALF], [POS_ZERO, QNAN, NEG_225]]),
                [THREE_HALF, NEG_225],
            )
            # RZ factor is constant zero: 0 * Inf + c folds cleanly to c.
            self.assertEqual(
                run_case('ffma_fmz_rz_reg', ffma_r(4, RZ, 2, 3, mode=FMZ), [[0, POS_INF, THREE_HALF], [0, QNAN, NEG_225]]),
                [THREE_HALF, NEG_225],
            )


if __name__ == '__main__':
    unittest.main()
