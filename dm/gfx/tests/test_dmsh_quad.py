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

    def test_refused_cases_skip_quad_ops(self):
        cases = [
            ('idx_b4',        'cs', cs_program([shfl_sm86(0, b=4, c=0x1c03)]), None, 'helper'),
            ('idx_var_b',     'cs', cs_program([shfl_sm86(0, b=1, c=0x1c03, b_imm=False)]), None, 'helper'),
            ('bfly_b0',       'cs', cs_program([shfl_sm86(3, b=0, c=0x1c03)]), None, 'copy'),
            ('bfly_b4',       'cs', cs_program([shfl_sm86(3, b=4, c=0x1c03)]), None, 'helper'),
            ('full_warp_c',   'cs', cs_program([shfl_sm86(3, b=1, c=0x001f)]), None, 'xor'),
            ('segmask_0c',    'cs', cs_program([shfl_sm86(3, b=1, c=0x0c03)]), None, 'helper'),
            ('segmask_18',    'cs', cs_program([shfl_sm86(3, b=1, c=0x1807)]), None, 'xor'),
            ('clamp_01',      'cs', cs_program([shfl_sm86(3, b=1, c=0x1c01)]), None, 'helper'),
            ('up_mode',       'cs', cs_program([shfl_sm86(1, b=1, c=0x1c03)]), None, 'helper'),
            ('down_mode',     'cs', cs_program([shfl_sm86(2, b=1, c=0x1c03)]), None, 'helper'),
            ('vertex_stage',  'vs', vs_program([shfl_sm86(3, b=1, c=0x1c03)]), None, 'xor'),
            ('mesh_stage',    'cs', cs_program([shfl_sm86(3, b=1, c=0x1c03)]), {'stage_memory': [0, 0, 0, 0]}, 'xor'),
        ]
        for name, stage, code, extra, expected in cases:
            with self.subTest(case=name):
                msl = self.translate(code, stage=stage, extra_job=extra)
                self.assertNotIn('quad_broadcast', msl)
                self.assertNotIn('quad_shuffle_xor', msl)
                helpers = re.findall(r'static inline __attribute__\(\(always_inline\)\)\nint (_\d+)\(', msl)
                if expected == 'helper':
                    self.assertIn('spvSubgroupShuffle(', msl)
                    self.assertEqual(len(helpers), 1)
                elif expected == 'xor':
                    self.assertIn('spvSubgroupShuffleXor(', msl)
                    self.assertEqual(len(helpers), 0)
                else:
                    self.assertNotIn('spvSubgroupShuffle', msl)
                    self.assertEqual(len(helpers), 0)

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


GPU_METAL_SRC = r'''#include <metal_stdlib>
using namespace metal;

static inline uint cmp_ops(uint v, uint lane) {
    uint bad = 0;
    if (quad_shuffle_xor(v, 1u) != simd_shuffle(v, lane ^ 1u)) bad |= 1u;
    if (quad_shuffle_xor(v, 2u) != simd_shuffle(v, lane ^ 2u)) bad |= 2u;
    if (quad_shuffle_xor(v, 3u) != simd_shuffle(v, lane ^ 3u)) bad |= 4u;
    if (quad_broadcast(v, 0u)   != simd_shuffle(v, (lane & ~3u) | 0u)) bad |= 8u;
    if (quad_broadcast(v, 1u)   != simd_shuffle(v, (lane & ~3u) | 1u)) bad |= 16u;
    if (quad_broadcast(v, 2u)   != simd_shuffle(v, (lane & ~3u) | 2u)) bad |= 32u;
    if (quad_broadcast(v, 3u)   != simd_shuffle(v, (lane & ~3u) | 3u)) bad |= 64u;
    return bad;
}

kernel void cmp_kernel(device uint* mismatches [[buffer(0)]],
                       uint tid [[thread_position_in_grid]],
                       uint lane [[thread_index_in_simdgroup]]) {
    uint v = tid * 2654435761u ^ 0x9e3779b9u;
    uint bad = cmp_ops(v, lane);
    if (bad) atomic_fetch_or_explicit((device atomic_uint*)mismatches, bad, memory_order_relaxed);
}

kernel void cmp_kernel_2d(device uint* mismatches [[buffer(0)]],
                          uint2 tid [[thread_position_in_grid]],
                          uint lane [[thread_index_in_simdgroup]]) {
    uint v = (tid.x * 73856093u) ^ (tid.y * 19349663u) ^ 0x9e3779b9u;
    uint bad = cmp_ops(v, lane);
    if (bad) atomic_fetch_or_explicit((device atomic_uint*)mismatches, bad, memory_order_relaxed);
}

struct VOut { float4 pos [[position]]; };
vertex VOut tri_vs(uint vid [[vertex_id]]) {
    // Diagonal triangle covering half of 1440x810 so many 2x2 quads have helper lanes along the edge.
    float2 p[3] = { float2(-1.0, -1.0), float2(1.0, -1.0), float2(-1.0, 1.0) };
    VOut o; o.pos = float4(p[vid], 0.0, 1.0); return o;
}

fragment uint cmp_frag(VOut in [[stage_in]], uint lane [[thread_index_in_simdgroup]], constant uint& do_discard [[buffer(0)]]) {
    uint2 xy = uint2(in.pos.xy);
    uint v = (xy.x * 73856093u) ^ (xy.y * 19349663u) ^ 0x12345678u;
    if (do_discard && ((xy.x ^ xy.y) & 1u) == 0u) discard_fragment();
    return cmp_ops(v, lane);
}
'''

GPU_RUNNER_M = r'''#import <Metal/Metal.h>
#import <stdio.h>
int main(int argc, char **argv) { @autoreleasepool {
  id<MTLDevice> d = MTLCreateSystemDefaultDevice(); if (!d) return 2;
  NSError *e = nil;
  id<MTLLibrary> lib = [d newLibraryWithURL:[NSURL fileURLWithPath:@(argv[1])] error:&e];
  if (!lib) { fprintf(stderr, "lib: %s\n", e.description.UTF8String); return 1; }
  id<MTLCommandQueue> q = [d newCommandQueue];

  // 1. 1D compute kernel over 1440*810 threads
  id<MTLComputePipelineState> cps = [d newComputePipelineStateWithFunction:[lib newFunctionWithName:@"cmp_kernel"] error:&e];
  if (!cps) { fprintf(stderr, "cps: %s\n", e.description.UTF8String); return 1; }
  id<MTLBuffer> mb = [d newBufferWithLength:4 options:MTLResourceStorageModeShared];
  *(uint32_t*)mb.contents = 0;
  id<MTLCommandBuffer> cb = [q commandBuffer];
  id<MTLComputeCommandEncoder> ce = [cb computeCommandEncoder];
  [ce setComputePipelineState:cps]; [ce setBuffer:mb offset:0 atIndex:0];
  [ce dispatchThreads:MTLSizeMake(1440 * 810, 1, 1) threadsPerThreadgroup:MTLSizeMake(64, 1, 1)];
  [ce endEncoding]; [cb commit]; [cb waitUntilCompleted];
  uint32_t kbad = *(uint32_t*)mb.contents;
  if (kbad) { fprintf(stderr, "kernel 1d mismatch mask=%#x\n", kbad); return 3; }

  // 2. 2D compute kernel with 8x8 and non-multiple-of-4 (6x6) threadgroups
  id<MTLComputePipelineState> cps2 = [d newComputePipelineStateWithFunction:[lib newFunctionWithName:@"cmp_kernel_2d"] error:&e];
  if (!cps2) { fprintf(stderr, "cps2: %s\n", e.description.UTF8String); return 1; }
  MTLSize tgs[2] = { MTLSizeMake(8, 8, 1), MTLSizeMake(6, 6, 1) };
  for (int t = 0; t < 2; t++) {
    *(uint32_t*)mb.contents = 0;
    cb = [q commandBuffer]; ce = [cb computeCommandEncoder];
    [ce setComputePipelineState:cps2]; [ce setBuffer:mb offset:0 atIndex:0];
    [ce dispatchThreads:MTLSizeMake(256, 256, 1) threadsPerThreadgroup:tgs[t]];
    [ce endEncoding]; [cb commit]; [cb waitUntilCompleted];
    uint32_t k2bad = *(uint32_t*)mb.contents;
    if (k2bad) { fprintf(stderr, "kernel 2d(%d) mismatch mask=%#x\n", t, k2bad); return 3; }
  }

  // 3. Fragment shader over 1440x810 diagonal triangle (with and without discard_fragment)
  MTLRenderPipelineDescriptor *rpd = [MTLRenderPipelineDescriptor new];
  rpd.vertexFunction = [lib newFunctionWithName:@"tri_vs"];
  rpd.fragmentFunction = [lib newFunctionWithName:@"cmp_frag"];
  rpd.colorAttachments[0].pixelFormat = MTLPixelFormatR32Uint;
  id<MTLRenderPipelineState> rps = [d newRenderPipelineStateWithDescriptor:rpd error:&e];
  if (!rps) { fprintf(stderr, "rps: %s\n", e.description.UTF8String); return 1; }
  MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatR32Uint width:1440 height:810 mipmapped:NO];
  td.usage = MTLTextureUsageRenderTarget;
  td.storageMode = MTLStorageModeShared;
  id<MTLTexture> tex = [d newTextureWithDescriptor:td];
  uint32_t *px = (uint32_t*)malloc(1440 * 810 * 4);
  for (uint32_t disc = 0; disc <= 1; disc++) {
    cb = [q commandBuffer];
    MTLRenderPassDescriptor *pass = [MTLRenderPassDescriptor new];
    pass.colorAttachments[0].texture = tex;
    pass.colorAttachments[0].loadAction = MTLLoadActionClear;
    pass.colorAttachments[0].storeAction = MTLStoreActionStore;
    pass.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 0, 0);
    id<MTLRenderCommandEncoder> re = [cb renderCommandEncoderWithDescriptor:pass];
    [re setRenderPipelineState:rps];
    [re setFragmentBytes:&disc length:4 atIndex:0];
    [re drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
    [re endEncoding]; [cb commit]; [cb waitUntilCompleted];
    [tex getBytes:px bytesPerRow:1440 * 4 fromRegion:MTLRegionMake2D(0, 0, 1440, 810) mipmapLevel:0];
    uint32_t fbad = 0;
    for (int i = 0; i < 1440 * 810; i++) fbad |= px[i];
    if (fbad) { fprintf(stderr, "frag(discard=%u) mismatch mask=%#x\n", disc, fbad); free(px); return 4; }
  }
  free(px);
  return 0;
} }
'''


@unittest.skipUnless((os.environ.get('DMSH_TEST_METAL') or os.environ.get('DMSH_TEST_GPU')) and sys.platform == 'darwin' and shutil.which('xcrun'),
                     'set DMSH_TEST_METAL=1 or DMSH_TEST_GPU=1 on macOS with Xcode')
class QuadLayoutOnGpu(unittest.TestCase):
    def test_quad_equals_simd_shuffle_kernel_and_fragment(self):
        with tempfile.TemporaryDirectory(prefix='dmsh_quad_gpu_') as tmp:
            work = Path(tmp)
            (work / 'q.metal').write_text(GPU_METAL_SRC)
            (work / 'run.m').write_text(GPU_RUNNER_M)
            subprocess.run([*dmsh_chain.MAC_METAL, str(work / 'q.metal'), '-o', str(work / 'q.air')], check=True, capture_output=True)
            subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(work / 'q.air'), '-o', str(work / 'q.metallib')], check=True, capture_output=True)
            subprocess.run(['clang', '-fobjc-arc', '-O1', str(work / 'run.m'), '-framework', 'Metal', '-framework', 'Foundation', '-o', str(work / 'run')], check=True, capture_output=True)
            r = subprocess.run([str(work / 'run'), str(work / 'q.metallib')], capture_output=True, text=True, timeout=60)
            if r.returncode == 2:
                self.skipTest('no Metal device')
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == '__main__':
    unittest.main()
