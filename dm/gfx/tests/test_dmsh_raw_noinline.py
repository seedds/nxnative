#!/usr/bin/env python3
"""One copy of a raw global memory lookup's search (dmsh_rewrite.py raw_noinline): the translator's dmsh_raw_find (GlobalToStorage GetRawFindFunction), as spirv-cross writes it, is
marked noinline outside mesh stages; final mesh code keeps it inline, including composed code whose inputs were already rewritten. The access helpers that check the last entry and
call it stay inline, and so does a function of the same shape without the name. The pass is idempotent, and with xcrun the rewritten shader compiles. test_dmsh_raw_last.py runs the
translator's own lookups on the GPU in both forms. Final mesh code keeps nested subgroup helpers out of line and passes their read-only subgroup inputs by value."""
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1] / 'tools'
sys.path.insert(0, str(TOOLS))
from dmsh_rewrite import mesh_subgroup_noinline, raw_1slot_tlb, raw_base_coalesce, raw_cache_by_value, raw_noinline   # noqa: E402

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

SUBGROUP_HELPERS = f'''
{INLINE}
int subgroup_leaf(thread uint& gl_SubgroupInvocationID, thread int& result)
{{
    result = int(gl_SubgroupInvocationID);
    return result;
}}

{INLINE}
int subgroup_caller(thread uint& gl_SubgroupInvocationID, thread uint4& gl_SubgroupLtMask, thread int& result)
{{
    return subgroup_leaf(gl_SubgroupInvocationID, result) + int(gl_SubgroupLtMask.x);
}}
'''


def attribute(src, name):
    return re.search(r'\n([^\n]*)\nint %s\(' % name, src).group(1)


class RawNoinline(unittest.TestCase):
    def test_mesh_keeps_the_search_inline(self):
        for source in (SRC, raw_noinline(SRC)):
            with self.subTest(already_noinline=source != SRC):
                out = raw_noinline(source, stage='ms')
                self.assertEqual(out, SRC)
                self.assertEqual(raw_noinline(out, stage='ms'), out)

    def test_other_stages_keep_one_search(self):
        for stage in ('ts', 'vs', 'ps', 'cs', 'rt'):
            with self.subTest(stage=stage):
                self.assertEqual(raw_noinline(SRC, stage=stage), raw_noinline(SRC))

    def test_marks(self):
        out = raw_noinline(SRC)
        self.assertEqual(attribute(out, 'dmsh_raw_find'), NOINLINE)
        for name in ('_63', '_64', '_71'):
            self.assertEqual(attribute(out, name), INLINE, name)   # the last entry's check and the access stay at each call
        self.assertEqual(attribute(out, '_70'), INLINE, 'not named dmsh_raw_find')
        self.assertEqual(out.replace(NOINLINE, INLINE), SRC)

    def test_unchanged(self):
        plain = HEAD + OTHER + helper('_71', '_70') + MAIN
        self.assertEqual(raw_noinline(plain), plain)
        self.assertEqual(raw_noinline(raw_noinline(SRC)), raw_noinline(SRC))

    def test_mesh_subgroup_noinline(self):
        one_line = '\nstatic inline __attribute__((always_inline)) float dm_zsnap(float z) { return z; }\n'
        body = '\nstatic inline __attribute__((always_inline)) void dm_stage_body(uint gl_SubgroupInvocationID) {}\n'
        unchanged = raw_noinline(SRC, stage='ms') + one_line + body
        by_value = SUBGROUP_HELPERS.replace('thread uint& gl_SubgroupInvocationID', 'uint gl_SubgroupInvocationID')
        by_value = by_value.replace('thread uint4& gl_SubgroupLtMask', 'uint4 gl_SubgroupLtMask')
        src = unchanged + SUBGROUP_HELPERS
        expected = unchanged + by_value.replace(INLINE, NOINLINE)

        out = mesh_subgroup_noinline(src)
        self.assertEqual(out, expected)
        self.assertEqual(mesh_subgroup_noinline(out), out)
        self.assertEqual(mesh_subgroup_noinline(unchanged + SUBGROUP_HELPERS.replace(INLINE, NOINLINE)), expected)

    @unittest.skipUnless(shutil.which('xcrun'), 'no xcrun')
    def test_compiles(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'raw.metal'; p.write_text(raw_noinline(SRC))
            r = subprocess.run(['xcrun', '-sdk', 'macosx', 'metal', '-c', str(p), '-o', str(Path(d) / 'raw.air')], capture_output=True, text=True)
            if 'unable to find utility' in r.stderr: self.skipTest('no Metal toolchain')
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_raw_1slot_and_coalesce(self):
        msl = '''#include <metal_stdlib>
using namespace metal;
struct _42 { uint _m0[1]; };
static inline __attribute__((always_inline))
int dmsh_raw_find(thread const int& a, thread const int& b, device _42& p)
{
    return (a == 0 && b == 0) ? 0 : int(p._m0[0]);
}

static inline __attribute__((always_inline))
int _140(thread const int& _70605, thread const int& _70606, device _42& fp_s3, thread uint& _65, thread uint& _67, thread uint& _69, thread uint& _71, thread uint& _73, thread uint& _75, thread uint& _77, thread uint& _79, thread uint& _81, thread uint& _83, thread uint& _85, thread uint& _87)
{
    bool _70657 = false;
    float _70609 = as_type<float>(_65);
    float _70611 = as_type<float>(_67);
    float _70613 = as_type<float>(_69);
    int _70615 = _70605 - as_type<int>(_70609);
    bool _70617 = _70606 == as_type<int>(_70611);
    bool _70619 = uint(_70615) < as_type<uint>(_70613);
    bool _70621 = _70617 && _70619;
    float _70623 = as_type<float>(_71);
    int _70625 = as_type<int>(_70623);
    float _70627 = as_type<float>(_73);
    int _70629 = as_type<int>(_70627);
    if (!_70621)
    {
        float _70631 = as_type<float>(_77);
        float _70633 = as_type<float>(_79);
        float _70635 = as_type<float>(_81);
        int _70637 = _70605 - as_type<int>(_70631);
        bool _70639 = _70606 == as_type<int>(_70633);
        bool _70641 = uint(_70637) < as_type<uint>(_70635);
        bool _70643 = _70639 && _70641;
        _70625 = as_type<int>(as_type<float>(_83));
        _70629 = as_type<int>(as_type<float>(_85));
        if (!_70643)
        {
            int _70653 = dmsh_raw_find(_70605, _70606, fp_s3);
            _70657 = !(_70653 != 0);
            if (!_70657)
            {
                _77 = as_type<uint>(_70609); _79 = as_type<uint>(_70611); _81 = as_type<uint>(_70613);
                _83 = _71; _85 = _73; _87 = _75;
                int _70659 = _70653 * 8;
                _65 = fp_s3._m0[_70659 + 0]; _67 = fp_s3._m0[_70659 + 1]; _69 = fp_s3._m0[_70659 + 7];
                _71 = fp_s3._m0[_70659 + 4]; _73 = fp_s3._m0[_70659 + 5]; _75 = uint(_70653);
                _70625 = as_type<int>(_71); _70629 = as_type<int>(_73);
            }
        }
    }
    if (!_70657)
    {
        uint lo = uint(_70605 + _70625), hi = uint(_70606 + _70629 + int(lo < uint(_70605)));
        uint v = *(reinterpret_cast<device uint*>(as_type<ulong>(uint2(lo, hi))));
        return as_type<int>(v);
    }
    return 0;
}

kernel void main0(device _42& fp_s3 [[buffer(0)]], device int* out [[buffer(1)]])
{
    uint _65 = 0u, _67 = 0u, _69 = 0u, _71 = 0u, _73 = 0u, _75 = 0u, _77 = 0u, _79 = 0u, _81 = 0u, _83 = 0u, _85 = 0u, _87 = 0u;
    float _193 = as_type<float>(fp_s3._m0[0]);
    float _199 = as_type<float>(fp_s3._m0[1]);
    int _271 = as_type<int>(_193) << 4;
    int _273 = as_type<int>(_199) << 4;
    uint _275 = uint(int(uint(as_type<int>(_193)) >> uint(28)));
    int _277 = _273 | int(_275);
    int _279 = _277 & 131071;
    int _281 = _271 + 476;
    bool _283 = uint(_281) < uint(_271);
    int _285 = int(_283);
    int _287 = _279 + _285;
    int _289 = _281;
    int _291 = _287;
    int _19140 = _140(_289, _291, fp_s3, _65, _67, _69, _71, _73, _75, _77, _79, _81, _83, _85, _87);
    int _297 = as_type<int>(_193) << 4;
    int _299 = as_type<int>(_199) << 4;
    uint _301 = uint(int(uint(as_type<int>(_193)) >> uint(28)));
    int _303 = _299 | int(_301);
    int _305 = _303 & 131071;
    int _307 = _297 + 792;
    bool _309 = uint(_307) < uint(_297);
    int _311 = int(_309);
    int _313 = _305 + _311;
    int _315 = _307;
    int _317 = _313;
    int _19175 = _140(_315, _317, fp_s3, _65, _67, _69, _71, _73, _75, _77, _79, _81, _83, _85, _87);
    out[0] = _19140 + _19175;
}
'''
        s1 = raw_1slot_tlb(raw_noinline(msl, 'fs'))
        self.assertNotIn('_77 = ', s1.split('kernel void')[0])
        self.assertEqual(raw_1slot_tlb(s1), s1)
        s2 = raw_cache_by_value(s1)
        self.assertIn('uint _65 = p_65;', s2)
        self.assertNotIn('uint _77 = p_77;', s2)
        s3 = raw_base_coalesce(s2, 'fs')
        self.assertEqual(s3.count('dmsh_raw_base_span_shl4('), 2)   # def + 1 hoisted call
        self.assertEqual(s3.count('dmsh_raw_load_slow_shl4('), 3)   # def + 2 cold fallbacks
        self.assertEqual(raw_base_coalesce(s3, 'fs'), s3)   # idempotent
        # Mesh composition restores always_inline on dmsh_raw_load_slow_shl4
        ms = raw_noinline(s3, 'ms')
        self.assertIn('static inline __attribute__((always_inline))\nint dmsh_raw_load_slow_shl4(', ms)
        if shutil.which('xcrun'):
            with tempfile.TemporaryDirectory() as d:
                p = Path(d) / 'coal.metal'; p.write_text(s3)
                r = subprocess.run(['xcrun', '-sdk', 'macosx', 'metal', '-c', str(p), '-o', str(Path(d) / 'coal.air')], capture_output=True, text=True)
                if 'unable to find utility' not in r.stderr:
                    self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == '__main__':
    unittest.main()
