"""dmsh_rewrite.direct_plan / direct_apply (T-230): a pixel shader's fixed-slot textures and their samplers become [[texture(n)]] / [[sampler(n)]] parameters; off by default; DMSH_DIRECT_BIND=1 turns it on"""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools'))
import dmsh_abi as abi, dmsh_rewrite

ENTRY = 'constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]]'
SRC = ('#include <metal_stdlib>\nusing namespace metal;\n'
       'struct spvDescriptorSetBuffer0 { texture2d<float> tA [[id(0)]]; sampler tASmplr [[id(1)]]; texture2d<float> tB [[id(2)]]; sampler tBSmplr [[id(3)]];'
       ' array<texture2d<float>, 4> tP [[id(4)]]; texture_buffer<float> tC [[id(8)]]; };\n'
       'static float4 helper(constant spvDescriptorSetBuffer0& spvDescriptorSet0, float2 uv)\n'
       '{ return spvDescriptorSet0.tB.sample(spvDescriptorSet0.tBSmplr, uv); }\n'
       'fragment float4 main0(float2 uv [[user(locn0)]], ' + ENTRY + ')\n'
       '{ float4 a = spvDescriptorSet0.tA.sample(spvDescriptorSet0.tASmplr, uv); a += spvDescriptorSet0.tA.sample(spvDescriptorSet0.tASmplr, uv * 2);\n'
       '  a += spvDescriptorSet0.tP[1].sample(spvDescriptorSet0.tASmplr, uv); a += spvDescriptorSet0.tC.read(0u);\n'
       '  return a + helper(spvDescriptorSet0, uv); }\n')
BINDS = [{'msl_name': 'tA', 'kind': abi.KIND_TEX, 'msl_type': 'texture2d<float>', 'arg_id': 0},
         {'msl_name': 'tASmplr', 'kind': abi.KIND_SAMP_TEX, 'msl_type': 'sampler', 'arg_id': 1},
         {'msl_name': 'tB', 'kind': abi.KIND_TEX, 'msl_type': 'texture2d<float>', 'arg_id': 2},
         {'msl_name': 'tBSmplr', 'kind': abi.KIND_SAMP_TEX, 'msl_type': 'sampler', 'arg_id': 3},
         {'msl_name': 'tP', 'kind': abi.KIND_TEX, 'msl_type': 'array<texture2d<float>, 4>', 'arg_id': 4},
         {'msl_name': 'tC', 'kind': abi.KIND_TBUF, 'msl_type': 'texture_buffer<float>', 'arg_id': 8}]

class Direct(unittest.TestCase):
    def setUp(self):   # the pass is off by default until the host binds the direct slots (T-230); these tests exercise it on
        self._old = dmsh_rewrite.DIRECT_BIND; dmsh_rewrite.DIRECT_BIND = True
    def tearDown(self): dmsh_rewrite.DIRECT_BIND = self._old

    def test_plan_takes_fixed_textures_and_their_samplers(self):
        plan = dmsh_rewrite.direct_plan(SRC, BINDS)
        self.assertEqual(plan, [('tA', 'tex', 'texture2d<float>', 0), ('tB', 'tex', 'texture2d<float>', 1), ('tASmplr', 'samp', 'sampler', 0), ('tBSmplr', 'samp', 'sampler', 1)])

    def test_no_border_twin_sampler(self):
        b = [dict(x, border_bit=1) if x['msl_name'] == 'tBSmplr' else x for x in BINDS]
        self.assertNotIn('tBSmplr', [p[0] for p in dmsh_rewrite.direct_plan(SRC, b)])   # the texture still goes direct, its border sampler stays in the argument buffer

    def test_apply_threads_parameters_through_helpers(self):
        out = dmsh_rewrite.direct_apply(SRC, dmsh_rewrite.direct_plan(SRC, BINDS))
        self.assertIn(ENTRY + ', texture2d<float> d_tA [[texture(0)]], texture2d<float> d_tB [[texture(1)]], sampler d_tASmplr [[sampler(0)]], sampler d_tBSmplr [[sampler(1)]]', out)
        self.assertIn('constant spvDescriptorSetBuffer0& spvDescriptorSet0, texture2d<float> d_tA, texture2d<float> d_tB, sampler d_tASmplr, sampler d_tBSmplr, float2 uv)', out)
        self.assertIn('helper(spvDescriptorSet0, d_tA, d_tB, d_tASmplr, d_tBSmplr, uv)', out)
        self.assertIn('d_tB.sample(d_tBSmplr, uv)', out)
        self.assertIn('spvDescriptorSet0.tP[1].sample(d_tASmplr, uv)', out)   # the array stays in the argument buffer
        self.assertIn('spvDescriptorSet0.tC.read(0u)', out)
        self.assertNotIn('spvDescriptorSet0.tA', out)
        self.assertEqual(dmsh_rewrite.direct_apply(out, dmsh_rewrite.direct_plan(SRC, BINDS)), out)   # applied twice: unchanged

    def test_no_entry_raises(self):
        with self.assertRaises(ValueError): dmsh_rewrite.direct_apply(SRC.replace(ENTRY, 'device int* x [[buffer(0)]]'), [('tA', 'tex', 'texture2d<float>', 0)])
        self.assertEqual(dmsh_rewrite.direct_plan(SRC.replace(ENTRY, 'device int* x [[buffer(0)]]'), BINDS), [])

    def test_texture_limit(self):
        src = SRC.replace('return a', ''.join(f'a += spvDescriptorSet0.t{i}.read(uint2(0));' for i in range(40)) + ' return a')
        b = BINDS + [{'msl_name': f't{i}', 'kind': abi.KIND_TEX, 'msl_type': 'texture2d<float>', 'arg_id': 20 + i} for i in range(40)]
        plan = dmsh_rewrite.direct_plan(src, b)
        self.assertEqual(sum(k == 'tex' for _, k, _, _ in plan), dmsh_rewrite.DIRECT_MAX_TEX)

    def test_default_off(self):   # the stack's default until the T-230 host side lands
        if 'DMSH_DIRECT_BIND' not in os.environ: self.assertFalse(self._old)

    def test_switch_off(self):
        old = dmsh_rewrite.DIRECT_BIND
        try: dmsh_rewrite.DIRECT_BIND = False; self.assertEqual(dmsh_rewrite.direct_plan(SRC, BINDS), [])
        finally: dmsh_rewrite.DIRECT_BIND = old

if __name__ == '__main__': unittest.main()
