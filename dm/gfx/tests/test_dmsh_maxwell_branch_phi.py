#!/usr/bin/env python3
"""Maxwell branch elimination through the offline translator: a conditional branch that skips an assignment is not
redundant when its target merges different values from the two paths. Covers three SSA shapes before PhiFunctions.Remove:
  1. Same-block def: R0 = 0 in the branching block, R0 = 1.0 in the next block (target phi: current vs nextBlock).
  2. Dominating def: R0 = 0 in a strict dominator before an earlier branch, R0 = 1.0 in nextBlock (target phi: dom vs nextBlock).
  3. Empty intermediate block: R0 = 0 in a strict dominator, R0 = 1.0 in a middle block whose own redundant branch is
     eliminated first, leaving it empty between current and nextBlock (target phi: dom vs midBlock).
In normal mode (debug = false) without the fix, BranchElimination drops the conditional SYNC so R0 = 1.0 for every
thread and the comparison behind P0 becomes dead code. Debug mode's comment nodes keep the branch. Needs DMSH_TEST_XLATE
(the translator) like the other translator tests."""
import json
import os
from pathlib import Path
import shutil
import struct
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
from test_dmsh_maxwell_ftz import EXIT, PT, RZ, code, op, sts  # noqa: E402

ONE = 0x3F800000
LE = 3
FLOAT_COMPARES = range(180, 192)  # OpFOrdEqual .. OpFUnordGreaterThanEqual


def mov32i(rd, bits):
    return 0x010000000007F000 | rd | (bits & 0xFFFFFFFF) << 20


def fsetp_le_c(a, slot, word, pred=0):
    # FSETP.LE.AND pred, PT, a, c[slot][word], PT
    return op(0x4BB, 52, a=a) | LE << 48 | PT << 39 | slot << 34 | word << 20 | pred << 3 | PT


def ssy(addr, target):
    return 0xE29 << 52 | ((target - addr - 8) & 0xFFFFFF) << 20 | PT << 16  # SSY target


def sync(pred=PT, inv=False):
    return 0x1E1F << 51 | int(inv) << 19 | pred << 16 | 0xF  # [@[!]Pn] SYNC


def bra(addr, target, pred=PT, inv=False):
    return 0xE24 << 52 | ((target - addr - 8) & 0xFFFFFF) << 20 | int(inv) << 19 | pred << 16 | 0xF  # [@[!]Pn] BRA target


def program_same_block():
    # Three instructions per 32-byte bundle after its scheduling word: instruction k sits at 32 * (k // 3) + 8 * (k % 3 + 1).
    return code(
        mov32i(0, 0),          # 0x08 R0 = 0
        fsetp_le_c(RZ, 3, 0),  # 0x10 P0 = 0 <= c[3][0]
        ssy(0x18, 0x48),       # 0x18 SSY L
        sync(0, inv=True),     # 0x28 @!P0 SYNC: leave with R0 = 0
        mov32i(0, ONE),        # 0x30 R0 = 1.0
        sync(),                # 0x38 SYNC
        sts(0, 8),             # 0x48 L: STS [RZ + 8], R0
        EXIT,                  # 0x50
        bra(0x58, 0x58),       # 0x58
    )


def program_dominating_def():
    # R0 = 0 is defined in B_init (strict dominator of B0); B0 does not define R0, so L's phi records (B_init, 0) and (B1, 1.0).
    return code(
        mov32i(0, 0),                          # 0x08 B_init: R0 = 0
        fsetp_le_c(RZ, 3, 1, pred=1),          # 0x10 B_init: P1 = 0 <= c[3][1]
        bra(0x18, 0x58, pred=1, inv=True),     # 0x18 B_init: @!P1 BRA L_exit
        fsetp_le_c(RZ, 3, 0, pred=0),          # 0x28 B0: P0 = 0 <= c[3][0]
        ssy(0x30, 0x68),                       # 0x30 B0: SSY L
        sync(0, inv=True),                     # 0x38 B0: @!P0 SYNC -> L
        mov32i(0, ONE),                        # 0x48 B1: R0 = 1.0
        sync(),                                # 0x50 B1: SYNC -> L (jumps past L_exit)
        EXIT,                                  # 0x58 L_exit: EXIT
        sts(0, 8),                             # 0x68 L: STS [RZ + 8], R0
        EXIT,                                  # 0x70
        bra(0x78, 0x78),                       # 0x78
    )


def program_empty_mid_block():
    # B_mid sets R0 = 1.0 and ends with a redundant @P1 BRA L before B1's SYNC -> L. Once copy propagation and
    # BranchElimination empty B_mid, Next(B0) skips B_mid to B1 while L's phi still records (B_init, 0) and (B_mid, 1.0).
    return code(
        mov32i(0, 0),                          # 0x08 B_init: R0 = 0
        fsetp_le_c(RZ, 3, 1, pred=1),          # 0x10 B_init: P1 = 0 <= c[3][1]
        bra(0x18, 0x70, pred=1, inv=True),     # 0x18 B_init: @!P1 BRA L_exit
        fsetp_le_c(RZ, 3, 0, pred=0),          # 0x28 B0: P0 = 0 <= c[3][0]
        ssy(0x30, 0x68),                       # 0x30 B0: SSY L
        sync(0, inv=True),                     # 0x38 B0: @!P0 SYNC -> L
        mov32i(0, ONE),                        # 0x48 B_mid: R0 = 1.0
        bra(0x50, 0x68, pred=1),               # 0x50 B_mid: @P1 BRA L (redundant with B1's SYNC -> L)
        sync(),                                # 0x58 B1: SYNC -> L
        sts(0, 8),                             # 0x68 L: STS [RZ + 8], R0
        EXIT,                                  # 0x70 L_exit: EXIT
        bra(0x78, 0x78),                       # 0x78
    )


CASES = (
    ('same_block', program_same_block, 1),
    ('dominating_def', program_dominating_def, 2),
    ('empty_mid_block', program_empty_mid_block, 2),
)


def opcodes(spv):
    words = struct.unpack(f'<{len(spv) // 4}I', spv)
    i, out = 5, []
    while i < len(words) and words[i] >> 16:
        out.append(words[i] & 0xFFFF)
        i += words[i] >> 16
    return out


@unittest.skipUnless(os.environ.get('DMSH_TEST_XLATE'), 'set DMSH_TEST_XLATE to the offline translator')
class MaxwellBranchPhi(unittest.TestCase):
    def translate(self, prog_bytes, debug):
        spirv_cross = dmsh_chain.SPIRV_CROSS if Path(dmsh_chain.SPIRV_CROSS).is_file() else shutil.which('spirv-cross')
        self.assertIsNotNone(spirv_cross, 'needs spirv-cross')
        assert spirv_cross is not None
        with tempfile.TemporaryDirectory(prefix='maxwell_branch_phi_') as d:
            work = Path(d)
            (work / 'k.bin').write_bytes(prog_bytes)
            (work / 'jobs.json').write_text(json.dumps([dict(
                key='k', stage='cs', code=str(work / 'k.bin'),
                tex={}, img={}, attr={}, fout={}, local=[32, 1, 1], debug=debug, shared=0x1000,
            )]))
            r = subprocess.run([os.environ['DMSH_TEST_XLATE'], str(work / 'jobs.json'), d], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue((work / 'k.spv').exists(), r.stdout + r.stderr)
            spv = (work / 'k.spv').read_bytes()
            spirv_val = shutil.which('spirv-val')
            if spirv_val:
                v = subprocess.run([spirv_val, '--target-env', 'vulkan1.2', str(work / 'k.spv')], capture_output=True, text=True)
                self.assertEqual(v.returncode, 0, v.stdout + v.stderr)
            dmsh_geometry.flatten_sets(work / 'k.spv')
            r = subprocess.run([spirv_cross, *dmsh_chain.CROSS_MSL, str(work / 'k.spv')], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            return spv

    def test_normal_mode_keeps_the_condition(self):
        for name, builder, expected_compares in CASES:
            with self.subTest(case=name):
                count = sum(o in FLOAT_COMPARES for o in opcodes(self.translate(builder(), debug=False)))
                self.assertEqual(
                    count, expected_compares,
                    f'{name} (normal mode): expected {expected_compares} float comparison(s), got {count}',
                )

    def test_debug_mode_keeps_the_condition(self):
        for name, builder, expected_compares in CASES:
            with self.subTest(case=name):
                count = sum(o in FLOAT_COMPARES for o in opcodes(self.translate(builder(), debug=True)))
                self.assertEqual(count, expected_compares, f'{name} (debug mode)')


if __name__ == '__main__':
    unittest.main()
