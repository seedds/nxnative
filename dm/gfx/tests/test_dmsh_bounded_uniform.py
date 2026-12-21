#!/usr/bin/env python3
"""dmsh_rewrite.bounded_uniform_reads: eliminates c25 row-bounds guards when 32-bit-safe interval arithmetic
proves every access to a uniform bank lies in [0, top] with top < 4096, and reports the required byte extent
for dmsh_build.py to promote into res['cbufs'][...]['fixed']."""
from pathlib import Path
import sys
import unittest

TOOLS = Path(__file__).resolve().parents[1] / 'tools'
sys.path.insert(0, str(TOOLS))
import dmsh_abi as abi   # noqa: E402
import dmsh_rewrite   # noqa: E402

C25 = f'(*spvDescriptorSet0.cp_c{abi.CBSIZE_BANK})._m0'
SHADER_TMPL = '''#include <metal_stdlib>
using namespace metal;

struct _cb { float4 _m0[4096]; };
struct _sz { uint4 _m0[8]; };
struct spvDescriptorSetBuffer0
{
    constant _cb* cp_c4 [[id(0)]];
    constant _sz* cp_c''' + str(abi.CBSIZE_BANK) + ''' [[id(1)]];
};

kernel void main0(constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]], device float* out [[buffer(1)]], uint tid [[thread_position_in_grid]])
{
%(body)s
}
'''


class BoundedUniformReads(unittest.TestCase):
    def test_proven_index_rewrites_and_reports_fixed_extent(self):
        # Bank 4 maps to c25[0].y (bank = 3 + 4 * row + comp)
        body = (
            '    int _10 = int(tid) & 255;\n'
            '    int _11 = _10 * 4;\n'
            '    int _12 = _11 + 3;\n'
            f'    bool _20 = uint(_12) < ({C25}[0].y >> 4u);\n'
            '    float _21 = select(0.0, (*spvDescriptorSet0.cp_c4)._m0[_20 ? _12 : 0].y, _20);\n'
            '    out[tid] = _21;\n'
        )
        src = SHADER_TMPL % {'body': body}
        out, extra = dmsh_rewrite.bounded_uniform_reads(src)
        self.assertEqual(extra, {4: (255 * 4 + 3 + 1) * 16})
        self.assertIn('float _21 = (*spvDescriptorSet0.cp_c4)._m0[_12].y;', out)
        self.assertNotIn(f'cp_c{abi.CBSIZE_BANK}', out.split('kernel void main0')[1])
        self.assertNotIn('bool _20', out)
        self.assertEqual(dmsh_rewrite.bounded_uniform_reads(out), (out, {}), 'idempotent')

    def test_mismatched_bank_stays_guarded(self):
        # c25[1].x is bank 7, not bank 4
        body = (
            '    int _10 = int(tid) & 255;\n'
            f'    bool _20 = uint(_10) < ({C25}[1].x >> 4u);\n'
            '    float _21 = select(0.0, (*spvDescriptorSet0.cp_c4)._m0[_20 ? _10 : 0].x, _20);\n'
            '    out[tid] = _21;\n'
        )
        src = SHADER_TMPL % {'body': body}
        out, extra = dmsh_rewrite.bounded_uniform_reads(src)
        self.assertEqual(extra, {})
        self.assertEqual(out, src)

    def test_signed_32bit_overflow_stays_guarded(self):
        # (_10 & 0x7fffffff) + 1 can wrap to INT32_MIN under -fwrapv, so uint(_11) can be 0x80000000
        body = (
            '    int _10 = int(tid) & 2147483647;\n'
            '    int _11 = _10 + 1;\n'
            f'    bool _20 = uint(_11) < ({C25}[0].y >> 4u);\n'
            '    float _21 = select(0.0, (*spvDescriptorSet0.cp_c4)._m0[_20 ? _11 : 0].x, _20);\n'
            '    out[tid] = _21;\n'
        )
        src = SHADER_TMPL % {'body': body}
        out, extra = dmsh_rewrite.bounded_uniform_reads(src)
        self.assertEqual(extra, {})
        self.assertEqual(out, src)

    def test_unbounded_and_reassigned_var_stay_guarded(self):
        body = (
            '    int _10 = 0;\n'
            '    _10 = int(tid);\n'
            f'    bool _20 = uint(_10) < ({C25}[0].y >> 4u);\n'
            '    float _21 = select(0.0, (*spvDescriptorSet0.cp_c4)._m0[_20 ? _10 : 0].x, _20);\n'
            '    out[tid] = _21;\n'
        )
        src = SHADER_TMPL % {'body': body}
        out, extra = dmsh_rewrite.bounded_uniform_reads(src)
        self.assertEqual(extra, {})
        self.assertEqual(out, src)


if __name__ == '__main__':
    unittest.main()
