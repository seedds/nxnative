"""Ampere HMMA.16816 with an f16 accumulator through simdgroup_matrix (dmsh_rewrite.py hmma_msl): the rewrite of the translator's helper dmsh_hmma16816_f16 as spirv-cross
writes it, its arguments and scratch array, the matrices and shared memory it gives the functions that call it, the compile with the chain's Metal flags, and on this Mac's
GPU the rewritten body against a CPU reference of PTX mma.m16n8k16 (f16 sources and accumulator): one call on random fragments, four SIMD-groups a threadgroup, and a run
of calls with TensorPass's flags (an accumulator kept in its slot between calls, A kept from the call before, C = 0, A loaded from shared memory where an LDSM read it,
plain and transposed). With DMSH_TEST_XLATE (the translator), the flags it gives two chained HMMAs on an LDSM's matrices."""
import ast
import collections
import itertools
import bisect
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
import dmsh_chain, dmsh_rewrite   # noqa: E402
from dmsh_rewrite import hmma_msl   # noqa: E402
scope = vars(dmsh_rewrite)

HEAD = '''#include <metal_stdlib>
#include <simd/simd.h>

using namespace metal;

template<typename T, size_t Num>
struct spvUnsafeArray
{
    T elements[Num ? Num : 1];

    thread T& operator [] (size_t pos) thread { return elements[pos]; }
    constexpr const thread T& operator [] (size_t pos) const thread { return elements[pos]; }
    threadgroup T& operator [] (size_t pos) threadgroup { return elements[pos]; }
    constexpr const threadgroup T& operator [] (size_t pos) const threadgroup { return elements[pos]; }
};
'''
# The helper as spirv-cross writes it (Ocarina of Time's e6be82d835fbe4d3, cut down to its signature and a body of the same shape): lane, block, A (4), B (2), C (2), flags,
# A's LDSM address, A's four offsets, A's row stride, out D1, the scratch
HELPER = '''
static inline __attribute__((always_inline))
int dmsh_hmma16816_f16(thread const int& _10, thread const int& _11, thread const int& _12, thread const int& _13, thread const int& _14, thread const int& _15, thread const int& _16, thread const int& _17, thread const int& _18, thread const int& _19, thread const int& _20, thread const int& _21, thread const int& _22, thread const int& _23, thread const int& _24, thread const int& _25, thread const int& _26, thread const int& _28, thread const int& _29, thread int& _27, threadgroup spvUnsafeArray<uint, 1024>& _34)
{
    uint _40 = uint(int(uint(_10) >> uint(2)));
    _34[_11 + int(_40)] = uint(_12);
    if (_40 > 3u)
    {
        _27 = 0;
    }
    simdgroup_barrier(mem_flags::mem_threadgroup);
    _27 = int(_34[_11]);
    return int(_34[_11 + 1]);
}
'''
KERNEL = '''
kernel void check(device const uint *in [[buffer(0)]], device uint *out [[buffer(1)]], uint lane [[thread_index_in_simdgroup]], uint sg [[simdgroup_index_in_threadgroup]],
                  uint gid [[thread_position_in_grid]])
{
    threadgroup spvUnsafeArray<uint, 1024> scr;
    int l = int(lane), blk = int(sg * 256), z = 0;
    int a0 = int(in[gid * 8 + 0]), a1 = int(in[gid * 8 + 1]), a2 = int(in[gid * 8 + 2]), a3 = int(in[gid * 8 + 3]);
    int b0 = int(in[gid * 8 + 4]), b1 = int(in[gid * 8 + 5]), c0 = int(in[gid * 8 + 6]), c1 = int(in[gid * 8 + 7]);
    int d1;
    int d0 = dmsh_hmma16816_f16(l, blk, a0, a1, a2, a3, b0, b1, c0, c1, z, z, z, z, z, z, z, z, z, d1, scr);
    out[gid * 2] = uint(d0); out[gid * 2 + 1] = uint(d1);
}
'''
# A run of four calls a SIMD-group, with the flags TensorPass gives them (TensorPass.Flag*): A0's tile lies in shared memory row-major, 48 bytes a row, read as an LDSM's
# matrices 0..3 at rows 0, 8 and columns 0, 8 (offsets 0, 384, 16, 400); A1 lies there transposed (A1's columns are the rows, 32 bytes apart: matrices at 0, 16, 256, 272).
#   1. A0 B0 + C       A where the LDSM read it, D left in slot 0          (flags 16 | 4)
#   2. A0 B1 + slot 0  A kept from call 1, C from slot 0: E0               (1 | 2 | 16)
#   3. A1 B2           C = 0, A through the scratch, D left in slot 1      (8 | 4 | 1 << 8)
#   4. A1 B3 + slot 1  A transposed where the LDSM read it, C slot 1: E1   (2 | 16 | 32 | 1 << 8)
# The registers each call is given are what the translator's body would compute with (a stale A or C included), so the run also checks that the flags are what is read.
# Input a SIMD-group: halves A0 (16 x 16, row-major), A1, B0..B3 (16 x 8, k-major), C (16 x 8): 1152 halves
SEQ_KERNEL = '''
static uint pk(device const ushort* p, int i, int j) { return uint(p[i]) | uint(p[j]) << 16; }
kernel void check_seq(device const ushort *in [[buffer(0)]], device uint *out [[buffer(1)]], uint lane [[thread_index_in_simdgroup]], uint sg [[simdgroup_index_in_threadgroup]],
                      uint gid [[thread_position_in_grid]])
{
    threadgroup spvUnsafeArray<uint, 1280> shm;
    threadgroup spvUnsafeArray<uint, 1024> scr;
    device const ushort* x = in + sg * 1152 + (gid / 128) * 4 * 1152;
    device const ushort *A0 = x, *A1 = x + 256, *B0 = x + 512, *B1 = x + 640, *B2 = x + 768, *B3 = x + 896, *C = x + 1024;
    threadgroup ushort* sh = (threadgroup ushort*)&shm[0];
    int base0 = int(sg) * 1280, base1 = base0 + 768;   // bytes: 16 rows of 48, then 16 rows of 32
    for (int i = int(lane); i < 256; i += 32) { int r = i / 16, c = i % 16; sh[base0 / 2 + r * 24 + c] = A0[i]; sh[base1 / 2 + c * 16 + r] = A1[i]; }
    threadgroup_barrier(mem_flags::mem_threadgroup);
    int l = int(lane), g = l / 4, t = l % 4, blk = int(sg) * 256;
    int a00 = int(pk(A0, g * 16 + 2 * t, g * 16 + 2 * t + 1)), a01 = int(pk(A0, (g + 8) * 16 + 2 * t, (g + 8) * 16 + 2 * t + 1));
    int a02 = int(pk(A0, g * 16 + 8 + 2 * t, g * 16 + 9 + 2 * t)), a03 = int(pk(A0, (g + 8) * 16 + 8 + 2 * t, (g + 8) * 16 + 9 + 2 * t));
    int a10 = int(pk(A1, g * 16 + 2 * t, g * 16 + 2 * t + 1)), a11 = int(pk(A1, (g + 8) * 16 + 2 * t, (g + 8) * 16 + 2 * t + 1));
    int a12 = int(pk(A1, g * 16 + 8 + 2 * t, g * 16 + 9 + 2 * t)), a13 = int(pk(A1, (g + 8) * 16 + 8 + 2 * t, (g + 8) * 16 + 9 + 2 * t));
    int b00 = int(pk(B0, (2 * t) * 8 + g, (2 * t + 1) * 8 + g)), b01 = int(pk(B0, (2 * t + 8) * 8 + g, (2 * t + 9) * 8 + g));
    int b10 = int(pk(B1, (2 * t) * 8 + g, (2 * t + 1) * 8 + g)), b11 = int(pk(B1, (2 * t + 8) * 8 + g, (2 * t + 9) * 8 + g));
    int b20 = int(pk(B2, (2 * t) * 8 + g, (2 * t + 1) * 8 + g)), b21 = int(pk(B2, (2 * t + 8) * 8 + g, (2 * t + 9) * 8 + g));
    int b30 = int(pk(B3, (2 * t) * 8 + g, (2 * t + 1) * 8 + g)), b31 = int(pk(B3, (2 * t + 8) * 8 + g, (2 * t + 9) * 8 + g));
    int c0 = int(pk(C, g * 8 + 2 * t, g * 8 + 2 * t + 1)), c1 = int(pk(C, (g + 8) * 8 + 2 * t, (g + 8) * 8 + 2 * t + 1));
    int addr0 = base0 + ((l & 7) + 8 * ((l >> 3) & 1)) * 48 + 16 * (l >> 4), addr1 = base1 + (l & 7) * 32 + ((l >> 3) & 1) * 16 + (l >> 4) * 256;
    int f1 = 16 | 4, f2 = 1 | 2 | 16, f3 = 8 | 4 | 1 << 8, f4 = 2 | 16 | 32 | 1 << 8, z = 0;
    int o0 = 0, o1 = 384, o2 = 16, o3 = 400, s0 = 48, p0 = 0, p1 = 16, p2 = 256, p3 = 272, s1 = 32;
    int e1, e2, e3, e4;
    int d1 = dmsh_hmma16816_f16(l, blk, a00, a01, a02, a03, b00, b01, c0, c1, f1, addr0, o0, o1, o2, o3, s0, z, z, e1, scr);
    int d2 = dmsh_hmma16816_f16(l, blk, a00, a01, a02, a03, b10, b11, d1, e1, f2, addr0, o0, o1, o2, o3, s0, z, z, e2, scr);
    int d3 = dmsh_hmma16816_f16(l, blk, a10, a11, a12, a13, b20, b21, z, z, f3, z, z, z, z, z, z, z, z, e3, scr);
    int d4 = dmsh_hmma16816_f16(l, blk, a00, a01, a02, a03, b30, b31, d3, e3, f4, addr1, p0, p1, p2, p3, s1, z, z, e4, scr);
    out[gid * 4] = uint(d2); out[gid * 4 + 1] = uint(e2); out[gid * 4 + 2] = uint(d4); out[gid * 4 + 3] = uint(e4);
}
'''
# Call 4 is given A0's registers on purpose: A1 must come from shared memory (FlagADirect), transposed (FlagATrans)
# The same run with A gathered (FlagAGather, 64, in place of 16): the LDSM's lanes hold their rows in another order, matrix m holding A's register P[m] (P = 2, 0, 3, 1),
# so A's register k is the LDSM's matrix 1, 3, 0, 2; call 4's A, transposed, the same way. Each lane copies its own row, so no row address need be lane 0's plus a stride
GATHER_KERNEL = (SEQ_KERNEL
    .replace("int addr0 = base0 + ((l & 7) + 8 * ((l >> 3) & 1)) * 48 + 16 * (l >> 4), addr1 = base1 + (l & 7) * 32 + ((l >> 3) & 1) * 16 + (l >> 4) * 256;",
             "const int P[4] = {2, 0, 3, 1}; int q = P[l >> 3];\n    int addr0 = base0 + ((l & 7) + 8 * (q & 1)) * 48 + 16 * (q >> 1), addr1 = base1 + (l & 7) * 32 + (q & 1) * 16 + (q >> 1) * 256;")
    .replace("int f1 = 16 | 4, f2 = 1 | 2 | 16, f3 = 8 | 4 | 1 << 8, f4 = 2 | 16 | 32 | 1 << 8, z = 0;", "int f1 = 64 | 4, f2 = 1 | 2 | 64, f3 = 8 | 4 | 1 << 8, f4 = 2 | 64 | 32 | 1 << 8, z = 0;")
    .replace("int o0 = 0, o1 = 384, o2 = 16, o3 = 400, s0 = 48, p0 = 0, p1 = 16, p2 = 256, p3 = 272, s1 = 32;", "int o0 = 1, o1 = 3, o2 = 0, o3 = 2, s0 = 0, p0 = 1, p1 = 3, p2 = 0, p3 = 2, s1 = 0;"))
assert GATHER_KERNEL.count('64') >= 3 and 'P[4]' in GATHER_KERNEL and 'o0 = 1' in GATHER_KERNEL
# A chain held in slot 0 while calls outside every chain run (Ocarina of Time's agl_ndsr_vr networks, GitHub issue #1537): such a call has slot 0 in its flags
# and must leave slot 0's accumulator alone. E0 = A0 B0 + C kept in slot 0 (flags 4), then E1 = A1 B2 (C = 0, 8) and + A1 B3 (C through the registers, 0), both outside
# every chain, then E0 += A0 B1 from slot 0 (2). The same outputs and reference as the run above
CLOBBER_KERNEL = '''
static uint pk(device const ushort* p, int i, int j) { return uint(p[i]) | uint(p[j]) << 16; }
kernel void check_seq(device const ushort *in [[buffer(0)]], device uint *out [[buffer(1)]], uint lane [[thread_index_in_simdgroup]], uint sg [[simdgroup_index_in_threadgroup]],
                      uint gid [[thread_position_in_grid]])
{
    threadgroup spvUnsafeArray<uint, 1280> shm;
    threadgroup spvUnsafeArray<uint, 1024> scr;
    device const ushort* x = in + sg * 1152 + (gid / 128) * 4 * 1152;
    device const ushort *A0 = x, *A1 = x + 256, *B0 = x + 512, *B1 = x + 640, *B2 = x + 768, *B3 = x + 896, *C = x + 1024;
    threadgroup ushort* sh = (threadgroup ushort*)&shm[0];
    int base0 = int(sg) * 1280, base1 = base0 + 768;   // bytes: 16 rows of 48, then 16 rows of 32
    for (int i = int(lane); i < 256; i += 32) { int r = i / 16, c = i % 16; sh[base0 / 2 + r * 24 + c] = A0[i]; sh[base1 / 2 + c * 16 + r] = A1[i]; }
    threadgroup_barrier(mem_flags::mem_threadgroup);
    int l = int(lane), g = l / 4, t = l % 4, blk = int(sg) * 256;
    int a00 = int(pk(A0, g * 16 + 2 * t, g * 16 + 2 * t + 1)), a01 = int(pk(A0, (g + 8) * 16 + 2 * t, (g + 8) * 16 + 2 * t + 1));
    int a02 = int(pk(A0, g * 16 + 8 + 2 * t, g * 16 + 9 + 2 * t)), a03 = int(pk(A0, (g + 8) * 16 + 8 + 2 * t, (g + 8) * 16 + 9 + 2 * t));
    int a10 = int(pk(A1, g * 16 + 2 * t, g * 16 + 2 * t + 1)), a11 = int(pk(A1, (g + 8) * 16 + 2 * t, (g + 8) * 16 + 2 * t + 1));
    int a12 = int(pk(A1, g * 16 + 8 + 2 * t, g * 16 + 9 + 2 * t)), a13 = int(pk(A1, (g + 8) * 16 + 8 + 2 * t, (g + 8) * 16 + 9 + 2 * t));
    int b00 = int(pk(B0, (2 * t) * 8 + g, (2 * t + 1) * 8 + g)), b01 = int(pk(B0, (2 * t + 8) * 8 + g, (2 * t + 9) * 8 + g));
    int b10 = int(pk(B1, (2 * t) * 8 + g, (2 * t + 1) * 8 + g)), b11 = int(pk(B1, (2 * t + 8) * 8 + g, (2 * t + 9) * 8 + g));
    int b20 = int(pk(B2, (2 * t) * 8 + g, (2 * t + 1) * 8 + g)), b21 = int(pk(B2, (2 * t + 8) * 8 + g, (2 * t + 9) * 8 + g));
    int b30 = int(pk(B3, (2 * t) * 8 + g, (2 * t + 1) * 8 + g)), b31 = int(pk(B3, (2 * t + 8) * 8 + g, (2 * t + 9) * 8 + g));
    int c0 = int(pk(C, g * 8 + 2 * t, g * 8 + 2 * t + 1)), c1 = int(pk(C, (g + 8) * 8 + 2 * t, (g + 8) * 8 + 2 * t + 1));
    int addr0 = base0 + ((l & 7) + 8 * ((l >> 3) & 1)) * 48 + 16 * (l >> 4), addr1 = base1 + (l & 7) * 32 + ((l >> 3) & 1) * 16 + (l >> 4) * 256;
    int f1 = 4, f2 = 8, f3 = 0, f4 = 2, z = 0;
    int e1, e2, e3, e4;
    int d1 = dmsh_hmma16816_f16(l, blk, a00, a01, a02, a03, b00, b01, c0, c1, f1, z, z, z, z, z, z, z, z, e1, scr);
    int d2 = dmsh_hmma16816_f16(l, blk, a10, a11, a12, a13, b20, b21, z, z, f2, z, z, z, z, z, z, z, z, e2, scr);
    int d3 = dmsh_hmma16816_f16(l, blk, a10, a11, a12, a13, b30, b31, d2, e2, f3, z, z, z, z, z, z, z, z, e3, scr);
    int d4 = dmsh_hmma16816_f16(l, blk, a00, a01, a02, a03, b10, b11, d1, e1, f4, z, z, z, z, z, z, z, z, e4, scr);
    out[gid * 4] = uint(d4); out[gid * 4 + 1] = uint(e4); out[gid * 4 + 2] = uint(d3); out[gid * 4 + 3] = uint(e3);
}
'''
HALF = r'''#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
static float h2f(uint16_t h) { __fp16 v; memcpy(&v, &h, 2); return (float)v; }
static uint16_t f2h(float f) { __fp16 v = (__fp16)f; uint16_t h; memcpy(&h, &v, 2); return h; }
static float r16(float f) { return h2f(f2h(f)); }   // one rounding to f16 (RNE)
static id<MTLComputePipelineState> pipeline(id<MTLDevice> dev, const char *path, NSString *name) {
    NSError *e = nil; NSData *lib_data = [NSData dataWithContentsOfFile:@(path)];
    id<MTLLibrary> lib = [dev newLibraryWithData:dispatch_data_create(lib_data.bytes, lib_data.length, nil, DISPATCH_DATA_DESTRUCTOR_DEFAULT) error:&e];
    if (!lib) { printf("library: %s\n", e.localizedDescription.UTF8String); exit(1); }
    id<MTLComputePipelineState> ps = [dev newComputePipelineStateWithFunction:[lib newFunctionWithName:name] error:&e];
    if (!ps) { printf("pipeline: %s\n", e.localizedDescription.UTF8String); exit(1); }
    return ps;
}
static void run(id<MTLDevice> dev, id<MTLComputePipelineState> ps, id<MTLBuffer> in, id<MTLBuffer> out, int groups) {
    id<MTLCommandQueue> q = [dev newCommandQueue]; id<MTLCommandBuffer> cb = [q commandBuffer]; id<MTLComputeCommandEncoder> ce = [cb computeCommandEncoder];
    [ce setComputePipelineState:ps]; [ce setBuffer:in offset:0 atIndex:0]; [ce setBuffer:out offset:0 atIndex:1];
    [ce dispatchThreadgroups:MTLSizeMake(groups, 1, 1) threadsPerThreadgroup:MTLSizeMake(128, 1, 1)]; [ce endEncoding]; [cb commit]; [cb waitUntilCompleted];
}
'''
# The GPU check: 64 threadgroups of 128 lanes, random halves in [-1, 1]; the reference is Ampere's: C, then k 0-7 summed in float in order and rounded once to f16,
# then k 8-15 the same way (dmsh_rewrite.py HMMA_BODY), and every output must match it bit for bit
RUNNER = HALF + r'''
int main(int argc, char **argv) {
    @autoreleasepool {
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        if (!dev) { printf("no Metal device\n"); return 2; }
        id<MTLComputePipelineState> ps = pipeline(dev, argv[1], @"check");
        const int groups = 64, tg = 128, n = groups * tg;
        id<MTLBuffer> in = [dev newBufferWithLength:n * 32 options:MTLResourceStorageModeShared], out = [dev newBufferWithLength:n * 8 options:MTLResourceStorageModeShared];
        uint32_t *w = in.contents; srand(11);
        for (int i = 0; i < n * 8; i++) w[i] = f2h((rand() % 2001 - 1000) / 1000.0f) | (uint32_t)f2h((rand() % 2001 - 1000) / 1000.0f) << 16;
        run(dev, ps, in, out, groups);
        uint32_t *o = out.contents; long bad = 0; double worst = 0;
        for (int warp = 0; warp < n / 32; warp++) {
            float A[16][16], B[16][8], C[16][8];
            for (int L = 0; L < 32; L++) {
                const uint32_t *f = w + (warp * 32 + L) * 8; int g = L / 4, t = L % 4;
                for (int r = 0; r < 4; r++) { int row = g + 8 * (r & 1), k = 2 * t + 8 * (r >> 1); A[row][k] = h2f(f[r] & 0xffff); A[row][k + 1] = h2f(f[r] >> 16); }
                for (int r = 0; r < 2; r++) { int k = 2 * t + 8 * r; B[k][g] = h2f(f[4 + r] & 0xffff); B[k + 1][g] = h2f(f[4 + r] >> 16); }
                for (int r = 0; r < 2; r++) { int row = g + 8 * r; C[row][2 * t] = h2f(f[6 + r] & 0xffff); C[row][2 * t + 1] = h2f(f[6 + r] >> 16); }
            }
            for (int L = 0; L < 32; L++) {
                int g = L / 4, t = L % 4; const uint32_t *r = o + (warp * 32 + L) * 2;
                for (int q2 = 0; q2 < 2; q2++) for (int j = 0; j < 2; j++) {
                    int row = g + 8 * q2, col = 2 * t + j; float ref = C[row][col];
                    for (int k = 0; k < 16; k++) { ref = fmaf(A[row][k], B[k][col], ref); if (k == 7 || k == 15) ref = r16(ref); }
                    double d = fabs(h2f((r[q2] >> (16 * j)) & 0xffff) - ref);
                    if (d > worst) worst = d;
                    bad += (r[q2] >> (16 * j) & 0xffff) != f2h(ref);
                }
            }
        }
        printf("%d SIMD-groups, max abs error %.4g, %ld outputs that differ from Ampere's\n", n / 32, worst, bad);
        return bad != 0;
    }
}
'''
# The run of calls: E0 = A0 B0 + A0 B1 + C and E1 = A1 B2 + A1 B3, each two HMMAs with an f16 accumulator in between, bit for bit against the same reference
SEQ_RUNNER = HALF + r'''
int main(int argc, char **argv) {
    @autoreleasepool {
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        if (!dev) { printf("no Metal device\n"); return 2; }
        id<MTLComputePipelineState> ps = pipeline(dev, argv[1], @"check_seq");
        const int groups = 16, warps = groups * 4;
        id<MTLBuffer> in = [dev newBufferWithLength:warps * 1152 * 2 options:MTLResourceStorageModeShared], out = [dev newBufferWithLength:warps * 32 * 16 options:MTLResourceStorageModeShared];
        uint16_t *h = in.contents; srand(7);
        for (int i = 0; i < warps * 1152; i++) h[i] = f2h((rand() % 2001 - 1000) / 1000.0f);
        run(dev, ps, in, out, groups);
        uint32_t *o = out.contents; long bad = 0; double worst = 0;
        for (int w = 0; w < warps; w++) {
            const uint16_t *x = h + w * 1152;
            for (int L = 0; L < 32; L++) {
                int g = L / 4, t = L % 4; const uint32_t *r = o + (w * 32 + L) * 4;
                for (int e = 0; e < 2; e++) for (int q2 = 0; q2 < 2; q2++) for (int j = 0; j < 2; j++) {
                    int row = g + 8 * q2, col = 2 * t + j;
                    const uint16_t *A = x + 256 * e, *Ba = x + 512 + 256 * e, *Bb = Ba + 128;
                    float ref = e == 0 ? h2f(x[1024 + row * 8 + col]) : 0;
                    for (int c = 0; c < 2; c++) for (int k = 0; k < 16; k++) {   // two calls, B0 then B1: their k 0-7 and k 8-15 each rounded once
                        ref = fmaf(h2f(A[row * 16 + k]), h2f((c ? Bb : Ba)[k * 8 + col]), ref); if (k == 7 || k == 15) ref = r16(ref);
                    }
                    double d = fabs(h2f((r[e * 2 + q2] >> (16 * j)) & 0xffff) - ref);
                    if (d > worst) worst = d;
                    bad += (r[e * 2 + q2] >> (16 * j) & 0xffff) != f2h(ref);
                }
            }
        }
        printf("%d SIMD-groups, max abs error %.4g, %ld outputs that differ from Ampere's\n", warps, worst, bad);
        return bad != 0;
    }
}
'''


# B slots (hmma_bslots): the network's weights, two pairs W and V written once at the top level, then calls through copies of them as spirv-cross writes its arguments:
#   1. W at the top level: keeps W                    2-4. W in a loop: take W                 5. V in a branch, before any V at the top level: through the scratch
#   6. V at the top level: keeps V                    7. V in a branch after it: takes V       8. B a call's D1 (written by call 7): through the scratch
#   9. B written twice (U): through the scratch       10. W through a function with a thread reference (touch): through the scratch
# The output must be the bits of the same kernel with every call through the scratch
SLOT_KERNEL = """
static inline __attribute__((always_inline))
void touch(thread int& x)
{
    x = x;
}

kernel void check_slots(device const uint *in [[buffer(0)]], device uint *out [[buffer(1)]], uint lane [[thread_index_in_simdgroup]], uint sg [[simdgroup_index_in_threadgroup]],
                        uint gid [[thread_position_in_grid]])
{
    threadgroup spvUnsafeArray<uint, 1024> scr;
    int l = int(lane);
    int blk = int(sg * 256);
    int z = 0;
    int a0 = int(in[gid * 8 + 0]);
    int a1 = int(in[gid * 8 + 1]);
    int a2 = int(in[gid * 8 + 2]);
    int a3 = int(in[gid * 8 + 3]);
    float w0 = as_type<float>(in[(gid & 31) + 4096]);
    float w1 = as_type<float>(in[(gid & 31) + 4128]);
    float v0 = as_type<float>(in[(gid & 31) + 4160]);
    float v1 = as_type<float>(in[(gid & 31) + 4192]);
    int u0 = int(in[(gid & 31) + 4224]);
    int u1 = int(in[(gid & 31) + 4256]);
    int c0 = int(in[gid * 8 + 6]);
    int c1 = int(in[gid * 8 + 7]);
    int d1;
    int k1 = as_type<int>(w0);
    int k2 = as_type<int>(w1);
    int d0 = dmsh_hmma16816_f16(l, blk, a0, a1, a2, a3, k1, k2, c0, c1, z, z, z, z, z, z, z, z, z, d1, scr);
    for (int i = 0; i < 3; i++)
    {
        int k3 = as_type<int>(w0);
        int k4 = as_type<int>(w1);
        int e1;
        int e0 = dmsh_hmma16816_f16(l, blk, a1, a2, a3, a0, k3, k4, d0, d1, z, z, z, z, z, z, z, z, z, e1, scr);
        d0 = e0;
        d1 = e1;
    }
    if (in[0] != 7u)
    {
        int k5 = as_type<int>(v0);
        int k6 = as_type<int>(v1);
        int e1;
        int e0 = dmsh_hmma16816_f16(l, blk, a2, a3, a0, a1, k5, k6, d0, d1, z, z, z, z, z, z, z, z, z, e1, scr);
        d0 = e0;
        d1 = e1;
    }
    int k7 = as_type<int>(v0);
    int k8 = as_type<int>(v1);
    int f1;
    int f0 = dmsh_hmma16816_f16(l, blk, a3, a0, a1, a2, k7, k8, d0, d1, z, z, z, z, z, z, z, z, z, f1, scr);
    int g1 = 0;
    if (in[1] != 7u)
    {
        int k9 = as_type<int>(v0);
        int k10 = as_type<int>(v1);
        f0 = dmsh_hmma16816_f16(l, blk, a0, a2, a1, a3, k9, k10, f0, f1, z, z, z, z, z, z, z, z, z, g1, scr);
    }
    int h1;
    int h0 = dmsh_hmma16816_f16(l, blk, a1, a0, a3, a2, g1, k8, f0, f1, z, z, z, z, z, z, z, z, z, h1, scr);
    u0 = u0 ^ 0x00010001;
    int p1;
    int p0 = dmsh_hmma16816_f16(l, blk, a2, a1, a0, a3, u0, u1, h0, h1, z, z, z, z, z, z, z, z, z, p1, scr);
    int q1;
    int k11 = as_type<int>(w0);
    touch(k11);
    int q0 = dmsh_hmma16816_f16(l, blk, a3, a2, a1, a0, k11, k2, p0, p1, z, z, z, z, z, z, z, z, z, q1, scr);
    out[gid * 4] = uint(d0); out[gid * 4 + 1] = uint(f0); out[gid * 4 + 2] = uint(q0); out[gid * 4 + 3] = uint(q1);
}
"""
SLOT_RUNNER = HALF + r"""
int main(int argc, char **argv) {
    @autoreleasepool {
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        if (!dev) { printf("no Metal device\n"); return 2; }
        const int groups = 64, n = groups * 128;
        id<MTLBuffer> in = [dev newBufferWithLength:(n * 8 + 4096 + 192) * 4 options:MTLResourceStorageModeShared];
        uint32_t *w = in.contents; srand(5);
        for (int i = 0; i < n * 8 + 4096 + 192; i++) w[i] = f2h((rand() % 2001 - 1000) / 4000.0f) | (uint32_t)f2h((rand() % 2001 - 1000) / 4000.0f) << 16;
        for (int v = 1; v < argc; v++) {
            id<MTLBuffer> out = [dev newBufferWithLength:n * 16 options:MTLResourceStorageModeShared];
            run(dev, pipeline(dev, argv[v], @"check_slots"), in, out, groups);
            uint32_t *o = out.contents; uint64_t h = 1469598103934665603ull; for (int i = 0; i < n * 4; i++) h = (h ^ o[i]) * 1099511628211ull;
            printf("%016llx\n", (unsigned long long)h);
        }
        return 0;
    }
}
"""


def run_libs(test, msls, runner):   # each source compiled to its own library, all run by the runner; its lines
    with tempfile.TemporaryDirectory() as d:
        d = Path(d); libs = []
        for i, msl in enumerate(msls):
            (d / f'{i}.metal').write_text(msl)
            subprocess.run(['xcrun', '-sdk', 'macosx', 'metal', '-c', '-O1', '-fpreserve-invariance', str(d / f'{i}.metal'), '-o', str(d / f'{i}.air')], check=True)
            subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(d / f'{i}.air'), '-o', str(d / f'{i}.metallib')], check=True)
            libs.append(str(d / f'{i}.metallib'))
        (d / 'run.m').write_text(runner)
        subprocess.run(['clang', '-fobjc-arc', '-O1', str(d / 'run.m'), '-framework', 'Metal', '-framework', 'Foundation', '-o', str(d / 'run')], check=True)
        r = subprocess.run([str(d / 'run')] + libs, capture_output=True, text=True)
        if r.returncode == 2: test.skipTest(r.stdout.strip())
        test.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout.split()


def compile_and_run(test, msl, runner):
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        (d / 'h.metal').write_text(msl)
        subprocess.run(['xcrun', '-sdk', 'macosx', 'metal', '-c', '-O1', '-fpreserve-invariance', str(d / 'h.metal'), '-o', str(d / 'h.air')], check=True)
        subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(d / 'h.air'), '-o', str(d / 'h.metallib')], check=True)
        (d / 'run.m').write_text(runner)
        subprocess.run(['clang', '-fobjc-arc', '-O1', str(d / 'run.m'), '-framework', 'Metal', '-framework', 'Foundation', '-o', str(d / 'run')], check=True)
        r = subprocess.run([str(d / 'run'), str(d / 'h.metallib')], capture_output=True, text=True)
        if r.returncode == 2: test.skipTest(r.stdout.strip())
        test.assertEqual(r.returncode, 0, r.stdout + r.stderr)


# A from the D of two earlier calls (FlagAFromD, a network's next layer): X = A0 B0 + C kept in keep slot 3 and written to the registers (2048 | 3 << 22), Y = A0 B1 kept in
# slot 5 and not written (C = 0, 8 | 2048 | 5 << 22 | 1 << 27: its registers come back 0), then E = [X | Y] B2 (C = 0) with A's registers X0, X1, Y0, Y1 (128 | 3 << 12 | 5 << 17):
# E is right only if its A comes from the slots. Out a lane: E0, E1, X0, X1
FROMD_KERNEL = """
static uint pk(device const ushort* p, int i, int j) { return uint(p[i]) | uint(p[j]) << 16; }
kernel void check_fromd(device const ushort *in [[buffer(0)]], device uint *out [[buffer(1)]], uint lane [[thread_index_in_simdgroup]], uint sg [[simdgroup_index_in_threadgroup]],
                        uint gid [[thread_position_in_grid]])
{
    threadgroup spvUnsafeArray<uint, 1024> scr;
    device const ushort* x = in + sg * 1152 + (gid / 128) * 4 * 1152;
    device const ushort *A0 = x, *B0 = x + 512, *B1 = x + 640, *B2 = x + 768, *C = x + 1024;
    int l = int(lane), g = l / 4, t = l % 4, blk = int(sg) * 256;
    int a00 = int(pk(A0, g * 16 + 2 * t, g * 16 + 2 * t + 1)), a01 = int(pk(A0, (g + 8) * 16 + 2 * t, (g + 8) * 16 + 2 * t + 1));
    int a02 = int(pk(A0, g * 16 + 8 + 2 * t, g * 16 + 9 + 2 * t)), a03 = int(pk(A0, (g + 8) * 16 + 8 + 2 * t, (g + 8) * 16 + 9 + 2 * t));
    int b00 = int(pk(B0, (2 * t) * 8 + g, (2 * t + 1) * 8 + g)), b01 = int(pk(B0, (2 * t + 8) * 8 + g, (2 * t + 9) * 8 + g));
    int b10 = int(pk(B1, (2 * t) * 8 + g, (2 * t + 1) * 8 + g)), b11 = int(pk(B1, (2 * t + 8) * 8 + g, (2 * t + 9) * 8 + g));
    int b20 = int(pk(B2, (2 * t) * 8 + g, (2 * t + 1) * 8 + g)), b21 = int(pk(B2, (2 * t + 8) * 8 + g, (2 * t + 9) * 8 + g));
    int c0 = int(pk(C, g * 8 + 2 * t, g * 8 + 2 * t + 1)), c1 = int(pk(C, (g + 8) * 8 + 2 * t, (g + 8) * 8 + 2 * t + 1));
    int f1 = 2048 | 3 << 22, f2 = 8 | 2048 | 5 << 22 | 1 << 27, f3 = 8 | 128 | 3 << 12 | 5 << 17, z = 0;
    int x1, y1, e1;
    int x0 = dmsh_hmma16816_f16(l, blk, a00, a01, a02, a03, b00, b01, c0, c1, f1, z, z, z, z, z, z, z, z, x1, scr);
    int y0 = dmsh_hmma16816_f16(l, blk, a00, a01, a02, a03, b10, b11, z, z, f2, z, z, z, z, z, z, z, z, y1, scr);
    int e0 = dmsh_hmma16816_f16(l, blk, x0, x1, y0, y1, b20, b21, z, z, f3, z, z, z, z, z, z, z, z, e1, scr);
    out[gid * 4] = uint(e0); out[gid * 4 + 1] = uint(e1); out[gid * 4 + 2] = uint(x0); out[gid * 4 + 3] = uint(x1);
}
"""
FROMD_RUNNER = HALF + r"""
static float mma(const float *A, const uint16_t *B, float c, int row, int col) {   // one output of an HMMA.16816: k 0-7 and 8-15 each rounded once to f16
    float r = c;
    for (int k = 0; k < 16; k++) { r = fmaf(A[row * 16 + k], h2f(B[k * 8 + col]), r); if (k == 7 || k == 15) r = r16(r); }
    return r;
}
int main(int argc, char **argv) {
    @autoreleasepool {
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        if (!dev) { printf("no Metal device\n"); return 2; }
        id<MTLComputePipelineState> ps = pipeline(dev, argv[1], @"check_fromd");
        const int groups = 16, warps = groups * 4;
        id<MTLBuffer> in = [dev newBufferWithLength:warps * 1152 * 2 options:MTLResourceStorageModeShared], out = [dev newBufferWithLength:warps * 32 * 16 options:MTLResourceStorageModeShared];
        uint16_t *h = in.contents; srand(9);
        for (int i = 0; i < warps * 1152; i++) h[i] = f2h((rand() % 2001 - 1000) / 1000.0f);
        run(dev, ps, in, out, groups);
        uint32_t *o = out.contents; long bad = 0; double worst = 0;
        for (int w = 0; w < warps; w++) {
            const uint16_t *x = h + w * 1152; float A0[256], AE[256], X[128], Y[128];
            for (int i = 0; i < 256; i++) A0[i] = h2f(x[i]);
            for (int r = 0; r < 16; r++) for (int c = 0; c < 8; c++) { X[r * 8 + c] = mma(A0, x + 512, h2f(x[1024 + r * 8 + c]), r, c); Y[r * 8 + c] = mma(A0, x + 640, 0, r, c); }
            for (int r = 0; r < 16; r++) for (int k = 0; k < 16; k++) AE[r * 16 + k] = k < 8 ? X[r * 8 + k] : Y[r * 8 + k - 8];
            for (int L = 0; L < 32; L++) {
                int g = L / 4, t = L % 4; const uint32_t *res = o + (w * 32 + L) * 4;
                for (int e = 0; e < 2; e++) for (int q2 = 0; q2 < 2; q2++) for (int j = 0; j < 2; j++) {
                    int row = g + 8 * q2, col = 2 * t + j;
                    float ref = e == 0 ? mma(AE, x + 768, 0, row, col) : X[row * 8 + col];
                    uint16_t got = (res[e * 2 + q2] >> (16 * j)) & 0xffff;
                    double d = fabs(h2f(got) - ref); if (d > worst) worst = d;
                    bad += got != f2h(ref);
                }
            }
        }
        printf("%d SIMD-groups, max abs error %.4g, %ld outputs that differ from Ampere's\n", warps, worst, bad);
        return bad != 0;
    }
}
"""


# B from the registers before a MOVM.MT88 (FlagBMovm): the kernel transposes each B word with MOVM's per-lane code (InstEmitAmpereTensor.MovmLane: a transpose, its own
# inverse), passes those as B's registers before the move and zeros as B itself, which the body must not read. The same reference as the single call
MOVM_KERNEL = KERNEL.replace("    int d1;\n", """    int d1;
    uint r = lane >> 2, t = lane & 3;
    int bx0 = 0, bx1 = 0;
    for (uint j = 0; j < 2; j++) {
        uint src = (((t << 1) + j) << 2) + (r >> 1), sh = (r & 1) << 4;
        bx0 |= int(extract_bits(simd_shuffle(uint(b0), ushort(src)), sh, 16u) << (16 * j));
        bx1 |= int(extract_bits(simd_shuffle(uint(b1), ushort(src)), sh, 16u) << (16 * j));
    }
    int fm = 1 << 28;
""").replace("dmsh_hmma16816_f16(l, blk, a0, a1, a2, a3, b0, b1, c0, c1, z, z, z, z, z, z, z, z, z, d1, scr)", "dmsh_hmma16816_f16(l, blk, a0, a1, a2, a3, z, z, c0, c1, fm, z, z, z, z, z, z, bx0, bx1, d1, scr)")
assert 'fm = 1 << 28' in MOVM_KERNEL and 'bx0, bx1, d1' in MOVM_KERNEL


class HmmaRewrite(unittest.TestCase):
    def test_body_replaced_with_its_arguments(self):
        out = hmma_msl(HEAD + HELPER + KERNEL)
        body = out[out.index('int dmsh_hmma16816_f16('):out.index('kernel void check')]
        self.assertEqual(body.count('simdgroup_multiply_accumulate('), 4)
        self.assertIn('threadgroup uint* s = &_34[uint(_11)];', body)        # the scratch array at the block offset
        self.assertIn('uint g = uint(_10) >> 2', body)                        # the lane
        self.assertIn('s[g * 8 + t] = uint(_12)', body)                       # A0
        self.assertIn('s[192 + (g + 8) * 4 + t] = uint(_19)', body)           # C1
        self.assertIn('const int f = int(_20)', body)                         # the flags
        self.assertIn('_27 = as_type<int>(d1);', body)                        # the out argument
        self.assertIn('return as_type<int>(d0);', body)
        self.assertNotIn('_40', body)                                         # the translator's body is gone, the braces of its blocks too
        self.assertEqual(out.count('static inline __attribute__((always_inline))'), 1)   # spirv-cross's line before it stays, alone

    def test_compute_loops_does_not_guard_hmma_body(self):
        # Pure-HMMA kernel: compute_loops leaves dmsh_hmma16816_f16 and the kernel unguarded, while preserving both per-block f16 roundings
        msl = hmma_msl(HEAD + HELPER + KERNEL.replace('kernel void check(', 'kernel void main0('))
        guarded, sites = dmsh_rewrite.compute_loops(msl)
        self.assertEqual(sites, [])
        self.assertNotIn('dm_lg_go', guarded)
        self.assertNotIn('dm_loop', guarded)
        body = guarded[guarded.index('int dmsh_hmma16816_f16('):guarded.index('kernel void main0')]
        for idx in (0, 1):
            self.assertEqual(body.count(f'c0.thread_elements()[{idx}] = half(f0.thread_elements()[{idx}]);'), 2)
            self.assertEqual(body.count(f'c1.thread_elements()[{idx}] = half(f1.thread_elements()[{idx}]);'), 2)
        # Kernel with its own loop: only main0's loop is guarded, never dmsh_hmma16816_f16
        seq = hmma_msl(HEAD + HELPER + SEQ_KERNEL.replace('kernel void check_seq(', 'kernel void main0('))
        guarded_seq, seq_sites = dmsh_rewrite.compute_loops(seq)
        self.assertEqual([(s['site'], s['function']) for s in seq_sites], [(1, 'main0')])
        seq_body = guarded_seq[guarded_seq.index('int dmsh_hmma16816_f16('):guarded_seq.index('static uint pk')]
        self.assertNotIn('dm_lg_go', seq_body)
        self.assertNotIn('dm_loop', seq_body)

    def test_callers_get_their_matrices_and_shared_memory(self):
        out = hmma_msl(HEAD + HELPER + SEQ_KERNEL)
        kernel = out[out.index('kernel void check_seq'):]
        self.assertIn('{\n    simdgroup_half8x8 dm_acc[16], dm_am[4], dm_bm[2], dm_dk[48];\n', kernel)   # first in the body
        self.assertEqual(kernel.count(', scr, dm_acc, dm_am, dm_bm, dm_dk, -1, shm)'), 4)              # every call: the matrices, its B slot (none: four B), then the one other threadgroup array
        self.assertIn('thread simdgroup_half8x8 (&acc)[16], thread simdgroup_half8x8 (&am)[4], thread simdgroup_half8x8 (&bm)[2], thread simdgroup_half8x8 (&dk)[48], const int bmode, threadgroup spvUnsafeArray<uint, 1280>& dm_shm)', out)
        self.assertIn('adirect = (f & 16) != 0', out)
        self.assertIn('agather = (f & 64) != 0', out)
        self.assertIn('threadgroup uint* src = (threadgroup uint*)&dm_shm[0] + (uint(_21) >> 2);', out)   # the lane's own row address

    def test_two_other_arrays_load_a_through_the_scratch(self):
        src = SEQ_KERNEL.replace('    threadgroup spvUnsafeArray<uint, 1024> scr;\n', '    threadgroup spvUnsafeArray<uint, 1024> scr;\n    threadgroup spvUnsafeArray<uint, 16> other;\n')
        out = hmma_msl(HEAD + HELPER + src)
        self.assertNotIn('dm_shm', out)
        self.assertIn('adirect = false', out)
        self.assertIn('agather = false', out)
        self.assertEqual(out.count(', scr, dm_acc, dm_am, dm_bm, dm_dk, -1)'), 4)

    def test_kernel_unchanged_but_its_calls(self):
        out = hmma_msl(HEAD + HELPER + KERNEL)
        self.assertIn(KERNEL.strip().replace('d1, scr)', 'd1, scr, dm_acc, dm_am, dm_bm, dm_dk, -1)').replace('{\n    threadgroup', '{\n    simdgroup_half8x8 dm_acc[16], dm_am[4], dm_bm[2], dm_dk[48];\n    threadgroup', 1), out)

    def test_b_slots(self):
        out = hmma_msl(HEAD + HELPER + SLOT_KERNEL)
        modes = [int(x) for x in re.findall(r', scr, dm_acc, dm_am, dm_bm, dm_dk, (-?\d+)\)', out)]
        self.assertEqual(modes, [0, 1, -1, 2, 3, -1, -1, -1])   # W kept and taken in the loop, V in the branch first through the scratch, kept, taken; D1, U and touched W through the scratch
        self.assertIn('simdgroup_half8x8 dm_acc[16], dm_am[4], dm_bm[4], dm_dk[48];', out)
        self.assertIn('thread simdgroup_half8x8 (&bm)[4], thread simdgroup_half8x8 (&dk)[48], const int bmode', out)

    def test_other_shaders_unchanged(self):
        src = HEAD + KERNEL.replace('dmsh_hmma16816_f16(l, blk, a0, a1, a2, a3, b0, b1, c0, c1, z, z, z, z, z, z, z, z, z, d1, scr)', 'a0')
        self.assertEqual(hmma_msl(src), src)

    @staticmethod
    def helper_parameters():   # HELPER's parameters as it declares them, so the tests below follow the fixture's names
        return re.split(r', (?=thread)', re.search(r'dmsh_hmma16816_f16\(([^)]*)\)', HELPER)[1])

    def test_malformed_parameter_names_refused(self):
        params = self.helper_parameters()
        for old in (params[0], params[-1]):   # the first input and the threadgroup scratch
            with self.subTest(parameter=old), self.assertRaisesRegex(ValueError, 'unexpected parameter'):
                hmma_msl(HEAD + HELPER.replace(old, old + '!'))

    def test_malformed_output_type_refused(self):
        out = next(p for p in self.helper_parameters() if p.startswith('thread int& '))
        with self.assertRaisesRegex(ValueError, 'unexpected parameter'):
            hmma_msl(HEAD + HELPER.replace(out, out.replace('int& ', 'int ')))

    def test_unexpected_signature_refused(self):
        with self.assertRaises(ValueError):
            hmma_msl(HEAD + HELPER.replace('thread const int& _28, ', ''))

    def test_block_end_as_a_scan_of_every_character(self):   # block_end steps from brace to brace; it gives what a scan of every character gives, a start past the end and an open block included
        def scan(src, start):
            depth = 0
            for i in range(start, len(src)):
                depth += {'{': 1, '}': -1}.get(src[i], 0)
                if depth == 0: return i
            return None
        def found(src, start):
            try: return scope['block_end'](src, start)
            except ValueError: return None
        for src in ('{a{b}c}d', '{{}', 'a{}', '}{}', '', '{'):
            for start in range(len(src) + 2): self.assertEqual(found(src, start), scan(src, start), (src, start))
        src = HEAD + HELPER + SEQ_KERNEL   # every brace of a shader, and some other characters
        for start in [i for i, ch in enumerate(src) if ch in '{}'] + list(range(0, len(src), 97)):
            self.assertEqual(found(src, start), scan(src, start), start)

    def test_function_openings_as_rfind_finds_them(self):   # hmma_msl finds a call's function among the openings found once (FUNC_OPEN, bisect): the last line holding only a brace that ends before it
        for src in (HEAD + HELPER + SEQ_KERNEL, '\n{\n{\nx\n{\n', 'x\n{', '\n{\n'):
            opens = [o.start() for o in scope['FUNC_OPEN'].finditer(src)]
            for at in range(len(src) + 1):
                k = bisect.bisect_right(opens, at - 3) - 1
                self.assertEqual(opens[k] if k >= 0 else -1, src.rfind('\n{\n', 0, at), (src[:40], at))


@unittest.skipUnless(shutil.which('xcrun') and shutil.which('clang'), 'needs Xcode')
class HmmaOnGpu(unittest.TestCase):
    def test_b_slots_change_no_bit(self):
        out = hmma_msl(HEAD + HELPER + SLOT_KERNEL)
        plain = re.sub(r'(, scr, dm_acc, dm_am, dm_bm, dm_dk, )-?\d+\)', r'\1-1)', out)
        self.assertNotEqual(out, plain)
        with_slots, without = run_libs(self, [out, plain], SLOT_RUNNER)
        self.assertEqual(with_slots, without)

    def test_matches_reference(self):
        compile_and_run(self, hmma_msl(HEAD + HELPER + KERNEL), RUNNER)

    def test_flagged_run_matches_reference(self):
        compile_and_run(self, hmma_msl(HEAD + HELPER + SEQ_KERNEL), SEQ_RUNNER)

    def test_gathered_a_matches_reference(self):
        compile_and_run(self, hmma_msl(HEAD + HELPER + GATHER_KERNEL), SEQ_RUNNER)

    def test_a_from_d_matches_reference(self):
        compile_and_run(self, hmma_msl(HEAD + HELPER + FROMD_KERNEL), FROMD_RUNNER)

    def test_b_before_movm_matches_reference(self):
        compile_and_run(self, hmma_msl(HEAD + HELPER + MOVM_KERNEL), RUNNER)

    def test_calls_outside_a_chain_leave_its_slot_alone(self):
        compile_and_run(self, hmma_msl(HEAD + HELPER + CLOBBER_KERNEL), SEQ_RUNNER)


def inst(hi, lo): return struct.pack('<QQ', lo, hi)
def waiting(i): return (i[0] | 0x3f << 52, i[1])   # waits on every scoreboard (control bits 116..121)


@unittest.skipUnless(os.environ.get('DMSH_TEST_XLATE'), 'set DMSH_TEST_XLATE to the offline translator')
class TranslatorFlags(unittest.TestCase):
    """R2 = thread x * 16 (local size 32: the lane), LDSM.16.M88.4 R36, [R2]: rows 16 bytes apart, matrix m at 128 m. HMMA R46 = R36..39 x R4 + 0, then HMMA R46 = R36..39 x R6 +
    R46, whose result is stored: the first gets C = 0, A from where the LDSM read it, D left in slot 0; the second A kept, C from slot 0, D to the registers.
    Encodings: Ocarina of Time's NDVE network (cs_movie.bin), with the registers changed"""
    S2R = (0x000e260000002100, 0x0000000000097919)    # S2R R9, SR_TID.X
    IMAD = (0x000fe200078e02ff, 0x0000001009027824)   # IMAD R2, R9, 16, RZ
    LDSM = (0x000e220000000200, 0x000000000224783b)   # LDSM.16.M88.4 R36, [R2]
    HMMA0 = (0x041ff000000008ff, 0x00000004242e723c)  # HMMA.16816.F16 R46, R36, R4, RZ
    HMMA1 = (0x000fe2000000082e, 0x00000006242e723c)  # HMMA.16816.F16 R46, R36, R6, R46
    STS = (0x000fe8000000c800, 0x0000082e09008388)    # STS.U32 [R9 * 16 + 8], R46
    STS1 = (0x000fe8000000c800, 0x00000c2f09008388)   # STS.U32 [R9 * 16 + 12], R47: D's two words, as a network stores them
    EXIT = (0x000fea0003800000, 0x000000000000794d)

    SQUARE = (0x000fe200078e02ff, 0x0000000909027224)   # IMAD R2, R9, R9, RZ
    SCALE = (0x000fe200078e02ff, 0x0000001002027824)    # IMAD R2, R2, 16, RZ: rows 16 lane^2 bytes, not lane 0's plus a stride

    def flags(self, prologue):   # the two calls' flags, the first call's matrix offsets and stride, and whether both get the LDSM's row address
        code = b''.join(inst(*waiting(i)) for i in prologue + (self.LDSM, self.HMMA0, self.HMMA1, self.STS, self.STS1)) + inst(*self.EXIT)
        with tempfile.TemporaryDirectory(prefix='tensor_') as d:
            work = Path(d); (work / 'k.bin').write_bytes(code)
            job = [dict(key='k', stage='cs', arch='sm86', code=str(work / 'k.bin'), tex={}, img={}, attr={}, fout={}, local=[32, 1, 1], debug=True, nvn2_cs=[0, 0, 3, 0x40, 0], shared=0x1000)]
            (work / 'jobs.json').write_text(json.dumps(job))
            r = subprocess.run([os.environ['DMSH_TEST_XLATE'], str(work / 'jobs.json'), d], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            sys.path.insert(0, str(TOOLS)); import dmsh_geometry
            dmsh_geometry.flatten_sets(work / 'k.spv')
            r = subprocess.run([str(TOOLS / 'spirv_cross_bin/spirv-cross'), '--msl', '--msl-version', dmsh_chain.MSL_VERSION, str(work / 'k.spv')], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
        msl = r.stdout[r.stdout.index('kernel void main0'):]
        consts = dict(re.findall(r'int (_\d+) = (-?\d+);', msl))
        calls = [[a.strip() for a in c.split(',')] for c in re.findall(r'dmsh_hmma16816_f16\(([^()]*)\)', msl)]
        self.assertEqual(len(calls), 2)
        value = lambda a: int(consts.get(a, a))
        copies = dict(re.findall(r'int (_\d+) = (_\d+);', msl))   # spirv-cross passes each argument through a copy of its own
        root = lambda a: root(copies[a]) if a in copies else a
        return msl, root(calls[0][11]), [value(a) for a in calls[0][10:17] if a != calls[0][11]], value(calls[1][10]), root(calls[0][11]) == root(calls[1][11])

    def test_chain_reuse_and_direct_a(self):
        msl, addr, first, second, same = self.flags((self.S2R, self.IMAD))
        self.assertEqual(first, [8 | 4 | 16, 0, 128, 256, 384, 16])   # C = 0, D to slot 0, A direct; offsets, stride
        self.assertEqual(second, 1 | 2 | 16)                          # A kept, C from slot 0
        self.assertTrue(same)                                         # the LDSM's row address
        self.assertRegex(msl, r'int %s = as_type<int>\(\w+\) \* 16;' % addr)   # R2

    HMMAY = (0x041ff000000008ff, 0x000000062430723c)  # HMMA.16816.F16 R48, R36, R6, RZ
    HMMAE = (0x041ff000000008ff, 0x000000082e32723c)  # HMMA.16816.F16 R50, R46, R8, RZ: A = R46..R49, the two D before it
    STSE = (0x000fe8000000c800, 0x0000083209008388)   # STS.U32 [R9 * 16 + 8], R50
    STSE1 = (0x000fe8000000c800, 0x00000c3309008388)  # STS.U32 [R9 * 16 + 12], R51

    def test_a_from_two_d(self):
        code = b''.join(inst(*waiting(i)) for i in (self.S2R, self.IMAD, self.LDSM, self.HMMA0, self.HMMAY, self.HMMAE, self.STSE, self.STSE1)) + inst(*self.EXIT)
        with tempfile.TemporaryDirectory(prefix='tensor_') as d:
            work = Path(d); (work / 'k.bin').write_bytes(code)
            job = [dict(key='k', stage='cs', arch='sm86', code=str(work / 'k.bin'), tex={}, img={}, attr={}, fout={}, local=[32, 1, 1], debug=True, nvn2_cs=[0, 0, 3, 0x40, 0], shared=0x1000)]
            (work / 'jobs.json').write_text(json.dumps(job))
            r = subprocess.run([os.environ['DMSH_TEST_XLATE'], str(work / 'jobs.json'), d], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            sys.path.insert(0, str(TOOLS)); import dmsh_geometry
            dmsh_geometry.flatten_sets(work / 'k.spv')
            r = subprocess.run([str(TOOLS / 'spirv_cross_bin/spirv-cross'), '--msl', '--msl-version', dmsh_chain.MSL_VERSION, str(work / 'k.spv')], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
        msl = r.stdout[r.stdout.index('kernel void main0'):]
        consts = dict(re.findall(r'int (_\d+) = (-?\d+);', msl))
        flags = [int(consts.get(c.split(',')[10].strip(), c.split(',')[10].strip())) for c in re.findall(r'dmsh_hmma16816_f16\(([^()]*)\)', msl)]
        only = 1 << 27
        self.assertEqual(flags, [8 | 16 | 2048 | only, 1 | 8 | 16 | 2048 | 1 << 22 | only, 8 | 128 | 0 << 12 | 1 << 17])   # X, Y kept in slots 0, 1 (registers unused); E takes A from them

    MOVM0 = (0x0000000000000000, 0x000000002404723a)  # MOVM.16.MT88 R4, R36
    MOVM1 = (0x0000000000000000, 0x000000002505723a)  # MOVM.16.MT88 R5, R37: B = R4, R5 of HMMA0

    def test_b_before_movm(self):
        code = b''.join(inst(*waiting(i)) for i in (self.S2R, self.IMAD, self.LDSM, self.MOVM0, self.MOVM1, self.HMMA0, self.STS, self.STS1)) + inst(*self.EXIT)
        with tempfile.TemporaryDirectory(prefix='tensor_') as d:
            work = Path(d); (work / 'k.bin').write_bytes(code)
            job = [dict(key='k', stage='cs', arch='sm86', code=str(work / 'k.bin'), tex={}, img={}, attr={}, fout={}, local=[32, 1, 1], debug=True, nvn2_cs=[0, 0, 3, 0x40, 0], shared=0x1000)]
            (work / 'jobs.json').write_text(json.dumps(job))
            r = subprocess.run([os.environ['DMSH_TEST_XLATE'], str(work / 'jobs.json'), d], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            sys.path.insert(0, str(TOOLS)); import dmsh_geometry
            dmsh_geometry.flatten_sets(work / 'k.spv')
            r = subprocess.run([str(TOOLS / 'spirv_cross_bin/spirv-cross'), '--msl', '--msl-version', dmsh_chain.MSL_VERSION, str(work / 'k.spv')], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
        msl = r.stdout[r.stdout.index('kernel void main0'):]
        consts = dict(re.findall(r'int (_\d+) = (-?\d+);', msl))
        calls = [[a.strip() for a in c.split(',')] for c in re.findall(r'dmsh_hmma16816_f16\(([^()]*)\)', msl)]
        self.assertEqual(len(calls), 1)
        self.assertTrue(int(consts.get(calls[0][10], calls[0][10])) & 1 << 28)           # FlagBMovm
        self.assertFalse(set(calls[0][17:19]) & {k for k, v in consts.items() if v == '0'})   # B's registers before the move, not zeros

    def test_rows_not_strided_gather_a(self):
        msl, addr, first, second, same = self.flags((self.S2R, self.SQUARE, self.SCALE))
        self.assertEqual(first, [8 | 4 | 64, 0, 1, 2, 3, 0])          # C = 0, D to slot 0, A gathered; A's registers are the LDSM's matrices 0..3
        self.assertEqual(second, 1 | 2 | 64)
        self.assertTrue(same)


OVERFLOW_RUNNER = HALF + r'''
// Block 0 (k 0-7) sums 8 * (128 * 128) = 131072 -> +Inf in f16 (0x7c00); block 1 (k 8-15) adds -131072.
// With Ampere's per-block f16 rounding, (+Inf) + (-131072) stays +Inf; without it (single round at k = 15), it cancels to 0.
int main(int argc, char **argv) {
    @autoreleasepool {
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        if (!dev) { printf("no Metal device\n"); return 2; }
        id<MTLComputePipelineState> ps = pipeline(dev, argv[1], @"check");
        const int n = 128;
        id<MTLBuffer> in = [dev newBufferWithLength:n * 32 options:MTLResourceStorageModeShared], out = [dev newBufferWithLength:n * 8 options:MTLResourceStorageModeShared];
        uint32_t *w = in.contents;
        uint32_t pos = f2h(128.0f) | (uint32_t)f2h(128.0f) << 16, neg = f2h(-128.0f) | (uint32_t)f2h(-128.0f) << 16;
        for (int i = 0; i < n; i++) {
            w[i * 8 + 0] = pos; w[i * 8 + 1] = pos; w[i * 8 + 2] = neg; w[i * 8 + 3] = neg;   // A: +128 for k 0-7, -128 for k 8-15
            w[i * 8 + 4] = pos; w[i * 8 + 5] = pos;                                            // B: +128 for all k
            w[i * 8 + 6] = 0;   w[i * 8 + 7] = 0;                                              // C: 0
        }
        run(dev, ps, in, out, 1);
        uint32_t *o = out.contents; long bad = 0;
        for (int i = 0; i < n * 2; i++) bad += o[i] != 0x7c007c00u;
        if (bad) printf("%ld words differed from +Inf (first %#x)\n", bad, o[0]);
        return bad != 0;
    }
}
'''


@unittest.skipUnless(os.environ.get('DMSH_TEST_XLATE'), 'set DMSH_TEST_XLATE to the offline translator')
class PerThreadHmma(unittest.TestCase):
    """Per-thread HMMA.16816 with an f16 accumulator (outside compute) and the fallback helper body round once per block of 8 products, matching compute's simdgroup_matrix path."""
    SPH = struct.pack('<32I', *([0x000c5482] + [0] * 4 + [0xb0000000] + [0] * 12 + [0xf] + [0] * 13))   # pixel shader: writes colour 0
    HMMA16_F16 = (0x041ff0000000080a, 0x000000080400723c)   # HMMA.16816.F16 R0, R4, R8, R10
    HMMA8_F16 = (0x041ff0000000000a, 0x000000080400723c)    # HMMA.1688.F16  R0, R4, R8, R10
    HMMA16_F32 = (0x041ff0000000180a, 0x000000080400723c)   # HMMA.16816.F32 R0, R4, R8, R10
    EXIT = (0x000fea0003800000, 0x000000000000794d)

    @staticmethod
    def mov_c3(rd, off):
        return (0x000fe20000000f00, 0x00c0000000007a02 | (off << 38) | (rd << 16))

    def translate_ps(self, hmma, nregs=10):
        ops = [self.mov_c3(r, (r - 4) * 4) for r in range(4, 4 + nregs)] + [hmma, self.EXIT]
        with tempfile.TemporaryDirectory(prefix='hmma_ps_') as d:
            work = Path(d); (work / 'k.bin').write_bytes(self.SPH + b''.join(inst(*o) for o in ops))
            (work / 'jobs.json').write_text(json.dumps([dict(key='k', stage='ps', arch='sm86', code=str(work / 'k.bin'), tex={}, img={}, attr={}, fout={}, debug=True)]))
            r = subprocess.run([os.environ['DMSH_TEST_XLATE'], str(work / 'jobs.json'), d], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            sys.path.insert(0, str(TOOLS)); import dmsh_geometry
            dmsh_geometry.flatten_sets(work / 'k.spv')
            m = subprocess.run([str(TOOLS / 'spirv_cross_bin/spirv-cross'), '--msl', '--msl-version', dmsh_chain.MSL_VERSION, '--msl-argument-buffers', str(work / 'k.spv')], capture_output=True, text=True)
            self.assertEqual(m.returncode, 0, m.stderr)
            return m.stdout

    def test_non_compute_16816_f16_emits_mid_block_round(self):
        msl16 = self.translate_ps(self.HMMA16_F16, nregs=8)
        self.assertNotIn('dmsh_hmma16816_f16', msl16)
        self.assertEqual(msl16.count('fma('), 64)
        self.assertEqual(msl16.count('as_type<uint>(half2('), 6)   # 4 mid-block f16 rounds + 2 final outputs
        self.assertEqual(msl16.count('& 65535'), 4)

        msl8 = self.translate_ps(self.HMMA8_F16, nregs=8)
        self.assertNotIn('dmsh_hmma16816_f16', msl8)
        self.assertEqual(msl8.count('fma('), 32)
        self.assertEqual(msl8.count('as_type<uint>(half2('), 2)    # single block of 8: final outputs only

        msl32 = self.translate_ps(self.HMMA16_F32, nregs=10)
        self.assertNotIn('dmsh_hmma16816_f16', msl32)
        self.assertEqual(msl32.count('fma('), 64)
        self.assertEqual(msl32.count('as_type<uint>(half2('), 0)

    @unittest.skipUnless(shutil.which('xcrun') and shutil.which('clang'), 'needs Xcode')
    def test_non_compute_16816_f16_matches_reference_on_gpu(self):
        msl = self.translate_ps(self.HMMA16_F16, nregs=8)
        # Wrap the translated fragment shader's HMMA body verbatim in a compute kernel so RUNNER can drive per-lane fragments
        sig = 'fragment main0_out main0(constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]], uint gl_SubgroupInvocationID [[thread_index_in_simdgroup]])'
        self.assertIn(sig, msl)
        kernel = msl.replace(sig, 'kernel void check(device const uint* in [[buffer(0)]], device uint* out_buf [[buffer(1)]], uint gl_SubgroupInvocationID [[thread_index_in_simdgroup]], uint gid [[thread_position_in_grid]])')
        for idx, field in enumerate(('[0].x', '[0].y', '[0].z', '[0].w', '[1].x', '[1].y', '[1].z', '[1].w')):
            kernel = kernel.replace(f'(*spvDescriptorSet0.fp_c3)._m0{field}', f'as_type<float>(in[gid * 8 + {idx}])')
        kernel = re.sub(r'return out;\s*\}', 'out_buf[gid * 2] = as_type<uint>(out.m_25.x); out_buf[gid * 2 + 1] = as_type<uint>(out.m_25.y);\n}', kernel, count=1)
        compile_and_run(self, kernel, RUNNER)
        compile_and_run(self, kernel, OVERFLOW_RUNNER)

    @unittest.skipUnless(shutil.which('xcrun') and shutil.which('clang'), 'needs Xcode')
    def test_fallback_helper_body_matches_reference_on_gpu(self):
        code = b''.join(inst(*waiting(i)) for i in (TranslatorFlags.S2R, TranslatorFlags.IMAD, TranslatorFlags.LDSM, TranslatorFlags.HMMA0, TranslatorFlags.STS, TranslatorFlags.STS1)) + inst(*self.EXIT)
        with tempfile.TemporaryDirectory(prefix='hmma_fb_') as d:
            work = Path(d); (work / 'k.bin').write_bytes(code)
            job = [dict(key='k', stage='cs', arch='sm86', code=str(work / 'k.bin'), tex={}, img={}, attr={}, fout={}, local=[32, 1, 1], debug=True, nvn2_cs=[0, 0, 3, 0x40, 0], shared=0x1000)]
            (work / 'jobs.json').write_text(json.dumps(job))
            r = subprocess.run([os.environ['DMSH_TEST_XLATE'], str(work / 'jobs.json'), d], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            sys.path.insert(0, str(TOOLS)); import dmsh_geometry
            dmsh_geometry.flatten_sets(work / 'k.spv')
            m = subprocess.run([str(TOOLS / 'spirv_cross_bin/spirv-cross'), '--msl', '--msl-version', dmsh_chain.MSL_VERSION, str(work / 'k.spv')], capture_output=True, text=True)
            self.assertEqual(m.returncode, 0, m.stderr)
        # Keep the translator's own dmsh_hmma16816_f16 body (no hmma_msl rewrite) and run it with KERNEL (scratch size 1024)
        helper_start = m.stdout.index('static inline __attribute__((always_inline))\nint dmsh_hmma16816_f16(')
        helper_end = m.stdout.index('\nkernel void main0(')
        helper = re.sub(r'spvUnsafeArray<uint, \d+>', 'spvUnsafeArray<uint, 1024>', m.stdout[helper_start:helper_end])
        compile_and_run(self, HEAD + helper + '\n' + KERNEL, RUNNER)
        compile_and_run(self, HEAD + helper + '\n' + KERNEL, OVERFLOW_RUNNER)


if __name__ == '__main__':
    unittest.main()
