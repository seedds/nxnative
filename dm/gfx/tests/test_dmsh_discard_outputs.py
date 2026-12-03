"""A return on an already-discarded path writes no outputs (dmsh_rewrite.py discard_outputs). Maxwell's KIL marks a fragment discarded and the game branches to EXIT later;
the translator emits `if (c) { discard_fragment(); }` followed by `if (c) { out.<member> = ...; return out; }` (or an unconditional `discard_fragment(); ... return out;`),
and `blend_zero` adds `dm_blend0(out, dm_blend);`. On an M2 Pro (`applegpu_g14s`, macOS 27.2), those dead writes on discarded returns corrupted Mario + Rabbids Sparks of Hope's
wet-ground decal `5a384a75f082fbf0`. `discard_outputs` tracks lexical block dominance across `main0` and drops only provably dead, pure trailing output writes and blend guards
immediately before `return out;` without moving control flow. Each rewritten text is compiled by Metal's compiler when available."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1] / 'tools'
sys.path.insert(0, str(TOOLS))
import dmsh_chain     # noqa: E402
import dmsh_rewrite   # noqa: E402
import dmsh_side      # noqa: E402
discard_outputs = dmsh_rewrite.discard_outputs

HEAD = '#include <metal_stdlib>\n#include <simd/simd.h>\n\nusing namespace metal;\n\n'
# Box decal shape as spirv-cross writes it: a test, the discard in its own block, intervening math,
# the same test writing zeroed registers out and returning, then the live shading path.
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
    """None when Metal's compiler is absent, else whether it accepts the text with the chain's Mac flags."""
    if not shutil.which('xcrun'): return None
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / 's.metal'; p.write_text(src)
        r = subprocess.run([*dmsh_chain.MAC_METAL, '-w', '-o', str(Path(d) / 's.air'), str(p)], capture_output=True, text=True)
        if 'unable to find utility' in r.stderr or 'missing Metal Toolchain' in r.stderr: return None
        return r.returncode == 0


class DiscardOutputs(unittest.TestCase):
    def test_conditional_discarded_return_loses_its_writes(self):
        out, k = discard_outputs(DECAL)
        self.assertEqual(k, 1)   # the second discard has no return of its own
        self.assertEqual(out, DECAL.replace(WRITES, ''))
        self.assertIn('    if (_340)\n    {\n        return out;\n    }\n', out)
        ok = metal_ok(out)
        if ok is not None: self.assertTrue(ok)

    def test_idempotent(self):
        once, _ = discard_outputs(DECAL)
        self.assertEqual(discard_outputs(once), (once, 0))

    def test_after_blend_zero_guard_is_dropped_too(self):
        guarded, n = dmsh_rewrite.blend_zero(DECAL)
        self.assertEqual(n, 2)
        out, k = discard_outputs(guarded)
        self.assertEqual(k, 1)
        self.assertEqual(out.count('dm_blend0(out, dm_blend);\n'), 1)   # live return keeps its guard
        self.assertIn('    if (_340)\n    {\n        return out;\n    }\n', out)
        ok = metal_ok(out)
        if ok is not None: self.assertTrue(ok)

    def test_after_frag_z_snap_leading_statement(self):
        src = DECAL.replace('    main0_out out = {};\n', '    float dm_zw = fwidth(gl_FragCoord.z);\n    main0_out out = {};\n')
        self.assertEqual(discard_outputs(src), (src.replace(WRITES, ''), 1))

    def test_negated_condition_and_nested_return(self):
        src = DECAL.replace('if (_340)', 'if (!_340)')
        out, k = discard_outputs(src)
        self.assertEqual((out, k), (src.replace(WRITES, ''), 1))
        # A return nested inside a dominated discarded condition is also discarded
        nested = DECAL.replace('    if (_340)\n    {\n' + WRITES + '        return out;\n    }\n',
                               '    if (_340)\n    {\n        if (in.m_96.z > 0.0)\n        {\n'
                               '            out.m_92.x = as_type<float>(_358);\n            return out;\n        }\n        return out;\n    }\n')
        out2, k2 = discard_outputs(nested)
        self.assertEqual(k2, 1)
        self.assertNotIn('out.m_92.x = as_type<float>(_358);', out2)
        ok = metal_ok(out2)
        if ok is not None: self.assertTrue(ok)

    def test_unconditional_discard_before_return(self):
        src = HEAD + '''struct main0_out
{
    float4 m_92 [[color(0)]];
};

fragment main0_out main0(float4 gl_FragCoord [[position]])
{
    main0_out out = {};
    if (gl_FragCoord.x > 4.0)
    {
        out.m_92 = float4(1.0);
        return out;
    }
    discard_fragment();
    out.m_92 = float4(0.0);
    return out;
}
'''
        guarded, n = dmsh_rewrite.blend_zero(src)
        self.assertEqual(n, 2)
        out, k = discard_outputs(guarded)
        self.assertEqual(k, 1)
        self.assertEqual(out.count('dm_blend0(out, dm_blend);\n'), 1)   # live return kept; post-discard guard + write dropped
        self.assertIn('    discard_fragment();\n    return out;\n', out)
        ok = metal_ok(out)
        if ok is not None: self.assertTrue(ok)

    def test_no_discard(self):
        src = DECAL.replace('        discard_fragment();\n', '')
        self.assertEqual(discard_outputs(src), (src, 0))

    def test_another_condition_is_left(self):
        src = DECAL.replace('    if (_340)\n    {\n        out.m_92.x', '    if (_400)\n    {\n        out.m_92.x').replace('    bool _400 = abs(in.m_96.y) > 0.5;\n', '').replace(
            '    bool _340 = _330 > 0.5;\n', '    bool _340 = _330 > 0.5;\n    bool _400 = abs(in.m_96.y) > 0.5;\n')
        self.assertEqual(discard_outputs(src), (src, 0))

    def test_non_dominating_nested_discard_is_left(self):
        # Discard is inside `if (in.m_96.z > 0.0)`, return is outside: live when z <= 0 && _340
        src = DECAL.replace('    if (_340)\n    {\n        discard_fragment();\n    }\n',
                            '    if (in.m_96.z > 0.0)\n    {\n        if (_340)\n        {\n            discard_fragment();\n        }\n    }\n')
        self.assertEqual(discard_outputs(src), (src, 0))

    def test_non_dominating_sibling_if_else_and_if_if_are_left(self):
        # Same indentation in if/else: else branch was never discarded
        src_else = HEAD + '''struct main0_out
{
    float4 m_92 [[color(0)]];
};

fragment main0_out main0(float4 gl_FragCoord [[position]])
{
    main0_out out = {};
    bool _340 = gl_FragCoord.x > 0.5;
    if (gl_FragCoord.y > 0.5)
    {
        if (_340)
        {
            discard_fragment();
        }
    }
    else
    {
        if (_340)
        {
            out.m_92 = float4(1.0);
            return out;
        }
    }
    out.m_92 = float4(0.0);
    return out;
}
'''
        self.assertEqual(discard_outputs(src_else), (src_else, 0))
        # Two sibling ifs at the same indentation
        src_two = src_else.replace('    else\n', '    if (gl_FragCoord.z > 0.5)\n')
        self.assertEqual(discard_outputs(src_two), (src_two, 0))

    def test_non_dominating_switch_cases_and_else_if_are_left(self):
        src_sw = HEAD + '''struct main0_out
{
    float4 m_92 [[color(0)]];
};

fragment main0_out main0(float4 gl_FragCoord [[position]])
{
    main0_out out = {};
    bool _340 = gl_FragCoord.x > 0.5;
    switch (int(gl_FragCoord.y))
    {
        case 0:
        if (_340)
        {
            discard_fragment();
        }
        case 1:
        if (_340)
        {
            out.m_92 = float4(1.0);
            return out;
        }
        default:
        break;
    }
    out.m_92 = float4(0.0);
    return out;
}
'''
        self.assertEqual(discard_outputs(src_sw), (src_sw, 0))
        # `else if (_340)` only discards when the outer `if` was false
        src_elif = DECAL.replace('    if (_340)\n    {\n        discard_fragment();\n    }\n',
                                 '    if (in.m_96.z > 0.0)\n    {\n    }\n    else if (_340)\n    {\n        discard_fragment();\n    }\n')
        self.assertEqual(discard_outputs(src_elif), (src_elif, 0))

    def test_reassigned_or_aliased_condition_is_left(self):
        # Direct reassignment
        src = DECAL.replace('    int _358 = _354;\n', '    int _358 = _354;\n    _340 = _358 == 1;\n')
        self.assertEqual(discard_outputs(src), (src, 0))
        # Declared without initializer then assigned
        src_decl = DECAL.replace('    bool _340 = _330 > 0.5;\n', '    bool _340;\n    _340 = _330 > 0.5;\n')
        self.assertEqual(discard_outputs(src_decl), (src_decl, 0))
        # Helper taking `thread bool&` in the same translation unit
        src_ref = DECAL.replace('using namespace metal;\n\n', 'using namespace metal;\n\nstatic void mut(thread bool& b) { b = false; }\n\n')
        self.assertEqual(discard_outputs(src_ref), (src_ref, 0))

    def test_side_effect_rhs_and_non_output_before_return_are_left(self):
        # Unknown function call on RHS is not proven pure
        src_call = DECAL.replace('out.m_92.x = as_type<float>(_358);', 'out.m_92.x = custom_side_effect(_358);')
        out_call, k_call = discard_outputs(src_call)
        self.assertEqual(k_call, 1)
        self.assertIn('out.m_92.x = custom_side_effect(_358);', out_call)   # side-effecting write preserved; pure writes after it dropped
        # Statement between writes and `return out;` stops backward strip
        src_mid = DECAL.replace(WRITES, WRITES + '        float _360 = _330;\n')
        self.assertEqual(discard_outputs(src_mid), (src_mid, 0))
        # Unbraced `if` right before `out.m_92.x` in a killed block is not stripped
        src_unb = DECAL.replace(WRITES, '        if (in.m_96.z > 0.0)\n        out.m_92.x = as_type<float>(_358);\n')
        self.assertEqual(discard_outputs(src_unb), (src_unb, 0))

    def test_unbraced_commented_and_single_line_discards_are_left(self):
        for a, b in (('    if (_340)\n    {\n        discard_fragment();\n    }\n', '    if (_340)\n        discard_fragment();\n'),
                     ('    if (_340)\n    {\n        discard_fragment();\n    }\n', '    if (_340) // note;\n        discard_fragment();\n'),
                     ('    if (_340)\n    {\n        discard_fragment();\n    }\n', '    if (_340) { discard_fragment(); }\n')):
            src = DECAL.replace(a, b, 1)
            self.assertNotEqual(src, DECAL)
            self.assertEqual(discard_outputs(src), (src, 0))

    def test_void_main0_shared_body_and_goto_are_left(self):
        void = HEAD + 'fragment void main0(float4 gl_FragCoord [[position]])\n{\n    bool _9 = gl_FragCoord.x > 4.0;\n    if (_9)\n    {\n        discard_fragment();\n    }\n}\n'
        self.assertEqual(discard_outputs(void), (void, 0))
        shared = dmsh_side.shared_body(DECAL)
        self.assertIsNotNone(shared)
        self.assertEqual(discard_outputs(shared), (shared, 0))   # build runs discard_outputs before shared_body
        with_goto = DECAL.replace('    int _358 = _354;\n', '    int _358 = _354;\n    if (false) goto done;\ndone:\n')
        self.assertEqual(discard_outputs(with_goto), (with_goto, 0))

    def test_conjunction_discard_cleans_nested_recomputed_return(self):
        src = HEAD + '''struct main0_out
{
    float4 m_46 [[color(0)]];
};

struct main0_in
{
    float4 m_39 [[user(locn19), flat]];
};

fragment main0_out main0(main0_in in [[stage_in]], float4 gl_FragCoord [[position]])
{
    main0_out out = {};
    float _75 = in.m_39.x;
    bool _132 = gl_FragCoord.x < 0.5;
    bool _134 = !_132;
    float _136 = abs(_75);
    bool _138 = _136 < 1.1754943508222875079687365372222e-38;
    float _140 = _138 ? 0.0 : _75;
    bool _142 = _140 > 0.0;
    bool _144 = !_134;
    bool _146 = _142 && _144;
    if (_146)
    {
        discard_fragment();
    }
    float _172 = abs(_75);
    bool _174 = _172 < 1.1754943508222875079687365372222e-38;
    float _176 = _174 ? 0.0 : _75;
    bool _178 = _176 > 0.0;
    if (!_134)
    {
        if (_178)
        {
            out.m_46.x = 0.0;
            out.m_46.y = 0.0;
            return out;
        }
    }
    out.m_46 = float4(1.0);
    return out;
}
'''
        guarded, _ = dmsh_rewrite.blend_zero(src)
        out, k = discard_outputs(guarded)
        self.assertEqual(k, 1)
        self.assertNotIn('out.m_46.x = 0.0;', out)
        self.assertEqual(out.count('dm_blend0(out, dm_blend);\n'), 1)
        ok = metal_ok(out)
        if ok is not None: self.assertTrue(ok)


if __name__ == '__main__':
    unittest.main()
