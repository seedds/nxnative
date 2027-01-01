#!/usr/bin/env python3
"""Pre-Apple10 LDTRAM per-vertex mesh fallback tests (dmsh_pvm.py and dmsh_rewrite.per_vertex_prim)."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'dm/gfx/tools'))
sys.path.insert(0, str(ROOT / 'dm/ios/tools'))
import dmsh_chain  # noqa: E402
import dmsh_pvm  # noqa: E402
import dmsh_rewrite  # noqa: E402
import ios_metal  # noqa: E402

PS_SRC = """#include <metal_stdlib>
#include <simd/simd.h>

using namespace metal;

struct main0_out
{
    float4 m_83 [[color(0)]];
};

struct main0_in
{
    float4 m_72 [[user(locn0)]];
    float4 dm_pv2_0 [[user(locn70), flat]];
    float4 dm_pv2_1 [[user(locn71), flat]];
    float4 dm_pv2_2 [[user(locn72), flat]];
    float3 gl_BaryCoordEXT [[barycentric_coord, center_perspective]];
};

fragment main0_out main0(main0_in in [[stage_in]])
{
    main0_out out = {};
    float _a = in.dm_pv2_0.x;
    float _b = in.dm_pv2_1.y;
    float _c = in.dm_pv2_2.z;
    out.m_83 = float4(_a, _b, _c, 1.0) + in.m_72;
    return out;
}
"""

VS_PULL_SRC = """#include <metal_stdlib>
#include <simd/simd.h>

using namespace metal;

struct spvDescriptorSetBuffer0
{
    constant float4* vp_c3 [[id(0)]];
};

struct main0_out
{
    float4 m_0 [[user(locn0)]];
    float3 m_2 [[user(locn2)]];
    uint4 m_3 [[user(locn3), flat]];
    float4 gl_Position [[position]] [[invariant]];
    float gl_PointSize [[point_size]];
};

struct main0_in
{
    float4 m_0 [[attribute(0)]];
    float4 m_1 [[attribute(1)]];
};

vertex main0_out main0(main0_in in [[stage_in]], constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]], uint gl_VertexIndex [[vertex_id]], uint gl_InstanceIndex [[instance_id]])
{
    main0_out out = {};
    out.gl_Position = in.m_0;
    out.m_0 = in.m_1;
    out.m_2 = in.m_1.xyz;
    out.m_3 = uint4(gl_VertexIndex, gl_InstanceIndex, 0u, 1u);
    out.gl_PointSize = 1.0;
    return out;
}

vertex main0_out main0_z(main0_in in [[stage_in]], constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]], uint gl_VertexIndex [[vertex_id]], uint gl_InstanceIndex [[instance_id]])
{
    main0_out out = {};
    out.gl_Position = in.m_0;
    out.m_0 = in.m_1;
    out.m_2 = in.m_1.xyz;
    out.m_3 = uint4(gl_VertexIndex, gl_InstanceIndex, 0u, 1u);
    out.gl_PointSize = 1.0;
    return out;
}
"""

VS_NO_STAGEIN_SRC = """#include <metal_stdlib>
#include <simd/simd.h>

using namespace metal;

struct main0_out
{
    float4 m_2 [[user(locn2)]];
    uint gl_Layer [[render_target_array_index]];
    uint gl_ViewportIndex [[viewport_array_index]];
    float gl_ClipDistance [[clip_distance]] [2];
    float4 gl_Position [[position]] [[invariant]];
};

vertex main0_out main0(uint gl_VertexIndex [[vertex_id]], uint gl_BaseVertex [[base_vertex]])
{
    main0_out out = {};
    out.gl_Position = float4(float(gl_VertexIndex), 0.0, 0.5, 1.0);
    out.m_2 = float4(float(gl_BaseVertex), 1.0, 2.0, 3.0);
    out.gl_Layer = 1u;
    out.gl_ViewportIndex = 0u;
    out.gl_ClipDistance[0] = 1.0;
    out.gl_ClipDistance[1] = 1.0;
    return out;
}
"""


class PerVertexMeshTests(unittest.TestCase):
    def test_per_vertex_locs_and_prim_roundtrip(self):
        self.assertEqual(dmsh_rewrite.per_vertex_locs(PS_SRC), [2])
        vv = dmsh_rewrite.per_vertex(PS_SRC)
        self.assertIn('vertex_value<float4>', vv)
        prim, locs = dmsh_rewrite.per_vertex_prim(vv)
        self.assertEqual(locs, [2])
        self.assertNotIn('vertex_value<', prim)
        for v in range(3):
            self.assertIn(f'float4 dm_pv2_{v} [[user(locn{70 + v}), flat]];', prim)
        self.assertIn('in.dm_pv2_0.x', prim)
        self.assertIn('in.dm_pv2_1.y', prim)
        self.assertIn('in.dm_pv2_2.z', prim)

    def test_per_vertex_prim_compiles_without_metal4_flag_on_ios(self):
        vv = dmsh_rewrite.per_vertex(PS_SRC)
        prim, _ = dmsh_rewrite.per_vertex_prim(vv)
        calls = []
        real_compile, real_spawn = ios_metal.dmsh_pch.compile, ios_metal.dmsh_pch.spawn_run
        try:
            ios_metal.dmsh_pch.compile = lambda metal, msl, air: calls.append(metal)
            ios_metal.dmsh_pch.spawn_run = lambda *a, **k: None
            with tempfile.TemporaryDirectory() as d:
                p = Path(d) / 'bpv.metal'; p.write_text(prim)
                ios_metal.compile(str(p), str(Path(d) / 'bpv.air'), str(Path(d) / 'bpv.metallib'))
        finally:
            ios_metal.dmsh_pch.compile, ios_metal.dmsh_pch.spawn_run = real_compile, real_spawn
        self.assertNotIn(ios_metal.METAL4_FLAG, calls[0])

    def test_pulling_vs_wrapped_to_mesh(self):
        msl, info = dmsh_pvm.variant(VS_PULL_SRC, [2, 3, 5])
        self.assertIsNotNone(msl, info)
        self.assertTrue(info['pull'])
        self.assertEqual(info['entry'], 'dm_pvm')
        self.assertEqual(info['entry_z'], 'dm_pvm_z')
        self.assertEqual(info['locs'], [2, 3, 5])
        self.assertEqual(info['prims'], 32)
        self.assertIn('[[mesh]] void dm_pvm(', msl)
        self.assertIn('[[mesh]] void dm_pvm_z(', msl)
        self.assertNotIn('[[point_size]]', msl)
        # float3 -> padded uint4 with 1.0f in w; uint4 -> bit-exact; missing loc 5 -> (0,0,0,1)
        self.assertIn('uint4(as_type<uint3>(dm_o.m_2), 0x3f800000u)', msl)
        self.assertIn('as_type<uint4>(dm_o.m_3)', msl)
        self.assertIn('uint4(0u, 0u, 0u, 0x3f800000u)', msl)
        for l in (2, 3, 5):
            for v in range(3):
                self.assertIn(f'float4 dm_pv{l}_{v} [[user(locn{64 + 3 * l + v})]];', msl)

    def test_no_stagein_vs_moves_layer_and_viewport_to_prim(self):
        msl, info = dmsh_pvm.variant(VS_NO_STAGEIN_SRC, [2])
        self.assertIsNotNone(msl, info)
        self.assertFalse(info['pull'])
        self.assertEqual(info['entry'], 'dm_pvm')
        self.assertIsNone(info['entry_z'])
        self.assertIn('uint dm_layer [[render_target_array_index]];', msl)
        self.assertIn('uint dm_vp [[viewport_array_index]];', msl)
        self.assertIn('for (uint dm_k = 0u; dm_k < 2u; dm_k++) dm_vo.gl_ClipDistance[dm_k] = dm_o.gl_ClipDistance[dm_k];', msl)
        # VOut struct must not retain render_target_array_index / viewport_array_index
        vout = msl.split('struct dm_pv_vout')[1].split('};')[0]
        self.assertNotIn('render_target_array_index', vout)
        self.assertNotIn('viewport_array_index', vout)

    def test_select_locs_respects_scalar_budget(self):
        # 20 float4 outputs + pos = 84 scalars -> 40 scalars left -> at most 3 LDTRAM locs (36 scalars)
        outs = '\n'.join(f'    float4 m_{i} [[user(locn{i})]];' for i in range(20))
        big_vs = f"""#include <metal_stdlib>
using namespace metal;
struct main0_out
{{
{outs}
    float4 gl_Position [[position]];
}};
vertex main0_out main0()
{{
    main0_out o = {{}};
    return o;
}}
"""
        chosen = dmsh_pvm.select_locs(big_vs, [0, 1, 2, 3, 4], pair_locs=[2, 3])
        self.assertEqual(chosen, [2, 3])
        msl, info = dmsh_pvm.variant(big_vs, chosen)
        self.assertIsNotNone(msl, info)
        self.assertIn(info['prims'], (16, 8, 4, 2, 1))
        # Requesting 4 locs (84 + 48 = 132 > 124) must be refused
        bad, why = dmsh_pvm.variant(big_vs, [0, 1, 2, 3])
        self.assertIsNone(bad)
        self.assertIn('124', why)

    def test_prims_for_accounts_for_layer_and_viewport_tg_staging(self):
        # 16 locs -> 16*16 + 1 = 257 B/vert (3*32*257 = 24,672 <= 24,576? no, P=16); with 15 locs:
        # without p_extra: 3*32*(16*15 + 1) = 23,136 <= 24,576 (P=32 if MESH_BYTES allows);
        # with p_extra=2 (+8 B/vert): 3*32*(241 + 8) = 23,904 <= 24,576; with 16 locs and p_extra=0 vs p_extra=2 check tight TG_BUDGET boundary
        # Pick small vbytes/pbytes so TG_BUDGET is the sole constraint: 3*32*(16*15 + 1 + 4*2) = 23,904 <= 24,576, while 3*32*(16*16 + 1 + 4*2) = 25,440 > 24,576.
        # At nlocs=15 with TG_BUDGET=24576: 3*32*(241) = 23136; test exact boundary where p_extra lowers P by checking TG_BUDGET formula directly:
        for nlocs in (1, 8, 16):
            for p_extra in (0, 1, 2):
                p = dmsh_pvm._prims_for(16, 4 + 4 * p_extra + 48 * nlocs, nlocs, p_extra)
                self.assertLessEqual(3 * p * (16 * nlocs + 1 + 4 * p_extra), dmsh_pvm.TG_BUDGET)

    @unittest.skipUnless(os.environ.get('DMSH_TEST_METAL') and shutil.which('xcrun'), 'set DMSH_TEST_METAL=1 to compile with Metal')
    def test_generated_mesh_and_bpv_compile(self):
        vv = dmsh_rewrite.per_vertex(PS_SRC)
        prim, _ = dmsh_rewrite.per_vertex_prim(vv)
        pvm_pull, _ = dmsh_pvm.variant(VS_PULL_SRC, [2, 3])
        pvm_plain, _ = dmsh_pvm.variant(VS_NO_STAGEIN_SRC, [2])
        with tempfile.TemporaryDirectory() as d:
            for name, text in (('bpv', prim), ('pvm_pull', pvm_pull), ('pvm_plain', pvm_plain)):
                p = Path(d) / f'{name}.metal'; p.write_text(text)
                for metal in (dmsh_chain.MAC_METAL, ios_metal.METAL):
                    r = subprocess.run([*metal, str(p), '-o', str(Path(d) / f'{name}.air')], capture_output=True, text=True)
                    self.assertEqual(r.returncode, 0, f'{name} ({metal}): {r.stderr}')


if __name__ == '__main__':
    unittest.main()
