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

    def test_dedup_emitted_for_indexed_and_strip_draws(self):
        msl, info = dmsh_pvm.variant(VS_PULL_SRC, [2])
        self.assertIsNotNone(msl, info)
        self.assertIn('bool dm_dedup = dm_d.itype != 0u || dm_d.prim != 4u;', msl)
        self.assertIn('simd_prefix_exclusive_sum(uint(dm_is_new))', msl)
        self.assertIn('threadgroup uint dm_uvid[', msl)
        self.assertIn('threadgroup uchar dm_map[', msl)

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

    @unittest.skipUnless(os.environ.get('DMSH_TEST_GPU') == '1' and shutil.which('xcrun') and shutil.which('clang'), 'set DMSH_TEST_GPU=1 on macOS')
    def test_dedup_on_gpu_counts_vs_invocations_and_preserves_per_vertex_attrs(self):
        # Vertex shader that increments an atomic counter per invocation and writes vertex_id into locn2.
        # On a 4x4 grid (32 triangles, 25 unique vertices), indexed list and strip draws must shade each
        # unique vertex once while delivering exact corner values dm_pv2_{0,1,2} to the fragment shader.
        vs_cnt = """#include <metal_stdlib>
#include <simd/simd.h>

using namespace metal;

struct main0_out
{
    float4 m_2 [[user(locn2)]];
    float4 gl_Position [[position]] [[invariant]];
};

vertex main0_out main0(device atomic_uint* ctr [[buffer(0)]], uint gl_VertexIndex [[vertex_id]])
{
    main0_out out = {};
    atomic_fetch_add_explicit(ctr, 1u, memory_order_relaxed);
    // 5x5 grid of vertices in clip space: vertex v at (v%5, v/5)
    float gx = float(gl_VertexIndex % 5u) * 0.4 - 0.8;
    float gy = float(gl_VertexIndex / 5u) * 0.4 - 0.8;
    out.gl_Position = float4(gx, gy, 0.5, 1.0);
    out.m_2 = float4(float(gl_VertexIndex), float(gl_VertexIndex * 3u + 1u), float(gl_VertexIndex * 7u + 2u), 1.0);
    return out;
}
"""
        pvm_src, info = dmsh_pvm.variant(vs_cnt, [2])
        self.assertIsNotNone(pvm_src, info)
        self.assertEqual(info['prims'], 32)
        full_msl = pvm_src + """
struct fs_in
{
    float4 pv0 [[user(locn70), flat]];
    float4 pv1 [[user(locn71), flat]];
    float4 pv2 [[user(locn72), flat]];
};
fragment uint4 dm_fs(fs_in in [[stage_in]])
{
    return uint4(uint(in.pv0.x), uint(in.pv1.x), uint(in.pv2.x), uint(in.pv0.y + in.pv1.z));
}
"""
        host = r"""#import <Metal/Metal.h>
#include <stdio.h>
#include <string.h>
typedef struct { uint64_t ib, ind; uint32_t itype, prim, first, count; int32_t base_vertex; uint32_t base_instance, restart, ri; } pvm_draw;
int main(int ac, char **av) { @autoreleasepool {
    id<MTLDevice> dev = MTLCreateSystemDefaultDevice(); if (!dev) return 77;
    NSError *err = nil;
    id<MTLLibrary> lib = [dev newLibraryWithURL:[NSURL fileURLWithPath:@(av[1])] error:&err];
    if (!lib) { fprintf(stderr, "%s\n", err.localizedDescription.UTF8String); return 1; }
    MTLMeshRenderPipelineDescriptor *pd = [MTLMeshRenderPipelineDescriptor new];
    pd.meshFunction = [lib newFunctionWithName:@"dm_pvm"];
    pd.fragmentFunction = [lib newFunctionWithName:@"dm_fs"];
    pd.maxTotalThreadsPerMeshThreadgroup = 96;
    pd.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA32Uint;
    id<MTLRenderPipelineState> ps = [dev newRenderPipelineStateWithMeshDescriptor:pd options:0 reflection:nil error:&err];
    if (!ps) { fprintf(stderr, "%s\n", err.localizedDescription.UTF8String); return 1; }
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA32Uint width:64 height:64 mipmapped:NO];
    td.usage = MTLTextureUsageRenderTarget; td.storageMode = MTLStorageModeShared;
    id<MTLTexture> tex = [dev newTextureWithDescriptor:td];
    id<MTLCommandQueue> q = [dev newCommandQueue];
    id<MTLBuffer> ctr = [dev newBufferWithLength:16 options:MTLResourceStorageModeShared];
    // 4x4 grid = 32 triangles sharing 25 unique vertices
    uint16_t idx[96]; int k = 0;
    for (int y = 0; y < 4; y++) for (int x = 0; x < 4; x++) {
        uint16_t v0 = y * 5 + x, v1 = v0 + 1, v2 = v0 + 5, v3 = v0 + 6;
        idx[k++] = v0; idx[k++] = v1; idx[k++] = v3;
        idx[k++] = v0; idx[k++] = v3; idx[k++] = v2;
    }
    id<MTLBuffer> ib = [dev newBufferWithBytes:idx length:sizeof idx options:MTLResourceStorageModeShared];
    // Case 1: indexed triangle list (32 tris, 25 unique vertices -> VS must run exactly 25 times, not 96)
    *(uint32_t *)ctr.contents = 0;
    pvm_draw d = { ib.gpuAddress, 0, 2, 4, 0, 96, 0, 0, 0, 0 };
    MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor renderPassDescriptor];
    rp.colorAttachments[0].texture = tex; rp.colorAttachments[0].loadAction = MTLLoadActionClear; rp.colorAttachments[0].storeAction = MTLStoreActionStore;
    rp.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 0, 0);
    id<MTLCommandBuffer> cb = [q commandBuffer];
    id<MTLRenderCommandEncoder> en = [cb renderCommandEncoderWithDescriptor:rp];
    [en setRenderPipelineState:ps];
    [en setMeshBuffer:ctr offset:0 atIndex:0];
    [en setMeshBytes:&d length:sizeof d atIndex:12];
    [en useResource:ib usage:MTLResourceUsageRead stages:MTLRenderStageMesh];
    [en drawMeshThreadgroups:MTLSizeMake(1, 1, 1) threadsPerObjectThreadgroup:MTLSizeMake(1, 1, 1) threadsPerMeshThreadgroup:MTLSizeMake(96, 1, 1)];
    [en endEncoding]; [cb commit]; [cb waitUntilCompleted];
    if (cb.error) { fprintf(stderr, "%s\n", cb.error.localizedDescription.UTF8String); return 1; }
    uint32_t inv1 = *(uint32_t *)ctr.contents;
    uint32_t px[64][64][4]; [tex getBytes:px bytesPerRow:64 * 16 fromRegion:MTLRegionMake2D(0, 0, 64, 64) mipmapLevel:0];
    // Sample inside first triangle (v0=0, v1=1, v3=6): clip (-0.8,-0.8), (-0.4,-0.8), (-0.4,-0.4) -> NDC (-0.5,-0.7) -> pixel (16, 54)
    int hit0 = 0, bad = 0;
    for (int y = 0; y < 64; y++) for (int x = 0; x < 64; x++) {
        uint32_t a = px[y][x][0], b = px[y][x][1], c = px[y][x][2], chk = px[y][x][3];
        if (chk == 0) continue;
        if (chk != (a * 3u + 1u) + (b * 7u + 2u)) bad++;
        if (a == 0 && b == 1 && c == 6) hit0++;
    }
    printf("indexed: inv=%u hit0=%d bad=%d\n", inv1, hit0, bad);
    if (inv1 != 25 || hit0 == 0 || bad != 0) return 1;
    // Case 2: non-indexed triangle strip of 10 verts (8 tris, 10 unique verts -> VS must run exactly 10 times, not 24)
    *(uint32_t *)ctr.contents = 0;
    pvm_draw d2 = { 0, 0, 0, 5, 0, 10, 0, 0, 0, 0 };
    cb = [q commandBuffer]; en = [cb renderCommandEncoderWithDescriptor:rp];
    [en setRenderPipelineState:ps]; [en setMeshBuffer:ctr offset:0 atIndex:0]; [en setMeshBytes:&d2 length:sizeof d2 atIndex:12];
    [en drawMeshThreadgroups:MTLSizeMake(1, 1, 1) threadsPerObjectThreadgroup:MTLSizeMake(1, 1, 1) threadsPerMeshThreadgroup:MTLSizeMake(96, 1, 1)];
    [en endEncoding]; [cb commit]; [cb waitUntilCompleted];
    uint32_t inv2 = *(uint32_t *)ctr.contents;
    printf("strip: inv=%u\n", inv2);
    if (inv2 != 10) return 1;
    // Case 3: indexed draw with all-restart indices -> VS runs 0 times and draws nothing
    uint16_t ridx[6] = { 0xffff, 0xffff, 0xffff, 0xffff, 0xffff, 0xffff };
    id<MTLBuffer> rib = [dev newBufferWithBytes:ridx length:sizeof ridx options:MTLResourceStorageModeShared];
    *(uint32_t *)ctr.contents = 0;
    pvm_draw d3 = { rib.gpuAddress, 0, 2, 4, 0, 6, 0, 0, 1, 0xffff };
    cb = [q commandBuffer]; en = [cb renderCommandEncoderWithDescriptor:rp];
    [en setRenderPipelineState:ps]; [en setMeshBuffer:ctr offset:0 atIndex:0]; [en setMeshBytes:&d3 length:sizeof d3 atIndex:12];
    [en useResource:rib usage:MTLResourceUsageRead stages:MTLRenderStageMesh];
    [en drawMeshThreadgroups:MTLSizeMake(1, 1, 1) threadsPerObjectThreadgroup:MTLSizeMake(1, 1, 1) threadsPerMeshThreadgroup:MTLSizeMake(96, 1, 1)];
    [en endEncoding]; [cb commit]; [cb waitUntilCompleted];
    uint32_t inv3 = *(uint32_t *)ctr.contents;
    printf("all-restart: inv=%u\n", inv3);
    if (inv3 != 0) return 1;
    return 0;
} }
"""
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / 'p.metal').write_text(full_msl)
            r = subprocess.run([*dmsh_chain.MAC_METAL, str(d / 'p.metal'), '-o', str(d / 'p.air')], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(d / 'p.air'), '-o', str(d / 'p.metallib')], check=True)
            (d / 'h.m').write_text(host)
            subprocess.run(['clang', '-fobjc-arc', '-framework', 'Metal', '-framework', 'Foundation', str(d / 'h.m'), '-o', str(d / 'h')], check=True)
            out = subprocess.run([str(d / 'h'), str(d / 'p.metallib')], capture_output=True, text=True)
            if out.returncode == 77:
                self.skipTest('no Metal device')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)


if __name__ == '__main__':
    unittest.main()
