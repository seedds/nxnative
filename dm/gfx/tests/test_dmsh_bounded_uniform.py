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

    def _guarded_case(self, setup, idx='_12'):
        body = (
            setup
            + f'    bool _20 = uint({idx}) < ({C25}[0].y >> 4u);\n'
            + f'    float _21 = select(0.0, (*spvDescriptorSet0.cp_c4)._m0[_20 ? {idx} : 0].x, _20);\n'
            + '    out[tid] = _21;\n'
        )
        return SHADER_TMPL % {'body': body}

    def test_overflow_and_narrowing_then_min_stay_guarded(self):
        cases = (
            # Signed 32-bit multiply overflow wraps to INT32_MIN at tid=32768; min() must not restore a safe range
            ('mul_overflow_min', '    int _10 = int(tid) & 65535;\n    int _11 = _10 * 65536;\n    int _12 = min(_11, 255);\n', '_12'),
            # Narrowing through short() cast or short declaration wraps [32768..65535] to negative
            ('short_cast_min', '    int _10 = int(tid) & 65535;\n    int _11 = int(short(_10));\n    int _12 = min(_11, 255);\n', '_12'),
            ('short_decl_min', '    int _10 = int(tid) & 65535;\n    short _11 = _10;\n    int _12 = min(int(_11), 255);\n', '_12'),
            # Unsigned-to-signed conversion wraps >= 2^31 to negative
            ('uint_to_int_min', '    uint _10 = tid;\n    int _11 = int(_10);\n    int _12 = min(_11, 255);\n', '_12'),
            ('as_type_uint_to_int_min', '    uint _10 = as_type<uint>(out[tid]);\n    int _11 = int(_10);\n    int _12 = min(_11, 255);\n', '_12'),
            # Half-bounded addition, unary negation of INT32_MIN, left shift overflow, and shift count >= width
            ('max_add_overflow_min', '    int _10 = max(int(tid), 0);\n    int _11 = _10 + 1;\n    int _12 = min(_11, 255);\n', '_12'),
            ('unary_neg_int_min', '    int _10 = min(int(tid), 0);\n    int _11 = -_10;\n    int _12 = min(_11, 255);\n', '_12'),
            ('lshift_overflow_min', '    int _10 = int(tid) & 65535;\n    int _11 = _10 << 16;\n    int _12 = min(_11, 255);\n', '_12'),
            ('lshift_uint_count_overflow_min', '    int _10 = int(tid) & 65535;\n    int _11 = _10 << 16u;\n    int _12 = min(_11, 255);\n', '_12'),
            ('rshift_ge_width', '    int _10 = (int(tid) & 1000) >> 32;\n', '_10'),
            # Unsigned subtraction underflow and signed/unsigned ternary conversion
            ('uint_sub_underflow_rshift', '    uint _10 = tid & 15u;\n    uint _11 = ((_10 - 1u) >> 1u) + 1u;\n', '_11'),
            ('ternary_signed_to_uint', '    int _10 = (int(tid) & 15) - 1;\n    uint _11 = ((tid != 0u ? _10 : 0u) >> 1u) + 1u;\n', '_11'),
            # Invalid clamp(x, minval > maxval) is UB in MSL
            ('inverted_clamp', '    int _10 = clamp(int(tid), 10, 5);\n', '_10'),
        )
        for name, setup, idx in cases:
            with self.subTest(name):
                src = self._guarded_case(setup, idx)
                out, extra = dmsh_rewrite.bounded_uniform_reads(src)
                self.assertEqual(extra, {})
                self.assertEqual(out, src)

    def test_safe_clamped_and_unsigned_patterns_still_proven(self):
        cases = (
            ('signed_clamp', '    int _10 = clamp(int(tid), 0, 255);\n', '_10', 256 * 16),
            ('signed_max_min', '    int _10 = min(max(int(tid), 0), 255);\n', '_10', 256 * 16),
            ('unsigned_min', '    uint _10 = min(tid, 255u);\n', '_10', 256 * 16),
            ('short_in_range', '    int _10 = int(tid) & 255;\n    int _11 = int(short(_10));\n', '_11', 256 * 16),
        )
        for name, setup, idx, want_bytes in cases:
            with self.subTest(name):
                src = self._guarded_case(setup, idx)
                out, extra = dmsh_rewrite.bounded_uniform_reads(src)
                self.assertEqual(extra, {4: want_bytes})
                self.assertIn(f'(*spvDescriptorSet0.cp_c4)._m0[{idx}].x', out)

    def test_reassigned_guard_bool_stays_guarded(self):
        body = (
            '    int _10 = int(tid) & 255;\n'
            f'    bool _20 = uint(_10) < ({C25}[0].y >> 4u);\n'
            '    _20 = false;\n'
            '    float _21 = select(0.0, (*spvDescriptorSet0.cp_c4)._m0[_20 ? _10 : 0].x, _20);\n'
            '    out[tid] = _21;\n'
        )
        src = SHADER_TMPL % {'body': body}
        out, extra = dmsh_rewrite.bounded_uniform_reads(src)
        self.assertEqual(extra, {})
        self.assertEqual(out, src)


if __name__ == '__main__':
    unittest.main()
