"""A return under a condition that discarded writes no outputs (dmsh_rewrite.py discard_outputs). Maxwell's KIL kills the fragment and the game branches to the end; the translator
writes that as the discard's condition again around the output writes and `return out;`. On an M2 Pro such a return with computed values painted blocks around Mario + Rabbids Sparks
of Hope's wet-ground decal, although nothing a discarded fragment returns is written. The return keeps its place and its condition (so the quad's other fragments get the derivatives
they got) and loses its writes and its blend guard; shapes the rewrite cannot prove are left as they are, and each text is compiled by Metal's compiler when it is there."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1] / 'tools'
sys.path.insert(0, str(TOOLS))
import dmsh_rewrite   # noqa: E402
import dmsh_side   # noqa: E402
discard_outputs = dmsh_rewrite.discard_outputs

HEAD = '#include <metal_stdlib>\n#include <simd/simd.h>\n\nusing namespace metal;\n\n'
# a box decal's shape as spirv-cross writes it: a test, the discard in a block of its own, a few statements, the same test writing the zeroed registers out and returning, then the shading
DECAL = HEAD + '''struct main0_out
{
    float4 m_92 [[color(0)]];
};

struct main0_in
{
    float4 m_96 [[user(locn1)]];
};

fragment main0_out main0(main0_in in [[stage_in]], float4 gl_FragCoord [[position]])
{
    main0_out out = {};
    float _330 = abs(in.m_96.x);
    bool _340 = _330 > 0.5;
    if (_340)
    {
        discard_fragment();
    }
    int _354 = as_type<int>(_330);
    if (_340)
    {
        _354 = 0;
    }
    int _358 = _354;
    if (_340)
    {
        out.m_92.x = as_type<float>(_358);
        out.m_92.y = as_type<float>(_358);
        out.m_92.z = as_type<float>(_358);
        out.m_92.w = as_type<float>(_358);
        return out;
    }
    bool _400 = abs(in.m_96.y) > 0.5;
    if (_400)
    {
        discard_fragment();
    }
    out.m_92 = float4(in.m_96.xyz, 1.0);
    return out;
}
'''
WRITES = ('        out.m_92.x = as_type<float>(_358);\n        out.m_92.y = as_type<float>(_358);\n'
          '        out.m_92.z = as_type<float>(_358);\n        out.m_92.w = as_type<float>(_358);\n')


def metal_ok(src):
    """None when Metal's compiler is absent, else whether it accepts the text"""
    if not shutil.which('xcrun'): return None
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / 's.metal'; p.write_text(src)
        r = subprocess.run(['xcrun', '-sdk', 'macosx', 'metal', '-c', '-w', '-o', str(Path(d) / 's.air'), str(p)], capture_output=True, text=True)
        if 'unable to find utility' in r.stderr or 'missing Metal Toolchain' in r.stderr: return None
        return r.returncode == 0


class DiscardOutputs(unittest.TestCase):
    def test_the_discarded_return_loses_its_writes(self):
        out, k = discard_outputs(DECAL)
        self.assertEqual(k, 1)   # the second discard has no return of its own
        self.assertEqual(out, DECAL.replace(WRITES, ''))   # the return, its condition and everything else stay where they were
        self.assertIn('    if (_340)\n    {\n        return out;\n    }\n', out)
        ok = metal_ok(out)
        if ok is not None: self.assertTrue(ok)

    def test_twice_is_once(self):
        once, _ = discard_outputs(DECAL)
        self.assertEqual(discard_outputs(once), (once, 0))

    def test_after_blend_zero_the_guard_goes_too(self):
        guarded, n = dmsh_rewrite.blend_zero(DECAL)
        self.assertEqual(n, 2)
        out, k = discard_outputs(guarded)
        self.assertEqual(k, 1)
        self.assertEqual(out.count('dm_blend0(out, dm_blend);\n'), 1)   # the live return keeps its guard
        self.assertIn('    if (_340)\n    {\n        return out;\n    }\n', out)
        ok = metal_ok(out)
        if ok is not None: self.assertTrue(ok)

    def test_after_frag_z_snap_shape(self):   # a statement before `main0_out out = {};` does not matter: nothing is inserted, and what a discarded fragment returns is not written
        src = DECAL.replace('    main0_out out = {};\n', '    float dm_zw = fwidth(gl_FragCoord.z);\n    main0_out out = {};\n')
        self.assertEqual(discard_outputs(src), (src.replace(WRITES, ''), 1))

    def test_no_discard(self):
        src = DECAL.replace('        discard_fragment();\n', '')
        self.assertEqual(discard_outputs(src), (src, 0))

    def test_another_condition_is_left(self):   # a return under a condition that did not discard writes what it writes
        src = DECAL.replace('    if (_340)\n    {\n        out.m_92.x', '    if (_400)\n    {\n        out.m_92.x').replace('    bool _400 = abs(in.m_96.y) > 0.5;\n', '').replace(
            '    bool _340 = _330 > 0.5;\n', '    bool _340 = _330 > 0.5;\n    bool _400 = abs(in.m_96.y) > 0.5;\n')
        out, k = discard_outputs(src)
        self.assertEqual((out, k), (src, 0))

    def test_reassigned_condition_is_left(self):
        src = DECAL.replace('    int _358 = _354;\n', '    int _358 = _354;\n    _340 = _358 == 1;\n')
        self.assertEqual(discard_outputs(src), (src, 0))

    def test_other_statements_in_the_return_are_left(self):
        src = DECAL.replace(WRITES, WRITES + '        float _360 = _330;\n')
        self.assertEqual(discard_outputs(src), (src, 0))

    def test_unbraced_and_commented_discards_are_left(self):   # only the block spirv-cross writes is taken; nothing is inserted, so no other form can change meaning
        for a, b in (('    if (_340)\n    {\n        discard_fragment();\n    }\n', '    if (_340)\n        discard_fragment();\n'),
                     ('    if (_340)\n    {\n        discard_fragment();\n    }\n', '    if (_340) // note;\n    {\n        discard_fragment();\n    }\n'),
                     ('    if (_340)\n    {\n        discard_fragment();\n    }\n', '    if (_340) { discard_fragment(); }\n')):
            src = DECAL.replace(a, b, 1)
            self.assertNotEqual(src, DECAL)
            self.assertEqual(discard_outputs(src), (src, 0))

    def test_void_main0_and_shared_body_are_left(self):
        void = HEAD + 'fragment void main0(float4 gl_FragCoord [[position]])\n{\n    bool _9 = gl_FragCoord.x > 4.0;\n    if (_9)\n    {\n        discard_fragment();\n    }\n}\n'
        self.assertEqual(discard_outputs(void), (void, 0))
        shared = dmsh_side.shared_body(DECAL)
        self.assertIsNotNone(shared)
        self.assertEqual(discard_outputs(shared), (shared, 0))   # the build rewrites before the body is shared


if __name__ == '__main__':
    unittest.main()
