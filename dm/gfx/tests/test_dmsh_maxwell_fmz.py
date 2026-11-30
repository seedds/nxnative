#!/usr/bin/env python3
"""Maxwell FMUL / FFMA with .FMZ through the offline translator: a product with a zero factor is zero whatever the other
factor (0 times Inf or NaN gives 0, not NaN), the rule the translator already follows for Ampere (AFmz). The flag is the
two-bit field 1 = .FTZ, 2 = .FMZ: bits 44..45 of FMUL (register form), bits 53..54 of FFMA and of FMUL32I / FFMA32I.
Before the fix the Maxwell emitters passed only .FTZ on and translated .FMZ as a plain product. The checks count the
comparisons with 0.0 in the MSL. Needs DMSH_TEST_XLATE (the translator) like the other translator tests."""
import json, os, re, subprocess, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_dmsh_maxwell_ftz import EXIT, code, op, s2r_tid, sts   # noqa: E402

TOOLS = Path(__file__).resolve().parents[1] / 'tools'
sys.path.insert(0, str(TOOLS)); import dmsh_chain   # noqa: E402  (the chain's MSL version)
ZERO_TEST = re.compile(r'== 0\.0')
FTZ, FMZ = 1, 2
TWO = 0x40000000   # 2.0


def fmul(rd, a, b, mode=FMZ): return op(0xb8d, 51, rd=rd, a=a, b=b) | mode << 44                  # FMUL[.FTZ|.FMZ] rd, a, b
def ffma(rd, a, b, c, mode=FMZ): return op(0xb3, 55, rd=rd, a=a, b=b) | c << 39 | mode << 53       # FFMA[.FTZ|.FMZ] rd, a, b, c
def fmul32i(rd, a, imm, mode=FMZ): return op(0x1e, 56, rd=rd, a=a) | imm << 20 | mode << 53       # FMUL32I[.FTZ|.FMZ] rd, a, imm
def ffma32i(rd, a, imm, mode=FMZ): return op(0x3, 58, rd=rd, a=a) | imm << 20 | mode << 53        # FFMA32I[.FTZ|.FMZ] rd, a, imm, rd


@unittest.skipUnless(os.environ.get('DMSH_TEST_XLATE'), 'set DMSH_TEST_XLATE to the offline translator')
class MaxwellMultiplyFmz(unittest.TestCase):
    def msl(self, *body):
        """body between S2R R1, R2, R3 = the thread index (nothing to fold) and the store of R3"""
        with tempfile.TemporaryDirectory(prefix='maxwell_fmz_') as d:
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

    def zero_tests(self, *body):
        return len(ZERO_TEST.findall(self.msl(*body)))

    def test_fmul_fmz_tests_both_factors(self):
        self.assertEqual(self.zero_tests(fmul(3, 1, 2)), 2)

    def test_fmul_ftz_is_not_fmz(self):
        self.assertEqual(self.zero_tests(fmul(3, 1, 2, mode=FTZ)), 0)

    def test_fmul_plain(self):
        self.assertEqual(self.zero_tests(fmul(3, 1, 2, mode=0)), 0)

    def test_ffma_fmz_tests_both_factors(self):
        self.assertEqual(self.zero_tests(ffma(3, 1, 2, 3)), 2)

    def test_ffma_plain(self):
        self.assertEqual(self.zero_tests(ffma(3, 1, 2, 3, mode=0)), 0)

    def test_fmul32i_fmz(self):
        self.assertGreaterEqual(self.zero_tests(fmul32i(3, 1, TWO)), 1)

    def test_ffma32i_fmz(self):
        self.assertGreaterEqual(self.zero_tests(ffma32i(3, 1, TWO)), 1)

    def test_fmul32i_plain(self):
        self.assertEqual(self.zero_tests(fmul32i(3, 1, TWO, mode=0)), 0)


if __name__ == '__main__':
    unittest.main()
