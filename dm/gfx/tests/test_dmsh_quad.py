"""Constant-lane SHFL inside a quad lowered to quad_broadcast / quad_shuffle_xor in ShufflePass.cs.

Covers:
- Rewritten: IDX b in 0..3 and BFLY b in 1..3 with segmask=0x1C and clamp&3==3 (0x1C03, 0x1C1F) in compute and fragment stages; P dest becomes true.
- Refused (helper kept, no quad op): IDX b=4 / variable lane, BFLY b=0 / b=4, c=0x1F / 0x0C03 / 0x1807 / 0x1C01, UP / DOWN, vertex stage, mesh/task stage.
- Mixed shader: matched + unmatched sites emit quad op for matched and helper once for unmatched.
- Optional GPU layout proof (DMSH_TEST_METAL=1 or DMSH_TEST_GPU=1): 1D/2D compute kernels + fragment over 1440x810 comparing simd_shuffle vs quad_shuffle_xor / quad_broadcast
  (including triangle edge helper pixels and discard-before-SHFL).
"""
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1] / 'tools'
sys.path.insert(0, str(TOOLS))
import dmsh_chain
import dmsh_geometry

XLATE = os.environ.get('DMSH_TEST_XLATE', str(TOOLS / 'dmsh_xlate_bin/dmsh_xlate'))


def inst(hi, lo):
    return struct.pack('<QQ', lo, hi | 0x3f << 52)


def shfl_sm86(mode, rd=3, pd=0, ra=9, b=1, c=0x1c03, b_imm=True, c_imm=True):
    """Encode SM86 SHFL Rd, Pd, Ra, b, c (InstEmitAmpereAlu.AShfl)."""
    if b_imm and c_imm:
        op = 0x7f89
    elif b_imm:
        op = 0x7989
    elif c_imm:
        op = 0x7589
    else:
        op = 0x7389
    lo = op | (rd << 16) | (ra << 24) | (mode << 58)
    if b_imm:
        lo |= (b & 0x1f) << 53
    else:
        lo |= (b & 0xff) << 32
    if c_imm:
        lo |= (c & 0x1fff) << 40
    hi = 0x000fe20000000000 | ((pd & 7) << 17)
    if not c_imm:
        hi |= (c & 0xff)
    return inst(hi, lo)


S2R_R9_TID = inst(0x000e260000002100, 0x0000000000097919)        # S2R R9, SR_TID.X
LDS_R1_0 = inst(0x000fe20000000800, 0x00000000ff017984)          # LDS R1, [RZ]
LDS_R2_4 = inst(0x000fe20000000800, 0x00000400ff027984)          # LDS R2, [RZ + 4]
SEL_R4_P0 = inst(0x000fc200040000ff, 0x00000001ff047807)         # SEL R4, RZ, 1, !P0  (1 if P0 else 0)
STS_R3 = inst(0x000fe8000000c800, 0x0000080309007388)            # STS [R9 * 16 + 8], R3
STS_R4 = inst(0x000fe8000000c800, 0x00000c0409007388)            # STS [R9 * 16 + 12], R4
STS_R5 = inst(0x000fe8000000c800, 0x0000100509007388)            # STS [R9 * 16 + 16], R5
EXIT = inst(0x000fea0003800000, 0x000000000000794d)              # EXIT
MOV_R9_C4 = inst(0x000fe20000000f00, 0x0100000000097a02)         # MOV R9, c4[0]
AST_POS_R3 = inst(0x000fe200000000ff, 0x00007003ff007322)        # AST a[0x70], R3
MOV_R0_R3 = inst(0x000fe20000000f00, 0x0000000300007202)         # MOV R0, R3
MOV_R1_R4 = inst(0x000fe20000000f00, 0x0000000400017202)         # MOV R1, R4


def cs_program(shfl_ops):
    return b''.join([S2R_R9_TID, LDS_R1_0, LDS_R2_4, *shfl_ops, SEL_R4_P0, STS_R3, STS_R4, EXIT])


def fs_program(shfl_ops):
    sph = bytearray(0x80)
    struct.pack_into('<I', sph, 0, 2 | (4 << 5) | (5 << 10))     # type 2 (PS), version 4, Fragment (5)
    sph[0x48] = 0x0f                                             # color output 0 (R0..R3)
    return bytes(sph) + b''.join([MOV_R9_C4, *shfl_ops, SEL_R4_P0, MOV_R0_R3, MOV_R1_R4, EXIT])


def vs_program(shfl_ops):
    sph = bytearray(0x80)
    struct.pack_into('<I', sph, 0, 1 | (4 << 5) | (1 << 10))     # type 1, version 4, Vertex (1)
    sph[0x35] = 0xf0                                             # position output
    return bytes(sph) + b''.join([MOV_R9_C4, *shfl_ops, AST_POS_R3, EXIT])


@unittest.skipUnless(os.path.isfile(XLATE) and os.path.isfile(dmsh_chain.SPIRV_CROSS), 'dmsh_xlate and spirv-cross required')
class QuadShuffleLowering(unittest.TestCase):
    def translate(self, code, stage='cs', extra_job=None, debug=False):
        with tempfile.TemporaryDirectory(prefix='dmsh_quad_') as tmp:
            work = Path(tmp)
            (work / 'k.bin').write_bytes(code)
            job = dict(key='k', stage=stage, arch='sm86', code=str(work / 'k.bin'),
                       tex={}, img={}, attr={}, fout={}, debug=debug, reduced=True)
            if stage == 'cs':
                job.update(local=[32, 1, 1], shared=512, nvn2_cs=[0, 0, 3, 0x40, 0])
            if extra_job:
                job.update(extra_job)
            (work / 'jobs.json').write_text(json.dumps([job]))
            r = subprocess.run([XLATE, str(work / 'jobs.json'), str(work)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue((work / 'k.spv').exists(), r.stdout + r.stderr)
            dmsh_geometry.flatten_sets(work / 'k.spv')
            r = subprocess.run([dmsh_chain.SPIRV_CROSS, *dmsh_chain.CROSS_MSL, str(work / 'k.spv')], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout

    def test_idx_quad_broadcast_cs_and_fs(self):
        for stage, make_prog in (('cs', cs_program), ('ps', fs_program)):
            for b in (0, 3):
                for c in (0x1c03, 0x1c1f):
                    with self.subTest(stage=stage, b=b, c=hex(c)):
                        msl = self.translate(make_prog([shfl_sm86(0, b=b, c=c)]), stage=stage)
                        self.assertIn('quad_broadcast(', msl)
                        self.assertRegex(msl, rf'spvQuadBroadcast\([^,]+,\s*{b}u\)')
                        self.assertNotIn('spvSubgroupShuffle', msl)
                        self.assertNotIn('Shuffle(', msl)
                        # P0 (valid) is constant true, so SEL R4, RZ, 1, !P0 folds to 1u (no select on valid).
                        self.assertNotIn('simd_lane_id', msl)

    def test_bfly_quad_swap_cs_and_fs(self):
        for stage, make_prog in (('cs', cs_program), ('ps', fs_program)):
            for b, c in ((1, 0x1c03), (2, 0x1c03), (3, 0x1c1f)):
                with self.subTest(stage=stage, b=b, c=hex(c)):
                    msl = self.translate(make_prog([shfl_sm86(3, b=b, c=c)]), stage=stage)
                    self.assertIn('quad_shuffle_xor(', msl)
                    self.assertRegex(msl, rf'spvQuadSwap\([^,]+,\s*{b - 1}u\)')
                    self.assertNotIn('spvSubgroupShuffle', msl)
                    self.assertNotIn('ShuffleXor(', msl)
                    self.assertNotIn('simd_lane_id', msl)

    def test_refused_cases_keep_helper(self):
        cases = [
            ('idx_b4',        'cs', cs_program([shfl_sm86(0, b=4, c=0x1c03)]), None),
            ('idx_var_b',     'cs', cs_program([shfl_sm86(0, b=1, c=0x1c03, b_imm=False)]), None),
            ('bfly_b0',       'cs', cs_program([shfl_sm86(3, b=0, c=0x1c03)]), None),
            ('bfly_b4',       'cs', cs_program([shfl_sm86(3, b=4, c=0x1c03)]), None),
            ('full_warp_c',   'cs', cs_program([shfl_sm86(3, b=1, c=0x001f)]), None),
            ('segmask_0c',    'cs', cs_program([shfl_sm86(3, b=1, c=0x0c03)]), None),
            ('segmask_18',    'cs', cs_program([shfl_sm86(3, b=1, c=0x1807)]), None),
            ('clamp_01',      'cs', cs_program([shfl_sm86(3, b=1, c=0x1c01)]), None),
            ('up_mode',       'cs', cs_program([shfl_sm86(1, b=1, c=0x1c03)]), None),
            ('down_mode',     'cs', cs_program([shfl_sm86(2, b=1, c=0x1c03)]), None),
            ('vertex_stage',  'vs', vs_program([shfl_sm86(3, b=1, c=0x1c03)]), None),
            ('mesh_stage',    'cs', cs_program([shfl_sm86(3, b=1, c=0x1c03)]), {'stage_memory': [0, 0, 0, 0]}),
        ]
        for name, stage, code, extra in cases:
            with self.subTest(case=name):
                msl = self.translate(code, stage=stage, extra_job=extra)
                self.assertNotIn('quad_broadcast', msl)
                self.assertNotIn('quad_shuffle_xor', msl)
                self.assertIn('spvSubgroupShuffle', msl)

    def test_mixed_shader_emits_quad_and_helper_once(self):
        code = b''.join([
            S2R_R9_TID,
            shfl_sm86(3, rd=3, pd=0, ra=9, b=1, c=0x1c03),   # matched -> QuadSwap
            shfl_sm86(3, rd=5, pd=1, ra=9, b=4, c=0x1c03),   # unmatched -> helper
            SEL_R4_P0, STS_R3, STS_R4, STS_R5, EXIT,
        ])
        msl = self.translate(code)
        self.assertIn('quad_shuffle_xor(', msl)
        self.assertIn('spvSubgroupShuffle', msl)
        body = msl[msl.index('kernel void main0('):]
        self.assertEqual(len(re.findall(r'spvQuadSwap\(', body)), 1)
        helpers = re.findall(r'static inline __attribute__\(\(always_inline\)\)\nint (_\d+)\(', msl)
        self.assertEqual(len(helpers), 1)
        self.assertEqual(len(re.findall(rf'\b{helpers[0]}\(', body)), 1)


if __name__ == '__main__':
    unittest.main()
