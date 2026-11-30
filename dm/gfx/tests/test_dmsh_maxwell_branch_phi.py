#!/usr/bin/env python3
"""Maxwell branch elimination through the offline translator: a conditional branch that skips an assignment is not
redundant when its target merges different values from the two paths. The program sets R0 = 0, compares c[3][0] (a
uniform the translator cannot fold) with 0, and inside an SSY / SYNC region leaves early when the comparison fails,
otherwise sets R0 = 1.0; the stored value must still depend on the comparison. Before the fix, normal mode
(debug = false) removed the conditional SYNC as redundant, so R0 = 1.0 for every thread and the comparison was dead
code. Debug mode's comment nodes kept the branch, which is why only normal mode showed it. Needs DMSH_TEST_XLATE (the
translator) like the other translator tests."""
import json, os, struct, subprocess, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_dmsh_maxwell_ftz import EXIT, PT, RZ, code, op, sts   # noqa: E402

TOOLS = Path(__file__).resolve().parents[1] / 'tools'
sys.path.insert(0, str(TOOLS)); import dmsh_chain   # noqa: E402  (the chain's MSL version)
ONE = 0x3f800000
LE = 3
FLOAT_COMPARES = range(180, 192)   # OpFOrdEqual .. OpFUnordGreaterThanEqual


def mov32i(rd, bits): return 0x010000000007f000 | rd | (bits & 0xffffffff) << 20
def fsetp_le_c(a, slot, word): return op(0x4bb, 52, a=a) | LE << 48 | PT << 39 | slot << 34 | word << 20 | 0 << 3 | PT   # FSETP.LE.AND P0, PT, a, c[slot][word], PT
def ssy(addr, target): return 0xe29 << 52 | ((target - addr - 8) & 0xffffff) << 20 | PT << 16               # SSY target
def sync(pred=PT, inv=False): return 0x1e1f << 51 | int(inv) << 19 | pred << 16 | 0xf                       # [@[!]Pn] SYNC
def bra(addr, target): return 0xe24 << 52 | ((target - addr - 8) & 0xffffff) << 20 | PT << 16 | 0xf         # BRA target


def program():
    # Three instructions per 32-byte bundle after its scheduling word: instruction k sits at 32 * (k // 3) + 8 * (k % 3 + 1).
    return code(mov32i(0, 0),          # 0x08 R0 = 0
                fsetp_le_c(RZ, 3, 0),  # 0x10 P0 = 0 <= c[3][0]
                ssy(0x18, 0x48),       # 0x18 SSY L
                sync(0, inv=True),     # 0x28 @!P0 SYNC: leave with R0 = 0
                mov32i(0, ONE),        # 0x30 R0 = 1.0
                sync(),                # 0x38 SYNC
                sts(0, 8),             # 0x48 L: STS [RZ + 8], R0
                EXIT,                  # 0x50
                bra(0x58, 0x58))       # 0x58


def opcodes(spv):
    words = struct.unpack(f'<{len(spv) // 4}I', spv)
    i, out = 5, []
    while i < len(words) and words[i] >> 16:
        out.append(words[i] & 0xffff)
        i += words[i] >> 16
    return out


@unittest.skipUnless(os.environ.get('DMSH_TEST_XLATE'), 'set DMSH_TEST_XLATE to the offline translator')
class MaxwellBranchPhi(unittest.TestCase):
    def translate(self, debug):
        with tempfile.TemporaryDirectory(prefix='maxwell_branch_phi_') as d:
            work = Path(d); (work / 'k.bin').write_bytes(program())
            (work / 'jobs.json').write_text(json.dumps([dict(key='k', stage='cs', code=str(work / 'k.bin'), tex={}, img={}, attr={}, fout={}, local=[32, 1, 1], debug=debug, shared=0x1000)]))
            r = subprocess.run([os.environ['DMSH_TEST_XLATE'], str(work / 'jobs.json'), d], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue((work / 'k.spv').exists(), r.stdout + r.stderr)
            spv = (work / 'k.spv').read_bytes()
            sys.path.insert(0, str(TOOLS)); import dmsh_geometry
            dmsh_geometry.flatten_sets(work / 'k.spv')
            r = subprocess.run([str(TOOLS / 'spirv_cross_bin/spirv-cross'), '--msl', '--msl-version', dmsh_chain.MSL_VERSION, '--msl-argument-buffers', str(work / 'k.spv')], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            return spv

    def test_normal_mode_keeps_the_condition(self):
        self.assertTrue(any(o in FLOAT_COMPARES for o in opcodes(self.translate(debug=False))),
                        'normal mode: the comparison is gone, so R0 = 1.0 for every thread')

    def test_debug_mode_keeps_the_condition(self):
        self.assertTrue(any(o in FLOAT_COMPARES for o in opcodes(self.translate(debug=True))))


if __name__ == '__main__':
    unittest.main()
