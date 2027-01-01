#!/usr/bin/env python3
"""Raw global memory lookups that start from the entry they chose last (GlobalToStorage.TryGenerateRawStorageOp): through the offline translator (dmsh_xlate, arch sm86), a compute shader's two loads
through an address it cannot trace share one zero-initialized word, the helper tries that entry before the hint and the search and records a new choice; and on this Mac's GPU the translated helper reads
what the pool table names on a run of addresses that hit, leave and come back to pools: adjacent pools, a gap, an address above 4 GiB, a hinted chunk, one lookup after another in each lane.
Needs DMSH_TEST_XLATE (the translator) like the other translator tests."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_dmsh_ampere_mem import EXIT, Translated, inst   # noqa: E402
from test_dmsh_ampere_alu import STORE, waiting, s2r_tid   # noqa: E402

TOOLS = Path(__file__).resolve().parents[1] / 'tools'
sys.path.insert(0, str(TOOLS))
import dmsh_abi   # noqa: E402
from dmsh_chain import MAC_METAL   # noqa: E402  (the build's Mac compile)
from dmsh_rewrite import raw_cache_by_value, raw_noinline   # noqa: E402

NVN_DIR = Path(__file__).resolve().parents[1] / 'nvn'

LDG = (0x000ea200081e890f, 0x0000000405067981)   # LDG.E R6, [R5.64 + UR4]: R5 the thread index, an address the translator traces to no storage buffer
ATOMG_INC = (0x000fe200019ee100, 0x00000009050673a8)   # ATOMG.E.INC.STRONG.GPU PT, R6, [R5.64], R9: global atomic write through untraced address R5.64
# Unified gmem_map helpers pass 10 hoisted UnifiedHdr ints after the base args; scalar/store/atomic helpers take zero gmem_vec args
# because the 128-bit L2 leaf load decodes directly into SSA uint4 locals.
_HDR10 = r'(?:thread const int& _\d+, ){10}'
HELPER = re.compile(rf'(?m)^int (_\d+)\(thread const int& _\d+, thread const int& _\d+, {_HDR10}const device (_\d+)& \w+\)\n\{{([\s\S]*?)^\}}')
RW_LOAD_HELPER = re.compile(rf'(?m)^int (_\d+)\(thread const int& _\d+, thread const int& _\d+, {_HDR10}device (_\d+)& \w+\)\n\{{([\s\S]*?)^\}}')
RW_ATOM_HELPER = re.compile(rf'(?m)^int (_\d+)\((?:thread const int& _\d+, ){{4}}{_HDR10}((?:thread const int& _\d+, ){{7}})?device (_\d+)& \w+, device (_\d+)& \w+\)\n\{{([\s\S]*?)^\}}')
OFF_HELPER = re.compile(r'(?m)^int (_\d+)\(([^)]+)\)\n\{([\s\S]*?)^\}')


def _find_off_helper(msl):
    for m in OFF_HELPER.finditer(msl):
        b = m.group(3)
        if 'dmsh_raw_find(' not in b and 'dmsh_raw_base(' not in b and re.search(r'int _\d+ = _\d+ \+ 4;\n\s+bool ', b):
            return m
    return None


# The pool table as the host writes it (nvn_mtl.m gmem_map_ex, dmsh_abi.h DMSH_GMEM_HDR_WORD, nvn_gmem_map.h):
# DMSH_GMEM_MAP_ENTRIES entries of 8 words, 12-word UnifiedHdr at DMSH_GMEM_HDR_WORD, then 2-level (1 MiB L1 / 4 KiB L2)
# directory (or 4-level 9+9+9+9 radix fallback when pool VA span > 1 TiB), plus a 16 KiB shared zero bank.
MAP_DEFINES = '''#import <Metal/Metal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "nvn_gmem_map.h"
#define MAP_ENTRIES DMSH_GMEM_MAP_ENTRIES
#define HDR_WORD DMSH_GMEM_HDR_WORD

static id<MTLBuffer> build_gmem_map(id<MTLDevice> d, id<MTLBuffer> __strong *pools, const uint64_t *guest, int npools, uint64_t pool_bytes, id<MTLBuffer> __strong *zb_out) {
    id<MTLBuffer> zb = [d newBufferWithLength:NVN_GMEM_ZERO_BANK_BYTES options:MTLResourceStorageModeShared];
    memset(zb.contents, 0, NVN_GMEM_ZERO_BANK_BYTES);
    *zb_out = zb;
    size_t ent_bytes = (size_t)MAP_ENTRIES * DMSH_GMEM_MAP_ENTRY;
    uint8_t *t = calloc(1, ent_bytes);
    for (int k = 1; k < MAP_ENTRIES; k++) memset(t + (size_t)k * DMSH_GMEM_MAP_ENTRY, 0xff, 8);
    nvn_gmem_range_t raw[16], rng[16];
    for (int p = 0; p < npools; p++) {
        uint64_t s = guest[p], end = s + pool_bytes, delta = pools[p].gpuAddress - s;
        uint64_t e[3] = {s, end, delta};
        memcpy(t + (size_t)(p + 1) * DMSH_GMEM_MAP_ENTRY, e, sizeof e);
        if ((s >> 32) == ((end - 1) >> 32)) {
            uint32_t sp = (uint32_t)pool_bytes;
            memcpy(t + (size_t)(p + 1) * DMSH_GMEM_MAP_ENTRY + 28, &sp, sizeof sp);
        }
        raw[p] = (nvn_gmem_range_t){s, end, delta, (uint32_t)(p + 1)};
    }
    size_t nr = nvn_gmem_coalesce(raw, (size_t)npools, rng);
    uint32_t tail_off = DMSH_GMEM_HDR_WORD + DMSH_GMEM_HDR_WORDS;
    nvn_gmem_plan_t plan;
    nvn_gmem_plan(rng, nr, tail_off, &plan);
    uint32_t *rad = NULL; size_t rlen = 0; uint32_t radix_off = 0;
    if (plan.need_radix) {
        radix_off = tail_off + (uint32_t)plan.total_words;
        rad = nvn_gmem_radix_build(t, npools + 1, radix_off, &rlen);
    }
    size_t total_bytes = ent_bytes + (DMSH_GMEM_HDR_WORDS + plan.total_words + rlen) * sizeof(uint32_t);
    id<MTLBuffer> map = [d newBufferWithLength:total_bytes options:MTLResourceStorageModeShared];
    memcpy(map.contents, t, ent_bytes);
    uint32_t *hdr = (uint32_t *)((uint8_t *)map.contents + ent_bytes);
    uint32_t *tail = hdr + DMSH_GMEM_HDR_WORDS;
    nvn_gmem_fill(&plan, rng, nr, zb.gpuAddress, map.gpuAddress + (uint64_t)plan.l2_word_off * sizeof(uint32_t), radix_off, hdr, tail);
    if (rad && rlen) memcpy(tail + plan.total_words, rad, rlen * sizeof(uint32_t));
    free(t); free(rad);
    return map;
}
static id<MTLFunction> load_fn(id<MTLLibrary> l, NSString *name, BOOL wide, NSError **e) {
    id<MTLFunction> f = [l newFunctionWithName:name];
    if (!f || !f.functionConstantsDictionary.count) return f;
    MTLFunctionConstantValues *cv = [MTLFunctionConstantValues new];
    if (f.functionConstantsDictionary[@"dm_gmem_wide"]) [cv setConstantValue:&wide type:MTLDataTypeBool atIndex:DMSH_GMEM_WIDE_FC];
    return [l newFunctionWithName:name constantValues:cv error:e];
}
'''
RUNNER = MAP_DEFINES + '''
enum { POOLS = 4, WORDS = 1024, LANES = 64, STEPS = 26 };
static const uint64_t GUEST[POOLS] = {0x10000000ull, 0x10001000ull, 0x200040000ull, 0x3fffff800ull};
static uint32_t value(int p, uint64_t off) { return (uint32_t)(p + 1) << 24 | (uint32_t)(off / 4); }
static int expect(uint64_t a, int64_t *pool) { for (int p = 0; p < POOLS; p++) if (a >= GUEST[p] && a < GUEST[p] + WORDS * 4) { *pool = p; return (int)value(p, a - GUEST[p]); } *pool = -1; return 0; }
int main(int ac, char **av) { @autoreleasepool {
    id<MTLDevice> d = MTLCreateSystemDefaultDevice(); NSError *e = nil;
    id<MTLLibrary> l = [d newLibraryWithURL:[NSURL fileURLWithPath:@(av[1])] error:&e]; if (!l) { puts(e.description.UTF8String); return 2; }
    id<MTLComputePipelineState> ps = [d newComputePipelineStateWithFunction:load_fn(l, @"k", NO, &e) error:&e]; if (!ps) { puts(e.description.UTF8String); return 2; }
    id<MTLBuffer> pool[POOLS], zb = nil;
    for (int p = 0; p < POOLS; p++) {
        pool[p] = [d newBufferWithLength:WORDS * 4 options:MTLResourceStorageModeShared]; uint32_t *w = pool[p].contents; for (int i = 0; i < WORDS; i++) w[i] = value(p, i * 4);
    }
    id<MTLBuffer> map = build_gmem_map(d, pool, GUEST, POOLS, WORDS * 4, &zb);
    static const int64_t SEQ[STEPS][2] = {{0, 0}, {0, 4}, {0, 8}, {1, 0}, {1, 4}, {0, 12}, {1, 8}, {0, 16}, {1, 12}, {-1, 0x10002000}, {2, 0}, {2, 4}, {-1, 0x200000000}, {-1, 0x20003fffc}, {-1, 0x200041000}, {2, 8}, {0, 20}, {2, 12}, {1, 16}, {-1, 0}, {-1, 0xfff}, {0, 24}, {0, 28}, {-1, 0x110000000}, {3, 0}, {3, 0x800}};
    id<MTLBuffer> addr = [d newBufferWithLength:LANES * STEPS * 8 options:MTLResourceStorageModeShared], out = [d newBufferWithLength:LANES * STEPS * 4 options:MTLResourceStorageModeShared];
    uint64_t *a = addr.contents; int want[LANES * STEPS];
    for (int lane = 0; lane < LANES; lane++) for (int s = 0; s < STEPS; s++) {
        uint64_t x = SEQ[s][0] < 0 ? (uint64_t)SEQ[s][1] : GUEST[SEQ[s][0]] + SEQ[s][1] + (uint64_t)(lane * 8) % (WORDS * 4 - 64); int64_t p;
        a[lane * STEPS + s] = x; want[lane * STEPS + s] = expect(x, &p);
    }
    id<MTLCommandQueue> q = [d newCommandQueue]; id<MTLCommandBuffer> c = [q commandBuffer]; id<MTLComputeCommandEncoder> ce = [c computeCommandEncoder];
    [ce setComputePipelineState:ps]; [ce setBuffer:map offset:0 atIndex:0]; [ce setBuffer:addr offset:0 atIndex:1]; [ce setBuffer:out offset:0 atIndex:2];
    [ce useResource:zb usage:MTLResourceUsageRead];
    for (int p = 0; p < POOLS; p++) [ce useResource:pool[p] usage:MTLResourceUsageRead];
    [ce dispatchThreads:MTLSizeMake(LANES, 1, 1) threadsPerThreadgroup:MTLSizeMake(32, 1, 1)]; [ce endEncoding]; [c commit]; [c waitUntilCompleted];
    const int *got = out.contents; int bad = 0;
    for (int i = 0; i < LANES * STEPS; i++) if (got[i] != want[i]) { if (bad++ < 8) printf("lane %d step %d: address 0x%llx read 0x%x, want 0x%x\\n", i / STEPS, i % STEPS, a[i], got[i], want[i]); }
    printf("bad %d of %d\\n", bad, LANES * STEPS); return 0;
} }
'''
HDR_LOAD_MSL = (
    f'    int h0 = int(map._m0[{dmsh_abi.GMEM_HDR_WORD}]), h1 = int(map._m0[{dmsh_abi.GMEM_HDR_WORD + 1}]), '
    f'h2 = int(map._m0[{dmsh_abi.GMEM_HDR_WORD + 2}]), h3 = int(map._m0[{dmsh_abi.GMEM_HDR_WORD + 3}]), '
    f'h4 = int(map._m0[{dmsh_abi.GMEM_HDR_WORD + 4}]), h5 = int(map._m0[{dmsh_abi.GMEM_HDR_WORD + 5}]), '
    f'h6 = int(map._m0[{dmsh_abi.GMEM_HDR_WORD + 6}]), h7 = int(map._m0[{dmsh_abi.GMEM_HDR_WORD + 7}]), '
    f'h8 = int(map._m0[{dmsh_abi.GMEM_HDR_WORD + 8}]), h9 = int(map._m0[{dmsh_abi.GMEM_HDR_WORD + 9}]);\n'
)
HDR_ARGS_MSL = 'h0, h1, h2, h3, h4, h5, h6, h7, h8, h9'


@unittest.skipUnless(os.environ.get('DMSH_TEST_XLATE'), 'set DMSH_TEST_XLATE to the offline translator')
class RawLast(Translated):
    def msl(self):
        code = (s2r_tid(9), s2r_tid(5), LDG, STORE, (LDG[0], LDG[1] | 4 << 40), STORE)   # two loads, the second 4 bytes on, each kept by a store to shared memory
        return self.translate(b''.join(inst(*waiting(i)) for i in code) + inst(*EXIT), shared=0x1000)

    def test_two_loads_use_unified_lookup_without_software_cache_or_gmem_vec(self):
        msl = self.msl()
        m = HELPER.search(msl)
        self.assertTrue(m, msl[:3000])
        name = m.group(1)
        main = msl[msl.index('kernel void main0'):]
        self.assertEqual(re.findall(r'(?m)^    uint (_\d+) = 0u;$', main), [], main[:800])
        self.assertEqual(len(re.findall(rf'\b{name}\(', main)), 2)
        # Scalar raw lookup hoists UnifiedHdr at DMSH_GMEM_HDR_WORD once in main0 and never threads gmem_vec
        self.assertIn(f'._m0[{dmsh_abi.GMEM_HDR_WORD}]', main)
        self.assertNotIn('spvUnsafeArray<uint, 3>', msl)
        self.assertNotIn('spvUnsafeArray', m.group(0))
        # Wide-VA >1 TiB fallback helper dmsh_raw_find takes 3 int args (lo, hi, radixOff) with no loop or software cache
        find_sig = re.search(r'(?m)^int dmsh_raw_find\(([^)]+)\)', msl)
        self.assertTrue(find_sig and 'thread uint&' not in find_sig.group(1), msl[:1500])
        find = msl[msl.index('dmsh_raw_find('):msl.index(name + '(')]
        self.assertIn('>> uint(21)', find)
        self.assertIn('>> uint(12)', find)
        self.assertNotIn('for (', find)

    @unittest.skipUnless(shutil.which('xcrun') and sys.platform == 'darwin', 'needs Metal')
    def test_reads_on_gpu(self):
        msl = self.msl()
        m = HELPER.search(msl)
        self.assertTrue(m, msl[:3000])
        kernel = (msl[:msl.index('kernel void main0')] +
                  f'kernel void k(const device {m.group(2)}& map [[buffer(0)]], const device uint2* addr [[buffer(1)]], device int* out [[buffer(2)]], uint id [[thread_position_in_grid]])\n'
                  f'{{\n{HDR_LOAD_MSL}    for (int s = 0; s < 26; s++)\n    {{\n        int lo = int(addr[id * 26 + s].x), hi = int(addr[id * 26 + s].y);\n'
                  f'        out[id * 26 + s] = {m.group(1)}(lo, hi, {HDR_ARGS_MSL}, map);\n    }}\n}}\n')
        rewritten = raw_noinline(kernel)
        self.assertIn('static inline __attribute__((always_inline))\nint dmsh_raw_find(', rewritten)
        for form, src in (('inline', kernel), ('rewritten', rewritten)):
            with tempfile.TemporaryDirectory() as w:
                w = Path(w)
                (w / 'k.metal').write_text(src)
                r = subprocess.run(MAC_METAL + [str(w / 'k.metal'), '-o', str(w / 'k.air')], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr[-3000:])
                subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(w / 'k.air'), '-o', str(w / 'k.metallib')], check=True)
                (w / 'r.m').write_text(RUNNER)
                subprocess.run(['clang', '-fobjc-arc', f'-I{NVN_DIR}', '-framework', 'Metal', '-framework', 'Foundation', str(w / 'r.m'), '-o', str(w / 'r')], check=True, capture_output=True)
                out = subprocess.run([str(w / 'r'), str(w / 'k.metallib')], capture_output=True, text=True)
                self.assertIn('bad 0 of 1664', out.stdout, form + ': ' + out.stdout + out.stderr)

    @unittest.skipUnless(shutil.which('xcrun') and sys.platform == 'darwin', 'needs Metal')
    def test_wide_va_radix_fallback_on_gpu(self):
        # Pools separated by > 1 TiB trigger plan.need_radix=1 (hdr[9] != 0) and resolve via dmsh_raw_find on GPU.
        msl = self.msl()
        m = HELPER.search(msl)
        self.assertTrue(m, msl[:3000])
        kernel = (msl[:msl.index('kernel void main0')] +
                  f'kernel void k(const device {m.group(2)}& map [[buffer(0)]], const device uint2* addr [[buffer(1)]], device int* out [[buffer(2)]], uint id [[thread_position_in_grid]])\n'
                  f'{{\n{HDR_LOAD_MSL}    for (int s = 0; s < 6; s++)\n    {{\n        int lo = int(addr[s].x), hi = int(addr[s].y);\n'
                  f'        out[s] = {m.group(1)}(lo, hi, {HDR_ARGS_MSL}, map);\n    }}\n}}\n')
        rewritten = raw_noinline(kernel)
        self.assertIn('dm_gmem_wide [[function_constant(236)]]', rewritten)
        self.assertIn('dm_gmem_wide_live &&', rewritten)
        wide_runner = MAP_DEFINES + '''
int main(int ac, char **av) { @autoreleasepool {
    id<MTLDevice> d = MTLCreateSystemDefaultDevice(); NSError *e = nil;
    id<MTLLibrary> l = [d newLibraryWithURL:[NSURL fileURLWithPath:@(av[1])] error:&e]; if (!l) { puts(e.description.UTF8String); return 2; }
    id<MTLComputePipelineState> ps = [d newComputePipelineStateWithFunction:load_fn(l, @"k", YES, &e) error:&e]; if (!ps) { puts(e.description.UTF8String); return 2; }
    uint64_t guest[3] = {0x10000000ull, 0x20000000000ull, 0x20000001000ull};
    id<MTLBuffer> pool[3], zb = nil;
    for (int p = 0; p < 3; p++) {
        pool[p] = [d newBufferWithLength:4096 options:MTLResourceStorageModeShared];
        uint32_t *w = pool[p].contents; for (int i = 0; i < 1024; i++) w[i] = 0x1000u * (uint32_t)(p + 1) + (uint32_t)i;
    }
    id<MTLBuffer> map = build_gmem_map(d, pool, guest, 3, 4096, &zb);
    uint32_t radix_off = ((const uint32_t *)map.contents)[HDR_WORD + 9];
    if (!radix_off) { puts("expected radix_off != 0 for >1 TiB span"); return 3; }
    id<MTLBuffer> addr = [d newBufferWithLength:6 * 8 options:MTLResourceStorageModeShared], out = [d newBufferWithLength:6 * 4 options:MTLResourceStorageModeShared];
    uint64_t *a = addr.contents;
    a[0] = guest[0] + 16; a[1] = guest[1] + 20; a[2] = guest[2] + 24;
    a[3] = 0x10000000000ull; a[4] = guest[1] + 4094; a[5] = 0x1000000000000ull;
    id<MTLCommandQueue> q = [d newCommandQueue]; id<MTLCommandBuffer> c = [q commandBuffer]; id<MTLComputeCommandEncoder> ce = [c computeCommandEncoder];
    [ce setComputePipelineState:ps]; [ce setBuffer:map offset:0 atIndex:0]; [ce setBuffer:addr offset:0 atIndex:1]; [ce setBuffer:out offset:0 atIndex:2];
    [ce useResource:zb usage:MTLResourceUsageRead];
    for (int p = 0; p < 3; p++) [ce useResource:pool[p] usage:MTLResourceUsageRead];
    [ce dispatchThreads:MTLSizeMake(1, 1, 1) threadsPerThreadgroup:MTLSizeMake(1, 1, 1)]; [ce endEncoding]; [c commit]; [c waitUntilCompleted];
    const uint32_t *got = out.contents;
    int ok = (got[0] == 0x1004u && got[1] == 0x2005u && got[2] == 0x3006u && got[3] == 0u && got[4] == 0u && got[5] == 0u);
    printf("wide_ok=%d got=%x,%x,%x,%x,%x,%x\\n", ok, got[0], got[1], got[2], got[3], got[4], got[5]);
    return ok ? 0 : 1;
} }
'''
        for form, src in (('inline', kernel), ('rewritten', rewritten)):
            with tempfile.TemporaryDirectory() as w:
                w = Path(w)
                (w / 'k.metal').write_text(src)
                r = subprocess.run(MAC_METAL + [str(w / 'k.metal'), '-o', str(w / 'k.air')], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr[-3000:])
                subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(w / 'k.air'), '-o', str(w / 'k.metallib')], check=True)
                (w / 'r.m').write_text(wide_runner)
                subprocess.run(['clang', '-fobjc-arc', f'-I{NVN_DIR}', '-framework', 'Metal', '-framework', 'Foundation', str(w / 'r.m'), '-o', str(w / 'r')], check=True, capture_output=True)
                out = subprocess.run([str(w / 'r'), str(w / 'k.metallib')], capture_output=True, text=True)
                self.assertEqual(out.returncode, 0, form + ': ' + out.stdout + out.stderr)
                self.assertIn('wide_ok=1', out.stdout, form + ': ' + out.stdout)

    @unittest.skipUnless(shutil.which('xcrun') and sys.platform == 'darwin', 'needs Metal')
    def test_read_and_write_log_pool_bits_on_gpu(self):
        # Raw loads and atomic writes through unified gmem_map: writes to L2-split pools and a
        # 4 GiB-straddling pool log their entry bits in gmem_log, and unmapped writes log nothing.
        code = (s2r_tid(9), s2r_tid(5), LDG, STORE, ATOMG_INC, STORE)
        msl = self.translate(b''.join(inst(*waiting(i)) for i in code) + inst(*EXIT), shared=0x1000)
        ml = RW_LOAD_HELPER.search(msl)
        ma = RW_ATOM_HELPER.search(msl)
        self.assertTrue(ml and ma, msl[:4000])
        has_inv = bool(ma.group(2))
        self.assertTrue(has_inv, 'ATOMG_INC CAS loop should hoist dmsh_raw_inv_base')
        kernel = (msl[:msl.index('kernel void main0')] +
                  f'kernel void k(device {ml.group(2)}& map [[buffer(0)]], device {ma.group(4)}& log [[buffer(1)]], const device uint2* addr [[buffer(2)]], device int* out [[buffer(3)]], uint id [[thread_position_in_grid]])\n'
                  f'{{\n{HDR_LOAD_MSL}'
                  '    int lo0 = int(addr[id * 6 + 0].x), hi0 = int(addr[id * 6 + 0].y);\n'
                  f'    out[id * 6 + 0] = {ml.group(1)}(lo0, hi0, {HDR_ARGS_MSL}, map);\n'
                  '    int lo1 = int(addr[id * 6 + 1].x), hi1 = int(addr[id * 6 + 1].y);\n'
                  f'    out[id * 6 + 1] = {ml.group(1)}(lo1, hi1, {HDR_ARGS_MSL}, map);\n'
                  '    int lo2 = int(addr[id * 6 + 2].x), hi2 = int(addr[id * 6 + 2].y);\n'
                  '    uint ib0 = 0u, ib1 = 0u, ib2 = 0u, ib3 = 0u, ib4 = 0u, ib5 = 0u;\n'
                  f'    int ibIdx = dmsh_raw_inv_base(lo2, hi2, {HDR_ARGS_MSL}, map, ib0, ib1, ib2, ib3, ib4, ib5);\n'
                  f'    out[id * 6 + 2] = {ma.group(1)}(lo2, hi2, 10, 11, {HDR_ARGS_MSL}, int(ib0), int(ib1), int(ib2), int(ib3), int(ib4), int(ib5), ibIdx, map, log);\n'
                  '    int lo3 = int(addr[id * 6 + 3].x), hi3 = int(addr[id * 6 + 3].y);\n'
                  f'    out[id * 6 + 3] = {ma.group(1)}(lo3, hi3, 11, 12, {HDR_ARGS_MSL}, int(ib0), int(ib1), int(ib2), int(ib3), int(ib4), int(ib5), ibIdx, map, log);\n'
                  '    int lo4 = int(addr[id * 6 + 4].x), hi4 = int(addr[id * 6 + 4].y);\n'
                  f'    out[id * 6 + 4] = {ma.group(1)}(lo4, hi4, 12, 13, {HDR_ARGS_MSL}, 0, 0, 0, 0, 0, 0, 0, map, log);\n'
                  '    int lo5 = int(addr[id * 6 + 5].x), hi5 = int(addr[id * 6 + 5].y);\n'
                  f'    out[id * 6 + 5] = {ma.group(1)}(lo5, hi5, 0, 99, {HDR_ARGS_MSL}, 0, 0, 0, 0, 0, 0, 0, map, log);\n'
                  '}\n')
        rw_runner = MAP_DEFINES + '''
int main(int ac, char **av) { @autoreleasepool {
    id<MTLDevice> d = MTLCreateSystemDefaultDevice(); NSError *e = nil;
    id<MTLLibrary> l = [d newLibraryWithURL:[NSURL fileURLWithPath:@(av[1])] error:&e]; if (!l) { puts(e.description.UTF8String); return 2; }
    id<MTLComputePipelineState> ps = [d newComputePipelineStateWithFunction:load_fn(l, @"k", NO, &e) error:&e]; if (!ps) { puts(e.description.UTF8String); return 2; }
    id<MTLBuffer> pool[3], zb = nil, log = [d newBufferWithLength:(MAP_ENTRIES / 32) * 4 options:MTLResourceStorageModeShared];
    memset(log.contents, 0, (MAP_ENTRIES / 32) * 4);
    uint64_t guest[3] = {0x10000000ull, 0x10002000ull, 0x3fffff800ull};
    for (int p = 0; p < 3; p++) {
        pool[p] = [d newBufferWithLength:4096 options:MTLResourceStorageModeShared]; uint32_t *w = pool[p].contents; for (int i = 0; i < 1024; i++) w[i] = 10 + p;
    }
    id<MTLBuffer> map = build_gmem_map(d, pool, guest, 3, 4096, &zb);
    id<MTLBuffer> addr = [d newBufferWithLength:6 * 8 options:MTLResourceStorageModeShared], out = [d newBufferWithLength:6 * 4 options:MTLResourceStorageModeShared];
    uint64_t *a = addr.contents;
    a[0] = guest[0];
    a[1] = guest[1];
    a[2] = guest[0] + 4;       // write to pool 1 -> logs bit 1 and increments 10 -> 11
    a[3] = guest[1] + 4;       // write to pool 2 -> logs bit 2 and increments 11 -> 12
    a[4] = guest[2] + 0x804;   // write to 4 GiB-straddling pool 3 -> logs bit 3 and increments 12 -> 13
    a[5] = 0x50000000ull;      // unmapped write -> returns 0 and logs no extra bit
    id<MTLCommandQueue> q = [d newCommandQueue]; id<MTLCommandBuffer> c = [q commandBuffer]; id<MTLComputeCommandEncoder> ce = [c computeCommandEncoder];
    [ce setComputePipelineState:ps]; [ce setBuffer:map offset:0 atIndex:0]; [ce setBuffer:log offset:0 atIndex:1]; [ce setBuffer:addr offset:0 atIndex:2]; [ce setBuffer:out offset:0 atIndex:3];
    [ce useResource:zb usage:MTLResourceUsageRead];
    for (int p = 0; p < 3; p++) [ce useResource:pool[p] usage:MTLResourceUsageRead | MTLResourceUsageWrite];
    [ce dispatchThreads:MTLSizeMake(1, 1, 1) threadsPerThreadgroup:MTLSizeMake(1, 1, 1)]; [ce endEncoding]; [c commit]; [c waitUntilCompleted];
    uint32_t bits = *(uint32_t *)log.contents;
    uint32_t *p0 = pool[0].contents, *p1 = pool[1].contents, *p2 = pool[2].contents;
    int *got = out.contents;
    int ok = (got[0] == 10 && got[1] == 11 && got[2] == 10 && p0[1] == 11 && got[3] == 11 && p1[1] == 12 && got[4] == 12 && p2[0x201] == 13 && got[5] == 0 && bits == 0xeu);
    printf("ok=%d bits=0x%x p0[1]=%u p1[1]=%u p2[0x201]=%u got=%d,%d,%d,%d,%d,%d\\n", ok, bits, p0[1], p1[1], p2[0x201], got[0], got[1], got[2], got[3], got[4], got[5]);
    return ok ? 0 : 1;
} }
'''
        for form, src in (('inline', kernel), ('rewritten', raw_noinline(kernel))):
            with tempfile.TemporaryDirectory() as w:
                w = Path(w)
                (w / 'k.metal').write_text(src)
                r = subprocess.run(MAC_METAL + [str(w / 'k.metal'), '-o', str(w / 'k.air')], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr[-3000:])
                subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(w / 'k.air'), '-o', str(w / 'k.metallib')], check=True)
                (w / 'r.m').write_text(rw_runner)
                subprocess.run(['clang', '-fobjc-arc', f'-I{NVN_DIR}', '-framework', 'Metal', '-framework', 'Foundation', str(w / 'r.m'), '-o', str(w / 'r')], check=True, capture_output=True)
                out = subprocess.run([str(w / 'r'), str(w / 'k.metallib')], capture_output=True, text=True)
                self.assertEqual(out.returncode, 0, form + ': ' + out.stdout + out.stderr)
                self.assertIn('ok=1 bits=0xe', out.stdout, form + ': ' + out.stdout)


LDG128 = ((LDG[0] & ~(7 << 9)) | 6 << 9, (LDG[1] & ~(0xff << 16)) | 12 << 16)   # LDG.E.128 R12, [R5.64 + UR4]: size bits 73..75 = 6 (B128), R12..R15
def sts(rb, off): return (STORE[0], (STORE[1] & ~(0xffffffff << 32)) | rb << 32 | off << 40)   # STS.U32 [R9 * 16 + off], Rb
VEC_HELPER = re.compile(rf'(?m)^int (_\d+)\(thread const int& _\d+, thread const int& _\d+, {_HDR10}const device (_\d+)& \w+, thread spvUnsafeArray<uint, 3>& (_\d+)\)\n\{{([\s\S]*?)^\}}')


@unittest.skipUnless(os.environ.get('DMSH_TEST_XLATE'), 'set DMSH_TEST_XLATE to the offline translator')
class RawVector(Translated):
    """An LDG.128 through an address the translator ties to no storage buffer: one pool table lookup and one 128-bit load (Operation.GlobalVectorCount, GlobalToStorage
    GenerateRawVectorLoad), not four, the other words passed back in gmem_vec; on the GPU each of the four words is the pool's"""
    def msl(self):
        code = (s2r_tid(9), s2r_tid(5), LDG128, sts(12, 0), sts(13, 4), sts(14, 8), sts(15, 12))
        return self.translate(b''.join(inst(*waiting(i)) for i in code) + inst(*EXIT), shared=0x1000)

    def test_one_vector_load_for_the_four_words(self):
        msl = self.msl()
        m = VEC_HELPER.search(msl)
        self.assertTrue(m, msl[:3000])
        helper = m.group(4)
        # One uint4 load for the L2 leaf and one uint4 load for the 128-bit data (zero scalar uint* data loads)
        self.assertEqual(len(re.findall(r'uint4 _\d+ = \*\(reinterpret_cast<const device uint4\*>', helper)), 2, helper[-1500:])
        self.assertNotRegex(helper, r'reinterpret_cast<const device uint\*>')   # no word loads besides it
        main = msl[msl.index('kernel void main0'):]
        self.assertEqual(len(re.findall(m.group(1) + r'\(', main)), 1)
        scalar = HELPER.search(msl)
        self.assertFalse(scalar and re.search(scalar.group(1) + r'\(', main), 'a word of the 128-bit load went through the scalar helper')
        for k in range(3): self.assertRegex(main, re.escape(m.group(3)) + rf'\[{k}\]')

    def test_a_miss_zeroes_the_other_words(self):   # branchless zero-bank load writes all 3 vec words on hit and miss alike
        msl = self.msl()
        m = VEC_HELPER.search(msl)
        self.assertTrue(m, msl[:3000])
        helper = m.group(4)
        for k, swz in enumerate(('y', 'z', 'w')):
            self.assertRegex(helper, rf'{re.escape(m.group(3))}\[{k}\] = _\d+\.{swz};', helper[-600:])

    def test_a_64_bit_miss_zeroes_its_other_word(self):
        ldg64 = ((LDG[0] & ~(7 << 9)) | 5 << 9, (LDG[1] & ~(0xff << 16)) | 12 << 16)   # LDG.E.64 R12, [R5.64 + UR4]: size bits = 5 (B64), R12..R13
        code = (s2r_tid(9), s2r_tid(5), ldg64, sts(12, 0), sts(13, 4))
        msl = self.translate(b''.join(inst(*waiting(i)) for i in code) + inst(*EXIT), shared=0x1000)
        m = VEC_HELPER.search(msl)
        self.assertTrue(m, msl[:3000])
        helper = m.group(4)
        self.assertIn('uint2 ', helper)
        self.assertRegex(helper, rf'{re.escape(m.group(3))}\[0\] = _\d+\.y;', helper[-600:])
        self.assertNotIn(f'{m.group(3)}[1]', helper)

    @unittest.skipUnless(shutil.which('xcrun') and sys.platform == 'darwin', 'needs Metal')
    def test_reads_on_gpu(self):
        msl = self.msl()
        m = VEC_HELPER.search(msl)
        self.assertTrue(m, msl[:3000])
        # each step's word 0 when words 1..3 are the next three of its pool (value() counts words), 0 where it reads no pool; the runner's addresses keep all four in one pool
        kernel = (msl[:msl.index('kernel void main0')] +
                  f'kernel void k(const device {m.group(2)}& map [[buffer(0)]], const device uint2* addr [[buffer(1)]], device int* out [[buffer(2)]], uint id [[thread_position_in_grid]])\n'
                  f'{{\n{HDR_LOAD_MSL}    spvUnsafeArray<uint, 3> vec;\n    for (int s = 0; s < 26; s++)\n    {{\n        int lo = int(addr[id * 26 + s].x), hi = int(addr[id * 26 + s].y);\n'
                  f'        vec[0] = vec[1] = vec[2] = 0xdeadu; int w = {m.group(1)}(lo, hi, {HDR_ARGS_MSL}, map, vec);\n'   # a miss must not leave them as they were
                  '        out[id * 26 + s] = (w == 0 && vec[0] == 0u && vec[1] == 0u && vec[2] == 0u) || (vec[0] == uint(w) + 1u && vec[1] == uint(w) + 2u && vec[2] == uint(w) + 3u) ? w : int(0xdead);\n    }\n}\n')
        rewritten = raw_noinline(kernel)
        for form, src in (('inline', kernel), ('rewritten', rewritten)):
            with tempfile.TemporaryDirectory() as w:
                w = Path(w)
                (w / 'k.metal').write_text(src)
                r = subprocess.run(MAC_METAL + [str(w / 'k.metal'), '-o', str(w / 'k.air')], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr[-3000:])
                subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(w / 'k.air'), '-o', str(w / 'k.metallib')], check=True)
                (w / 'r.m').write_text(RUNNER)
                subprocess.run(['clang', '-fobjc-arc', f'-I{NVN_DIR}', '-framework', 'Metal', '-framework', 'Foundation', str(w / 'r.m'), '-o', str(w / 'r')], check=True, capture_output=True)
                out = subprocess.run([str(w / 'r'), str(w / 'k.metallib')], capture_output=True, text=True)
                self.assertIn('bad 0 of 1664', out.stdout, form + ': ' + out.stdout + out.stderr)


@unittest.skipUnless(os.environ.get('DMSH_TEST_XLATE'), 'set DMSH_TEST_XLATE to the offline translator')
class RawVectorPair(Translated):
    """Two LDG.128 in one block (lunks on PR #1813): the first's words 1..3 unused, the second's word 0 unused and its word 2 used. The first load's follower scan took the
    second's word 2 as its own (same word count, word > 0), so it read the first load's gmem_vec and the second load's memory was never read. Each LDG's words now carry
    their own group (Operation.GlobalVectorGroup): whether uncoalesced (>4 KiB apart: vector helper + scalar helper) or coalesced (<=4 KiB apart: one dmsh_raw_base +
    LoadRawOff_v4 + scalar LoadRawOff), the second load's word 2 is never read from the first load's gmem_vec."""
    def msl(self, disp=0x2000):
        a = (LDG128[0] & ~0xf, LDG128[1])   # predicate PT (64..67 = 0, stored as 7 - P): no branch around the load, so both loads are in one block
        b = (a[0], (a[1] & ~(0xff << 16) & ~(0xffffff << 40)) | 16 << 16 | disp << 40)   # LDG.E.128 R16, [R5.64 + UR4 + disp]
        code = (s2r_tid(9), s2r_tid(5), a, b, sts(12, 0), sts(18, 4))
        return self.translate(b''.join(inst(*waiting(i)) for i in code) + inst(*EXIT), shared=0x1000)

    def test_a_word_of_the_next_load_is_not_read_from_this_ones_vector(self):
        # >4 KiB apart: uncoalesced vector helper + standalone scalar helper
        msl = self.msl(0x2000)
        vec, scalar = VEC_HELPER.search(msl), HELPER.search(msl)
        self.assertTrue(vec, msl[:3000])
        main = msl[msl.index('kernel void main0'):]
        self.assertEqual(len(re.findall(vec.group(1) + r'\(', main)), 1, main[:3000])
        self.assertNotRegex(main, re.escape(vec.group(3)) + r'\[\d\]', 'a word was read from the vector call\'s gmem_vec')
        self.assertTrue(scalar and len(re.findall(scalar.group(1) + r'\(', main)) == 1, 'the second load\'s word 2 has no lookup of its own:\n' + main[:3000])

        # <=4 KiB apart: coalesced onto one dmsh_raw_base, still with separate LoadRawOff_v4 + scalar LoadRawOff and no gmem_vec read
        msl_coal = self.msl(0x40)
        main_coal = msl_coal[msl_coal.index('kernel void main0'):]
        self.assertEqual(len(re.findall(r'\bdmsh_raw_base\(', main_coal)), 1, main_coal[:3000])
        gmem_vec = re.search(r'spvUnsafeArray<uint, 3>\s+(_\d+);', main_coal)
        self.assertTrue(gmem_vec, main_coal[:3000])
        self.assertNotRegex(main_coal, re.escape(gmem_vec.group(1)) + r'\[\d\]', 'a word was read from the coalesced vector call\'s gmem_vec')
        scalar_off = _find_off_helper(msl_coal)
        self.assertTrue(scalar_off and len(re.findall(scalar_off.group(1) + r'\(', main_coal)) == 1, 'the second load\'s word 2 has no scalar LoadRawOff:\n' + main_coal[:3000])


# Unpredicated LDG.E [R5.64 + URZ + imm]: PT (bits 64..67 = 0) so loads live in one basic block, UR = URZ (63 in bits 32..37) so all share R5.64 directly.
LDG_PT = (LDG[0] & ~0xf, (LDG[1] & ~(0x3f << 32)) | 63 << 32)
LDG128_PT = (LDG128[0] & ~0xf, (LDG128[1] & ~(0x3f << 32)) | 63 << 32)
COALESCE_RUNNER = MAP_DEFINES + '''
enum { POOLS = 4, WORDS = 1024, CASES = 8, OFFS = 4 };
static const uint64_t GUEST[POOLS] = {0x10000000ull, 0x10001000ull, 0x200040000ull, 0x3fffff800ull};
static const uint32_t OFF[OFFS] = {0, 4, 16, 32};
static uint32_t value(int p, uint64_t off) { return (uint32_t)(p + 1) << 24 | (uint32_t)(off / 4); }
static int expect(uint64_t a) { for (int p = 0; p < POOLS; p++) if (a >= GUEST[p] && a < GUEST[p] + WORDS * 4) return (int)value(p, a - GUEST[p]); return 0; }
int main(int ac, char **av) { @autoreleasepool {
    id<MTLDevice> d = MTLCreateSystemDefaultDevice(); NSError *e = nil;
    id<MTLLibrary> l = [d newLibraryWithURL:[NSURL fileURLWithPath:@(av[1])] error:&e]; if (!l) { puts(e.description.UTF8String); return 2; }
    id<MTLComputePipelineState> ps = [d newComputePipelineStateWithFunction:load_fn(l, @"k", NO, &e) error:&e]; if (!ps) { puts(e.description.UTF8String); return 2; }
    id<MTLBuffer> pool[POOLS], zb = nil;
    for (int p = 0; p < POOLS; p++) {
        pool[p] = [d newBufferWithLength:WORDS * 4 options:MTLResourceStorageModeShared]; uint32_t *w = pool[p].contents; for (int i = 0; i < WORDS; i++) w[i] = value(p, i * 4);
    }
    id<MTLBuffer> map = build_gmem_map(d, pool, GUEST, POOLS, WORDS * 4, &zb);
    static const uint64_t BASES[CASES] = {
        0x10000040ull, 0x10000100ull, 0x10000ff0ull, 0x0ffffff0ull,
        0x10001ff0ull, 0x3ffffffe0ull, 0x50000000ull, 0x200040100ull
    };
    id<MTLBuffer> addr = [d newBufferWithLength:CASES * 8 options:MTLResourceStorageModeShared];
    id<MTLBuffer> out = [d newBufferWithLength:CASES * OFFS * 4 options:MTLResourceStorageModeShared];
    memcpy(addr.contents, BASES, sizeof BASES);
    id<MTLCommandQueue> q = [d newCommandQueue]; id<MTLCommandBuffer> c = [q commandBuffer]; id<MTLComputeCommandEncoder> ce = [c computeCommandEncoder];
    [ce setComputePipelineState:ps]; [ce setBuffer:map offset:0 atIndex:0]; [ce setBuffer:addr offset:0 atIndex:1]; [ce setBuffer:out offset:0 atIndex:2];
    [ce useResource:zb usage:MTLResourceUsageRead];
    for (int p = 0; p < POOLS; p++) [ce useResource:pool[p] usage:MTLResourceUsageRead];
    [ce dispatchThreads:MTLSizeMake(1, 1, 1) threadsPerThreadgroup:MTLSizeMake(1, 1, 1)]; [ce endEncoding]; [c commit]; [c waitUntilCompleted];
    const int *got = out.contents; int bad = 0;
    for (int i = 0; i < CASES; i++) for (int j = 0; j < OFFS; j++) {
        int want = expect(BASES[i] + OFF[j]);
        if (got[i * OFFS + j] != want) { bad++; printf("case %d off %u (0x%llx): got 0x%x want 0x%x\\n", i, OFF[j], BASES[i] + OFF[j], got[i * OFFS + j], want); }
    }
    printf("bad %d of %d\\n", bad, CASES * OFFS); return bad != 0;
} }
'''


@unittest.skipUnless(os.environ.get('DMSH_TEST_XLATE'), 'set DMSH_TEST_XLATE to the offline translator')
class RawCoalesced(Translated):
    """Same-base raw global loads coalesce onto one dmsh_raw_base(startLo, startHi, maxNeed) lookup + zero-call inline LoadRawOff helpers,
    remaining bit-exact across normal hits, adjacent-pool straddles, unmapped-before-pool straddles, pool-end straddles, and 4 GiB-straddling pools."""
    def msl(self):
        # Four unpredicated scalar loads at +0, +4, +16, +32 from the same base [R5.64 + UR4]
        def ldg_off(rd, off):
            return (LDG_PT[0], (LDG_PT[1] & ~(0xff << 16) & ~(0xffffff << 40)) | rd << 16 | off << 40)
        code = (s2r_tid(9), s2r_tid(5),
                ldg_off(6, 0), ldg_off(7, 4), ldg_off(8, 16), ldg_off(10, 32),
                sts(6, 0), sts(7, 4), sts(8, 8), sts(10, 12))
        return self.translate(b''.join(inst(*waiting(i)) for i in code) + inst(*EXIT), shared=0x1000)

    def test_four_same_base_loads_coalesce_to_one_base_lookup(self):
        msl = self.msl()
        self.assertIn('int dmsh_raw_base(', msl)
        main = msl[msl.index('kernel void main0'):]
        self.assertEqual(len(re.findall(r'dmsh_raw_base\(', main)), 1, main)
        # Coalesced load helper takes no gmem_map buffer and makes no dmsh_raw_find call
        off_fn = _find_off_helper(msl)
        self.assertTrue(off_fn, msl[:4000])
        self.assertNotIn('dmsh_raw_find(', off_fn.group(3))
        self.assertEqual(len(re.findall(rf'\b{off_fn.group(1)}\(', main)), 4, main)

    def test_ampere_task_mesh_stage_skips_coalescing(self):
        # Native Ampere task/mesh stages carry stage_memory (QueryAmpereStageMemory() != null) and skip
        # BuildRawCoalesceGroups to avoid Apple's G13/G14 mesh backend miscompilation of dmsh_raw_base (#3524).
        def ldg_off(rd, off):
            return (LDG_PT[0], (LDG_PT[1] & ~(0xff << 16) & ~(0xffffff << 40)) | rd << 16 | off << 40)
        code = (s2r_tid(9), s2r_tid(5),
                ldg_off(6, 0), ldg_off(7, 4), ldg_off(8, 16), ldg_off(10, 32),
                sts(6, 0), sts(7, 4), sts(8, 8), sts(10, 12))
        msl = self.translate(b''.join(inst(*waiting(i)) for i in code) + inst(*EXIT), shared=0x1000, stage_memory=[0, 0, 0, 0, 0])
        self.assertNotIn('dmsh_raw_base(', msl)
        self.assertTrue(HELPER.search(msl), msl[:3000])

    @unittest.skipUnless(shutil.which('xcrun') and sys.platform == 'darwin', 'needs Metal')
    def test_coalesced_reads_and_boundary_straddles_on_gpu(self):
        msl = self.msl()
        bm = re.search(rf'(?m)^int dmsh_raw_base\((?:thread const int& _\d+, ){{3}}{_HDR10}const device (_\d+)& \w+, thread uint& _\d+, thread uint& _\d+, thread uint& _\d+, thread uint& _\d+, thread uint& _\d+\)', msl)
        self.assertTrue(bm, msl[:4000])
        off_fn = _find_off_helper(msl)
        self.assertTrue(off_fn, msl[:4000])
        kernel = (msl[:msl.index('kernel void main0')] +
                  f'kernel void k(const device {bm.group(1)}& map [[buffer(0)]], const device uint2* bases [[buffer(1)]], device int* out [[buffer(2)]])\n'
                  f'{{\n{HDR_LOAD_MSL}    uint h0lo = 0u, h0hi = 0u, h1lo = 0u, h1hi = 0u, sp = 0u;\n'
                  '    const int offs[4] = {0, 4, 16, 32};\n'
                  '    for (int i = 0; i < 8; i++)\n    {\n'
                  '        int lo = int(bases[i].x), hi = int(bases[i].y);\n'
                  f'        (void)dmsh_raw_base(lo, hi, 36, {HDR_ARGS_MSL}, map, h0lo, h0hi, h1lo, h1hi, sp);\n'
                  '        for (int j = 0; j < 4; j++)\n'
                  f'            out[i * 4 + j] = {off_fn.group(1)}(int(h0lo), int(h0hi), int(h1lo), int(h1hi), int(sp), offs[j], h0, h1);\n'
                  '    }\n}\n')
        for form, src in (('inline', kernel), ('rewritten', raw_noinline(kernel))):
            with tempfile.TemporaryDirectory() as w:
                w = Path(w)
                (w / 'k.metal').write_text(src)
                r = subprocess.run(MAC_METAL + [str(w / 'k.metal'), '-o', str(w / 'k.air')], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr[-3000:])
                subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(w / 'k.air'), '-o', str(w / 'k.metallib')], check=True)
                (w / 'r.m').write_text(COALESCE_RUNNER)
                subprocess.run(['clang', '-fobjc-arc', f'-I{NVN_DIR}', '-framework', 'Metal', '-framework', 'Foundation', str(w / 'r.m'), '-o', str(w / 'r')], check=True, capture_output=True)
                out = subprocess.run([str(w / 'r'), str(w / 'k.metallib')], capture_output=True, text=True)
                self.assertEqual(out.returncode, 0, form + ': ' + out.stdout + out.stderr)
                self.assertIn('bad 0 of 32', out.stdout, form + ': ' + out.stdout)


class BindlessCbCoalesced(Translated):
    """Ampere bindless constant-buffer loads (InstEmitAmpere.ABindlessConstant) emit fresh SSA (lo << 4, ((hi << 4) | (lo >> 28)) & 0x1ffff)
    per instruction. GlobalToStorage canonicalizes RawBaseKey to the unshifted (handleLo, handleHi) while passing the anchor's shifted 49-bit
    address to RawCoalesceGroup, so repeated loads sharing a handle coalesce onto one dmsh_raw_base + full-width LoadRawOff helpers."""
    @staticmethod
    def s2ur(urd, sr=0x21):
        # S2UR URd, SR (0x9c3; 0x21 = SR_TID.X, 0x22 = SR_TID.Y)
        return (0x000e260000000000 | (sr << 8), 0x79c3 | (urd << 16))

    @staticmethod
    def umov_zero(urd):
        # UMOV URd, URZ (0xc82, form 6, URb = 63 = URZ -> Const(0))
        return (0x000fe20000000000, 0x0000003f00007c82 | (urd << 16))

    @staticmethod
    def mov_from_ur(rd, urb):
        # MOV Rd, URb (0xc02, form 6)
        return (0x000fe20000000000, 0x7c02 | (rd << 16) | (urb << 32))

    @staticmethod
    def lea_shl4(rd, ra, rb=255, rc=255, high=False):
        # LEA[.HI] Rd, Ra, Rb, [Rc,] 0x4 (0x211, form 1; pdest = PT)
        hi = 0x000fe200000e0000 | ((1 if high else 0) << 16) | (4 << 11) | (rc & 0xff)
        lo = 0x7211 | (rd << 16) | (ra << 24) | ((rb & 0xff) << 32)
        return (hi, lo)

    @staticmethod
    def ldc_bindless(rd, ura, rb=255, off=0, size=4, pred=7):
        # LDC Rd, cx[URa][Rb + off] (0x582, bit 91 = bindless; rb=255 = RZ, size 4 = 32-bit, size 5 = 64-bit)
        hi = 0x000e260000000000 | (1 << 27) | (size << 9) | (rb & 0xff)
        lo = 0x0582 | (pred << 12) | (rd << 16) | (ura << 24) | ((off & 0xffff) << 38)
        return (hi, lo)

    def test_shared_handle_const_offsets_coalesce_to_one_base(self):
        # Four bindless-CB loads at +0, +4, +8, +16 sharing (UR4, UR5) coalesce to 1 dmsh_raw_base + 4 LoadRawOff.
        code = (
            self.s2ur(4, 0x21), self.s2ur(5, 0x22),
            self.ldc_bindless(6, 4, rb=255, off=0),
            self.ldc_bindless(7, 4, rb=255, off=4),
            self.ldc_bindless(8, 4, rb=255, off=8),
            self.ldc_bindless(10, 4, rb=255, off=16),
            sts(6, 0), sts(7, 4), sts(8, 8), sts(10, 12),
        )
        msl = self.translate(b''.join(inst(*waiting(i)) for i in code) + inst(*EXIT), shared=0x1000)
        self.assertIn('int dmsh_raw_base(', msl)
        main = msl[msl.index('kernel void main0'):]
        self.assertEqual(len(re.findall(r'\bdmsh_raw_base\(', main)), 1, main)
        off_fn = _find_off_helper(msl)
        self.assertTrue(off_fn, msl[:4000])
        self.assertEqual(len(re.findall(rf'\b{off_fn.group(1)}\(', main)), 4, main)
        # No uncoalesced scalar raw load helper remains.
        self.assertIsNone(HELPER.search(msl))

    def test_size_two_bindless_dynamic_pair_does_not_coalesce(self):
        # A standalone dynamic-index LDC.64 (2 loads: word and word+4) stays uncoalesced because dmsh_raw_base + 2 LoadRawOff
        # is larger than 2 scalar lookups; minimum group size for bindless-CB handles is 3.
        code = (
            self.s2ur(4, 0x21), self.s2ur(5, 0x22),
            s2r_tid(9),
            self.ldc_bindless(6, 4, rb=9, off=0, size=5),
            sts(6, 0), sts(7, 4),
        )
        msl = self.translate(b''.join(inst(*waiting(i)) for i in code) + inst(*EXIT), shared=0x1000)
        self.assertNotIn('dmsh_raw_base(', msl)

    def test_size_three_bindless_group_coalesces(self):
        # Three bindless-CB loads sharing (UR4, UR5) meet the >= 3 threshold and coalesce to 1 dmsh_raw_base + 3 LoadRawOff.
        code = (
            self.s2ur(4, 0x21), self.s2ur(5, 0x22),
            self.ldc_bindless(6, 4, rb=255, off=0),
            self.ldc_bindless(7, 4, rb=255, off=4),
            self.ldc_bindless(8, 4, rb=255, off=8),
            sts(6, 0), sts(7, 4), sts(8, 8),
        )
        msl = self.translate(b''.join(inst(*waiting(i)) for i in code) + inst(*EXIT), shared=0x1000)
        self.assertIn('int dmsh_raw_base(', msl)
        main = msl[msl.index('kernel void main0'):]
        self.assertEqual(len(re.findall(r'\bdmsh_raw_base\(', main)), 1, main)
        off_fn = _find_off_helper(msl)
        self.assertTrue(off_fn, msl[:4000])
        self.assertEqual(len(re.findall(rf'\b{off_fn.group(1)}\(', main)), 3, main)

    def test_folded_zero_handle_hi_coalesces(self):
        # When UR5 is Const(0) (UMOV UR5, URZ), baseHi folds to (UR4 >> 28) & 0x1ffff without BitwiseOr; still coalesces.
        code = (
            self.s2ur(4, 0x21), self.umov_zero(5),
            self.ldc_bindless(6, 4, rb=255, off=0),
            self.ldc_bindless(7, 4, rb=255, off=4),
            self.ldc_bindless(8, 4, rb=255, off=16),
            sts(6, 0), sts(7, 4), sts(8, 8),
        )
        msl = self.translate(b''.join(inst(*waiting(i)) for i in code) + inst(*EXIT), shared=0x1000)
        self.assertIn('int dmsh_raw_base(', msl)
        main = msl[msl.index('kernel void main0'):]
        self.assertEqual(len(re.findall(r'\bdmsh_raw_base\(', main)), 1, main)
        off_fn = _find_off_helper(msl)
        self.assertTrue(off_fn, msl[:4000])
        self.assertEqual(len(re.findall(rf'\b{off_fn.group(1)}\(', main)), 3, main)

    def test_dynamic_aligned_and_unaligned_bindless_loads_coalesce(self):
        # Dynamic-index LDC / LDC.64 (ALdcBindless emits ((Rb + off) & -4) + 4*k): both aligned (tid << 4, eliding
        # redundant & -4) and unaligned (tid, keeping DynMask = -4) coalesce onto one dmsh_raw_base + LoadRawOff.
        # Unaligned dynamic index Rb = R12 (tid.x) with +0 (zero-off Pattern 3), +4 (LDC.64 -> +4, +8), +16
        code_unaligned = (
            self.s2ur(4, 0x21), self.s2ur(5, 0x22),
            s2r_tid(12),
            self.ldc_bindless(6, 4, rb=12, off=0, size=4),
            self.ldc_bindless(8, 4, rb=12, off=4, size=5),
            self.ldc_bindless(10, 4, rb=12, off=16, size=4),
            sts(6, 0), sts(8, 4), sts(9, 8), sts(10, 12),
        )
        msl = self.translate(b''.join(inst(*waiting(i)) for i in code_unaligned) + inst(*EXIT), shared=0x1000)
        self.assertIn('int dmsh_raw_base(', msl)
        main = msl[msl.index('kernel void main0'):]
        self.assertEqual(len(re.findall(r'\bdmsh_raw_base\(', main)), 1, main)
        self.assertIn('& (-4)', main)   # unaligned Rb keeps the 4-byte alignment mask once before dmsh_raw_base
        self.assertIsNone(HELPER.search(msl))

        # Aligned dynamic index Rb = R12 << 4 (via LEA R12, R12, RZ, 4): KnownAlign >= 4 elides the redundant & -4
        code_aligned = (
            self.s2ur(4, 0x21), self.s2ur(5, 0x22),
            s2r_tid(12),
            self.lea_shl4(12, 12, rb=255, rc=255, high=False),
            self.ldc_bindless(6, 4, rb=12, off=8, size=5),
            self.ldc_bindless(8, 4, rb=12, off=16, size=5),
            sts(6, 0), sts(7, 4), sts(8, 8), sts(9, 12),
        )
        msl_a = self.translate(b''.join(inst(*waiting(i)) for i in code_aligned) + inst(*EXIT), shared=0x1000)
        self.assertIn('int dmsh_raw_base(', msl_a)
        main_a = msl_a[msl_a.index('kernel void main0'):]
        self.assertEqual(len(re.findall(r'\bdmsh_raw_base\(', main_a)), 1, main_a)
        self.assertNotIn('& (-4)', main_a)   # redundant mask elided when Rb is already 16-byte aligned
        self.assertIsNone(HELPER.search(msl_a))

    def test_sibling_guarded_blocks_hoist_to_lca(self):
        # Four predicated bindless-CB loads across 4 sibling blocks sharing a dominating handle (UR4, UR5)
        # hoist one dmsh_raw_base to their lowest common dominator block (reconstructing the 49-bit base once),
        # eliminating all uncoalesced helpers.
        isetp_p0 = (0x000fe20003f06070, 0x000000200200780c)   # ISETP.GE P0, R2, 0x20
        code = (
            self.s2ur(4, 0x21), self.s2ur(5, 0x22),
            s2r_tid(2), isetp_p0,
            self.ldc_bindless(6, 4, rb=255, off=0, pred=0),
            self.ldc_bindless(7, 4, rb=255, off=4, pred=0),
            self.ldc_bindless(8, 4, rb=255, off=8, pred=8),
            self.ldc_bindless(10, 4, rb=255, off=12, pred=8),
            sts(6, 0), sts(7, 4), sts(8, 8), sts(10, 12),
        )
        msl = self.translate(b''.join(inst(*waiting(i)) for i in code) + inst(*EXIT), shared=0x1000)
        self.assertIn('int dmsh_raw_base(', msl)
        main = msl[msl.index('kernel void main0'):]
        self.assertEqual(len(re.findall(r'\bdmsh_raw_base\(', main)), 1, main)
        # Hoisted dmsh_raw_base precedes the first guarded branch
        self.assertLess(main.index('dmsh_raw_base('), main.index('if ('), main)
        self.assertIsNone(HELPER.search(msl))
        # Generated Metal must compile cleanly (proves SSA dominance of all hoisted operands)
        if shutil.which('xcrun') and sys.platform == 'darwin':
            with tempfile.TemporaryDirectory() as w:
                w = Path(w)
                (w / 'k.metal').write_text(raw_cache_by_value(raw_noinline(msl)))
                r = subprocess.run(MAC_METAL + [str(w / 'k.metal'), '-o', str(w / 'k.air')], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr[-3000:])

    def test_two_sibling_blocks_do_not_speculatively_hoist(self):
        # Two sibling guarded loads (only 2 distinct blocks, < 3 threshold) stay unhoisted.
        isetp_p0 = (0x000fe20003f06070, 0x000000200200780c)   # ISETP.GE P0, R2, 0x20
        code = (
            self.s2ur(4, 0x21), self.s2ur(5, 0x22),
            s2r_tid(2), isetp_p0,
            self.ldc_bindless(6, 4, rb=255, off=0, pred=0),
            self.ldc_bindless(8, 4, rb=255, off=8, pred=8),
            sts(6, 0), sts(8, 8),
        )
        msl = self.translate(b''.join(inst(*waiting(i)) for i in code) + inst(*EXIT), shared=0x1000)
        self.assertNotIn('dmsh_raw_base(', msl)

    def test_unmasked_64bit_shift_does_not_alias_bindless_handle(self):
        # Two bindless-CB loads (49-bit & 0x1ffff) plus an unmasked 64-bit shift-by-4 LDG sharing (UR4, UR5) must not coalesce together:
        # TryMatchBindlessHandleBase requires & 0x1ffff so upper bits of an unmasked 64-bit pointer are never dropped (or bindless size bits kept).
        ldg_r10 = (LDG_PT[0], (LDG_PT[1] & ~(0xff << 16) & ~(0xff << 24) & ~(0xffffff << 40)) | (12 << 16) | (10 << 24))
        code = (
            self.s2ur(4, 0x21), self.s2ur(5, 0x22),
            self.mov_from_ur(4, 4), self.mov_from_ur(5, 5),
            self.lea_shl4(10, 4, rb=255, rc=255, high=False),
            self.lea_shl4(11, 4, rb=255, rc=5, high=True),
            self.ldc_bindless(6, 4, rb=255, off=0),
            self.ldc_bindless(7, 4, rb=255, off=4),
            ldg_r10,
            sts(6, 0), sts(7, 4), sts(12, 8),
        )
        msl = self.translate(b''.join(inst(*waiting(i)) for i in code) + inst(*EXIT), shared=0x1000)
        self.assertNotIn('dmsh_raw_base(', msl)

    def test_rw_shader_preserves_atomic_write_logging(self):
        # Mixing coalesced bindless-CB loads with an untraced raw atomic write keeps dmsh_raw_base and gmem_log atomic write helper.
        code = (
            self.s2ur(4, 0x21), self.s2ur(5, 0x22),
            s2r_tid(9), s2r_tid(5),
            self.ldc_bindless(6, 4, rb=255, off=0),
            self.ldc_bindless(7, 4, rb=255, off=4),
            self.ldc_bindless(8, 4, rb=255, off=8),
            ATOMG_INC,
            sts(6, 0), sts(7, 4), sts(8, 8),
        )
        msl = self.translate(b''.join(inst(*waiting(i)) for i in code) + inst(*EXIT), shared=0x1000)
        bm = re.search(rf'(?m)^int dmsh_raw_base\((?:thread const int& _\d+, ){{3}}{_HDR10}device (_\d+)& \w+, thread uint&', msl)
        self.assertTrue(bm, msl[:4000])
        self.assertTrue(RW_ATOM_HELPER.search(msl), msl[:4000])

    def test_mesh_stage_guard_skips_bindless_coalescing(self):
        # Native Ampere task/mesh stages (stage_memory != null) skip raw load coalescing (#3524).
        code = (
            self.s2ur(4, 0x21), self.s2ur(5, 0x22),
            self.ldc_bindless(6, 4, rb=255, off=0),
            self.ldc_bindless(7, 4, rb=255, off=4),
            self.ldc_bindless(8, 4, rb=255, off=8),
            sts(6, 0), sts(7, 4), sts(8, 8),
        )
        msl = self.translate(b''.join(inst(*waiting(i)) for i in code) + inst(*EXIT), shared=0x1000, stage_memory=[0, 0, 0, 0, 0])
        self.assertNotIn('dmsh_raw_base(', msl)


class RawCacheByValue(unittest.TestCase):
    """raw_cache_by_value copies 10/12-word 2-entry raw cache refs to locals on helper entry and writes them back before every return/exit (#3524)."""
    def test_rewrites_load_atomic_vector_void_and_skips_base_and_single_entry(self):
        c10 = ', '.join(f'thread uint& _{20 + 2 * i}' for i in range(10))
        c12 = ', '.join(f'thread uint& _{20 + 2 * i}' for i in range(12))
        c5 = ', '.join(f'thread uint& _{20 + 2 * i}' for i in range(5))
        src = (
            'static inline __attribute__((always_inline))\n'
            'int dmsh_raw_find(thread const int& _1, thread const int& _2, const device _15& cp_s0)\n{\n    return 0;\n}\n'
            f'static inline __attribute__((always_inline))\nint _10(thread const int& _1, thread const int& _2, const device _15& cp_s0, {c10})\n{{\n'
            '    int _3 = dmsh_raw_find(_1, _2, cp_s0);\n    if (_3 != 0)\n    {\n        return 1;\n    }\n    return 0;\n}\n'
            f'static inline __attribute__((always_inline))\nint _11(thread const int& _1, thread const int& _2, const device _15& cp_s0, {c10}, thread spvUnsafeArray<uint, 3>& _90)\n{{\n'
            '    int _3 = dmsh_raw_find(_1, _2, cp_s0);\n    _90[0] = 0u;\n    return _3;\n}\n'
            f'static inline __attribute__((always_inline))\nvoid _12(thread const int& _1, thread const int& _2, thread const int& _3, device _15& cp_s0, device _15& cp_s1, {c12})\n{{\n'
            '    int _4 = dmsh_raw_find(_1, _2, cp_s0);\n    if (_4 == 0)\n    {\n        return;\n    }\n    cp_s1._m0[0] = uint(_3);\n}\n'
            f'static inline __attribute__((always_inline))\nint _13(thread const int& _1, thread const int& _2, const device _15& cp_s0, {c5})\n{{\n'
            '    int _3 = dmsh_raw_find(_1, _2, cp_s0);\n    return _3;\n}\n'
            f'static inline __attribute__((always_inline))\nint dmsh_raw_base(thread const int& _1, thread const int& _2, thread const int& _3, const device _15& cp_s0, {c10}, thread uint& _70, thread uint& _71)\n{{\n'
            '    int _4 = dmsh_raw_find(_1, _2, cp_s0);\n    return _4;\n}\n'
        )
        out = raw_cache_by_value(src)
        self.assertEqual(raw_cache_by_value(out), out)   # idempotent
        # 10-word scalar load: params renamed, locals initialized, writeback before both returns
        b10 = out[out.index('int _10('):out.index('int _11(')]
        self.assertIn('thread uint& p_20', b10)
        self.assertIn('    uint _20 = p_20;\n', b10)
        self.assertEqual(b10.count('p_20 = _20;'), 2)
        # 10-word vector load: spvUnsafeArray ref untouched
        b11 = out[out.index('int _11('):out.index('void _12(')]
        self.assertIn('thread uint& p_38, thread spvUnsafeArray<uint, 3>& _90)', b11)
        self.assertEqual(b11.count('p_20 = _20;'), 1)
        # 12-word void store with 2 device buffers: writeback on both early return and fall-through exit
        b12_start = out.index('void _12(')
        b12 = out[b12_start:out.index('\n}\n', b12_start) + 2]
        self.assertIn('thread uint& p_42)', b12)
        self.assertEqual(b12.count('p_42 = _42;'), 2)
        self.assertTrue(b12.endswith('p_42 = _42;\n}'))
        # 5-word 1-entry helper and dmsh_raw_base stay untouched
        self.assertIn('int _13(thread const int& _1, thread const int& _2, const device _15& cp_s0, thread uint& _20', out)
        self.assertIn('int dmsh_raw_base(thread const int& _1, thread const int& _2, thread const int& _3, const device _15& cp_s0, thread uint& _20', out)


STG_BASE = (0x000fe2200c101900, 0x0000000c08ff7986)   # STG.E [R8.64], R12 (size bits 73..75 = 4 -> B32; Ra=R8, Rb=R12)
STG64 = ((STG_BASE[0] & ~(7 << 9)) | (5 << 9), STG_BASE[1])    # STG.E.64 [R8.64], R12 (R12..R13)
STG128 = ((STG_BASE[0] & ~(7 << 9)) | (6 << 9), STG_BASE[1])   # STG.E.128 [R8.64], R12 (R12..R15)
VEC_STORE64_HELPER = re.compile(rf'(?m)^void (_\d+)\((?:thread const int& _\d+, ){{4}}{_HDR10}device (_\d+)& \w+, device (_\d+)& \w+\)\n\{{\n')
VEC_STORE128_HELPER = re.compile(rf'(?m)^void (_\d+)\((?:thread const int& _\d+, ){{6}}{_HDR10}device (_\d+)& \w+, device (_\d+)& \w+\)\n\{{\n')


@unittest.skipUnless(os.environ.get('DMSH_TEST_XLATE'), 'set DMSH_TEST_XLATE to the offline translator')
class RawVectorStore(Translated):
    """STG.64 / STG.128 through an untraced raw address resolves unified gmem_map and logs gmem_log ONCE,
    then writes all 2 or 4 words using the single translated host pointer."""
    def msl_for(self, stg_op):
        code = (s2r_tid(8), s2r_tid(12), s2r_tid(13), s2r_tid(14), s2r_tid(15), stg_op)
        return self.translate(b''.join(inst(*waiting(i)) for i in code) + inst(*EXIT), shared=0x1000)

    def test_stg128_uses_one_lookup_and_writes_four_words(self):
        msl = self.msl_for(STG128)
        m = VEC_STORE128_HELPER.search(msl)
        self.assertTrue(m, msl[:4000])
        helper = msl[m.end():msl.index('\n}\n', m.end())]
        self.assertEqual(helper.count('dmsh_raw_find('), 1, helper)
        self.assertEqual(len(re.findall(r'\*\(reinterpret_cast<device uint\*>', helper)), 4, helper)
        self.assertEqual(helper.count('atomic_fetch_or_explicit('), 1, helper)
        main = msl[msl.index('kernel void main0'):]
        self.assertEqual(len(re.findall(rf'\b{m.group(1)}\(', main)), 1, main)

    def test_stg64_uses_one_lookup_and_writes_two_words(self):
        msl = self.msl_for(STG64)
        m = VEC_STORE64_HELPER.search(msl)
        self.assertTrue(m, msl[:4000])
        helper = msl[m.end():msl.index('\n}\n', m.end())]
        self.assertEqual(helper.count('dmsh_raw_find('), 1, helper)
        self.assertEqual(len(re.findall(r'\*\(reinterpret_cast<device uint\*>', helper)), 2, helper)
        self.assertEqual(helper.count('atomic_fetch_or_explicit('), 1, helper)
        main = msl[msl.index('kernel void main0'):]
        self.assertEqual(len(re.findall(rf'\b{m.group(1)}\(', main)), 1, main)

    @unittest.skipUnless(shutil.which('xcrun') and sys.platform == 'darwin', 'needs Metal')
    def test_stg128_and_stg64_write_all_words_and_log_bits_on_gpu(self):
        msl128 = self.msl_for(STG128)
        m128 = VEC_STORE128_HELPER.search(msl128)
        self.assertTrue(m128, msl128[:4000])
        kernel = (msl128[:msl128.index('kernel void main0')] +
                  f'kernel void k(device {m128.group(2)}& map [[buffer(0)]], device {m128.group(3)}& log [[buffer(1)]], const device uint2* addr [[buffer(2)]])\n'
                  f'{{\n{HDR_LOAD_MSL}'
                  f'    {m128.group(1)}(int(addr[0].x), int(addr[0].y), 0x11111111, 0x22222222, 0x33333333, 0x44444444, {HDR_ARGS_MSL}, map, log);\n'
                  f'    {m128.group(1)}(int(addr[1].x), int(addr[1].y), 0x55555555, 0x66666666, 0x77777777, 0x08888888, {HDR_ARGS_MSL}, map, log);\n'
                  f'    {m128.group(1)}(int(addr[2].x), int(addr[2].y), 0x09999999, 0x0aaaaaaa, 0x0bbbbbbb, 0x0ccccccc, {HDR_ARGS_MSL}, map, log);\n'
                  '}\n')
        runner = MAP_DEFINES + '''
int main(int ac, char **av) { @autoreleasepool {
    id<MTLDevice> d = MTLCreateSystemDefaultDevice(); NSError *e = nil;
    id<MTLLibrary> l = [d newLibraryWithURL:[NSURL fileURLWithPath:@(av[1])] error:&e]; if (!l) { puts(e.description.UTF8String); return 2; }
    id<MTLComputePipelineState> ps = [d newComputePipelineStateWithFunction:load_fn(l, @"k", NO, &e) error:&e]; if (!ps) { puts(e.description.UTF8String); return 2; }
    id<MTLBuffer> pool[2], zb = nil, log = [d newBufferWithLength:(MAP_ENTRIES / 32) * 4 options:MTLResourceStorageModeShared];
    memset(log.contents, 0, (MAP_ENTRIES / 32) * 4);
    uint64_t guest[2] = {0x10000000ull, 0x3fffff800ull};
    for (int p = 0; p < 2; p++) {
        pool[p] = [d newBufferWithLength:4096 options:MTLResourceStorageModeShared];
        memset(pool[p].contents, 0, 4096);
    }
    id<MTLBuffer> map = build_gmem_map(d, pool, guest, 2, 4096, &zb);
    id<MTLBuffer> addr = [d newBufferWithLength:3 * 8 options:MTLResourceStorageModeShared];
    uint64_t *a = addr.contents;
    a[0] = guest[0] + 0x10;    // 16-byte aligned in pool 1
    a[1] = guest[1] + 0x810;   // 16-byte aligned past 4 GiB in pool 2
    a[2] = 0x50000000ull;      // unmapped: must drop without logging
    id<MTLCommandQueue> q = [d newCommandQueue]; id<MTLCommandBuffer> c = [q commandBuffer]; id<MTLComputeCommandEncoder> ce = [c computeCommandEncoder];
    [ce setComputePipelineState:ps]; [ce setBuffer:map offset:0 atIndex:0]; [ce setBuffer:log offset:0 atIndex:1]; [ce setBuffer:addr offset:0 atIndex:2];
    [ce useResource:zb usage:MTLResourceUsageRead];
    for (int p = 0; p < 2; p++) [ce useResource:pool[p] usage:MTLResourceUsageRead | MTLResourceUsageWrite];
    [ce dispatchThreads:MTLSizeMake(1, 1, 1) threadsPerThreadgroup:MTLSizeMake(1, 1, 1)]; [ce endEncoding]; [c commit]; [c waitUntilCompleted];
    uint32_t bits = *(uint32_t *)log.contents;
    uint32_t *p0 = pool[0].contents, *p1 = pool[1].contents;
    int ok = (p0[4] == 0x11111111u && p0[5] == 0x22222222u && p0[6] == 0x33333333u && p0[7] == 0x44444444u &&
              p1[0x204] == 0x55555555u && p1[0x205] == 0x66666666u && p1[0x206] == 0x77777777u && p1[0x207] == 0x08888888u &&
              bits == 0x6u);
    printf("ok=%d bits=0x%x p0=%x,%x,%x,%x p1=%x,%x,%x,%x\\n", ok, bits, p0[4], p0[5], p0[6], p0[7], p1[0x204], p1[0x205], p1[0x206], p1[0x207]);
    return ok ? 0 : 1;
} }
'''
        for form, src in (('inline', kernel), ('rewritten', raw_noinline(kernel))):
            with tempfile.TemporaryDirectory() as w:
                w = Path(w)
                (w / 'k.metal').write_text(src)
                r = subprocess.run(MAC_METAL + [str(w / 'k.metal'), '-o', str(w / 'k.air')], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr[-3000:])
                subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(w / 'k.air'), '-o', str(w / 'k.metallib')], check=True)
                (w / 'r.m').write_text(runner)
                subprocess.run(['clang', '-fobjc-arc', f'-I{NVN_DIR}', '-framework', 'Metal', '-framework', 'Foundation', str(w / 'r.m'), '-o', str(w / 'r')], check=True, capture_output=True)
                out = subprocess.run([str(w / 'r'), str(w / 'k.metallib')], capture_output=True, text=True)
                self.assertEqual(out.returncode, 0, form + ': ' + out.stdout + out.stderr)
                self.assertIn('ok=1 bits=0x6', out.stdout, form + ': ' + out.stdout)


if __name__ == '__main__':
    unittest.main()
