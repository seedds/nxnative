#!/usr/bin/env python3
"""dmsh_rewrite.sb_fits: a shader with bounded storage buffers (TranslationFlags.MetalStorageBounds, test_dmsh_storage_bounds.py) gets the function constant dm_sb_fits
(dmsh_abi.h DMSH_SB_FITS_FC). Set (nvn_mtl.m sb_fits_ok: every bounded binding is an SBUFP / UBOP of known size inside the Metal buffer that holds it), it turns each
length-table test true so the compiler drops the bounds check; unset, the shader is the checked one it was. Sparse storage lookup is guarded separately by dm_sparse_off
(DMSH_SPARSE_OFF_FC). Runs without the translator."""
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
        self.assertEqual(out.count('(dm_sb_fits_on || (uint('), 4)
        self.assertEqual(len(re.findall(r'(?<!\|\| )\(uint\(', out)), 0, 'a length-table test left unwrapped')
        self.assertIn(SPARSE, out, 'dmsh_sparse_storage_address is guarded by dm_sparse_off, not dm_sb_fits')
        self.assertEqual(dmsh_rewrite.sb_fits(out), out, 'not idempotent')

    def test_unset_constant_is_the_checked_shader(self):   # each test becomes (false || test): the same value
        out = dmsh_rewrite.sb_fits(HEAD + BODY)
        self.assertEqual(out.replace(dmsh_rewrite.SB_FITS_FC, '').replace('(dm_sb_fits_on || ', '(', 4).count(test('_7', 0)), 1)
        self.assertIn('is_function_constant_defined(dm_sb_fits) && dm_sb_fits', out)

    def test_unbounded_shader_unchanged(self):
        src = HEAD + 'kernel void main0(device uint* o [[buffer(0)]]) { o[0] = 1u; }\n'
        self.assertEqual(dmsh_rewrite.sb_fits(src), src)

    def test_unknown_shape_fails(self):   # a compare with the table this pass does not know: the build reports it instead of leaving it checked unseen
        src = HEAD + BODY.replace(test('_9', 2), '(_9 + %s) < %s' % (T % (B, 2, 'x'), T % (B, 2, 'y')))   # no uint(): not the translator's shape
        with self.assertRaises(ValueError):
            dmsh_rewrite.sb_fits(src)

    def test_after_wide_loads_wraps_packed_and_scalar_tests(self):
        # dmsh_build.py runs wide_loads before sb_fits: wide_loads emits _dmwN_in with (uint(first + k) + before) < total
        # alongside scalar (uint(_id) + before) < total tests. sb_fits must wrap every one cleanly.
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
        self.assertIn('bool _dmw0_in = (dm_sb_fits_on || (uint(_s0 + 0) + ', out)
        self.assertEqual(out.count('(dm_sb_fits_on || (uint('), 8)
        self.assertEqual(len(re.findall(r'(?<!\|\| )\(uint\([^()\n]+\) \+ \(\*spvDescriptorSet0\.[a-z]+_c%d\)\._m0\[' % B, out)), 0,
                         'a length-table test left unwrapped after wide_loads')
        self.assertEqual(dmsh_rewrite.sb_fits(out), out, 'not idempotent after wide_loads')


if __name__ == '__main__':
    unittest.main()
