"""Shadow vertex inputs (dm/gfx/tools/dmsh_vin.py): small vertex shaders in the translator's MSL shape, no game needed. The variant must give each integer input a float4 and
other-sign shadow, and each as_type<int|uint>-used float4 input uint4/int4 shadows, across unused attribute indices 0-30 (preferring 16-30, then 0-15), OR the bits into the input
in both entry points, leave the transform feedback entry out, and compile with the Metal compiler for macOS and iOS (temporary files only in a temporary folder)."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import dmsh_vin

def shader(types, tf=False):
    """types: the MSL type of each input in location order ('float4' / 'uint4' / 'int4')"""
    ins = ''.join(f'    {t} m_{l} [[attribute({l})]];\n' for l, t in enumerate(types))
    use = ''.join(f'    acc += float4(as_type<float4>(in.m_{l}));\n' if t != 'float4' else f'    acc += in.m_{l};\n' for l, t in enumerate(types))
    main = lambda name: f'\nvertex main0_out {name}(main0_in in [[stage_in]], constant float4& u [[buffer(0)]])\n{{\n    main0_out out = {{}};\n    float4 acc = u;\n{use}    out.gl_Position = acc;\n    return out;\n}}\n'
    src = '#include <metal_stdlib>\n#include <simd/simd.h>\n\nusing namespace metal;\n\nstruct main0_out\n{\n    float4 gl_Position [[position]];\n};\n\nstruct main0_in\n{\n' + ins.rstrip('\n') + '\n};\n'
    src += main('main0') + main('main0_z')
    if tf: src += '\nvertex void main0_tf(main0_in in [[stage_in]], constant float4& u [[buffer(0)]], uint dm_vid [[vertex_id]], device uint* dm_tf0 [[buffer(8)]])\n{ dm_tf0[dm_vid] = 0u; }\n'
    return src

class ShadowInputs(unittest.TestCase):
    def compiles(self, msl):
        with tempfile.TemporaryDirectory(prefix='dmsh_vin_test_') as d:
            p = Path(d) / 'v.metal'; p.write_text(msl)
            for sdk in ('macosx', 'iphoneos'):
                r = subprocess.run(['xcrun', '-sdk', sdk, 'metal', '-c', str(p), '-o', str(Path(d) / f'v.{sdk}.air')], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, f'{sdk}: {r.stderr[:400]}')

    def test_one_uint_input(self):
        v, sh = dmsh_vin.variant(shader(['float4', 'uint4']))
        self.assertEqual(sh, [{'location': 1, 'float': 16, 'sint': 17}])
        self.assertIn('    int4 m_1_vo [[attribute(17)]];', v)
        self.assertEqual(v.count('in.m_1 = dm_in.m_1 | as_type<uint4>(dm_in.m_1_vf) | as_type<uint4>(dm_in.m_1_vo);'), 2)   # main0 and main0_z
        self.assertEqual(v.count('    in.m_0 = dm_in.m_0;'), 2)
        self.compiles(v)

    def test_int_input_gets_a_uint_shadow(self):
        v, sh = dmsh_vin.variant(shader(['int4']))
        self.assertEqual(sh, [{'location': 0, 'float': 16, 'uint': 17}])
        self.assertIn('in.m_0 = dm_in.m_0 | as_type<int4>(dm_in.m_0_vf) | as_type<int4>(dm_in.m_0_vo);', v)
        self.compiles(v)

    def test_eight_inputs_spill_into_low_slots(self):
        v, sh = dmsh_vin.variant(shader(['uint4'] * 8))
        self.assertEqual([s['float'] for s in sh], list(range(16, 24)))
        self.assertEqual([s.get('sint') for s in sh], list(range(24, 31)) + [8])   # 15 high slots + fallback to unused low slot 8
        self.assertIn('in.m_7 = dm_in.m_7 | as_type<uint4>(dm_in.m_7_vf) | as_type<uint4>(dm_in.m_7_vo);', v)
        self.compiles(v)

    def test_more_inputs_than_indices(self):
        v, sh = dmsh_vin.variant(shader(['uint4'] * 16))
        self.assertEqual(len(sh), 15)   # 0..15 occupied: 15 high slots left, so the 16th integer input gets no shadow
        self.assertIn('    in.m_15 = dm_in.m_15;', v)
        self.compiles(v)

    def test_attr16_and_low_slot_fallback(self):
        # High base input at attr 16 with low inputs 0, 1 (uint4), 16 (uint4) -> high shadows start at 17, skipping 16
        ins = [('float4', 0), ('uint4', 1), ('uint4', 16)]
        src = ('#include <metal_stdlib>\n#include <simd/simd.h>\n\nusing namespace metal;\n\n'
               'struct main0_out\n{\n    float4 gl_Position [[position]];\n};\n\n'
               'struct main0_in\n{\n' +
               '\n'.join(f'    {t} m_{l} [[attribute({l})]];' for t, l in ins) +
               '\n};\n\nvertex main0_out main0(main0_in in [[stage_in]], constant float4& u [[buffer(0)]])\n{\n'
               '    main0_out out = {};\n    out.gl_Position = u + in.m_0 + as_type<float4>(in.m_1) + as_type<float4>(in.m_16);\n    return out;\n}\n')
        v, sh = dmsh_vin.variant(src)
        self.assertEqual(sh, [{'location': 1, 'float': 17, 'sint': 19}, {'location': 16, 'float': 18, 'sint': 20}])
        self.compiles(v)

        # High slots 16..29 occupied (only 30 free) plus low slots 1, 2 occupied (0 free) -> allocates 30 first, then unused low slots 0, 3, 4
        ins2 = [('float4', 1), ('uint4', 2)] + [('float4', l) for l in range(16, 29)] + [('uint4', 29)]
        src2 = ('#include <metal_stdlib>\n#include <simd/simd.h>\n\nusing namespace metal;\n\n'
                'struct main0_out\n{\n    float4 gl_Position [[position]];\n};\n\n'
                'struct main0_in\n{\n' +
                '\n'.join(f'    {t} m_{l} [[attribute({l})]];' for t, l in ins2) +
                '\n};\n\nvertex main0_out main0(main0_in in [[stage_in]], constant float4& u [[buffer(0)]])\n{\n'
                '    main0_out out = {};\n    out.gl_Position = u + in.m_1 + as_type<float4>(in.m_2) + as_type<float4>(in.m_29);\n    return out;\n}\n')
        v2, sh2 = dmsh_vin.variant(src2)
        self.assertEqual(sh2, [{'location': 2, 'float': 30, 'sint': 3}, {'location': 29, 'float': 0, 'sint': 4}])
        used_base = {l for _, l in ins2}
        alloc = [s[k] for s in sh2 for k in ('float', 'sint', 'uint') if k in s]
        self.assertEqual(len(alloc), len(set(alloc)))
        self.assertTrue(used_base.isdisjoint(alloc))
        self.compiles(v2)

    def test_transform_feedback_entry_left_out(self):
        v, sh = dmsh_vin.variant(shader(['uint4'], tf=True))
        self.assertNotIn('main0_tf', v)
        self.compiles(v)

    def test_split_input_array(self):
        src = shader(['float4', 'float4', 'uint4']).replace('m_0', 'm_7_0').replace('m_1', 'm_7_1').replace('m_2', 'm_7_2')   # SPIRV-Cross splits an input array per element
        self.assertEqual(dmsh_vin.variant(shader(['float4', 'float4']).replace('m_0', 'm_7_0').replace('m_1', 'm_7_1'))[1], 'no integer input')
        v, sh = dmsh_vin.variant(src)
        self.assertEqual(sh, [{'location': 2, 'float': 16, 'sint': 17}])
        self.assertIn('in.m_7_2 = dm_in.m_7_2 | as_type<uint4>(dm_in.m_7_2_vf) | as_type<uint4>(dm_in.m_7_2_vo);', v)
        self.compiles(v)

    def test_float_input_with_astype_gets_int_shadows(self):
        # Direct as_type<uint>(in.m_1.x) and local-hop float _163 = in.m_3.x; as_type<int>(_163) (UE5 BLENDINDICES); plain float4 m_0 gets no shadow
        src = ('#include <metal_stdlib>\n#include <simd/simd.h>\n\nusing namespace metal;\n\n'
               'struct main0_out\n{\n    float4 gl_Position [[position]];\n};\n\n'
               'struct main0_in\n{\n'
               '    float4 m_0 [[attribute(0)]];\n'
               '    float4 m_1 [[attribute(1)]];\n'
               '    float4 m_3 [[attribute(3)]];\n'
               '};\n\n'
               'vertex main0_out main0(main0_in in [[stage_in]], constant float4& u [[buffer(0)]])\n{\n'
               '    main0_out out = {};\n'
               '    float _163 = in.m_3.x;\n'
               '    uint b = as_type<uint>(in.m_1.x) + uint(as_type<int>(_163));\n'
               '    out.gl_Position = u + in.m_0 + float4(float(b));\n'
               '    return out;\n}\n')
        v, sh = dmsh_vin.variant(src)
        self.assertEqual(sh, [{'location': 1, 'uint': 16, 'sint': 18}, {'location': 3, 'uint': 17, 'sint': 19}])
        self.assertIn('    uint4 m_3_vu [[attribute(17)]];', v)
        self.assertIn('    int4 m_3_vs [[attribute(19)]];', v)
        self.assertIn('    in.m_0 = dm_in.m_0;', v)
        self.assertIn('    in.m_3 = as_type<float4>(as_type<uint4>(dm_in.m_3) | dm_in.m_3_vu | as_type<uint4>(dm_in.m_3_vs));', v)
        self.compiles(v)

        # Mixed uint4 + as_type-referenced float4: integer input keeps priority slots 16/17, float4 gets 18/19
        src2 = src.replace('    float4 m_1 [[attribute(1)]];', '    uint4 m_1 [[attribute(1)]];').replace('as_type<uint>(in.m_1.x)', 'in.m_1.x')
        v2, sh2 = dmsh_vin.variant(src2)
        self.assertEqual(sh2, [{'location': 1, 'float': 16, 'sint': 17}, {'location': 3, 'uint': 18, 'sint': 19}])
        self.compiles(v2)

        # Ryujinx FMNMX signed-zero tie-break on pure float4 inputs (1-operand zero and 2-operand min/max) must not trigger shadow libraries
        fmnmx = ('#include <metal_stdlib>\n#include <simd/simd.h>\n\nusing namespace metal;\n\n'
                 'struct main0_out\n{\n    float4 gl_Position [[position]];\n};\n\n'
                 'struct main0_in\n{\n    float4 m_0 [[attribute(0)]];\n    float4 m_1 [[attribute(1)]];\n};\n\n'
                 'vertex main0_out main0(main0_in in [[stage_in]], constant float4& u [[buffer(0)]])\n{\n'
                 '    main0_out out = {};\n'
                 '    float _10 = in.m_0.x;\n'
                 '    int _11 = as_type<int>(_10) << 1;\n'
                 '    bool _12 = _11 == 0;\n'
                 '    float _13 = precise::min(0.0, _10);\n'
                 '    float _14 = _12 ? _10 : _13;\n'
                 '    float _20 = in.m_1.x;\n'
                 '    int _21 = as_type<int>(_20) | as_type<int>(u.x);\n'
                 '    int _22 = _21 << 1;\n'
                 '    bool _23 = _22 == 0;\n'
                 '    float _24 = precise::max(_20, u.x);\n'
                 '    int _25 = as_type<int>(_20) & as_type<int>(u.x);\n'
                 '    int _26 = _23 ? _25 : as_type<int>(_24);\n'
                 '    out.gl_Position = float4(_14, as_type<float>(_26), 0.0, 1.0);\n'
                 '    return out;\n}\n')
        self.assertEqual(dmsh_vin.variant(fmnmx), (None, 'no integer input'))

    def test_nested_cast_and_name_prefixes(self):
        # m_1 and _1 share prefixes with the names used as integers, but stay plain float inputs.
        use = ('    float4 _1 = in.m_1;\n'
               '    float4 _10 = in.m_2;\n'
               '    acc += _1 + float4(as_type<uint4>(in.m_10) + as_type<uint4>(as_type<int4>(_10.xyzw)));\n')
        src = shader(['float4'] * 11).replace('    out.gl_Position = acc;', use + '    out.gl_Position = acc;')
        v, sh = dmsh_vin.variant(src)
        self.assertEqual(sh, [{'location': 2, 'uint': 16, 'sint': 18}, {'location': 10, 'uint': 17, 'sint': 19}])
        self.compiles(v)

    def test_refusals(self):
        self.assertEqual(dmsh_vin.variant(shader(['float4']))[1], 'no integer input')
        no_input = re.sub(r'\nstruct main0_in\n\{\n.*?\n\};\n', '\n', shader(['uint4']), flags=re.S).replace('main0_in in [[stage_in]], ', '')
        self.assertEqual(dmsh_vin.variant(no_input), (None, 'no integer input'))   # no stage input at all: nothing to shadow, not a refusal
        self.assertIsNone(dmsh_vin.variant(shader(['uint4']).replace('[[attribute(0)]]', '[[attribute(31)]]'))[0])
        self.assertIsNone(dmsh_vin.variant(shader(['float4'] * 30 + ['uint4']))[0])   # 0..30 all occupied: no free slots left
        self.assertIsNone(dmsh_vin.variant(shader(['uint4']).replace('uint4 m_0', 'uint2 m_0'))[0])

if __name__ == '__main__':
    unittest.main()
