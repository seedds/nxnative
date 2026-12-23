"""Constant-mask SHFL lowering to native SPIR-V subgroup shuffle ops in ShufflePass.cs.

Covers:
- IDX / BFLY / UP / DOWN with constant mask `c` lowered directly to OpGroupNonUniformShuffle*
  (Metal simd_shuffle*) without helper functions, plus compile-time edge folds (delta==0, delta>clamp,
  unused predicate on ShuffleDown delta==0 avoiding SubgroupLaneId).
- Refused cases (segmented IDX/UP/DOWN, out-of-bounds/dynamic-index segmented BFLY, nonzero-clamp UP,
  dynamic-index clamped IDX) staying on the generic helper.
- Vertex `spv_single_lane` compatibility with Capability.GroupNonUniformShuffleRelative.
- Optional Metal GPU bit-exactness proof (DMSH_TEST_METAL=1 or DMSH_TEST_GPU=1) across both sm50 and sm86,
  all four modes, constant and dynamic `b` (including high bits), and all 32 lanes (result + predicate).
"""
import array
import ast
import json
import os
from pathlib import Path
import re
import shutil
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

# Load spv_single_lane from dmsh_build.py without executing dmsh_build.py's module-level build logic.
_build_src = TOOLS / 'dmsh_build.py'
_build_tree = ast.parse(_build_src.read_text())
_build_nodes = [
    n for n in _build_tree.body
    if (isinstance(n, ast.FunctionDef) and n.name in ('spv_single_lane', '_ep_drop'))
    or (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in ('SG_OPS', 'SG_BUILTINS') for t in n.targets))
]
_build_scope = {'struct': struct}
exec(compile(ast.Module(body=_build_nodes, type_ignores=[]), str(_build_src), 'exec'), _build_scope)
spv_single_lane = _build_scope['spv_single_lane']


def inst_sm86(hi, lo):
    return struct.pack('<QQ', lo, hi | 0x3f << 52)


def shfl_sm86(mode, rd=3, pd=0, ra=9, b=1, c=0x001f, b_imm=True, c_imm=True):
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
    return inst_sm86(hi, lo)


S2R_R9_TID = inst_sm86(0x000e260000002100, 0x0000000000097919)   # S2R R9, SR_TID.X
SEL_R4_P0 = inst_sm86(0x000fc200040000ff, 0x00000001ff047807)    # SEL R4, RZ, 1, !P0
STS_R3 = inst_sm86(0x000fe8000000c800, 0x0000080309007388)       # STS [R9 * 16 + 8], R3
STS_R4 = inst_sm86(0x000fe8000000c800, 0x00000c0409007388)       # STS [R9 * 16 + 12], R4
EXIT_SM86 = inst_sm86(0x000fea0003800000, 0x000000000000794d)    # EXIT
MOV_R9_C4 = inst_sm86(0x000fe20000000f00, 0x0100000000097a02)    # MOV R9, c4[0]
AST_POS_R3 = inst_sm86(0x000fe200000000ff, 0x00007003ff007322)   # AST a[0x70], R3


def cs_sm86(shfl_op, store_pred=True):
    # Load per-lane dynamic b from shared[R9 * 4 + 0] (LDS.U32 with scaled Ra = R9 * 16).
    lds_r1 = inst_sm86(0x000fe2000000c800, 0x0000000009017984)   # LDS R1, [R9 * 16]
    ops = [S2R_R9_TID, lds_r1, shfl_op]
    if store_pred:
        ops.extend([SEL_R4_P0, STS_R3, STS_R4, EXIT_SM86])
    else:
        ops.extend([STS_R3, EXIT_SM86])
    return b''.join(ops)


def vs_sm86(shfl_ops):
    sph = bytearray(0x80)
    struct.pack_into('<I', sph, 0, 1 | (4 << 5) | (1 << 10))     # type 1, version 4, Vertex (1)
    sph[0x35] = 0xf0                                             # position output
    return bytes(sph) + b''.join([MOV_R9_C4, *shfl_ops, AST_POS_R3, EXIT_SM86])


def cs_sm50(mode, b, c, b_imm=True):
    """Maxwell CS: R9 = lane ID, R1 = shared[R9 * 4], SHFL R3|P0, R9, b (imm or R1), c (imm); store R3, P0."""
    # Maxwell SHFL: bit 28 = BFixShfl, bit 29 = CFixShfl, bits 30..31 = mode,
    # bits 20..27 = SrcB (reg or 5-bit imm), bits 34..46 = SrcCImm (13-bit imm), bits 48..50 = DestPred (P0 = 0).
    shfl = (0xef10000000070000 | 3 | (9 << 8) | (mode << 30) | (1 << 29) | ((c & 0x1fff) << 34))
    if b_imm:
        shfl |= (1 << 28) | ((b & 0x1f) << 20)
    else:
        shfl |= (1 << 20)   # R1
    body = [
        0xf0c8000002170009,                                        # S2R R9, SR_TID.X
        0x3848000000000000 | (7 << 16) | 8 | (9 << 8) | (4 << 20), # SHL R8, R9, 4
        0xef4c000000070000 | 1 | (8 << 8),                         # LDS R1, [R8] (per-lane dynamic b)
        shfl,
        0x0100000000070005 | (1 << 20),                            # MOV32I R5, 1
        0x5ca0000000070004 | (5 << 8) | (255 << 20),               # SEL R4, R5, RZ, P0
        0xef5c000000070003 | (8 << 8) | (8 << 20),                 # STS [R8 + 8], R3
        0xef5c000000070004 | (8 << 8) | (12 << 20),                # STS [R8 + 12], R4
        0xe30000000007000f,                                        # EXIT
    ]
    return b''.join(
        struct.pack('<4Q', 0x001f8000fc0007e0, *(tuple(body[i:i + 3]) + (0x50b0000000070f00,) * 2)[:3])
        for i in range(0, len(body), 3)
    )


def helper_count(msl):
    return len(re.findall(r'static inline __attribute__\(\(always_inline\)\)\nint (_\d+)\(', msl))


def harness(msl):
    """Seed each lane's dynamic b in shared[lane * 4] and copy each lane's R3 and P0 words to buffer 30."""
    start = msl.index('kernel void main0(') + len('kernel void main0(')
    msl = msl[:start] + 'device uint* dm_io [[buffer(30)]], uint dm_lane [[thread_index_in_threadgroup]], uint3 dm_group [[threadgroup_position_in_grid]], ' + msl[start:]
    start = msl.index('{', msl.index('kernel void main0(')) + 1
    end = msl.rindex('}')
    body = msl[start:end]
    shared = re.search(r'threadgroup (?:spvUnsafeArray<uint, \d+> (\w+)|uint (\w+)\[\d+\]);', body)
    if not shared:
        raise ValueError('no shared array')
    name = shared.group(1) or shared.group(2)
    seed = f'\n    {name}[dm_lane * 4] = dm_io[dm_group.x * 96 + dm_lane];\n    threadgroup_barrier(mem_flags::mem_threadgroup);\n'
    dump = f'dm_io[dm_group.x * 96 + 32 + dm_lane * 2] = {name}[dm_lane * 4 + 2]; dm_io[dm_group.x * 96 + 33 + dm_lane * 2] = {name}[dm_lane * 4 + 3];'
    body = body[:shared.end()] + seed + body[shared.end():]
    return msl[:start] + re.sub(r'\breturn;', '{ ' + dump + ' return; }', body) + '\n    ' + dump + '\n' + msl[end:]


RUNNER_M = r'''#import <Metal/Metal.h>
int main(int argc, char **argv) { @autoreleasepool {
  id<MTLDevice> d = MTLCreateSystemDefaultDevice(); if (!d) return 2;
  NSError *e = nil;
  id<MTLLibrary> lib = [d newLibraryWithURL:[NSURL fileURLWithPath:@(argv[1])] error:&e];
  id<MTLFunction> f = [lib newFunctionWithName:@"main0"];
  id<MTLComputePipelineState> ps = f ? [d newComputePipelineStateWithFunction:f error:&e] : nil;
  if (!ps || ps.threadExecutionWidth != 32) { fprintf(stderr, "pipeline: %s\n", e.description.UTF8String); return 1; }
  NSData *in = [NSData dataWithContentsOfFile:@(argv[2])];
  id<MTLBuffer> b = [d newBufferWithBytes:in.bytes length:in.length options:MTLResourceStorageModeShared];
  id<MTLCommandQueue> q = [d newCommandQueue]; id<MTLCommandBuffer> cb = [q commandBuffer]; id<MTLComputeCommandEncoder> ce = [cb computeCommandEncoder];
  [ce setComputePipelineState:ps]; [ce setBuffer:b offset:0 atIndex:30];
  [ce dispatchThreadgroups:MTLSizeMake(in.length / (96 * 4), 1, 1) threadsPerThreadgroup:MTLSizeMake(32, 1, 1)];
  [ce endEncoding]; [cb commit]; [cb waitUntilCompleted];
  if (cb.error) { fprintf(stderr, "%s\n", cb.error.description.UTF8String); return 1; }
  return [[NSData dataWithBytes:b.contents length:in.length] writeToFile:@(argv[2]) atomically:YES] ? 0 : 1;
} }
'''


@unittest.skipUnless(os.path.isfile(XLATE) and os.path.isfile(dmsh_chain.SPIRV_CROSS), 'dmsh_xlate and spirv-cross required')
class ConstMaskShuffleLowering(unittest.TestCase):
    def translate(self, code, arch='sm86', stage='cs', debug=True, single_lane=False):
        with tempfile.TemporaryDirectory(prefix='dmsh_cshfl_') as tmp:
            work = Path(tmp)
            (work / 'k.bin').write_bytes(code)
            job = dict(key='k', stage=stage, arch=arch, code=str(work / 'k.bin'),
                       tex={}, img={}, attr={}, fout={}, debug=debug, reduced=True)
            if stage == 'cs':
                job.update(local=[32, 1, 1], shared=512)
                if arch == 'sm86':
                    job['nvn2_cs'] = [0, 0, 3, 0x40, 0]
            (work / 'jobs.json').write_text(json.dumps([job]))
            r = subprocess.run([XLATE, str(work / 'jobs.json'), str(work)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            spv = work / 'k.spv'
            self.assertTrue(spv.exists(), r.stdout + r.stderr)
            if shutil.which('spirv-val'):
                rv = subprocess.run(['spirv-val', '--target-env', 'vulkan1.2', str(spv)], capture_output=True, text=True)
                self.assertEqual(rv.returncode, 0, rv.stderr)
            if single_lane:
                self.assertTrue(spv_single_lane(spv))
                if shutil.which('spirv-val'):
                    rv = subprocess.run(['spirv-val', '--target-env', 'vulkan1.2', str(spv)], capture_output=True, text=True)
                    self.assertEqual(rv.returncode, 0, rv.stderr)
            dmsh_geometry.flatten_sets(spv)
            r = subprocess.run([dmsh_chain.SPIRV_CROSS, *dmsh_chain.CROSS_MSL, str(spv)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout

    def test_bfly_const_mask_lowering(self):
        for arch, make in (('sm86', lambda b, c, bi: cs_sm86(shfl_sm86(3, b=b, c=c, b_imm=bi))),
                           ('sm50', lambda b, c, bi: cs_sm50(3, b=b, c=c, b_imm=bi))):
            for b, c in ((1, 0x001f), (16, 0x001f), (3, 0x1807), (8, 0x100f)):
                with self.subTest(arch=arch, b=b, c=hex(c), b_imm=True):
                    msl = self.translate(make(b, c, True), arch=arch)
                    self.assertIn('simd_shuffle_xor(', msl)
                    self.assertIn('spvSubgroupShuffleXor(', msl)
                    self.assertEqual(helper_count(msl), 0)
                    self.assertNotIn('thread_index_in_simdgroup', msl)
            with self.subTest(arch=arch, b='dyn', c='0x1f', b_imm=False):
                msl = self.translate(make(1, 0x001f, False), arch=arch)
                self.assertIn('simd_shuffle(', msl)
                self.assertNotIn('simd_shuffle_xor(', msl)
                self.assertEqual(helper_count(msl), 0)

    def test_bfly_zero_delta_folds_to_copy(self):
        for c in (0x001f, 0x1807, 0x1c03):
            with self.subTest(c=hex(c)):
                msl = self.translate(cs_sm86(shfl_sm86(3, b=0, c=c)))
                self.assertNotIn('spvSubgroupShuffle', msl)
                self.assertEqual(helper_count(msl), 0)
                self.assertNotIn('thread_index_in_simdgroup', msl)

    def test_idx_const_mask_lowering(self):
        for b, c, b_imm in ((5, 0x001f, True), (1, 0x001f, False), (7, 0x0007, True)):
            with self.subTest(b=b, c=hex(c), b_imm=b_imm):
                msl = self.translate(cs_sm86(shfl_sm86(0, b=b, c=c, b_imm=b_imm)))
                self.assertIn('simd_shuffle(', msl)
                self.assertIn('spvSubgroupShuffle(', msl)
                self.assertEqual(helper_count(msl), 0)
                self.assertNotIn('thread_index_in_simdgroup', msl)

        # Out-of-bounds constant IDX folds to copy with valid=false and no shuffle.
        msl = self.translate(cs_sm86(shfl_sm86(0, b=8, c=0x0007)))
        self.assertNotIn('spvSubgroupShuffle', msl)
        self.assertEqual(helper_count(msl), 0)
        self.assertNotIn('thread_index_in_simdgroup', msl)

    def test_up_const_mask_lowering(self):
        for arch, make in (('sm86', lambda b, bi: cs_sm86(shfl_sm86(1, b=b, c=0x0000, b_imm=bi))),
                           ('sm50', lambda b, bi: cs_sm50(1, b=b, c=0x0000, b_imm=bi))):
            for b in (1, 4):
                with self.subTest(arch=arch, b=b, b_imm=True):
                    msl = self.translate(make(b, True), arch=arch)
                    self.assertIn('simd_shuffle_up(', msl)
                    self.assertIn('spvSubgroupShuffleUp(', msl)
                    self.assertEqual(helper_count(msl), 0)
            with self.subTest(arch=arch, b='dyn', b_imm=False):
                msl = self.translate(make(1, False), arch=arch)
                self.assertIn('simd_shuffle(', msl)
                self.assertNotIn('simd_shuffle_up(', msl)
                self.assertEqual(helper_count(msl), 0)

        msl = self.translate(cs_sm86(shfl_sm86(1, b=0, c=0x0000)))
        self.assertNotIn('spvSubgroupShuffle', msl)
        self.assertEqual(helper_count(msl), 0)
        self.assertNotIn('thread_index_in_simdgroup', msl)

    def test_down_const_mask_lowering_and_edge_cases(self):
        for arch, make in (('sm86', lambda b, c, bi: cs_sm86(shfl_sm86(2, b=b, c=c, b_imm=bi))),
                           ('sm50', lambda b, c, bi: cs_sm50(2, b=b, c=c, b_imm=bi))):
            for b, c in ((1, 0x001f), (3, 0x000f)):
                with self.subTest(arch=arch, b=b, c=hex(c), b_imm=True):
                    msl = self.translate(make(b, c, True), arch=arch)
                    self.assertIn('simd_shuffle_down(', msl)
                    self.assertIn('spvSubgroupShuffleDown(', msl)
                    self.assertEqual(helper_count(msl), 0)
            for c in (0x001f, 0x0007):
                with self.subTest(arch=arch, b='dyn', c=hex(c), b_imm=False):
                    msl = self.translate(make(1, c, False), arch=arch)
                    self.assertIn('simd_shuffle(', msl)
                    self.assertNotIn('simd_shuffle_down(', msl)
                    self.assertEqual(helper_count(msl), 0)

        # delta==0 with clamp==31 and delta>clamp fold without SubgroupLaneId.
        for b, c in ((0, 0x001f), (8, 0x0007)):
            with self.subTest(fold=(b, hex(c))):
                msl = self.translate(cs_sm86(shfl_sm86(2, b=b, c=c)))
                self.assertNotIn('spvSubgroupShuffle', msl)
                self.assertEqual(helper_count(msl), 0)
                self.assertNotIn('thread_index_in_simdgroup', msl)

        # delta==0 with clamp<31 and unused predicate (PT = 7) must not emit SubgroupLaneId.
        msl_unused = self.translate(cs_sm86(shfl_sm86(2, pd=7, b=0, c=0x0007), store_pred=False))
        self.assertNotIn('spvSubgroupShuffle', msl_unused)
        self.assertNotIn('thread_index_in_simdgroup', msl_unused)

        # delta==0 with clamp<31 and used predicate still computes lane <= clamp without shuffling.
        msl_used = self.translate(cs_sm86(shfl_sm86(2, pd=0, b=0, c=0x0007), store_pred=True))
        self.assertNotIn('spvSubgroupShuffle', msl_used)
        self.assertIn('thread_index_in_simdgroup', msl_used)

    def test_refused_const_masks_keep_helper(self):
        cases = [
            ('bfly_cross_seg', shfl_sm86(3, b=8, c=0x1807)),
            ('bfly_seg_dyn_b', shfl_sm86(3, b=1, c=0x1807, b_imm=False)),
            ('bfly_clamped',   shfl_sm86(3, b=1, c=0x1805)),
            ('idx_dyn_clamp',  shfl_sm86(0, b=1, c=0x0007, b_imm=False)),
            ('idx_seg',        shfl_sm86(0, b=1, c=0x1807)),
            ('up_nz_clamp',    shfl_sm86(1, b=1, c=0x0004)),
            ('up_seg',         shfl_sm86(1, b=1, c=0x1800)),
            ('down_seg',       shfl_sm86(2, b=1, c=0x1807)),
        ]
        for name, op in cases:
            with self.subTest(case=name):
                msl = self.translate(cs_sm86(op))
                self.assertEqual(helper_count(msl), 1)
                self.assertIn('spvSubgroupShuffle(', msl)

    def test_vertex_single_lane_strips_relative_shuffle(self):
        code = vs_sm86([
            shfl_sm86(1, rd=3, pd=0, ra=9, b=1, c=0x0000),
            shfl_sm86(2, rd=3, pd=0, ra=3, b=1, c=0x001f),
            shfl_sm86(3, rd=3, pd=0, ra=3, b=1, c=0x001f),
        ])
        msl = self.translate(code, stage='vs', single_lane=True)
        self.assertNotIn('simd_', msl)
        self.assertNotIn('spvSubgroup', msl)


@unittest.skipUnless((os.environ.get('DMSH_TEST_METAL') or os.environ.get('DMSH_TEST_GPU')) and sys.platform == 'darwin' and shutil.which('xcrun'),
                     'set DMSH_TEST_METAL=1 or DMSH_TEST_GPU=1 on macOS with Xcode')
@unittest.skipUnless(os.path.isfile(XLATE) and os.path.isfile(dmsh_chain.SPIRV_CROSS), 'dmsh_xlate and spirv-cross required')
class ConstMaskShuffleOnGpu(unittest.TestCase):
    def test_bit_exact_on_metal_gpu(self):
        # Matrix covering lowered immediate and dynamic `b` across all four modes, edge folds,
        # and both Maxwell (sm50) and Ampere (sm86).
        cases = [
            # (mode, c, b_imm, imm_b_values)
            (0, 0x001f, True,  (0, 5, 31)),
            (0, 0x0007, True,  (0, 7, 8)),
            (0, 0x001f, False, (0,)),
            (1, 0x0000, True,  (0, 1, 7, 31)),
            (1, 0x0000, False, (0,)),
            (2, 0x001f, True,  (0, 1, 15, 31)),
            (2, 0x0007, True,  (0, 3, 7, 8)),
            (2, 0x001f, False, (0,)),
            (2, 0x0007, False, (0,)),
            (3, 0x001f, True,  (0, 1, 16, 31)),
            (3, 0x1807, True,  (0, 3, 7)),
            (3, 0x100f, True,  (8, 15)),
            (3, 0x001f, False, (0,)),
        ]
        with tempfile.TemporaryDirectory(prefix='cshfl_gpu_') as tmp:
            work = Path(tmp)
            (work / 'run.m').write_text(RUNNER_M)
            subprocess.run(['clang', '-fobjc-arc', '-O1', str(work / 'run.m'), '-framework', 'Metal', '-framework', 'Foundation', '-o', str(work / 'run')],
                           check=True, capture_output=True)
            for arch in ('sm50', 'sm86'):
                for mode, c, b_imm, imm_bs in cases:
                    for imm_b in imm_bs:
                        with self.subTest(arch=arch, mode=('IDX', 'UP', 'DOWN', 'BFLY')[mode], c=hex(c), b_imm=b_imm, b=imm_b):
                            self._run_case(work, arch, mode, c, b_imm, imm_b)

    def _run_case(self, work, arch, mode, c, b_imm, imm_b):
        b_arg = imm_b if b_imm else 1
        code = cs_sm86(shfl_sm86(mode, b=b_arg, c=c, b_imm=b_imm)) if arch == 'sm86' else cs_sm50(mode, b=b_arg, c=c, b_imm=b_imm)
        (work / 'k.bin').write_bytes(code)
        job = dict(key='k', stage='cs', arch=arch, code=str(work / 'k.bin'),
                   tex={}, img={}, attr={}, fout={}, local=[32, 1, 1], debug=True, reduced=True, shared=512)
        if arch == 'sm86':
            job['nvn2_cs'] = [0, 0, 3, 0x40, 0]
        (work / 'jobs.json').write_text(json.dumps([job]))
        (work / 'k.spv').unlink(missing_ok=True)
        r = subprocess.run([XLATE, str(work / 'jobs.json'), str(work)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        dmsh_geometry.flatten_sets(work / 'k.spv')
        r = subprocess.run([dmsh_chain.SPIRV_CROSS, *dmsh_chain.CROSS_MSL, str(work / 'k.spv')], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(helper_count(r.stdout), 0)
        (work / 'k.metal').write_text(harness(r.stdout))
        subprocess.run([*dmsh_chain.MAC_METAL, str(work / 'k.metal'), '-o', str(work / 'k.air')], check=True, capture_output=True)
        subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(work / 'k.air'), '-o', str(work / 'k.metallib')], check=True, capture_output=True)

        if b_imm:
            groups = [[imm_b] * 32]
        else:
            # Uniform groups (all lanes same b) + divergent groups (each lane has a different b and high bits).
            groups = [[high | low] * 32 for high in (0, 0x80000000) for low in range(32)]
            groups.extend([
                [((lane * 7 + step) & 31) | (0xffffffe0 if (lane & 1) else 0x80000000) for lane in range(32)]
                for step in range(8)
            ])
        words = array.array('I', [v for grp in groups for v in (*grp, *([0xcdcdcdcd] * 64))])
        (work / 'io.bin').write_bytes(words.tobytes())
        r = subprocess.run([str(work / 'run'), str(work / 'k.metallib'), str(work / 'io.bin')], capture_output=True, text=True, timeout=60)
        if r.returncode == 2:
            self.skipTest('no Metal device')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        out = array.array('I')
        out.frombytes((work / 'io.bin').read_bytes())

        seg = (c >> 8) & 31
        clamp = c & 31
        for i, grp in enumerate(groups):
            for lane in range(32):
                b_in = grp[lane]
                offset = (imm_b if b_imm else b_in) & 31
                lo = lane & seg
                hi = lo | (clamp & ~seg)
                src = ((offset & ~seg) | lo, lane - offset, lane + offset, lane ^ offset)[mode]
                valid = src >= lo if mode == 1 else src <= hi
                expected = [src if valid else lane, int(valid)]
                got = list(out[i * 96 + 32 + lane * 2:i * 96 + 34 + lane * 2])
                self.assertEqual(got, expected, f'lane={lane} b={b_in:#x} c={c:#x}')


if __name__ == '__main__':
    unittest.main()
