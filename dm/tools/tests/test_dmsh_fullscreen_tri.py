"""Fullscreen-triangle reflection (dm/gfx/tools/dmsh_reflect.py fullscreen_tri_info, raster_facts):
static vertex_id triangles with optional c1 constant-table lookups and optional single-UBO gl_Position.z
(used by pass_first_draw_cover_mask to elide full-screen render-target loads). No game files, no Metal compiler."""
from pathlib import Path
import struct
import sys
import unittest

TOOLS = Path(__file__).resolve().parents[3] / 'dm/gfx/tools'
sys.path.insert(0, str(TOOLS))
import dmsh_reflect  # noqa: E402


C1_FS_TRI = struct.pack('<12f',
    -1.0, -1.0, 0.0, 1.0,
     3.0, -1.0, 0.0, 1.0,
    -1.0,  3.0, 0.0, 1.0,
)

C1_HALF_TRI = struct.pack('<12f',
    -1.0, -1.0, 0.0, 1.0,
     0.0, -1.0, 0.0, 1.0,
    -1.0,  1.0, 0.0, 1.0,
)

C1_SRC_TMPL = """#include <metal_stdlib>
using namespace metal;
struct _16 {{ float4 _m0[4096]; }};
struct spvDescriptorSetBuffer0 {{
    constant _16* vp_c1 [[id(0)]];
    constant _16* vp_c6 [[id(1)]];
}};
struct main0_out {{ float4 gl_Position [[position]]; }};
vertex main0_out main0(constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]], uint gl_VertexIndex [[vertex_id]])
{{
    main0_out out = {{}};
    float _41 = as_type<float>(int(gl_VertexIndex));
    int _44 = as_type<int>(_41) << 4;
    uint _47 = uint(int(uint(_44) >> uint(2)));
    uint _49 = uint(int(uint(int(_47)) >> uint(2)));
    int _51 = int(_47) & 3;
    float _53 = (*spvDescriptorSet0.vp_c1)._m0[int(_49)][_51];
    int _55 = int(_47) + 1;
    uint _57 = uint(int(uint(_55) >> uint(2)));
    int _59 = _55 & 3;
    float _61 = (*spvDescriptorSet0.vp_c1)._m0[int(_57)][_59];
    int _63 = _44 + 12;
    uint _65 = uint(int(uint(_63) >> uint(2)));
    uint _67 = uint(int(uint(int(_65)) >> uint(2)));
    int _69 = int(_65) & 3;
    float _71 = (*spvDescriptorSet0.vp_c1)._m0[int(_67)][_69];
    out.gl_Position.x = _53;
    out.gl_Position.y = _61;
    out.gl_Position.z = {z_expr};
    out.gl_Position.w = _71;
    {remap}
    return out;
}}
"""


class FullscreenTri(unittest.TestCase):
    def test_c1_table_const_z(self):
        src = C1_SRC_TMPL.format(
            z_expr='0.5',
            remap='out.gl_Position.z = fma(out.gl_Position.z, 0.5, out.gl_Position.w * 0.5);',
        )
        bits, z_ubo = dmsh_reflect.fullscreen_tri_info(src, C1_FS_TRI)
        self.assertEqual(bits, 1 | 2 | 4 | 8)
        self.assertIsNone(z_ubo)
        self.assertEqual(dmsh_reflect.fullscreen_tri(src, C1_FS_TRI), bits)

    def test_c1_table_ubo_z_with_gl_remap(self):
        src = C1_SRC_TMPL.format(
            z_expr='(*spvDescriptorSet0.vp_c6)._m0[0].z',
            remap='out.gl_Position.z = fma(out.gl_Position.z, 0.5, out.gl_Position.w * 0.5);',
        )
        ra = dmsh_reflect.raster_facts('vs', src, C1_FS_TRI)
        self.assertEqual(ra.get('fs_tri'), 1 | 2)
        self.assertEqual(ra.get('fs_tri_z_ubo'), [3, 8, 1.0, 1])

    def test_c1_table_ubo_z_without_remap(self):
        src = C1_SRC_TMPL.format(z_expr='(*spvDescriptorSet0.vp_c6)._m0[2][1]', remap='')
        ra = dmsh_reflect.raster_facts('vs', src, C1_FS_TRI)
        self.assertEqual(ra.get('fs_tri'), 1 | 2)
        self.assertEqual(ra.get('fs_tri_z_ubo'), [3, 36, 1.0, 0])

    def test_missing_c1_rejected(self):
        src = C1_SRC_TMPL.format(z_expr='0.0', remap='')
        self.assertEqual(dmsh_reflect.fullscreen_tri_info(src, b''), (0, None))

    def test_non_covering_c1_triangle_rejected(self):
        src = C1_SRC_TMPL.format(z_expr='0.0', remap='')
        self.assertEqual(dmsh_reflect.fullscreen_tri_info(src, C1_HALF_TRI), (0, None))

    def test_driver_bank_z_rejected(self):
        src = C1_SRC_TMPL.format(z_expr='(*spvDescriptorSet0.vp_c2)._m0[0].z', remap='')
        self.assertEqual(dmsh_reflect.fullscreen_tri_info(src, C1_FS_TRI), (0, None))

    def test_bool_ternary_base_vertex_fs_tri(self):
        src = """#include <metal_stdlib>
using namespace metal;
struct _16 { float4 _m0[4096]; };
struct spvDescriptorSetBuffer0 { constant _16* vp_c0 [[id(0)]]; };
struct main0_out { float4 gl_Position [[position]]; };
vertex main0_out main0(constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]], uint gl_VertexIndex [[vertex_id]])
{
    main0_out out = {};
    out.gl_Position.x = 0.0;
    out.gl_Position.y = 0.0;
    out.gl_Position.z = 0.0;
    out.gl_Position.w = 1.0;
    float _36 = as_type<float>(int(gl_VertexIndex));
    int _39 = ~as_type<int>((*spvDescriptorSet0.vp_c0)._m0[100].x);
    int _41 = as_type<int>(_36) + _39;
    int _43 = _41 + 1;
    int _45 = _43 & 1;
    bool _49 = _45 != 0;
    int _51 = _43 & 2;
    bool _53 = _51 != 0;
    bool _55 = !_53;
    int _57 = _55 ? 1 : (-3);
    bool _59 = !_49;
    int _61 = _59 ? (-1) : 3;
    out.gl_Position.x = float(_61);
    out.gl_Position.y = float(_57);
    out.gl_Position.z = fma(out.gl_Position.z, 0.5, out.gl_Position.w * 0.5);
    return out;
}
"""
        bits, z_ubo = dmsh_reflect.fullscreen_tri_info(src)
        self.assertEqual(bits, 1 | 4 | 8)
        self.assertIsNone(z_ubo)

    def test_bool_unary_precedence_with_binary_ops(self):
        env = {'a': ('b', True), 'b': ('b', False)}
        # !a && !b must parse as (!a) && (!b) == False, not !(a && !b) == False;
        # !b && a must parse as (!b) && a == True, whereas !(b && a) would also be True;
        # !a || b must parse as (!a) || b == False, whereas !(a || b) is also False;
        # !b || b is True, and !a == b must parse as (!a) == b == True (whereas !(a == b) is True too);
        # !a == a must parse as (!a) == a == False (whereas !(a == a) is False);
        # !b && !a is False, and !a || !b is True (whereas !(a || !b) would be False!).
        self.assertEqual(dmsh_reflect._eval_fs_expr('!a || !b', env, 0), ('b', True))
        self.assertEqual(dmsh_reflect._eval_fs_expr('!a && b', env, 0), ('b', False))
        self.assertEqual(dmsh_reflect._eval_fs_expr('!b && a', env, 0), ('b', True))

    def test_layered_or_viewport_array_rejected(self):
        layered = """#include <metal_stdlib>
using namespace metal;
struct main0_out { float4 gl_Position [[position]]; uint gl_Layer [[render_target_array_index]]; };
vertex main0_out main0(uint gl_VertexIndex [[vertex_id]])
{
    main0_out out = {};
    bool a = (int(gl_VertexIndex) & 1) != 0;
    bool b = (int(gl_VertexIndex) & 2) != 0;
    out.gl_Position.x = !a ? (-1.0) : 3.0;
    out.gl_Position.y = !b ? 1.0 : (-3.0);
    out.gl_Position.z = 0.0;
    out.gl_Position.w = 1.0;
    out.gl_Layer = 0u;
    return out;
}
"""
        self.assertEqual(dmsh_reflect.fullscreen_tri_info(layered), (0, None))


if __name__ == '__main__':
    unittest.main()
