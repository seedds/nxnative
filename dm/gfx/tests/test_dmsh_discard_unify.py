#!/usr/bin/env python3
"""Top-level conditional discards unified/deferred into non-short-circuit `dm_disc` branches (dmsh_rewrite.py discard_unify).
Covers two problems in one pass:
1. NVIDIA -> Metal quad-derivative semantics (GitHub #4115, Kirby and the Forgotten Land Switch 2 Edition `26de0f5404a32171`):
   Maxwell/Ampere pixel shaders emit `KIL` + conditional `EXIT` before implicit-LOD `.sample()` or `dfdx`/`dfdy`/`fwidth`.
   In Metal (both Metal 3 and Metal 4), `discard_fragment()` demotes to a helper lane while `return` exits control flow,
   making implicit LOD undefined in 2x2 quads split across the discard edge (thin black lines along decal edges).
2. Apple Metal 4 GPU compiler defect (MTL4Compiler / AGXMetalG16* on Apple M4 Pro/Max, macOS 27.2-27.2.1, Metal 32023.922,
   GitHub #1723): optimizing (-O1/-O2) fragment shaders with multiple conditional `discard_fragment();` / early-return branches
   leaks black `out = 0` pixels and wedges the M4 shader cores.
3. Apple Metal / AGX helper-lane loop hang (metal -O1 + applegpu-nt on M1 Pro / M2 / M6, iPadOS 26.7 / macOS 27.3, Metal 3 & 4,
   GitHub #4513, Hyrule Warriors: Age of Imprisonment `02e49c189b769074`): a conditional `discard_fragment()` before a loop with a
   convergent op inside or after the loop lets -O1 delete the loop guard while AGX keeps discarded helper lanes running through
   the loop, spinning 2^32 iterations on `cnt == 0` helper lanes.

Run with DMSH_TEST_GPU=1 on a Mac to also compile and rasterize synthetic shaders on Metal 3 and Metal 4, verifying both split
2x2 edge quads (0 dark-mip artifacts) and discard-before-loop-with-convergent-op shaders (exact outputs, 0 GPU hangs)."""
import os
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
        # simd_is_helper_thread() between discard and sample fails closed (moving discard_fragment would flip its value)
        helper_query = HEAD + '''struct main0_out
{
    float4 m_46 [[color(0)]];
};

fragment main0_out main0(float4 gl_FragCoord [[position]], texture2d<float> t0 [[texture(0)]], sampler s0 [[sampler(0)]])
{
    main0_out out = {};
    bool _10 = gl_FragCoord.x < 10.0;
    if (_10)
    {
        discard_fragment();
    }
    if (_10)
    {
        return out;
    }
    bool _11 = simd_is_helper_thread();
    float4 _20 = t0.sample(s0, gl_FragCoord.xy * 0.01);
    out.m_46 = _11 ? float4(0.0) : _20;
    return out;
}
'''
        self.assertEqual(discard_unify(helper_query), (helper_query, 0))

    def test_kirby_decal_prefix_before_nested_discard(self):
        # Kirby Switch 2 Edition 26de0f5404a32171 shape: 3 box-clip discards before implicit-LOD sample,
        # 1 top-level alpha discard after sample, and 1 nested discard after that.
        src = HEAD + '''struct main0_out
{
    float4 m_46 [[color(0)]];
};

fragment main0_out main0(float4 gl_FragCoord [[position]], texture2d<float> t0 [[texture(0)]], sampler s0 [[sampler(0)]])
{
    main0_out out = {};
    float2 _10 = (gl_FragCoord.xy - float2(31.0, 31.0)) / float2(64.0, 64.0);
    bool _20 = _10.x < 0.0;
    if (_20)
    {
        discard_fragment();
    }
    if (_20)
    {
        return out;
    }
    bool _21 = _10.y < 0.0;
    if (_21)
    {
        discard_fragment();
    }
    if (_21)
    {
        return out;
    }
    bool _22 = gl_FragCoord.z > 0.9;
    if (_22)
    {
        discard_fragment();
    }
    if (_22)
    {
        return out;
    }
    float4 _30 = t0.sample(s0, _10);
    bool _31 = _30.x < 0.01;
    if (_31)
    {
        discard_fragment();
    }
    if (_31)
    {
        return out;
    }
    if (gl_FragCoord.w > 0.5)
    {
        if (_30.y < 0.5)
        {
            discard_fragment();
        }
        if (_30.y < 0.5)
        {
            return out;
        }
    }
    out.m_46 = float4(0.0, 0.0, 0.0, _30.x);
    return out;
}
'''
        guarded, _ = dmsh_rewrite.blend_zero(src)
        cleaned, _ = discard_outputs(guarded)
        out, k = discard_unify(cleaned)
        self.assertEqual(k, 4)
        self.assertEqual(out.count('discard_fragment();'), 2)   # 1 unified prefix + 1 untouched nested discard
        self.assertLess(out.index('t0.sample(s0, _10)'), out.index('discard_fragment();'))
        self.assertIn('    dm_disc |= (_20);\n', out)
        self.assertIn('    dm_disc |= (_21);\n', out)
        self.assertIn('    dm_disc |= (_22);\n', out)
        self.assertIn('    dm_disc |= (_31);\n', out)
        self.assertEqual(discard_unify(out), (out, 0))
        res = metal_air(out)
        if res is not None:
            rc, _, err = res
            self.assertEqual(rc, 0, err)
            self.assertNotIn('warning:', err)

    def test_single_and_multi_discards_all_before_implicit_lod_sample_deferred_past_sample(self):
        # Single discard before implicit-LOD sample, followed by a loop (must exit after sample and before loop)
        single_src = HEAD + '''struct main0_out
{
    float4 m_46 [[color(0)]];
};

fragment main0_out main0(float4 gl_FragCoord [[position]], texture2d<float> t0 [[texture(0)]], sampler s0 [[sampler(0)]])
{
    main0_out out = {};
    float2 _10 = (gl_FragCoord.xy - float2(31.0, 31.0)) / float2(64.0, 64.0);
    bool _20 = _10.x < 0.0;
    if (_20)
    {
        discard_fragment();
    }
    if (_20)
    {
        return out;
    }
    float4 _30 = t0.sample(s0, _10);
    for (int i = 0; i < 4; i++)
    {
        _30.x += 0.1;
    }
    out.m_46 = _30;
    return out;
}
'''
        out, k = discard_unify(single_src)
        self.assertEqual(k, 1)
        self.assertEqual(out.count('discard_fragment();'), 1)
        self.assertLess(out.index('t0.sample(s0, _10)'), out.index('discard_fragment();'))
        self.assertLess(out.index('discard_fragment();'), out.index('for (int i = 0;'))
        self.assertEqual(discard_unify(out), (out, 0))
        res = metal_air(out)
        if res is not None:
            rc, _, err = res
            self.assertEqual(rc, 0, err)

        # Three top-level discards ALL before implicit-LOD sample (no discard after sample): exit must move AFTER sample
        multi_before = single_src.replace(
            '    float4 _30 = t0.sample(s0, _10);\n',
            '    bool _21 = _10.y < 0.0;\n    if (_21)\n    {\n        discard_fragment();\n    }\n'
            '    if (_21)\n    {\n        return out;\n    }\n'
            '    bool _22 = _10.x > 1.0;\n    if (_22)\n    {\n        discard_fragment();\n    }\n'
            '    if (_22)\n    {\n        return out;\n    }\n'
            '    float4 _30 = t0.sample(s0, _10);\n'
        )
        out2, k2 = discard_unify(multi_before)
        self.assertEqual(k2, 3)
        self.assertEqual(out2.count('discard_fragment();'), 1)
        self.assertLess(out2.index('t0.sample(s0, _10)'), out2.index('discard_fragment();'))
        self.assertLess(out2.index('discard_fragment();'), out2.index('for (int i = 0;'))

    def test_explicit_vs_implicit_lod_and_convergent_variants(self):
        tmpl = HEAD + '''struct main0_out
{
    float4 m_46 [[color(0)]];
};

fragment main0_out main0(float4 gl_FragCoord [[position]], texture2d<float> t0 [[texture(0)]], depth2d<float> d0 [[texture(1)]], sampler s0 [[sampler(0)]])
{
    main0_out out = {};
    float2 _10 = gl_FragCoord.xy * 0.01;
    bool _20 = _10.x < 0.5;
    if (_20)
    {
        discard_fragment();
    }
    if (_20)
    {
        return out;
    }
    SAMPLE_LINE
    out.m_46 = _30;
    return out;
}
'''
        # Explicit LOD / gradient on a single-discard shader: NOT convergent -> untouched
        for line in (
            'float4 _30 = t0.sample(s0, _10, level(0.0));',
            'float4 _30 = t0.sample(s0, _10, gradient2d(float2(0.01, 0.0), float2(0.0, 0.01)));',
        ):
            src = tmpl.replace('SAMPLE_LINE', line)
            self.assertEqual(discard_unify(src), (src, 0), line)
        # Implicit LOD (plain, bias, min_lod_clamp, nested explicit inside implicit, sample_compare), lod query, derivatives: deferred
        for line in (
            'float4 _30 = t0.sample(s0, _10);',
            'float4 _30 = t0.sample(s0, _10, bias(0.5));',
            'float4 _30 = t0.sample(s0, _10, min_lod_clamp(0.0));',
            'float4 _30 = t0.sample(s0, _10 + float2(t0.sample(s0, _10, level(0.0)).x, 0.0));',
            'float4 _30 = float4(d0.sample_compare(s0, _10, 0.5));',
            'float4 _30 = float4(t0.calculate_clamped_lod(s0, _10));',
            'float4 _30 = float4(dfdx(_10.x), dfdy(_10.y), fwidth(_10.x), 1.0);',
        ):
            src = tmpl.replace('SAMPLE_LINE', line)
            out, k = discard_unify(src)
            self.assertEqual(k, 1, line)
            self.assertLess(out.index(line), out.index('discard_fragment();'), line)

    def test_border_emu_and_helper_convergent_ops(self):
        # border_emu wraps implicit-LOD sample in dm_bs(...): still detected; explicit level(0.0) in dm_bs: ignored
        src = HEAD + '''struct spvDescriptorSetBuffer0
{
    texture2d<float> fp_t0 [[id(0)]];
    sampler fp_s0 [[id(1)]];
};

struct main0_out
{
    float4 m_46 [[color(0)]];
};

fragment main0_out main0(constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]], float4 gl_FragCoord [[position]])
{
    main0_out out = {};
    float2 _10 = gl_FragCoord.xy * 0.01;
    bool _20 = _10.x < 0.5;
    if (_20)
    {
        discard_fragment();
    }
    if (_20)
    {
        return out;
    }
    float4 _30 = spvDescriptorSet0.fp_t0.sample(spvDescriptorSet0.fp_s0, _10);
    out.m_46 = _30;
    return out;
}
'''
        bordered = dmsh_rewrite.border_emu(src)
        self.assertIn('dm_bs(', bordered)
        out, k = discard_unify(bordered)
        self.assertEqual(k, 1)
        self.assertLess(out.index('dm_bs('), out.index('discard_fragment();'))
        # Explicit level(0.0) with border_emu stays untouched
        bordered_lod = dmsh_rewrite.border_emu(src.replace(', _10);', ', _10, level(0.0));'))
        self.assertIn('dm_bs(', bordered_lod)
        self.assertEqual(discard_unify(bordered_lod), (bordered_lod, 0))

        # User helper function containing an implicit-LOD sample is recognized as convergent
        helper_src = HEAD + '''static inline __attribute__((always_inline)) float4 _99(texture2d<float> t, sampler s, float2 uv)
{
    return t.sample(s, uv);
}

struct main0_out
{
    float4 m_46 [[color(0)]];
};

fragment main0_out main0(float4 gl_FragCoord [[position]], texture2d<float> t0 [[texture(0)]], sampler s0 [[sampler(0)]])
{
    main0_out out = {};
    bool _20 = gl_FragCoord.x < 10.0;
    if (_20)
    {
        discard_fragment();
    }
    if (_20)
    {
        return out;
    }
    float4 _30 = _99(t0, s0, gl_FragCoord.xy * 0.01);
    out.m_46 = _30;
    return out;
}
'''
        out_h, kh = discard_unify(helper_src)
        self.assertEqual(kh, 1)
        self.assertLess(out_h.index('_99(t0, s0,'), out_h.index('discard_fragment();'))

    def test_if_else_sample_and_direct_out_sample_and_void_main0(self):
        # Implicit-LOD sample inside `if (...) { ... } else { ... }`: exit must go AFTER the entire if/else chain
        if_else_src = HEAD + '''struct main0_out
{
    float4 m_46 [[color(0)]];
};

fragment main0_out main0(float4 gl_FragCoord [[position]], texture2d<float> t0 [[texture(0)]], sampler s0 [[sampler(0)]])
{
    main0_out out = {};
    bool _20 = gl_FragCoord.x < 10.0;
    if (_20)
    {
        discard_fragment();
    }
    if (_20)
    {
        return out;
    }
    float4 _30 = float4(0.0);
    if (gl_FragCoord.y > 10.0)
    {
        _30 = t0.sample(s0, gl_FragCoord.xy * 0.01);
    }
    else
    {
        _30 = float4(1.0);
    }
    out.m_46 = _30;
    return out;
}
'''
        out_ie, k_ie = discard_unify(if_else_src)
        self.assertEqual(k_ie, 1)
        self.assertLess(out_ie.index('_30 = float4(1.0);'), out_ie.index('discard_fragment();'))
        res = metal_air(out_ie)
        if res is not None:
            rc, _, err = res
            self.assertEqual(rc, 0, err)

        # Direct `out.m_46 = t0.sample(...)` followed by dm_blend0 + return out: Case 3 end discard before dm_blend0
        direct_out = HEAD + '''struct main0_out
{
    float4 m_46 [[color(0)]];
};

fragment main0_out main0(float4 gl_FragCoord [[position]], texture2d<float> t0 [[texture(0)]], sampler s0 [[sampler(0)]])
{
    main0_out out = {};
    bool _20 = gl_FragCoord.x < 10.0;
    if (_20)
    {
        discard_fragment();
    }
    if (_20)
    {
        return out;
    }
    out.m_46 = t0.sample(s0, gl_FragCoord.xy * 0.01);
    return out;
}
'''
        guarded, _ = dmsh_rewrite.blend_zero(direct_out)
        cleaned, _ = discard_outputs(guarded)
        out_do, k_do = discard_unify(cleaned)
        self.assertEqual(k_do, 1)
        self.assertEqual(out_do.count('return out;'), 1)
        self.assertIn('    if (dm_disc)\n    {\n        discard_fragment();\n    }\n    dm_blend0(out, dm_blend);\n    return out;\n', out_do)
        res = metal_air(out_do)
        if res is not None:
            rc, _, err = res
            self.assertEqual(rc, 0, err)

        # Depth-only `fragment void main0(...)` shader with discard + `return;` before implicit-LOD sample
        void_src = HEAD + '''fragment void main0(float4 gl_FragCoord [[position]], texture2d<float> t0 [[texture(0)]], sampler s0 [[sampler(0)]])
{
    bool _20 = gl_FragCoord.x < 10.0;
    if (_20)
    {
        discard_fragment();
    }
    if (_20)
    {
        return;
    }
    float4 _30 = t0.sample(s0, gl_FragCoord.xy * 0.01);
    bool _31 = _30.w < 0.5;
    if (_31)
    {
        discard_fragment();
    }
}
'''
        out_v, k_v = discard_unify(void_src)
        self.assertEqual(k_v, 2)
        self.assertEqual(out_v.count('discard_fragment();'), 1)
        self.assertIn('    bool dm_disc = false;\n', out_v)
        self.assertLess(out_v.index('t0.sample(s0,'), out_v.index('discard_fragment();'))
        res = metal_air(out_v)
        if res is not None:
            rc, _, err = res
            self.assertEqual(rc, 0, err)

    def test_multi_segment_around_side_effect_and_loop(self):
        # Two segments separated by a hard side-effect barrier stay independent with one exit each.
        se_src = HEAD + '''struct S { uint _m0[4]; };
struct main0_out
{
    float4 m_46 [[color(0)]];
};

fragment main0_out main0(float4 gl_FragCoord [[position]], texture2d<float> t0 [[texture(0)]], sampler s0 [[sampler(0)]], device S* sb [[buffer(0)]])
{
    main0_out out = {};
    bool _10 = gl_FragCoord.x < 10.0;
    if (_10)
    {
        discard_fragment();
    }
    if (_10)
    {
        return out;
    }
    float4 _20 = t0.sample(s0, gl_FragCoord.xy * 0.01);
    (*sb)._m0[0] = 1u;
    bool _30 = _20.x < 0.5;
    if (_30)
    {
        discard_fragment();
    }
    if (_30)
    {
        return out;
    }
    float4 _40 = t0.sample(s0, gl_FragCoord.yx * 0.01);
    out.m_46 = _20 + _40;
    return out;
}
'''
        out_se, k_se = discard_unify(se_src)
        self.assertEqual(k_se, 2)
        self.assertEqual(out_se.count('bool dm_disc = false;'), 1)
        self.assertEqual(out_se.count('discard_fragment();'), 2)
        store_pos = out_se.index('(*sb)._m0[0] = 1u;')
        first_disc = out_se.index('discard_fragment();')
        second_disc = out_se.index('discard_fragment();', first_disc + 1)
        self.assertLess(out_se.index('t0.sample(s0, gl_FragCoord.xy * 0.01)'), first_disc)
        self.assertLess(first_disc, store_pos)
        self.assertLess(out_se.index('t0.sample(s0, gl_FragCoord.yx * 0.01)'), second_disc)
        res = metal_air(out_se)
        if res is not None:
            rc, _, err = res
            self.assertEqual(rc, 0, err)

        # When a loop sits between a discard and a later convergent op, the whole loop-convergent region is wrapped
        # in SIMD-uniform `if (!simd_all(dm_disc))` + `if (!dm_disc)` with a single trailing `discard_fragment();`.
        loop_src = HEAD + '''struct main0_out
{
    float4 m_46 [[color(0)]];
};

fragment main0_out main0(float4 gl_FragCoord [[position]], texture2d<float> t0 [[texture(0)]], sampler s0 [[sampler(0)]])
{
    main0_out out = {};
    bool _10 = gl_FragCoord.x < 10.0;
    if (_10)
    {
        discard_fragment();
    }
    if (_10)
    {
        return out;
    }
    float4 _20 = t0.sample(s0, gl_FragCoord.xy * 0.01);
    for (int i = 0; i < 2; i++)
    {
        _20.x += 0.1;
    }
    bool _30 = _20.x < 0.5;
    if (_30)
    {
        discard_fragment();
    }
    if (_30)
    {
        return out;
    }
    float4 _40 = t0.sample(s0, gl_FragCoord.yx * 0.01);
    out.m_46 = _20 + _40;
    return out;
}
'''
        out, k = discard_unify(loop_src)
        self.assertEqual(k, 2)
        self.assertEqual(out.count('bool dm_disc = false;'), 1)
        self.assertEqual(out.count('if (!simd_all(dm_disc))'), 1)
        self.assertEqual(out.count('if (!dm_disc)'), 1)
        self.assertEqual(out.count('discard_fragment();'), 1)
        self.assertLess(out.index('if (!simd_all(dm_disc))'), out.index('for (int i = 0;'))
        self.assertLess(out.index('t0.sample(s0, gl_FragCoord.yx * 0.01)'), out.index('if (!dm_disc)'))
        self.assertLess(out.index('if (!dm_disc)'), out.index('out.m_46 = _20 + _40;'))
        self.assertLess(out.index('out.m_46 = _20 + _40;'), out.index('discard_fragment();'))
        self.assertEqual(discard_unify(out), (out, 0))
        res = metal_air(out)
        if res is not None:
            rc, ir, err = res
            self.assertEqual(rc, 0, err)
            self.assertEqual(ir.count('call void @air.discard_fragment()'), 1)

    def test_spv_quad_and_discard_before_loop_convergent_shapes(self):
        # Hyrule Warriors 02e49c189b769074 shape: two discards+returns before a dynamic do-while loop guarded by
        # `cnt > 0u`, followed by spvQuadBroadcast + implicit-LOD sample, with blend_zero + discard_outputs + discard_late.
        hw_src = HEAD + '''template<typename T>
inline T spvQuadBroadcast(T value, uint lane)
{
    return quad_broadcast(value, lane);
}

struct main0_out
{
    float4 m_69 [[color(0)]];
};

fragment main0_out main0(float4 gl_FragCoord [[position]], device const uint* counts [[buffer(0)]], device const float* data [[buffer(1)]])
{
    main0_out out = {};
    uint idx = uint(gl_FragCoord.x) + uint(gl_FragCoord.y) * 16u;
    uint _193 = counts[idx];
    bool _199 = _193 != 0u;
    if (!_199)
    {
        discard_fragment();
    }
    if (!_199)
    {
        out.m_69.x = 0.0;
        return out;
    }
    bool _278 = gl_FragCoord.y < 15.0;
    if (!_278)
    {
        discard_fragment();
    }
    if (!_278)
    {
        out.m_69.x = 0.0;
        return out;
    }
    float acc = 0.0;
    if (_193 > 0u)
    {
        uint i = 0u;
        do
        {
            acc += data[i & 255u];
            i++;
        } while (!(i >= _193));
    }
    float q = spvQuadBroadcast(acc, 3u);
    out.m_69 = float4(acc + q, 0.0, 0.0, 1.0);
    return out;
}
'''
        guarded, _ = dmsh_rewrite.blend_zero(hw_src)
        cleaned, k1 = discard_outputs(guarded)
        self.assertEqual(k1, 2)
        out, k2 = discard_unify(cleaned)
        self.assertEqual(k2, 2)
        self.assertEqual(dmsh_rewrite.discard_late(out), (out, 0))
        self.assertEqual(discard_unify(out), (out, 0))
        self.assertEqual(out.count('discard_fragment();'), 1)
        self.assertEqual(out.count('if (!simd_all(dm_disc))'), 1)
        self.assertEqual(out.count('if (!dm_disc)'), 1)
        self.assertLess(out.index('dm_disc |= (!_278);'), out.index('if (!simd_all(dm_disc))'))
        self.assertLess(out.index('if (!simd_all(dm_disc))'), out.index('if (_193 > 0u)'))
        self.assertLess(out.index('spvQuadBroadcast(acc, 3u)'), out.index('if (!dm_disc)'))
        self.assertLess(out.index('dm_blend0(out, dm_blend);'), out.index('discard_fragment();'))
        res = metal_air(out)
        if res is not None:
            rc, ir, err = res
            self.assertEqual(rc, 0, err)
            self.assertEqual(ir.count('call void @air.discard_fragment()'), 1)
            self.assertIn('@air.simd_all(', ir)

        # Single discard before a loop with implicit-LOD sample INSIDE the loop, plus a live early return after it
        # (Hyrule Warriors 571bd36ff261b193 / sample_inside_loop shape).
        in_loop_live_ret = HEAD + '''struct main0_out
{
    float4 m_46 [[color(0)]];
};

fragment main0_out main0(float4 gl_FragCoord [[position]], device const uint* counts [[buffer(0)]], texture2d<float> t0 [[texture(0)]], sampler s0 [[sampler(0)]])
{
    main0_out out = {};
    uint cnt = counts[uint(gl_FragCoord.x) & 15u];
    bool _10 = cnt == 0u;
    if (_10)
    {
        discard_fragment();
    }
    if (_10)
    {
        return out;
    }
    float acc = 0.0;
    if (cnt > 0u)
    {
        uint i = 0u;
        do
        {
            acc += t0.sample(s0, gl_FragCoord.xy * 0.01 + float2(float(i) * 0.01)).x;
            i++;
        } while (!(i >= cnt));
    }
    if (gl_FragCoord.y > 8.0)
    {
        out.m_46 = float4(acc + 1.0, 0.0, 0.0, 1.0);
        return out;
    }
    out.m_46 = float4(acc, 0.0, 0.0, 1.0);
    return out;
}
'''
        out_il, k_il = discard_unify(in_loop_live_ret)
        self.assertEqual(k_il, 1)
        self.assertEqual(out_il.count('discard_fragment();'), 1)
        self.assertLess(out_il.index('if (!simd_all(dm_disc))'), out_il.index('do'))
        self.assertLess(out_il.index('while (!(i >= cnt));'), out_il.index('if (!dm_disc)'))
        self.assertLess(out_il.index('if (!dm_disc)'), out_il.index('if (gl_FragCoord.y > 8.0)'))
        res = metal_air(out_il)
        if res is not None:
            rc, ir, err = res
            self.assertEqual(rc, 0, err)
            self.assertEqual(ir.count('call void @air.discard_fragment()'), 1)

        # Bare discard (no early return) before loop + quad op, and void shader without trailing `return;`.
        bare_void = HEAD + '''fragment void main0(float4 gl_FragCoord [[position]], device const uint* counts [[buffer(0)]], texture2d<float> t0 [[texture(0)]], sampler s0 [[sampler(0)]])
{
    uint cnt = counts[uint(gl_FragCoord.x) & 15u];
    bool _10 = cnt == 0u;
    if (_10)
    {
        discard_fragment();
    }
    float acc = 0.0;
    if (cnt > 0u)
    {
        uint i = 0u;
        do
        {
            acc += t0.sample(s0, gl_FragCoord.xy * 0.01).x;
            i++;
        } while (!(i >= cnt));
    }
}
'''
        out_bv, k_bv = discard_unify(bare_void)
        self.assertEqual(k_bv, 1)
        self.assertEqual(out_bv.count('discard_fragment();'), 1)
        self.assertIn('        return;\n    }\n    }\n    discard_fragment();\n    return;\n', out_bv)
        res = metal_air(out_bv)
        if res is not None:
            rc, _, err = res
            self.assertEqual(rc, 0, err)

        # Two discards separated by a loop, followed by another loop and a convergent op (2024d1a327023e37 shape):
        # opens two nested `if (!simd_all(dm_disc))` guards and still emits a single trailing `discard_fragment();`.
        two_loop = HEAD + '''struct main0_out
{
    float4 m_46 [[color(0)]];
};

fragment main0_out main0(float4 gl_FragCoord [[position]], device const uint* counts [[buffer(0)]], texture2d<float> t0 [[texture(0)]], sampler s0 [[sampler(0)]])
{
    main0_out out = {};
    uint cnt = counts[uint(gl_FragCoord.x) & 15u];
    bool _10 = cnt == 0u;
    if (_10)
    {
        discard_fragment();
    }
    if (_10)
    {
        return out;
    }
    float acc = 0.0;
    for (uint i = 0u; i < cnt; i++)
    {
        acc += 1.0;
    }
    bool _20 = acc < 0.5;
    if (_20)
    {
        discard_fragment();
    }
    if (_20)
    {
        return out;
    }
    for (uint j = 0u; j < cnt; j++)
    {
        acc += 2.0;
    }
    float4 _30 = t0.sample(s0, gl_FragCoord.xy * 0.01);
    out.m_46 = _30 + float4(acc);
    return out;
}
'''
        out_tl, k_tl = discard_unify(two_loop)
        self.assertEqual(k_tl, 2)
        self.assertEqual(out_tl.count('if (!simd_all(dm_disc))'), 2)
        self.assertEqual(out_tl.count('if (!dm_disc)'), 1)
        self.assertEqual(out_tl.count('discard_fragment();'), 1)
        res = metal_air(out_tl)
        if res is not None:
            rc, ir, err = res
            self.assertEqual(rc, 0, err)
            self.assertEqual(ir.count('call void @air.discard_fragment()'), 1)

        # Fail-closed: storage-buffer write between loop and convergent op prevents loop-wrap
        with_store = in_loop_live_ret.replace(
            '            acc += t0.sample(s0, gl_FragCoord.xy * 0.01 + float2(float(i) * 0.01)).x;\n',
            '            acc += 1.0;\n'
        ).replace(
            '    if (gl_FragCoord.y > 8.0)\n',
            '    atomic_fetch_add_explicit((device atomic_uint*)0, 1u, memory_order_relaxed);\n'
            '    acc += t0.sample(s0, gl_FragCoord.xy * 0.01).x;\n'
            '    if (gl_FragCoord.y > 8.0)\n'
        )
        self.assertEqual(discard_unify(with_store), (with_store, 0))

        # Fail-closed: single discard + spvQuadBroadcast without loop is still deferred (not loop-wrapped)
        no_loop_quad = hw_src.replace(
            '    if (_193 > 0u)\n    {\n        uint i = 0u;\n        do\n        {\n            acc += data[i & 255u];\n            i++;\n        } while (!(i >= _193));\n    }\n',
            '    acc = data[_193 & 255u];\n'
        )
        out_nlq, k_nlq = discard_unify(no_loop_quad)
        self.assertEqual(k_nlq, 2)
        self.assertNotIn('simd_all', out_nlq)
        self.assertLess(out_nlq.index('spvQuadBroadcast(acc, 3u)'), out_nlq.index('discard_fragment();'))

    @unittest.skipUnless(os.environ.get('DMSH_TEST_GPU') == '1' and shutil.which('xcrun'), 'set DMSH_TEST_GPU=1 on macOS to run Metal GPU test')
    def test_gpu_discard_before_loop_convergent_metal3_and_metal4(self):
        # Synthetic Apple AGX helper-lane loop-hang pattern (#4513): split 2x2 quads where even lanes have cnt == 0
        # (discarded) and odd lanes have cnt == 2, followed by a dynamic do-while loop and a convergent op
        # (spvQuadBroadcast, dfdx, implicit-LOD sample, or inside-loop implicit-LOD sample).
        # Verifies discard_unify output runs with 0 GPU errors and exact pixel values on both Metal 3 and Metal 4.
        cases = {}
        tmpl = HEAD + '''template<typename T>
inline T spvQuadBroadcast(T value, uint lane)
{
    return quad_broadcast(value, lane);
}

struct main0_out
{
    float4 m_46 [[color(0)]];
};

fragment main0_out main0(float4 gl_FragCoord [[position]], device const uint* counts [[buffer(0)]], device const float* data [[buffer(1)]], texture2d<float> t0 [[texture(0)]], sampler s0 [[sampler(0)]])
{
    main0_out out = {};
    uint idx = uint(gl_FragCoord.x) + uint(gl_FragCoord.y) * 16u;
    uint cnt = counts[idx];
    bool _10 = cnt == 0u;
    if (_10)
    {
        discard_fragment();
    }
    if (_10)
    {
        return out;
    }
    float acc = 0.0;
    if (cnt > 0u)
    {
        uint i = 0u;
        do
        {
            BODY_LINE
            i++;
        } while (!(i >= cnt));
    }
    CONV_LINE
    return out;
}
'''
        cases['quad_after'] = (
            tmpl.replace('BODY_LINE', 'acc += data[i & 255u];')
                .replace('CONV_LINE', 'float q = spvQuadBroadcast(acc, 3u);\n    out.m_46 = float4(acc + q, 0.0, 0.0, 1.0);'),
            1.50,
        )
        cases['dfdx_after'] = (
            tmpl.replace('BODY_LINE', 'acc += data[i & 255u];')
                .replace('CONV_LINE', 'float d = dfdx(acc);\n    out.m_46 = float4(acc + d, 0.0, 0.0, 1.0);'),
            1.50,
        )
        cases['sample_after'] = (
            tmpl.replace('BODY_LINE', 'acc += data[i & 255u];')
                .replace('CONV_LINE', 'float s = t0.sample(s0, gl_FragCoord.xy * 0.0625).x;\n    out.m_46 = float4(acc + s, 0.0, 0.0, 1.0);'),
            0.75,
        )
        cases['sample_inside'] = (
            tmpl.replace('BODY_LINE', 'acc += t0.sample(s0, gl_FragCoord.xy * 0.0625 + float2(float(i) * 0.01)).x + 0.5;')
                .replace('CONV_LINE', 'out.m_46 = float4(acc, 0.0, 0.0, 1.0);'),
            1.00,
        )
        vs_src = '''#include <metal_stdlib>
using namespace metal;
vertex float4 full_vs(uint vid [[vertex_id]])
{
    float2 p = float2((vid == 1) ? 3.0 : -1.0, (vid == 2) ? 3.0 : -1.0);
    return float4(p, 0.5, 1.0);
}
'''
        runner_m = r'''#import <Metal/Metal.h>
#include <math.h>
#include <stdio.h>

static int run_one(id<MTLDevice> dev, id<MTLCommandQueue> q, id<MTLRenderPipelineState> pso,
                   id<MTLBuffer> cntBuf, id<MTLBuffer> dataBuf, id<MTLTexture> tex, id<MTLSamplerState> smp,
                   float expected, const char *tag) {
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA32Float width:16 height:16 mipmapped:NO];
    td.storageMode = MTLStorageModeShared;
    td.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
    id<MTLTexture> rt = [dev newTextureWithDescriptor:td];
    MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor renderPassDescriptor];
    rp.colorAttachments[0].texture = rt;
    rp.colorAttachments[0].loadAction = MTLLoadActionClear;
    rp.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 0, 0);
    rp.colorAttachments[0].storeAction = MTLStoreActionStore;
    id<MTLCommandBuffer> cmd = [q commandBuffer];
    id<MTLRenderCommandEncoder> enc = [cmd renderCommandEncoderWithDescriptor:rp];
    [enc setRenderPipelineState:pso];
    [enc setFragmentBuffer:cntBuf offset:0 atIndex:0];
    [enc setFragmentBuffer:dataBuf offset:0 atIndex:1];
    [enc setFragmentTexture:tex atIndex:0];
    [enc setFragmentSamplerState:smp atIndex:0];
    [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
    [enc endEncoding];
    [cmd commit];
    [cmd waitUntilCompleted];
    if (cmd.error) { fprintf(stderr, "%s error: %s\n", tag, cmd.error.description.UTF8String); return 1; }
    float px[4 * 256];
    [rt getBytes:px bytesPerRow:16 * 16 fromRegion:MTLRegionMake2D(0, 0, 16, 16) mipmapLevel:0];
    for (int i = 0; i < 256; i++) {
        float r = px[i * 4 + 0], a = px[i * 4 + 3];
        if ((i & 1) == 0) {
            if (a != 0.0f) { fprintf(stderr, "%s discarded px %d leaked a=%f\n", tag, i, a); return 1; }
        } else {
            if (fabsf(r - expected) > 1e-3f || fabsf(a - 1.0f) > 1e-3f) {
                fprintf(stderr, "%s live px %d got r=%f a=%f want r=%f\n", tag, i, r, a, expected);
                return 1;
            }
        }
    }
    return 0;
}

int main(int argc, const char **argv) { @autoreleasepool {
    if (argc != 4) return 2;
    float expected = strtof(argv[3], NULL);
    id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
    if (!dev) return 77;
    NSError *err = nil;
    id<MTLLibrary> vlib = [dev newLibraryWithURL:[NSURL fileURLWithPath:@(argv[1])] error:&err];
    id<MTLLibrary> flib = [dev newLibraryWithURL:[NSURL fileURLWithPath:@(argv[2])] error:&err];
    id<MTLFunction> vs = [vlib newFunctionWithName:@"full_vs"];
    id<MTLFunction> fs = [flib newFunctionWithName:@"main0"];
    if (!vs || !fs) return 1;
    uint32_t counts[256]; float data[256];
    for (int i = 0; i < 256; i++) { counts[i] = (i & 1) ? 2u : 0u; data[i] = (float)(i + 1) * 0.25f; }
    id<MTLBuffer> cntBuf = [dev newBufferWithBytes:counts length:sizeof(counts) options:MTLResourceStorageModeShared];
    id<MTLBuffer> dataBuf = [dev newBufferWithBytes:data length:sizeof(data) options:MTLResourceStorageModeShared];
    MTLTextureDescriptor *sd = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA32Float width:16 height:16 mipmapped:YES];
    sd.usage = MTLTextureUsageShaderRead;
    id<MTLTexture> tex = [dev newTextureWithDescriptor:sd];
    MTLSamplerDescriptor *smpd = [MTLSamplerDescriptor new];
    smpd.minFilter = smpd.magFilter = MTLSamplerMinMagFilterLinear; smpd.mipFilter = MTLSamplerMipFilterLinear;
    id<MTLSamplerState> smp = [dev newSamplerStateWithDescriptor:smpd];
    id<MTLCommandQueue> q = [dev newCommandQueue];
    MTLRenderPipelineDescriptor *d3 = [MTLRenderPipelineDescriptor new];
    d3.vertexFunction = vs; d3.fragmentFunction = fs; d3.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA32Float;
    id<MTLRenderPipelineState> p3 = [dev newRenderPipelineStateWithDescriptor:d3 error:&err];
    if (!p3 || run_one(dev, q, p3, cntBuf, dataBuf, tex, smp, expected, "MTL3") != 0) return 1;
    if (@available(macOS 26.0, *)) {
        id<MTL4Compiler> c4 = [dev newCompilerWithDescriptor:[MTL4CompilerDescriptor new] error:&err];
        if (c4) {
            MTL4LibraryFunctionDescriptor *vfd = [MTL4LibraryFunctionDescriptor new]; vfd.library = vlib; vfd.name = @"full_vs";
            MTL4LibraryFunctionDescriptor *ffd = [MTL4LibraryFunctionDescriptor new]; ffd.library = flib; ffd.name = @"main0";
            MTL4RenderPipelineDescriptor *d4 = [MTL4RenderPipelineDescriptor new];
            d4.vertexFunctionDescriptor = vfd; d4.fragmentFunctionDescriptor = ffd; d4.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA32Float;
            id<MTLRenderPipelineState> p4 = [c4 newRenderPipelineStateWithDescriptor:d4 compilerTaskOptions:nil error:&err];
            if (!p4 || run_one(dev, q, p4, cntBuf, dataBuf, tex, smp, expected, "MTL4") != 0) return 1;
        }
    }
    return 0;
} }
'''
        with tempfile.TemporaryDirectory() as d:
            w = Path(d)
            (w / 'vs.metal').write_text(vs_src)
            r = subprocess.run([*dmsh_chain.MAC_METAL, '-o', str(w / 'vs.air'), str(w / 'vs.metal')], capture_output=True, text=True)
            if 'missing Metal Toolchain' in r.stderr:
                self.skipTest('Metal Toolchain unavailable')
            self.assertEqual(r.returncode, 0, r.stderr)
            subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(w / 'vs.air'), '-o', str(w / 'vs.metallib')], check=True, capture_output=True)
            (w / 'run.m').write_text(runner_m)
            subprocess.run(['clang', '-fobjc-arc', '-framework', 'Metal', '-framework', 'Foundation',
                            str(w / 'run.m'), '-o', str(w / 'run')], check=True, capture_output=True)
            for label, (raw_src, expected) in cases.items():
                fixed, k = discard_unify(raw_src)
                self.assertEqual(k, 1, label)
                self.assertIn('if (!simd_all(dm_disc))', fixed, label)
                mp, air, lib = w / f'{label}.metal', w / f'{label}.air', w / f'{label}.metallib'
                mp.write_text(fixed)
                r = subprocess.run([*dmsh_chain.MAC_METAL, '-o', str(air), str(mp)], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, f'{label}: {r.stderr}')
                subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(air), '-o', str(lib)], check=True, capture_output=True)
                res = subprocess.run([str(w / 'run'), str(w / 'vs.metallib'), str(lib), str(expected)], capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, f'{label}: {res.stdout}{res.stderr}')

    @unittest.skipUnless(os.environ.get('DMSH_TEST_GPU') == '1' and shutil.which('xcrun'), 'set DMSH_TEST_GPU=1 on macOS to run Metal GPU test')
    def test_gpu_split_quad_decal_edge_metal3_and_metal4(self):
        # Synthetic box-clipped decal matching Kirby 26de0f5404a32171:
        # 3 box-clip discards+returns before an implicit-LOD mipmapped mask sample, plus a nested discard after.
        # The mask is transparent (alpha=0) at mip 0 along its border and opaque (alpha=1) in coarse mips (mip>=2)
        # and the interior. On split 2x2 quads along the odd-pixel decal edge (x=31, y=31), early returns break
        # implicit LOD and read a coarse mip (dark edge pixels); after discard_unify, 0 dark edge pixels appear.
        decal_fs = HEAD + '''struct main0_out
{
    float4 m_46 [[color(0)]];
};

fragment main0_out main0(float4 gl_FragCoord [[position]], texture2d<float> t0 [[texture(0)]], sampler s0 [[sampler(0)]])
{
    main0_out out = {};
    float2 _10 = (gl_FragCoord.xy - float2(31.0, 31.0)) / float2(64.0, 64.0);
    bool _20 = _10.x < 0.0;
    if (_20)
    {
        discard_fragment();
    }
    if (_20)
    {
        return out;
    }
    bool _21 = _10.y < 0.0;
    if (_21)
    {
        discard_fragment();
    }
    if (_21)
    {
        return out;
    }
    bool _22 = _10.x > 1.0;
    if (_22)
    {
        discard_fragment();
    }
    if (_22)
    {
        return out;
    }
    float4 _30 = t0.sample(s0, _10);
    bool _31 = _30.x < 0.001;
    if (_31)
    {
        discard_fragment();
    }
    if (_31)
    {
        return out;
    }
    if (gl_FragCoord.z < -1.0)
    {
        if (_30.y < 0.5)
        {
            discard_fragment();
        }
        if (_30.y < 0.5)
        {
            return out;
        }
    }
    out.m_46 = float4(_30.x, _30.x, _30.x, 1.0);
    return out;
}
'''
        fixed_fs, k = discard_unify(decal_fs)
        self.assertEqual(k, 4)

        # Also test a single-discard shader (5,283 shaders in Kirby) with no discard after the sample
        single_fs = HEAD + '''struct main0_out
{
    float4 m_46 [[color(0)]];
};

fragment main0_out main0(float4 gl_FragCoord [[position]], texture2d<float> t0 [[texture(0)]], sampler s0 [[sampler(0)]])
{
    main0_out out = {};
    float2 _10 = (gl_FragCoord.xy - float2(31.0, 31.0)) / float2(64.0, 64.0);
    bool _20 = (_10.x < 0.0) || (_10.y < 0.0) || (_10.x > 1.0);
    if (_20)
    {
        discard_fragment();
    }
    if (_20)
    {
        return out;
    }
    float4 _30 = t0.sample(s0, _10);
    out.m_46 = float4(_30.x, _30.x, _30.x, 1.0);
    return out;
}
'''
        single_fix, ks = discard_unify(single_fs)
        self.assertEqual(ks, 1)

        vs_src = '''#include <metal_stdlib>
using namespace metal;
vertex float4 full_vs(uint vid [[vertex_id]])
{
    float2 p = float2((vid == 1) ? 3.0 : -1.0, (vid == 2) ? 3.0 : -1.0);
    return float4(p, 0.5, 1.0);
}
'''
        runner_m = r'''#import <Metal/Metal.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>

static int run_one(id<MTLDevice> dev, id<MTLCommandQueue> q, id<MTLRenderPipelineState> pso,
                   id<MTLTexture> mask, id<MTLSamplerState> smp, const char *tag) {
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm
                                                                                  width:128 height:128 mipmapped:NO];
    td.storageMode = MTLStorageModeShared;
    td.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
    id<MTLTexture> rt = [dev newTextureWithDescriptor:td];

    MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor renderPassDescriptor];
    rp.colorAttachments[0].texture = rt;
    rp.colorAttachments[0].loadAction = MTLLoadActionClear;
    rp.colorAttachments[0].clearColor = MTLClearColorMake(0.0, 0.0, 0.0, 0.0);
    rp.colorAttachments[0].storeAction = MTLStoreActionStore;

    id<MTLCommandBuffer> cmd = [q commandBuffer];
    id<MTLRenderCommandEncoder> enc = [cmd renderCommandEncoderWithDescriptor:rp];
    [enc setRenderPipelineState:pso];
    [enc setFragmentTexture:mask atIndex:0];
    [enc setFragmentSamplerState:smp atIndex:0];
    [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
    [enc endEncoding];
    [cmd commit];
    [cmd waitUntilCompleted];
    if (cmd.error) { fprintf(stderr, "%s cmd error: %s\n", tag, cmd.error.description.UTF8String); return -1; }

    uint8_t px[128 * 128 * 4];
    [rt getBytes:px bytesPerRow:128 * 4 fromRegion:MTLRegionMake2D(0, 0, 128, 128) mipmapLevel:0];

    int edge_bad = 0, edge_total = 0, center_ok = 0, outside_bad = 0;
    for (int y = 0; y < 128; ++y) {
        for (int x = 0; x < 128; ++x) {
            uint8_t r = px[(y * 128 + x) * 4 + 0];
            uint8_t a = px[(y * 128 + x) * 4 + 3];
            if (x < 31 || y < 31 || x >= 95) {
                if (a != 0) outside_bad++;
            } else if (x == 31 && y >= 33 && y < 93) {
                // Split 2x2 quad edge (x=30 discarded, x=31 inside transparent mip-0 border)
                edge_total++;
                if (r > 16) edge_bad++;
            } else if (x >= 47 && x < 79 && y >= 47 && y < 79) {
                if (r > 200) center_ok++;
            }
        }
    }
    printf("%s edge_bad=%d/%d center_ok=%d outside_bad=%d\n", tag, edge_bad, edge_total, center_ok, outside_bad);
    if (center_ok != 32 * 32 || outside_bad != 0) return -2;
    return edge_bad;
}

int main(int argc, const char **argv) { @autoreleasepool {
    if (argc != 4) return 2;
    id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
    if (!dev) return 77;
    NSError *err = nil;
    id<MTLLibrary> vlib = [dev newLibraryWithURL:[NSURL fileURLWithPath:@(argv[1])] error:&err];
    id<MTLLibrary> orig_lib = [dev newLibraryWithURL:[NSURL fileURLWithPath:@(argv[2])] error:&err];
    id<MTLLibrary> fix_lib = [dev newLibraryWithURL:[NSURL fileURLWithPath:@(argv[3])] error:&err];
    id<MTLFunction> vs = [vlib newFunctionWithName:@"full_vs"];
    id<MTLFunction> fs_orig = [orig_lib newFunctionWithName:@"main0"];
    id<MTLFunction> fs_fix = [fix_lib newFunctionWithName:@"main0"];
    if (!vs || !fs_orig || !fs_fix) { fprintf(stderr, "missing fn: %s\n", err.description.UTF8String); return 1; }

    // 64x64 mipmapped mask: mip 0 has 6-texel transparent border (0) and opaque interior (255);
    // mip >= 2 is opaque (255) everywhere so a bad coarse LOD read lights up the transparent border.
    MTLTextureDescriptor *md = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm
                                                                                  width:64 height:64 mipmapped:YES];
    md.storageMode = MTLStorageModeShared;
    md.usage = MTLTextureUsageShaderRead;
    id<MTLTexture> mask = [dev newTextureWithDescriptor:md];
    for (NSUInteger mip = 0; mip < mask.mipmapLevelCount; ++mip) {
        NSUInteger w = 64 >> mip; if (w < 1) w = 1;
        uint8_t *buf = (uint8_t *)calloc(w * w * 4, 1);
        for (NSUInteger y = 0; y < w; ++y) {
            for (NSUInteger x = 0; x < w; ++x) {
                uint8_t v = (mip >= 2 || (x >= (6 >> mip) && x < w - (6 >> mip) && y >= (6 >> mip) && y < w - (6 >> mip))) ? 255 : 0;
                buf[(y * w + x) * 4 + 0] = v;
                buf[(y * w + x) * 4 + 1] = 255;
                buf[(y * w + x) * 4 + 2] = v;
                buf[(y * w + x) * 4 + 3] = 255;
            }
        }
        [mask replaceRegion:MTLRegionMake2D(0, 0, w, w) mipmapLevel:mip withBytes:buf bytesPerRow:w * 4];
        free(buf);
    }

    MTLSamplerDescriptor *sd = [MTLSamplerDescriptor new];
    sd.minFilter = MTLSamplerMinMagFilterLinear;
    sd.magFilter = MTLSamplerMinMagFilterLinear;
    sd.mipFilter = MTLSamplerMipFilterLinear;
    sd.sAddressMode = sd.tAddressMode = MTLSamplerAddressModeClampToEdge;
    id<MTLSamplerState> smp = [dev newSamplerStateWithDescriptor:sd];
    id<MTLCommandQueue> q = [dev newCommandQueue];

    MTLRenderPipelineDescriptor *d3 = [MTLRenderPipelineDescriptor new];
    d3.vertexFunction = vs;
    d3.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
    d3.fragmentFunction = fs_orig;
    id<MTLRenderPipelineState> p3_orig = [dev newRenderPipelineStateWithDescriptor:d3 error:&err];
    d3.fragmentFunction = fs_fix;
    id<MTLRenderPipelineState> p3_fix = [dev newRenderPipelineStateWithDescriptor:d3 error:&err];
    if (!p3_orig || !p3_fix) { fprintf(stderr, "mtl3 pso: %s\n", err.description.UTF8String); return 1; }
    int b3_orig = run_one(dev, q, p3_orig, mask, smp, "MTL3_orig");
    int b3_fix = run_one(dev, q, p3_fix, mask, smp, "MTL3_fix");
    if (b3_orig < 0 || b3_fix != 0) return 1;

    if (@available(macOS 26.0, *)) {
        id<MTL4Compiler> comp4 = [dev newCompilerWithDescriptor:[MTL4CompilerDescriptor new] error:&err];
        if (comp4) {
            MTL4LibraryFunctionDescriptor *vfd = [MTL4LibraryFunctionDescriptor new];
            vfd.library = vlib; vfd.name = @"full_vs";
            MTL4LibraryFunctionDescriptor *ffd = [MTL4LibraryFunctionDescriptor new];
            ffd.name = @"main0";
            MTL4RenderPipelineDescriptor *d4 = [MTL4RenderPipelineDescriptor new];
            d4.vertexFunctionDescriptor = vfd;
            d4.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
            ffd.library = orig_lib; d4.fragmentFunctionDescriptor = ffd;
            id<MTLRenderPipelineState> p4_orig = [comp4 newRenderPipelineStateWithDescriptor:d4 compilerTaskOptions:nil error:&err];
            ffd.library = fix_lib; d4.fragmentFunctionDescriptor = ffd;
            id<MTLRenderPipelineState> p4_fix = [comp4 newRenderPipelineStateWithDescriptor:d4 compilerTaskOptions:nil error:&err];
            if (!p4_orig || !p4_fix) { fprintf(stderr, "mtl4 pso: %s\n", err.description.UTF8String); return 1; }
            int b4_orig = run_one(dev, q, p4_orig, mask, smp, "MTL4_orig");
            int b4_fix = run_one(dev, q, p4_fix, mask, smp, "MTL4_fix");
            if (b4_orig < 0 || b4_fix != 0) return 1;
        }
    }
    return 0;
} }
'''
        with tempfile.TemporaryDirectory() as d:
            w = Path(d)
            (w / 'vs.metal').write_text(vs_src)
            r = subprocess.run([*dmsh_chain.MAC_METAL, '-o', str(w / 'vs.air'), str(w / 'vs.metal')], capture_output=True, text=True)
            if 'missing Metal Toolchain' in r.stderr:
                self.skipTest('Metal Toolchain unavailable')
            self.assertEqual(r.returncode, 0, r.stderr)
            subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(w / 'vs.air'), '-o', str(w / 'vs.metallib')], check=True, capture_output=True)
            (w / 'run.m').write_text(runner_m)
            subprocess.run(['clang', '-fobjc-arc', '-framework', 'Metal', '-framework', 'Foundation',
                            str(w / 'run.m'), '-o', str(w / 'run')], check=True, capture_output=True)
            for label, src_orig, src_fix in (('kirby4', decal_fs, fixed_fs), ('single1', single_fs, single_fix)):
                for name, src in (('orig', src_orig), ('fix', src_fix)):
                    mp = w / f'{label}_{name}.metal'
                    air = w / f'{label}_{name}.air'
                    lib = w / f'{label}_{name}.metallib'
                    mp.write_text(src)
                    r = subprocess.run([*dmsh_chain.MAC_METAL, '-o', str(air), str(mp)], capture_output=True, text=True)
                    if 'missing Metal Toolchain' in r.stderr:
                        self.skipTest('Metal Toolchain unavailable')
                    self.assertEqual(r.returncode, 0, r.stderr)
                    subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(air), '-o', str(lib)], check=True, capture_output=True)
                res = subprocess.run([str(w / 'run'), str(w / 'vs.metallib'), str(w / f'{label}_orig.metallib'), str(w / f'{label}_fix.metallib')],
                                     capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, f'{label}: ' + res.stdout + res.stderr)
                self.assertIn('MTL3_fix edge_bad=0/60', res.stdout, label)
                if 'MTL4_fix' in res.stdout:
                    self.assertIn('MTL4_fix edge_bad=0/60', res.stdout, label)


if __name__ == '__main__':
    unittest.main()
