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


if __name__ == '__main__':
    unittest.main()
