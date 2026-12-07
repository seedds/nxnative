"""dmsh_rewrite.render_scale_one (RS1): each read of the render-scale table becomes dm_rs1 ? 1.0 : the read, under the host's bool constant DMSH_RSCALE_FC; DMSH_RS1=0 turns it off"""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools'))
import dmsh_abi as abi, dmsh_rewrite

SRC = ('#include <metal_stdlib>\nusing namespace metal;\n'
       '    float _12 = (*spvDescriptorSet0.support_buffer)._m5[0].x;\n'
       '    float _13 = support_buffer._m5[_7 + 1].x;\n    float _14 = support_buffer._m5[2].y;\n')

class RenderScaleOne(unittest.TestCase):
    def test_reads_fold_under_the_constant(self):
        out = dmsh_rewrite.render_scale_one(SRC)
        self.assertEqual(out.count('dm_rs1 ? 1.0 : '), 2)   # .x reads only: the table's .y is not the scale
        self.assertEqual(out.count(f'[[function_constant({abi.RSCALE_FC})]]'), 1)
        self.assertIn('is_function_constant_defined(dm_rscale_one) && dm_rscale_one', out)   # undefined: the table is read as before

    def test_no_read_no_change(self):
        src = 'using namespace metal;\n    float _1 = x;\n'
        self.assertEqual(dmsh_rewrite.render_scale_one(src), src)

    def test_switch_off(self):
        old = dmsh_rewrite.RS1
        try: dmsh_rewrite.RS1 = False; self.assertEqual(dmsh_rewrite.render_scale_one(SRC), SRC)
        finally: dmsh_rewrite.RS1 = old

if __name__ == '__main__': unittest.main()
