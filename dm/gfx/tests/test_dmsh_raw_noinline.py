#!/usr/bin/env python3
"""One copy of a raw global memory lookup's search (dmsh_rewrite.py raw_noinline): the translator's dmsh_raw_find (GlobalToStorage GetRawFindFunction), as spirv-cross writes it, is
marked noinline outside mesh stages; final mesh code keeps it inline, including composed code whose inputs were already rewritten. The access helpers that check the last entry and
call it stay inline, and so does a function of the same shape without the name. The pass is idempotent, and with xcrun the rewritten shader compiles. test_dmsh_raw_last.py runs the
translator's own lookups on the GPU in both forms. Constant-value subgroup shuffles and broadcasts are folded to their literal so Apple's M1/M2 mesh compiler never sees small-immediate simd_shuffle operands."""
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1] / 'tools'
sys.path.insert(0, str(TOOLS))
from dmsh_rewrite import const_subgroup_shuffle, raw_noinline   # noqa: E402
import dmsh_abi as abi   # noqa: E402

HEAD = '''#include <metal_stdlib>
#include <simd/simd.h>

using namespace metal;

struct _29
{
    uint _m0[1];
};
'''
INLINE, NOINLINE = 'static inline __attribute__((always_inline))', 'static __attribute__((noinline))'
# The search, shortened: the chunk's hint, else one step of the binary search
FIND = f'''
{INLINE}
int dmsh_raw_find(thread const int& _lo, thread const int& _hi, const device _29& cp_s2)
{{
    uint _h = cp_s2._m0[((uint(_lo) >> uint(21)) & 8191u) * 8u + 6u];
    if ((_h >> 13u) == (uint(_lo) >> uint(21)))
    {{
        return int(_h & 8191u);
    }}
    return (cp_s2._m0[4096 * 8] <= uint(_lo)) ? 4096 : 0;
}}
'''
# An access helper: the last entry's range, else the search; then the access through the entry's delta
def helper(name, find):
    return f'''
{INLINE}
int {name}(thread const int& _lo, thread const int& _hi, const device _29& cp_s2, thread uint& _last)
{{
    int _e = int(_last);
    if (cp_s2._m0[_e * 8] > uint(_lo))
    {{
        _e = {find}(_lo, _hi, cp_s2);
        _last = uint(_e);
    }}
    int _hl = _lo + int(cp_s2._m0[_e * 8 + 4]);
    int _hh = _hi + int(cp_s2._m0[_e * 8 + 5]) + int(uint(_hl) < uint(_lo));
    return int(*(reinterpret_cast<const device uint*>(as_type<ulong>(uint2(uint(_hl), uint(_hh))))));
}}
'''
OTHER = FIND.replace('dmsh_raw_find', '_70')   # the same search under a name the translator did not give
MAIN = '''
kernel void main0(const device _29& cp_s2 [[buffer(0)]], device uint* out [[buffer(1)]], uint gid [[thread_position_in_grid]])
{
    uint _last = 0u;
    int a = int(gid) * 4, b = 0, c = a + 16;
    out[gid] = uint(_63(a, b, cp_s2, _last) + _63(c, b, cp_s2, _last) + _64(a, b, cp_s2, _last) + _71(c, b, cp_s2, _last));
}
'''
SRC = HEAD + FIND + OTHER + helper('_63', 'dmsh_raw_find') + helper('_64', 'dmsh_raw_find') + helper('_71', '_70') + MAIN

SHUFFLE_DECL = '''
template<typename T>
inline T spvSubgroupShuffle(T value, ushort lane)
{
    return simd_shuffle(value, lane);
}
'''


def attribute(src, name):
    return re.search(r'\n([^\n]*)\nint %s\(' % name, src).group(1)


class RawNoinline(unittest.TestCase):
    def test_all_stages_keep_radix_find_inline(self):
        noinl_src = SRC.replace(f'{INLINE}\nint dmsh_raw_find(', f'{NOINLINE}\nint dmsh_raw_find(')
        for stage in ('', 'ms', 'ts', 'vs', 'ps', 'cs', 'rt'):
            for source in (SRC, noinl_src):
                with self.subTest(stage=stage, from_noinline=source != SRC):
                    out = raw_noinline(source, stage=stage)
                    self.assertEqual(out, SRC)
                    self.assertEqual(attribute(out, 'dmsh_raw_find'), INLINE)
                    self.assertEqual(raw_noinline(out, stage=stage), out)

    def test_unchanged(self):
        plain = HEAD + OTHER + helper('_71', '_70') + MAIN
        self.assertEqual(raw_noinline(plain), plain)
        self.assertEqual(raw_noinline(SRC), SRC)

    def test_const_subgroup_shuffle_folds_literals_only(self):
        src = (
            HEAD + SHUFFLE_DECL +
            'kernel void main0(device uint* out [[buffer(0)]], uint gid [[thread_position_in_grid]])\n{\n'
            '    float a = spvSubgroupShuffle(2.8025969286496341418474591665798e-45, 0u);\n'
            '    float b = spvSubgroupShuffle(0.0, uint(gid));\n'
            '    int c = spvSubgroupShuffleXor(-1, uint(gid) ^ 1u);\n'
            '    uint d = spvSubgroupShuffleUp(7u, 1u);\n'
            '    bool e = spvSubgroupShuffleDown(true, ushort(gid));\n'
            '    float f = spvSubgroupBroadcast(1.5f, 0u);\n'
            '    int g = spvSubgroupBroadcastFirst((-2));\n'
            '    float dyn = spvSubgroupShuffle(as_type<float>(gid), uint(gid));\n'
            '    int side = spvSubgroupShuffle(2, ++gid);\n'
            '    int call = spvSubgroupShuffle(2, foo(gid));\n'
            '    out[gid] = uint(as_type<int>(a) + as_type<int>(b) + c + int(d) + int(e) + int(f) + g + as_type<int>(dyn) + side + call);\n'
            '}\n'
        )
        out = const_subgroup_shuffle(src)
        self.assertIn(SHUFFLE_DECL, out)   # template definition is untouched
        self.assertIn('float a = 2.8025969286496341418474591665798e-45;', out)
        self.assertIn('float b = 0.0;', out)
        self.assertIn('int c = (-1);', out)
        self.assertIn('uint d = 7u;', out)
        self.assertIn('bool e = true;', out)
        self.assertIn('float f = 1.5f;', out)
        self.assertIn('int g = (-2);', out)
        self.assertIn('float dyn = spvSubgroupShuffle(as_type<float>(gid), uint(gid));', out)
        self.assertIn('int side = spvSubgroupShuffle(2, ++gid);', out)
        self.assertIn('int call = spvSubgroupShuffle(2, foo(gid));', out)
        self.assertEqual(const_subgroup_shuffle(out), out)   # idempotent
        self.assertIs(const_subgroup_shuffle(SRC), SRC)      # unchanged fast path

    @unittest.skipUnless(shutil.which('xcrun'), 'no xcrun')
    def test_const_subgroup_shuffle_compiles(self):
        src = (
            HEAD + SHUFFLE_DECL +
            'kernel void main0(device uint* out [[buffer(0)]], uint gid [[thread_position_in_grid]])\n{\n'
            '    float a = spvSubgroupShuffle(2.8025969286496341418474591665798e-45, 0u);\n'
            '    float b = spvSubgroupShuffle(as_type<float>(gid), ushort(gid));\n'
            '    int c = -spvSubgroupShuffle(-1, 0u);\n'
            '    out[gid] = uint(as_type<int>(a) + as_type<int>(b) + c);\n'
            '}\n'
        )
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'shfl.metal'; p.write_text(const_subgroup_shuffle(src))
            r = subprocess.run(['xcrun', '-sdk', 'macosx', 'metal', '-c', str(p), '-o', str(Path(d) / 'shfl.air')], capture_output=True, text=True)
            if 'unable to find utility' in r.stderr or 'missing Metal Toolchain' in r.stderr: self.skipTest('no Metal toolchain')
            self.assertEqual(r.returncode, 0, r.stderr)

    @unittest.skipUnless(shutil.which('xcrun'), 'no xcrun')
    def test_compiles(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'raw.metal'; p.write_text(raw_noinline(SRC))
            r = subprocess.run(['xcrun', '-sdk', 'macosx', 'metal', '-c', str(p), '-o', str(Path(d) / 'raw.air')], capture_output=True, text=True)
            if 'unable to find utility' in r.stderr: self.skipTest('no Metal toolchain')
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_radix_find_rewrites_to_compact_ulong2_bounds(self):
        radix_find = f'''
{INLINE}
int dmsh_raw_find(thread const int& _10, thread const int& _11, const device _29& cp_s2)
{{
    if (uint(_11) < 65536u)
    {{
        int _20 = int(cp_s2._m0[{abi.GMEM_RADIX_WORD}u + (uint(_11) >> uint(7))]);
        if (_20 > 0)
        {{
            _20 = int(cp_s2._m0[uint(_20) + (((uint(_11) << 2u) | (uint(_10) >> uint(30))) & 511u)]);
            if (_20 > 0)
            {{
                _20 = int(cp_s2._m0[uint(_20) + ((uint(_10) >> uint(21)) & 511u)]);
                if (_20 > 0)
                {{
                    _20 = int(cp_s2._m0[uint(_20) + ((uint(_10) >> uint(12)) & 511u)]);
                }}
            }}
        }}
        int _21 = _20 & {abi.GMEM_MAP_ENTRIES - 1};
        if (_21 != 0)
        {{
            int _22 = _21 * {abi.GMEM_MAP_ENTRY // 4};
            uint _23 = cp_s2._m0[_22];
            uint _24 = cp_s2._m0[_22 + 1];
            uint _25 = cp_s2._m0[_22 + 2];
            uint _26 = cp_s2._m0[_22 + 3];
            bool _27 = (uint(_11) > _24) || ((uint(_11) == _24) && (uint(_10) >= _23));
            bool _28 = (uint(_11) < _26) || ((uint(_11) == _26) && (uint(_10) < _25));
            return (_27 && _28) ? _21 : 0;
        }}
    }}
    return 0;
}}
'''
        src = HEAD + radix_find + helper('_63', 'dmsh_raw_find') + MAIN.replace('_64(a, b, cp_s2, _last) + _71(c, b, cp_s2, _last)', '0')
        out = raw_noinline(src, stage='cs')
        self.assertIn('ulong2 dm_b = *(reinterpret_cast<const device ulong2*>(&cp_s2._m0[uint(dm_s) * 8u]));', out)
        self.assertIn('return (dm_a >= dm_b.x && dm_a < dm_b.y) ? dm_s : 0;', out)
        self.assertEqual(raw_noinline(out, stage='cs'), out)   # idempotent
        if shutil.which('xcrun'):
            with tempfile.TemporaryDirectory() as d:
                p = Path(d) / 'raw_radix.metal'; p.write_text(out)
                r = subprocess.run(['xcrun', '-sdk', 'macosx', 'metal', '-c', str(p), '-o', str(Path(d) / 'raw_radix.air')], capture_output=True, text=True)
                if 'unable to find utility' not in r.stderr and 'missing Metal Toolchain' not in r.stderr:
                    self.assertEqual(r.returncode, 0, r.stderr)

    def _radix_rw_source(self):
        ew = abi.GMEM_MAP_ENTRY // 4
        radix_find = f'''
{INLINE}
int dmsh_raw_find(thread const int& _10, thread const int& _11, device _29& cp_s2)
{{
    if (uint(_11) < 65536u)
    {{
        int _20 = int(cp_s2._m0[{abi.GMEM_RADIX_WORD}u + (uint(_11) >> uint(7))]);
        if (_20 > 0)
        {{
            _20 = int(cp_s2._m0[uint(_20) + (((uint(_11) << 2u) | (uint(_10) >> uint(30))) & 511u)]);
            if (_20 > 0)
            {{
                _20 = int(cp_s2._m0[uint(_20) + ((uint(_10) >> uint(21)) & 511u)]);
                if (_20 > 0)
                {{
                    _20 = int(cp_s2._m0[uint(_20) + ((uint(_10) >> uint(12)) & 511u)]);
                }}
            }}
        }}
        int _21 = _20 & {abi.GMEM_MAP_ENTRIES - 1};
        if (_21 != 0)
        {{
            int _22 = _21 * {ew};
            uint _23 = cp_s2._m0[_22];
            uint _24 = cp_s2._m0[_22 + 1];
            uint _25 = cp_s2._m0[_22 + 2];
            uint _26 = cp_s2._m0[_22 + 3];
            bool _27 = (uint(_11) > _24) || ((uint(_11) == _24) && (uint(_10) >= _23));
            bool _28 = (uint(_11) < _26) || ((uint(_11) == _26) && (uint(_10) < _25));
            return (_27 && _28) ? _21 : 0;
        }}
    }}
    return 0;
}}
'''
        load_h = f'''
{INLINE}
int _82(thread const int& _100, thread const int& _101, device _29& cp_s2)
{{
    int _102 = _100;
    int _103 = _101;
    int _104 = dmsh_raw_find(_102, _103, cp_s2);
    bool _105 = _104 != 0;
    if (_105)
    {{
        int _106 = _104 * {ew};
        int _107 = _106 + 4;
        float _108 = as_type<float>(cp_s2._m0[_107]);
        int _109 = _106 + 5;
        float _110 = as_type<float>(cp_s2._m0[_109]);
        int _111 = _100 + as_type<int>(_108);
        bool _112 = uint(_111) < uint(_100);
        int _113 = int(_112);
        int _114 = _101 + as_type<int>(_110);
        int _115 = _114 + _113;
        uint _116 = *(reinterpret_cast<device uint*>(as_type<ulong>(uint2(uint(_111), uint(_115)))));
        float _117 = as_type<float>(_116);
        return as_type<int>(_117);
    }}
    return 0;
}}
'''
        store_h = f'''
{INLINE}
void _84(thread const int& _200, thread const int& _201, thread const int& _202, device _29& cp_s2, device _29& cp_s4)
{{
    int _203 = _200;
    int _204 = _201;
    int _205 = dmsh_raw_find(_203, _204, cp_s2);
    bool _206 = _205 != 0;
    if (_206)
    {{
        int _207 = _205 * {ew};
        int _208 = _207 + 4;
        float _209 = as_type<float>(cp_s2._m0[_208]);
        int _210 = _207 + 5;
        float _211 = as_type<float>(cp_s2._m0[_210]);
        uint _212 = uint(int(uint(_205) >> uint(5)));
        int _213 = _205 & 31;
        int _214 = 1 << _213;
        float _215 = as_type<float>(cp_s4._m0[int(_212)]);
        int _216 = as_type<int>(_215) & _214;
        bool _217 = _216 != 0;
        if (!_217)
        {{
            uint _218 = atomic_fetch_or_explicit((device atomic_uint*)&cp_s4._m0[int(_212)], uint(_214), memory_order_relaxed);
            uint _219 = _218;
        }}
        int _220 = _200 + as_type<int>(_209);
        bool _221 = uint(_220) < uint(_200);
        int _222 = int(_221);
        int _223 = _201 + as_type<int>(_211);
        int _224 = _223 + _222;
        *(reinterpret_cast<device uint*>(as_type<ulong>(uint2(uint(_220), uint(_224))))) = uint(_202);
        return;
    }}
}}
'''
        body = '''
kernel void main0(device _29& cp_s2 [[buffer(0)]], device _29& cp_s4 [[buffer(1)]], const device uint2* raddr [[buffer(2)]], const device uint2* waddr [[buffer(3)]], device int* out [[buffer(4)]], uint gid [[thread_position_in_grid]])
{
    int _1 = int(raddr[gid * 4 + 0].x), _2 = int(raddr[gid * 4 + 0].y);
    int _3 = _82(_1, _2, cp_s2);
    int _4 = int(raddr[gid * 4 + 1].x), _5 = int(raddr[gid * 4 + 1].y);
    int _6 = _82(_4, _5, cp_s2);
    int _7 = int(raddr[gid * 4 + 2].x), _8 = int(raddr[gid * 4 + 2].y);
    int _9 = _82(_7, _8, cp_s2);
    int _10 = int(raddr[gid * 4 + 3].x), _11 = int(raddr[gid * 4 + 3].y);
    int _12 = _82(_10, _11, cp_s2);
    int _20 = int(waddr[gid * 4 + 0].x), _21 = int(waddr[gid * 4 + 0].y);
    _84(_20, _21, _3, cp_s2, cp_s4);
    int _22 = int(waddr[gid * 4 + 1].x), _23 = int(waddr[gid * 4 + 1].y);
    _84(_22, _23, _6, cp_s2, cp_s4);
    int _24 = int(waddr[gid * 4 + 2].x), _25 = int(waddr[gid * 4 + 2].y);
    _84(_24, _25, _9, cp_s2, cp_s4);
    int _26 = int(waddr[gid * 4 + 3].x), _27 = int(waddr[gid * 4 + 3].y);
    _84(_26, _27, _12, cp_s2, cp_s4);
    out[gid * 4 + 0] = _3;
    out[gid * 4 + 1] = _6;
    out[gid * 4 + 2] = _9;
    out[gid * 4 + 3] = _12;
}
'''
        return '#include <metal_stdlib>\n#include <simd/simd.h>\n#include <metal_atomic>\n\nusing namespace metal;\n\nstruct _29\n{\n    uint _m0[1];\n};\n' + radix_find + load_h + store_h + body

    def test_pure_value_rw_pool_cache_rewrite_and_ms_inline_flip(self):
        src = self._radix_rw_source()
        out_cs = raw_noinline(src, stage='cs')
        self.assertIn('struct dm_rc { ulong lo; ulong span; ulong delta; };', out_cs)
        self.assertIn(f'{NOINLINE}\ndm_rc dm_rc_miss_r(', out_cs)
        self.assertIn(f'{NOINLINE}\ndm_rc dm_rc_miss_w(', out_cs)
        self.assertIn('dm_rc dm_rc_r = { 0ul, 0ul, 0ul };', out_cs)
        self.assertIn('dm_rc dm_rc_w = { 0ul, 0ul, 0ul };', out_cs)
        self.assertNotIn('thread uint&', out_cs)
        self.assertNotIn('int _82(', out_cs)
        self.assertNotIn('void _84(', out_cs)
        self.assertEqual(raw_noinline(out_cs, stage='cs'), out_cs)   # idempotent
        # Re-running with stage='ms' (composed mesh) flips cold miss helpers to always_inline.
        out_ms = raw_noinline(out_cs, stage='ms')
        self.assertIn(f'{INLINE}\ndm_rc dm_rc_miss_r(', out_ms)
        self.assertIn(f'{INLINE}\ndm_rc dm_rc_miss_w(', out_ms)
        self.assertNotIn(NOINLINE, out_ms)
        self.assertEqual(raw_noinline(out_ms, stage='ms'), out_ms)

    @unittest.skipUnless(sys.platform == 'darwin' and shutil.which('xcrun'), 'needs macOS Metal')
    def test_pure_value_rw_pool_cache_gpu_oracle(self):
        """Run both uncached and dm_rc_r/dm_rc_w cached kernels on the GPU across 1-pool, 2-pool alternating,
        4 GiB-straddling, and unmapped addresses; verify 100% bit-exact outputs, pool memory, and write-log bits."""
        src0 = self._radix_rw_source()
        src1 = raw_noinline(src0, stage='cs')
        runner = f'''#import <Metal/Metal.h>
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#define MAP_ENTRIES {abi.GMEM_MAP_ENTRIES}
#define RADIX_WORD {abi.GMEM_RADIX_WORD}
static uint32_t radix_alloc(uint32_t *t, uint32_t *rlen) {{ uint32_t off = *rlen; memset(t + RADIX_WORD + off, 0, 512 * 4); *rlen += 512; return RADIX_WORD + off; }}
static void radix_fill_l3(uint32_t *t, uint32_t l3_w, uint64_t lo, uint64_t hi, uint64_t c2_lo, uint32_t k) {{
    uint64_t a = lo > c2_lo ? lo : c2_lo, b = hi < c2_lo + (1ull << 21) ? hi : c2_lo + (1ull << 21);
    if (a >= b) return;
    for (uint32_t p = (uint32_t)((a - c2_lo) >> 12); p <= (uint32_t)((b - 1 - c2_lo) >> 12); p++) t[l3_w + p] = 0x80000000u | k;
}}
static void radix_build(uint32_t *t, int npools) {{
    uint32_t rlen = 0; (void)radix_alloc(t, &rlen);
    for (int k = 1; k <= npools; k++) {{
        uint64_t lo, hi; memcpy(&lo, t + k * 8, 8); memcpy(&hi, t + k * 8 + 2, 8);
        for (uint64_t c2 = lo >> 21; c2 <= (hi - 1) >> 21; c2++) {{
            uint32_t l0i = (uint32_t)((c2 >> 18) & 511u), l1_w = t[RADIX_WORD + l0i];
            if (!l1_w) {{ l1_w = radix_alloc(t, &rlen); t[RADIX_WORD + l0i] = l1_w; }}
            uint32_t l1i = (uint32_t)((c2 >> 9) & 511u), l2_w = t[l1_w + l1i];
            if (!l2_w) {{ l2_w = radix_alloc(t, &rlen); t[l1_w + l1i] = l2_w; }}
            uint32_t l2_pos = l2_w + (uint32_t)(c2 & 511u), slot = t[l2_pos];
            if (!slot) t[l2_pos] = 0x80000000u | (uint32_t)k;
            else if (slot & 0x80000000u) {{
                uint32_t pk = slot & (MAP_ENTRIES - 1), l3_w = radix_alloc(t, &rlen); t[l2_pos] = l3_w;
                uint64_t plo, phi; memcpy(&plo, t + pk * 8, 8); memcpy(&phi, t + pk * 8 + 2, 8);
                radix_fill_l3(t, l3_w, plo, phi, c2 << 21, pk);
                radix_fill_l3(t, l3_w, lo, hi, c2 << 21, (uint32_t)k);
            }} else radix_fill_l3(t, slot, lo, hi, c2 << 21, (uint32_t)k);
        }}
    }}
}}
int main(int ac, char **av) {{ @autoreleasepool {{
    id<MTLDevice> d = MTLCreateSystemDefaultDevice(); NSError *e = nil;
    id<MTLLibrary> l0 = [d newLibraryWithURL:[NSURL fileURLWithPath:@(av[1])] error:&e];
    id<MTLLibrary> l1 = [d newLibraryWithURL:[NSURL fileURLWithPath:@(av[2])] error:&e];
    if (!l0 || !l1) {{ puts(e.description.UTF8String); return 2; }}
    id<MTLComputePipelineState> ps0 = [d newComputePipelineStateWithFunction:[l0 newFunctionWithName:@"main0"] error:&e];
    id<MTLComputePipelineState> ps1 = [d newComputePipelineStateWithFunction:[l1 newFunctionWithName:@"main0"] error:&e];
    id<MTLCommandQueue> q = [d newCommandQueue];
    // 4 lanes: lane 0 = 1-pool hit; lane 1 = 2-pool alternating; lane 2 = 4 GiB straddle; lane 3 = unmapped + hit mix
    uint64_t guest[4] = {{0x10000000ull, 0x10001000ull, 0x200040000ull, 0x3fffff800ull}};
    id<MTLBuffer> raddr = [d newBufferWithLength:16 * 8 options:MTLResourceStorageModeShared];
    id<MTLBuffer> waddr = [d newBufferWithLength:16 * 8 options:MTLResourceStorageModeShared];
    uint64_t *ra = raddr.contents, *wa = waddr.contents;
    uint64_t rseq[16] = {{
        guest[0]+0, guest[0]+4, guest[0]+8, guest[0]+12,
        guest[0]+16, guest[1]+0, guest[0]+20, guest[1]+4,
        guest[3]+0x7fc, guest[3]+0x800, guest[3]+0x804, guest[2]+0,
        0x50000000ull, guest[1]+8, 0ull, guest[0]+24
    }};
    uint64_t wseq[16] = {{
        guest[0]+256, guest[0]+260, guest[0]+264, guest[0]+268,
        guest[0]+272, guest[1]+256, guest[0]+276, guest[1]+260,
        guest[3]+0x900, guest[3]+0x904, guest[2]+256, guest[2]+260,
        0x50000000ull, guest[1]+264, 0ull, guest[0]+280
    }};
    memcpy(ra, rseq, sizeof rseq); memcpy(wa, wseq, sizeof wseq);
    id<MTLBuffer> map = [d newBufferWithLength:MAP_ENTRIES * 32 + 65536 options:MTLResourceStorageModeShared];
    id<MTLBuffer> p[2][4], logb[2], out[2];
    for (int k = 0; k < 2; k++) {{
        logb[k] = [d newBufferWithLength:(MAP_ENTRIES / 32) * 4 options:MTLResourceStorageModeShared];
        out[k] = [d newBufferWithLength:16 * 4 options:MTLResourceStorageModeShared];
        memset(logb[k].contents, 0, logb[k].length);
        uint32_t *t = map.contents; memset(t, 0, map.length);
        for (int j = 1; j < MAP_ENTRIES; j++) memset(t + j * 8, 0xff, 8);
        for (int i = 0; i < 4; i++) {{
            p[k][i] = [d newBufferWithLength:4096 options:MTLResourceStorageModeShared];
            uint32_t *w = p[k][i].contents; for (int j = 0; j < 1024; j++) w[j] = ((uint32_t)(i + 1) << 24) | (uint32_t)j;
            uint64_t *ent = (uint64_t*)(t + (i + 1) * 8);
            ent[0] = guest[i]; ent[1] = guest[i] + 4096; ent[2] = p[k][i].gpuAddress - guest[i];
        }}
        radix_build(t, 4);
        id<MTLCommandBuffer> cb = [q commandBuffer]; id<MTLComputeCommandEncoder> ce = [cb computeCommandEncoder];
        [ce setComputePipelineState:(k == 0 ? ps0 : ps1)];
        [ce setBuffer:map offset:0 atIndex:0]; [ce setBuffer:logb[k] offset:0 atIndex:1];
        [ce setBuffer:raddr offset:0 atIndex:2]; [ce setBuffer:waddr offset:0 atIndex:3]; [ce setBuffer:out[k] offset:0 atIndex:4];
        for (int i = 0; i < 4; i++) [ce useResource:p[k][i] usage:MTLResourceUsageRead | MTLResourceUsageWrite];
        [ce dispatchThreads:MTLSizeMake(4, 1, 1) threadsPerThreadgroup:MTLSizeMake(4, 1, 1)];
        [ce endEncoding]; [cb commit]; [cb waitUntilCompleted];
    }}
    int bad = memcmp(out[0].contents, out[1].contents, 64) != 0 || memcmp(logb[0].contents, logb[1].contents, logb[0].length) != 0;
    for (int i = 0; i < 4; i++) bad |= memcmp(p[0][i].contents, p[1][i].contents, 4096) != 0;
    uint32_t bits = *(uint32_t*)logb[1].contents;
    printf("bad=%d bits=0x%x\\n", bad, bits);
    return (bad == 0 && bits == 0x1eu) ? 0 : 1;
}} }}
'''
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            for tag, s in (('b', src0), ('c', src1)):
                (d / f'{tag}.metal').write_text(s)
                r = subprocess.run(['xcrun', '-sdk', 'macosx', 'metal', '-c', str(d / f'{tag}.metal'), '-o', str(d / f'{tag}.air')], capture_output=True, text=True)
                if 'unable to find utility' in r.stderr or 'missing Metal Toolchain' in r.stderr: self.skipTest('no Metal toolchain')
                self.assertEqual(r.returncode, 0, r.stderr)
                subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(d / f'{tag}.air'), '-o', str(d / f'{tag}.metallib')], check=True)
            (d / 'r.m').write_text(runner)
            subprocess.run(['clang', '-fobjc-arc', '-framework', 'Metal', '-framework', 'Foundation', str(d / 'r.m'), '-o', str(d / 'r')], check=True, capture_output=True)
            out = subprocess.run([str(d / 'r'), str(d / 'b.metallib'), str(d / 'c.metallib')], capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertIn('bad=0 bits=0x1e', out.stdout)


if __name__ == '__main__':
    unittest.main()
