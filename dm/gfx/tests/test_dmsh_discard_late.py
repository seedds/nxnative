#!/usr/bin/env python3
"""A discard the shader runs on from to its outputs, made once at the end of main0 instead (dmsh_rewrite.py discard_late).
Apple's optimizing compiler leaves such pixels with what the tile memory held: the leaves behind Kaer Morhen's windows in
The Witcher 3: Wild Hunt — Nintendo Switch 2 Edition (`f9ea0474b0ead39f`, M2 Max, macOS 27.2.1, GitHub issue #4235).
These cases cover the rewrite, its limits, the rules before it, and that the result compiles. The fault itself needs the
game's own frame, so it has no case here."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1] / 'tools'
sys.path.insert(0, str(TOOLS))
import dmsh_chain     # noqa: E402
import dmsh_reflect   # noqa: E402
import dmsh_rewrite   # noqa: E402
late = dmsh_rewrite.discard_late

HEAD = '#include <metal_stdlib>\n#include <simd/simd.h>\n\nusing namespace metal;\n\n'
IO = '''struct main0_out
{
    float4 m_75 [[color(0)]];
    float4 m_77 [[color(1)]];
};

struct main0_in
{
    float4 m_62 [[user(locn0)]];
};

'''
SIG = 'fragment main0_out main0(main0_in in [[stage_in]], texture2d<float> t0 [[texture(0)]], sampler s0 [[sampler(0)]]%s)\n'


def shader(body, extra='', before=''):
    return HEAD + before + IO + SIG % extra + '{\n    main0_out out = {};\n' + body + '}\n'


# f9ea0474b0ead39f in short: a dithered fade, then the leaf's alpha in a nested block, then samples and every output
LEAF_BODY = '''    float4 _130 = t0.sample(s0, in.m_62.xy * 0.0625);
    bool _154 = in.m_62.z > _130.x;
    if (_154)
    {
        discard_fragment();
    }
    bool _212 = in.m_62.w > 0.0;
    if (!_212)
    {
        float4 _224 = t0.sample(s0, in.m_62.xy);
        bool _236 = _224.w >= 0.1;
        if (!_236)
        {
            discard_fragment();
        }
    }
    float4 _288 = t0.sample(s0, in.m_62.yx);
    out.m_75.x = _288.x;
    out.m_77 = _288;
    return out;
'''
EXIT = '    if (dm_late)\n    {\n        discard_fragment();\n        return out;\n    }\n'
UNSAFE_ARRAY = '''template<typename T, size_t Num>
struct spvUnsafeArray
{
    T elements[Num ? Num : 1];
    thread T& operator [] (size_t pos) thread { return elements[pos]; }
    device T& operator [] (size_t pos) device { return elements[pos]; }
    threadgroup T& operator [] (size_t pos) threadgroup { return elements[pos]; }
};

'''


class DiscardLate(unittest.TestCase):
    def compiles(self, msl):
        if sys.platform != 'darwin' or not shutil.which('xcrun'): self.skipTest('no Metal compiler')
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / 'a.metal'; f.write_text(msl)
            cmd = [*dmsh_chain.MAC_METAL, '-c', str(f), '-o', str(f.with_suffix('.air'))] if '-c' not in dmsh_chain.MAC_METAL else [*dmsh_chain.MAC_METAL, str(f), '-o', str(f.with_suffix('.air'))]
            r = subprocess.run(cmd, capture_output=True, text=True)
            if 'unable to find utility' in r.stderr or 'missing Metal Toolchain' in r.stderr: self.skipTest('missing Metal Toolchain')
            self.assertEqual(r.returncode, 0, r.stderr)

    def same(self, msl): self.assertEqual(late(msl), (msl, 0))

    def test_top_level_and_nested_discards_become_one_at_the_end(self):
        src, n = late(shader(LEAF_BODY))
        self.assertEqual(n, 2)
        self.assertEqual(src.count('dm_late = true;'), 2)
        self.assertEqual(src.count('discard_fragment();'), 1)
        self.assertIn('    main0_out out = {};\n    bool dm_late = false;\n', src)
        self.assertTrue(src.endswith('    out.m_77 = _288;\n' + EXIT + '    return out;\n}\n'))
        self.assertEqual(src.count('.sample('), 3)   # nothing leaves before a sample: its quads stay whole
        self.assertTrue(dmsh_reflect.raster_facts('ps', src)['discard'])   # the host still treats it as a shader that may discard
        self.compiles(src)

    def test_the_discard_goes_before_the_blend_guard(self):
        guard = 'static inline void dm_blend0(thread main0_out& o, constant uint& s) { if (s) o.m_75 = float4(0.0); }\n\n'
        msl = HEAD + IO + guard + SIG % ', constant uint& dm_blend [[buffer(28)]]' + '{\n    main0_out out = {};\n' + LEAF_BODY.replace('    return out;', '    dm_blend0(out, dm_blend);\n    return out;') + '}\n'
        src, n = late(msl)
        self.assertEqual(n, 2)
        self.assertIn(EXIT + '    dm_blend0(out, dm_blend);\n    return out;\n', src)
        self.compiles(src)
        # Blank line between the last statement and dm_blend0 still passes and places EXIT directly before dm_blend0
        msl_blank = msl.replace('    dm_blend0(out, dm_blend);\n', '\n    dm_blend0(out, dm_blend);\n')
        src2, n2 = late(msl_blank)
        self.assertEqual(n2, 2)
        self.assertIn(EXIT + '    dm_blend0(out, dm_blend);\n    return out;\n', src2)

    def test_multiple_returns_are_left_alone(self):
        # Live early return: duplicating `if (dm_late) { discard_fragment(); return out; }` across returns risks Metal 4 #1723
        body = LEAF_BODY.replace('    float4 _288', '    if (_212)\n    {\n        out.m_75 = float4(1.0);\n        return out;\n    }\n    float4 _288')
        self.same(shader(body))
        # Single-discard early return intentionally left alone by discard_unify must stay untouched by discard_late too
        single_early = '''    bool _1 = in.m_62.z > 0.5;
    if (_1)
    {
        discard_fragment();
    }
    if (_1)
    {
        return out;
    }
    out.m_75 = in.m_62;
    return out;
'''
        self.same(shader(single_early))

    def test_the_rules_before_it_keep_their_shapes(self):   # a discard with its own early return: discard_unify's one exit stays as it is
        body = '''    float4 _130 = t0.sample(s0, in.m_62.xy);
    bool _1 = in.m_62.z > _130.x;
    if (_1)
    {
        discard_fragment();
    }
    if (_1)
    {
        return out;
    }
    float4 _288 = t0.sample(s0, in.m_62.yx);
    out.m_75 = _288;
    return out;
'''
        src, n = dmsh_rewrite.discard_unify(dmsh_rewrite.discard_outputs(shader(body))[0])
        self.assertEqual(n, 1)
        self.same(src)

    def test_left_alone(self):
        self.same(shader('    out.m_75 = in.m_62;\n    return out;\n'))   # no discard
        self.same(shader('    out.m_75 = in.m_62;\n    if (in.m_62.x > 0.0)\n    {\n        discard_fragment();\n    }\n    return out;\n'))   # nothing written after it
        self.same(shader(LEAF_BODY.replace('    float4 _288', '    bool _9 = simd_any(_154);\n    float4 _288')))   # asks which lanes are live
        # SPIRV-Cross subgroup helpers (`spvSubgroup*`) and helper functions calling simd_* / simd_is_helper_thread
        ballot_helper = 'inline uint4 spvSubgroupBallot(bool v) { return uint4(as_type<uint2>((simd_vote::vote_t)simd_ballot(v)), 0u, 0u); }\n\n'
        self.same(shader(LEAF_BODY.replace('    float4 _288', '    uint4 _9 = spvSubgroupBallot(_154);\n    float4 _288'), before=ballot_helper))
        self.same(shader(LEAF_BODY, before='static inline bool h() { return simd_is_helper_thread(); }\n\n'))
        self.same(shader(LEAF_BODY.replace('    return out;\n', '    if (_154) return out;\n    return out;\n')))   # no room before an unbraced return
        self.same(HEAD + 'fragment void main0(float4 p [[position]])\n{\n    if (p.x > 1.0)\n    {\n        discard_fragment();\n    }\n}\n')   # no outputs (a shadow pass)

    def test_a_shader_that_stores_is_left_alone(self):   # a discarded pixel's stores must not happen
        self.same(shader(LEAF_BODY.replace('    float4 _288', '    b0[0] = 1u;\n    float4 _288'), ', device uint* b0 [[buffer(1)]]'))
        # Writable `device` sharing a line with `constant` or `const` must still be caught
        self.same(shader(LEAF_BODY.replace('    float4 _288', '    b0[0] = 1u;\n    float4 _288'), ', constant uint& c0 [[buffer(0)]], device uint* b0 [[buffer(1)]]'))
        self.same(shader(LEAF_BODY, ', texture2d<float, access::read_write> i0 [[texture(1)]]'))
        self.same(shader(LEAF_BODY.replace('    float4 _288', '    i0.write(float4(1.0), uint2(0u));\n    float4 _288'), ', texture2d<float, access::write> i0 [[texture(1)]]'))
        # Read-only `const device` / `device const` and `spvUnsafeArray` are not stores
        self.assertEqual(late(shader(LEAF_BODY, ', const device uint* b0 [[buffer(1)]]'))[1], 2)
        self.assertEqual(late(shader(LEAF_BODY, ', device const uint* b0 [[buffer(1)]]'))[1], 2)
        src, n = late(shader(LEAF_BODY, before=UNSAFE_ARRAY))
        self.assertEqual(n, 2)
        self.compiles(src)

    def test_the_read_mark_is_no_store_of_the_game(self):
        self.assertIn('atomic_fetch_or_explicit', dmsh_reflect.POOL_MARK)
        src, n = late(shader(LEAF_BODY, before=dmsh_reflect.POOL_MARK))
        self.assertEqual(n, 2)
        self.same(shader(LEAF_BODY, before=dmsh_reflect.POOL_MARK + 'static inline void other(device atomic_uint* w) { atomic_fetch_or_explicit(w, 1u, memory_order_relaxed); }\n'))

    def test_twice_is_once(self): self.same(late(shader(LEAF_BODY))[0])


if __name__ == '__main__': unittest.main()
