#!/usr/bin/env python3
"""dmsh_rewrite.sb_fits: shaders with bounded storage buffers (c[0] SBUFP / UBOP and unsized SBUFU / SBUFQ) get the function
constant dm_sb_fits (dmsh_abi.h DMSH_SB_FITS_FC). Set (nvn_mtl.m sb_checked_need: every bounded c[0] binding is an aligned
SBUFP / UBOP of known size inside its direct Metal buffer, and every SBUFU / SBUFQ binding is an aligned whole-pool ordinary
memory pool), it folds each length-table test to true so the compiler drops the bounds checks; unset or false, the shader keeps
every check. Sparse storage lookup is guarded separately by dm_sparse_off (DMSH_SPARSE_OFF_FC). Runs without the translator."""
import re, sys, unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / 'tools'
sys.path.insert(0, str(TOOLS))
import dmsh_abi as abi, dmsh_rewrite, dmsh_wide   # noqa: E402

B = abi.SBLEN_BANK
T = '(*spvDescriptorSet0.fp_c%d)._m0[%d].%s'
def test(v, slot): return '(uint(%s) + %s) < %s' % (v, T % (B, slot, 'x'), T % (B, slot, 'y'))

SPARSE = '''ulong dmsh_sparse_storage_address(bool _112, uint _113, uint4 _114)
{
    if ((!_112) && (_113 < _114.w))
    {
        return 1ul;
    }
    return 0ul;
}
'''
HEAD = '#include <metal_stdlib>\n#include <simd/simd.h>\n\nusing namespace metal;\n\n'
BODY = ('kernel void main0(device uint* o [[buffer(0)]])\n{\n'
        '    bool _a = %s;\n'
        '    bool _dmw0_in = %s && %s;\n'
        '    o[0] = select(0u, o[1], %s);\n}\n') % (test('_7', 0), test('_7 + 0', 1), test('_7 + 1', 1), test('_9', 2))


class SbFits(unittest.TestCase):
    def test_wraps_every_test_without_touching_sparse_helper(self):
        src = HEAD + SPARSE + BODY
        out = dmsh_rewrite.sb_fits(src)
        self.assertIn('[[function_constant(%d)]]' % abi.SB_FITS_FC, out)
        # BODY uses _m0[0].xy (slot 0 -> bit 0x1u), _m0[1].xy (slot 2 -> bit 0x4u), _m0[2].xy (slot 4 -> bit 0x10u).
        self.assertIn('(((dm_sb_fits_mask & 0x1u) != 0u) || (uint(_7) +', out)
        self.assertEqual(out.count('(((dm_sb_fits_mask & 0x4u) != 0u) || (uint(_7 +'), 2)
        self.assertIn('(((dm_sb_fits_mask & 0x10u) != 0u) || (uint(_9) +', out)
        self.assertEqual(len(re.findall(r'(?<!\|\| )\(uint\(', out)), 0, 'a length-table test left unwrapped')
        self.assertIn(SPARSE, out, 'dmsh_sparse_storage_address is guarded by dm_sparse_off, not dm_sb_fits')
        self.assertEqual(dmsh_rewrite.sb_fits(out), out, 'not idempotent')

    def test_per_slot_bit_mapping_xy_and_zw_and_clamp(self):
        zw_cmp = '(uint(_1) + %s) < %s' % (T % (B, 0, 'z'), T % (B, 0, 'w'))   # slot 1 -> 0x2u
        hi_cmp = '(uint(_2) + %s) < %s' % (T % (B, 4, 'x'), T % (B, 4, 'y'))   # slot 8 -> 0x100u
        ov_cmp = '(uint(_3) + %s) < %s' % (T % (B, 17, 'z'), T % (B, 17, 'w')) # slot 35 -> clamped to bit 31 (0x80000000u)
        src = (HEAD +
               'kernel void main0(device uint* o [[buffer(0)]])\n{\n'
               f'    bool _a = {zw_cmp};\n'
               f'    bool _b = {hi_cmp};\n'
               f'    bool _c = {ov_cmp};\n'
               '    o[0] = (_a && _b && _c) ? 1u : 0u;\n}\n')
        out = dmsh_rewrite.sb_fits(src)
        self.assertIn('(((dm_sb_fits_mask & 0x2u) != 0u) || ' + zw_cmp + ')', out)
        self.assertIn('(((dm_sb_fits_mask & 0x100u) != 0u) || ' + hi_cmp + ')', out)
        self.assertIn('(((dm_sb_fits_mask & 0x80000000u) != 0u) || ' + ov_cmp + ')', out)

    def test_unset_constant_is_the_checked_shader(self):
        out = dmsh_rewrite.sb_fits(HEAD + BODY)
        self.assertIn('is_function_constant_defined(dm_sb_fits) ? dm_sb_fits : 0u', out)
        stripped = re.sub(r'\(\(\(dm_sb_fits_mask & 0x[0-9a-f]+u\) != 0u\) \|\| ', '(', out.replace(dmsh_rewrite.SB_FITS_FC, ''))
        self.assertEqual(stripped.count(test('_7', 0)), 1)

    def test_unbounded_shader_unchanged(self):
        src = HEAD + 'kernel void main0(device uint* o [[buffer(0)]]) { o[0] = 1u; }\n'
        self.assertEqual(dmsh_rewrite.sb_fits(src), src)

    def test_unknown_shape_fails(self):
        src = HEAD + BODY.replace(test('_9', 2), '(_9 + %s) < %s' % (T % (B, 2, 'x'), T % (B, 2, 'y')))
        with self.assertRaises(ValueError):
            dmsh_rewrite.sb_fits(src)

    def test_wraps_storage_subword_msl_comparison(self):
        # storage_subword_msl emits `if (_word + before < total)` without outer parens around the sum.
        subword = (HEAD +
                   'kernel void main0(device uint* o [[buffer(0)]], uint _3)\n{\n'
                   '    if (_3 + %s < %s)\n'
                   '        o[0] = 1u;\n}\n') % (T % (B, 0, 'x'), T % (B, 0, 'y'))
        out = dmsh_rewrite.sb_fits(subword)
        self.assertIn('[[function_constant(%d)]]' % abi.SB_FITS_FC, out)
        self.assertIn('if ((((dm_sb_fits_mask & 0x1u) != 0u) || _3 + %s < %s))' % (T % (B, 0, 'x'), T % (B, 0, 'y')), out)
        self.assertEqual(dmsh_rewrite.sb_fits(out), out, 'not idempotent after storage_subword_msl')

    def test_after_wide_loads_wraps_packed_and_scalar_tests(self):
        src = (HEAD +
               'struct _buf { uint _m0[1]; };\n'
               'struct _len { uint4 _m0[4]; };\n'
               'struct spvDescriptorSetBuffer0 {\n'
               '    const device _buf* fp_s0 [[id(0)]];\n'
               '    constant _len* fp_c%d [[id(1)]];\n'
               '};\n'
               'kernel void main0(constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]], device uint* o [[buffer(1)]], int _base [[thread_position_in_grid]])\n{\n'
               '    int _a0 = _base + 0;\n'
               '    uint _u0 = uint(int(uint(_a0) >> uint(2)));\n'
               '    int _s0 = int(_u0);\n'
               '    bool _b0 = %s;\n'
               '    int _a1 = _base + 4;\n'
               '    uint _u1 = uint(int(uint(_a1) >> uint(2)));\n'
               '    int _s1 = int(_u1);\n'
               '    bool _b1 = %s;\n'
               '    uint _v0 = select(0u, (*spvDescriptorSet0.fp_s0)._m0[_b0 ? _s0 : 0], _b0);\n'
               '    uint _v1 = select(0u, (*spvDescriptorSet0.fp_s0)._m0[_b1 ? _s1 : 0], _b1);\n'
               '    o[0] = _v0 + _v1;\n'
               '}\n') % (B, test('_s0', 0), test('_s1', 0))
        widened = dmsh_wide.wide_loads(src)
        self.assertIn('bool _dmw0_in = (uint(_s0 + 0) + ', widened)
        out = dmsh_rewrite.sb_fits(widened)
        self.assertIn('[[function_constant(%d)]]' % abi.SB_FITS_FC, out)
        self.assertIn('bool _dmw0_in = (((dm_sb_fits_mask & 0x1u) != 0u) || (uint(_s0 + 0) + ', out)
        self.assertEqual(out.count('(((dm_sb_fits_mask & 0x1u) != 0u) || (uint('), 8)
        self.assertEqual(len(re.findall(r'(?<!\|\| )\(uint\([^()\n]+\) \+ \(\*spvDescriptorSet0\.[a-z]+_c%d\)\._m0\[' % B, out)), 0,
                         'a length-table test left unwrapped after wide_loads')
        self.assertEqual(dmsh_rewrite.sb_fits(out), out, 'not idempotent after wide_loads')

    def test_wraps_helper_function_storage_param_only(self):
        # Helper functions take constant-buffer refs directly (e.g. fp_c27._m0[...]) instead of (*spvDescriptorSet0.fp_c27)._m0[...].
        sb_ref = 'fp_c%d._m0[%%d].%%s' % B
        cb_ref = 'fp_c5._m0[0]'
        sb_cmp = '(uint(_7) + %s) < %s' % (sb_ref % (0, 'x'), sb_ref % (0, 'y'))
        sb_sub = '_3 + %s < %s' % (sb_ref % (1, 'x'), sb_ref % (1, 'y'))
        cb_cmp = '(uint(_7) + %s.x) < %s.y' % (cb_ref, cb_ref)
        src = (HEAD +
               'static uint helper(constant _len& fp_c%d, constant _cb& fp_c5, int _7, uint _3)\n{\n'
               '    bool _a = %s;\n'
               '    bool _c = %s;\n'
               '    if (%s)\n'
               '        return (_a && _c) ? 1u : 0u;\n'
               '    return 0u;\n}\n'
               'kernel void main0(device uint* o [[buffer(0)]]) { o[0] = 0u; }\n') % (B, sb_cmp, cb_cmp, sb_sub)
        out = dmsh_rewrite.sb_fits(src)
        self.assertIn('[[function_constant(%d)]]' % abi.SB_FITS_FC, out)
        self.assertIn('bool _a = (((dm_sb_fits_mask & 0x1u) != 0u) || %s);' % sb_cmp, out)
        self.assertIn('if ((((dm_sb_fits_mask & 0x4u) != 0u) || %s))' % sb_sub, out)
        self.assertIn('bool _c = %s;' % cb_cmp, out, 'non-storage parameter comparison must stay untouched')
        self.assertEqual(out.count('!= 0u) || '), 2)
        self.assertEqual(dmsh_rewrite.sb_fits(out), out, 'not idempotent on helper-function param')

        bad = src.replace(sb_cmp, '(_7 + %s) < %s' % (sb_ref % (0, 'x'), sb_ref % (0, 'y')))
        with self.assertRaises(ValueError):
            dmsh_rewrite.sb_fits(bad)

    def test_geometry_finish_runs_sb_fits(self):
        # geometry_finish returns early before finish()'s sb_fits pass, so it must run dmsh_rewrite.sb_fits itself
        # before lean/capture/compose (otherwise nvn_refl sets sblen_fits on geometry kernels lacking dm_sb_fits).
        build = (TOOLS / 'dmsh_build.py').read_text()
        gf_start = build.index('def geometry_finish(')
        gf_end = build.index('\ndef cross_msl(', gf_start)
        gf = build[gf_start:gf_end]
        self.assertIn('dmsh_rewrite.sb_fits(', gf)
        self.assertLess(gf.index('dmsh_rewrite.sb_fits('), gf.index('dmsh_geometry.lean('))


if __name__ == '__main__':
    unittest.main()
