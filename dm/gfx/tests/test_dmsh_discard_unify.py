#!/usr/bin/env python3
"""Multiple top-level conditional discards unified into one non-short-circuit branch (dmsh_rewrite.py discard_unify).
Apple's Metal 4 GPU compiler (MTL4Compiler / AGXMetalG16* on Apple M4 Pro/Max, macOS 27.2–27.2.1, Metal 32023.922, GitHub #1723)
miscompiles optimized (-O1/-O2) fragment shaders that have multiple conditional `discard_fragment();` / early-return branches
(or a short-circuit `||` multi-predecessor CFG diamond into `discard_fragment(); return out;`), leaking black `out = 0` pixels
into the G-buffer and wedging the M4 shader cores (`firmware-detected lockup` / `CDM Kill timeout`), while Metal 3 (MTLDevice)
and `-O0` are unaffected. `discard_unify` accumulates top-level discard predicates with bitwise `|=` into `bool dm_disc` and emits
one structured `if (dm_disc)` exit, preserving quad derivatives across intervening implicit-LOD texture reads."""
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
discard_unify = dmsh_rewrite.discard_unify

HEAD = '#include <metal_stdlib>\n#include <simd/simd.h>\n\nusing namespace metal;\n\n'

# Mario Tennis Fever Donkey Kong fur pixel shader shape (e27206787bc56841 / 5c1269abdfe46d99):
# two top-level discards separated by an implicit-LOD sample, a nested recomputed early return, and a second early return.
FUR = HEAD + '''struct main0_out
{
    float4 m_46 [[color(0)]];
    float4 m_48 [[color(1)]];
};

struct main0_in
{
    float4 m_37 [[user(locn0)]];
    float4 m_39 [[user(locn19), flat]];
};

fragment main0_out main0(main0_in in [[stage_in]], texture2d<float> t0 [[texture(0)]], sampler s0 [[sampler(0)]])
{
    main0_out out = {};
    float _75 = in.m_39.x;
    float4 _84 = t0.sample(s0, in.m_37.xy);
    bool _132 = _84.x < 0.5;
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
    float4 _148 = t0.sample(s0, in.m_37.xy + float2(0.1, 0.2));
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
            out.m_48.x = 0.0;
            return out;
        }
    }
    bool _210 = _148.w < 0.5;
    bool _212 = !_210;
    if (!_212)
    {
        discard_fragment();
    }
    if (!_212)
    {
        return out;
    }
    out.m_46 = _148;
    out.m_48 = _84;
    return out;
}
'''

# Two top-level discards with direct early returns and an intervening pure branch (00a57b2d4fc716c5 shape).
DITHER = HEAD + '''struct main0_out
{
    float4 m_46 [[color(0)]];
};

fragment main0_out main0(float4 gl_FragCoord [[position]])
{
    main0_out out = {};
    bool _167 = gl_FragCoord.x > 4.0;
    if (!_167)
    {
        discard_fragment();
    }
    if (!_167)
    {
        return out;
    }
    float _240 = gl_FragCoord.y;
    if (gl_FragCoord.z > 0.5)
    {
        _240 = 0.0;
    }
    bool _333 = _240 > 1.0;
    if (_333)
    {
        discard_fragment();
    }
    if (_333)
    {
        return out;
    }
    out.m_46 = float4(_240);
    return out;
}
'''


def metal_air(src):
    """None when Metal's compiler is absent, else (returncode, llvm_ir_text)."""
    if not shutil.which('xcrun'): return None
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / 's.metal'; ll = Path(d) / 's.ll'
        p.write_text(src)
        flags = [*dmsh_chain.MAC_METAL[:4], '-S', '-emit-llvm', *dmsh_chain.MAC_METAL[5:], '-Wall', '-Wno-unused-variable', '-o', str(ll), str(p)]
        r = subprocess.run(flags, capture_output=True, text=True)
        if 'unable to find utility' in r.stderr or 'missing Metal Toolchain' in r.stderr: return None
        return r.returncode, (ll.read_text() if ll.exists() else ''), r.stderr


class DiscardUnify(unittest.TestCase):
    def test_fur_nested_return_and_second_discard_unified(self):
        guarded, _ = dmsh_rewrite.blend_zero(FUR)
        cleaned, k1 = discard_outputs(guarded)
        self.assertEqual(k1, 2)
        out, k2 = discard_unify(cleaned)
        self.assertEqual(k2, 2)
        self.assertIn('    bool dm_disc = false;\n', out)
        self.assertIn('    dm_disc |= (_146);\n', out)
        self.assertIn('    dm_disc |= (!_212);\n', out)
        self.assertEqual(out.count('discard_fragment();'), 1)
        self.assertEqual(out.count('return out;'), 2)
        self.assertIn('    if (dm_disc)\n    {\n        discard_fragment();\n        return out;\n    }\n', out)
        # Intervening implicit-LOD sample stays outside any discard branch (quad derivatives preserved)
        self.assertLess(out.index('t0.sample(s0, in.m_37.xy + float2(0.1, 0.2))'), out.index('discard_fragment();'))
        # Idempotent
        self.assertEqual(discard_unify(out), (out, 0))
        res = metal_air(out)
        if res is not None:
            rc, ir, err = res
            self.assertEqual(rc, 0, err)
            self.assertEqual(ir.count('call void @air.discard_fragment()'), 1)
            self.assertNotIn('warning:', err)

    def test_standalone_without_prior_discard_outputs(self):
        out, k = discard_unify(FUR)
        self.assertEqual(k, 2)
        self.assertEqual(out.count('discard_fragment();'), 1)
        self.assertEqual(out.count('return out;'), 2)
        self.assertNotIn('out.m_46.x = 0.0;', out)

    def test_dither_two_top_level_discards_with_intervening_branch(self):
        out, k = discard_unify(DITHER)
        self.assertEqual(k, 2)
        self.assertEqual(out.count('discard_fragment();'), 1)
        self.assertEqual(out.count('return out;'), 2)
        self.assertIn('    dm_disc |= (!_167);\n', out)
        self.assertIn('    dm_disc |= (_333);\n', out)
        res = metal_air(out)
        if res is not None:
            rc, ir, err = res
            self.assertEqual(rc, 0, err)
            self.assertEqual(ir.count('call void @air.discard_fragment()'), 1)

    def test_last_discard_without_early_return_emits_single_end_discard(self):
        # Second discard has no early return of its own: single discard placed before final return (before dm_blend0).
        src = DITHER.replace('    if (_333)\n    {\n        return out;\n    }\n', '')
        guarded, _ = dmsh_rewrite.blend_zero(src)
        out, k = discard_unify(guarded)
        self.assertEqual(k, 2)
        self.assertEqual(out.count('discard_fragment();'), 1)
        self.assertEqual(out.count('return out;'), 1)
        self.assertIn('    if (dm_disc)\n    {\n        discard_fragment();\n    }\n    dm_blend0(out, dm_blend);\n    return out;\n', out)
        res = metal_air(out)
        if res is not None:
            rc, _, err = res
            self.assertEqual(rc, 0, err)

    def test_single_discard_is_left_untouched(self):
        single = DITHER.replace('    if (_333)\n    {\n        discard_fragment();\n    }\n    if (_333)\n    {\n        return out;\n    }\n', '')
        self.assertEqual(discard_unify(single), (single, 0))

    def test_no_discarded_early_return_is_left_untouched(self):
        no_early = DITHER.replace('    if (!_167)\n    {\n        return out;\n    }\n', '').replace(
            '    if (_333)\n    {\n        return out;\n    }\n', '')
        self.assertEqual(discard_unify(no_early), (no_early, 0))

    def test_nested_discard_or_else_clause_is_left_untouched(self):
        nested = DITHER.replace('    if (!_167)\n    {\n        discard_fragment();\n    }\n',
                                '    if (gl_FragCoord.y > 0.0)\n    {\n        if (!_167)\n        {\n            discard_fragment();\n        }\n    }\n')
        self.assertEqual(discard_unify(nested), (nested, 0))
        with_else = DITHER.replace('    if (!_167)\n    {\n        discard_fragment();\n    }\n',
                                   '    if (!_167)\n    {\n        discard_fragment();\n    }\n    else\n    {\n    }\n')
        self.assertEqual(discard_unify(with_else), (with_else, 0))

    def test_unsafe_intervening_code_is_left_untouched(self):
        # Loop between discards
        with_loop = DITHER.replace('    float _240 = gl_FragCoord.y;\n', '    float _240 = gl_FragCoord.y;\n    for (int i = 0; i < 2; i++) { _240 += 1.0; }\n')
        self.assertEqual(discard_unify(with_loop), (with_loop, 0))
        # Side-effecting write / atomic / storage buffer store between discards
        with_atomic = DITHER.replace('    float _240 = gl_FragCoord.y;\n', '    float _240 = gl_FragCoord.y;\n    atomic_fetch_add_explicit((device atomic_uint*)0, 1u, memory_order_relaxed);\n')
        self.assertEqual(discard_unify(with_atomic), (with_atomic, 0))
        with_ssbo = DITHER.replace('    float _240 = gl_FragCoord.y;\n', '    float _240 = gl_FragCoord.y;\n    (*spvDescriptorSet0.fp_s0)._m0[0] = 1u;\n')
        self.assertEqual(discard_unify(with_ssbo), (with_ssbo, 0))
        # Live early return between discards
        with_live_ret = DITHER.replace('    float _240 = gl_FragCoord.y;\n',
                                       '    float _240 = gl_FragCoord.y;\n    if (gl_FragCoord.w > 0.5)\n    {\n        out.m_46 = float4(1.0);\n        return out;\n    }\n')
        self.assertEqual(discard_unify(with_live_ret), (with_live_ret, 0))
        # Live `out.` write between discards
        with_out = DITHER.replace('    float _240 = gl_FragCoord.y;\n', '    out.m_46.x = 1.0;\n    float _240 = gl_FragCoord.y;\n')
        self.assertEqual(discard_unify(with_out), (with_out, 0))
        # Reassigned predicate
        reassigned = DITHER.replace('    bool _167 = gl_FragCoord.x > 4.0;\n', '    bool _167 = gl_FragCoord.x > 4.0;\n    _167 = gl_FragCoord.y > 4.0;\n')
        self.assertEqual(discard_unify(reassigned), (reassigned, 0))
        # Shared body already split
        shared = dmsh_side.shared_body(FUR)
        self.assertIsNotNone(shared)
        self.assertEqual(discard_unify(shared), (shared, 0))


if __name__ == '__main__':
    unittest.main()
