"""dmsh_prefix.py: vertex functions write each float4 user(locnN) output also as its x / xy / xyz prefixes, and each pixel shader declares the prefix covering its reads, so a
pipeline stores only the components its fragment reads (T-189). Run: python3 dm/gfx/tests/test_dmsh_prefix.py (DMSH_TEST_GPU=1 also links and draws on the GPU)."""
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import json
import dmsh_prefix as px

VS = """#include <metal_stdlib>
using namespace metal;

struct main0_out
{
    float4 m_1 [[user(locn1)]];
    float4 m_2 [[user(locn2)]];
    float4 m_3 [[user(locn3)]];
    float4 gl_Position [[position, invariant]];
};

static inline main0_out body(uint v)
{
    main0_out out = {};
    out.m_1 = float4(0.25, 0.5, 0.75, 1.0);
    out.m_2 = float4(0.125, 0.0, 0.0, 1.0);
    out.m_3 = float4(0.5, 0.25, 0.0, 1.0);
    out.gl_Position = float4(v == 1u ? 3.0 : -1.0, v == 2u ? 3.0 : -1.0, 0.0, 1.0);
    return out;
}

vertex main0_out main0(uint v [[vertex_id]])
{
    main0_out out = body(v);
    if (v > 9u) return out;
    return out;
}

vertex main0_out main0_z(uint v [[vertex_id]])
{
    return body(v);
}

vertex void main0_gs(uint v [[vertex_id]])
{
    if (v > 1u) return;
}
"""

FS = """#include <metal_stdlib>
using namespace metal;

struct main0_out
{
    float4 m_9 [[color(0)]];
};

struct main0_in
{
    float4 m_1 [[user(locn1)]];
    float4 m_2 [[user(locn2), flat]];
    float4 m_3 [[user(locn3), center_no_perspective]];
};

fragment main0_out main0(main0_in in [[stage_in]])
{
    main0_out out = {};
    out.m_9 = float4(in.m_1.xyz, in.m_2.x + in.m_3.g);
    return out;
}
"""


class Producer(unittest.TestCase):
    def test_variants_and_copies(self):
        s = px.producer(VS)
        for n in (1, 2, 3):
            self.assertIn(f'float m_{n}_x [[user(locn{n}_x)]];', s)
            self.assertIn(f'float2 m_{n}_xy [[user(locn{n}_xy)]];', s)
            self.assertIn(f'float3 m_{n}_xyz [[user(locn{n}_xyz)]];', s)
        # every return of a vertex function returning the struct writes them; main0 has two returns, main0_z returns an expression
        self.assertEqual(s.count(px.MARK + 'return out;'), 2)
        self.assertEqual(s.count(px.MARK + 'return dm_pfx;'), 1)
        self.assertIn('main0_out dm_pfx = body(v);', s)
        self.assertIn('out.m_3_xyz = out.m_3.xyz;', s)
        # a helper returning the struct and a void vertex function are left as they are
        self.assertIn('    return out;\n}\n\nvertex main0_out main0(', s)
        self.assertIn('if (v > 1u) return;', s)

    def test_idempotent(self):
        s = px.producer(VS)
        self.assertEqual(px.producer(s), s)

    def test_switch_off_gives_the_input(self):   # DMSH_PREFIX=0
        self.assertNotEqual(px.producer(VS), VS)
        self.assertNotEqual(px.consumer(FS)[0], FS)
        old = px.PREFIX
        try:
            px.PREFIX = False
            self.assertEqual(px.producer(VS), VS)
            self.assertEqual(px.consumer(FS), (FS, {}))
        finally: px.PREFIX = old

    def test_switch_enters_the_key(self):
        self.assertIn("b'\\0prefix\\0' + str(int(dmsh_prefix.PREFIX)).encode()", (Path(__file__).resolve().parents[1] / 'tools' / 'dmsh_build.py').read_text())

    def test_reflection_records_narrowed_inputs(self):   # the host refuses such a pixel shader in a mesh pipeline (nvn_geometry.inc mtk_refused)
        tools = Path(__file__).resolve().parents[1] / 'tools'
        build = (tools / 'dmsh_build.py').read_text()
        self.assertIn("src, prefix_in = dmsh_prefix.consumer(src)", build)
        self.assertIn("**({'prefix_in': {str(n): w for n, w in prefix_in.items()}} if prefix_in else {})", build)
        done = px.consumer(FS)[1]
        self.assertEqual(json.loads(json.dumps({'prefix_in': {str(n): w for n, w in done.items()}})), {'prefix_in': {'1': 3, '2': 1, '3': 2}})
        host = (tools.parent / 'nvn' / 'nvn_mtl.m').read_text()
        self.assertIn('j[@"prefix_in"]', host)
        self.assertIn('mtk_refused(fs)', (tools.parent / 'nvn' / 'nvn_geometry.inc').read_text())

    def test_mesh_and_fragment_sources_unchanged(self):
        self.assertEqual(px.producer(FS), FS)
        mesh = VS + '\n[[mesh]] void m(int x) {}\n'
        self.assertEqual(px.producer(mesh), mesh)

    def test_qualifiers_copied(self):
        s = px.producer(VS.replace('[[user(locn2)]]', '[[user(locn2), flat]]'))
        self.assertIn('float2 m_2_xy [[user(locn2_xy), flat]];', s)


class Consumer(unittest.TestCase):
    def test_widths(self):
        s, done = px.consumer(FS)
        self.assertEqual(done, {1: 3, 2: 1, 3: 2})
        self.assertIn('float3 m_1 [[user(locn1_xyz)]];', s)
        self.assertIn('float m_2 [[user(locn2_x), flat]];', s)
        self.assertIn('float2 m_3 [[user(locn3_xy), center_no_perspective]];', s)
        self.assertIn('in.m_2 + in.m_3.g', s)   # a scalar input is read without a swizzle

    def test_scalar_repeated_swizzle(self):
        s, done = px.consumer(FS.replace('in.m_2.x + in.m_3.g', 'dot(in.m_2.xx, in.m_3.xy)'))
        self.assertEqual(done[2], 1); self.assertIn('dot(float2(in.m_2), in.m_3.xy)', s)

    def test_whole_w_indexed_unread(self):
        for expr in ('in.m_1.xyz + in.m_1.w', 'in.m_1.xww', 'float3(in.m_1[2])', 'in.m_1.aaa', 'float4(in.m_1).xyz'):
            self.assertNotIn(1, px.consumer(FS.replace('in.m_1.xyz', expr))[1], expr)
        unread = FS.replace('in.m_1.xyz', 'float3(0.0)')
        self.assertNotIn(1, px.consumer(unread)[1])
        self.assertIn('float4 m_1 [[user(locn1)]];', px.consumer(unread)[0])

    def test_rgba(self):
        self.assertEqual(px.reads(FS.replace('in.m_1.xyz', 'in.m_1.rg'), 'm_1'), 2)

    def test_per_vertex_inputs_left(self):
        src = FS.replace('    float4 m_1 [[user(locn1)]];', '    vertex_value<float4> m_1 [[user(locn1)]];')
        self.assertNotIn(1, px.consumer(src)[1])

    def test_declared(self):
        self.assertEqual(px.declared(px.consumer(FS)[0]), {(1, 'xyz'), (2, 'x'), (3, 'xy')})


class Restrict(unittest.TestCase):
    def test_keeps_only_named(self):
        s = px.restrict(px.producer(VS), {(1, 'xyz'), (3, 'xy')})
        self.assertIn('m_1_xyz [[user(locn1_xyz)]]', s)
        self.assertIn('m_3_xy [[user(locn3_xy)]]', s)
        self.assertNotIn('locn1_x)', s); self.assertNotIn('locn2_', s)
        self.assertNotIn('m_2_x', s); self.assertIn('out.m_1_xyz = out.m_1.xyz;', s); self.assertNotIn('out.m_1_xy =', s)
        self.assertEqual(px.restrict(px.producer(VS), set()).count('_x'), 0)


METAL_OK = shutil.which('xcrun') and subprocess.run(['xcrun', '-sdk', 'macosx', '-f', 'metal'], capture_output=True).returncode == 0


@unittest.skipUnless(METAL_OK, 'no Metal compiler')
class Compiles(unittest.TestCase):
    def test_both_sides_compile(self):
        with tempfile.TemporaryDirectory() as d:
            for name, src in (('v', px.producer(VS)), ('f', px.consumer(FS)[0]), ('r', px.restrict(px.producer(VS), {(1, 'x')}))):
                f = Path(d, name + '.metal'); f.write_text(src)
                r = subprocess.run(['xcrun', '-sdk', 'macosx', 'metal', '-c', str(f), '-o', str(f.with_suffix('.air'))], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, name + ': ' + r.stderr[-1500:])


HOST = r"""
#import <Metal/Metal.h>
#include <stdio.h>
int main(int argc, char **argv) { @autoreleasepool {
    id<MTLDevice> d = MTLCreateSystemDefaultDevice(); NSError *e = nil;
    id<MTLLibrary> vl = [d newLibraryWithURL:[NSURL fileURLWithPath:@(argv[1])] error:&e], fl = [d newLibraryWithURL:[NSURL fileURLWithPath:@(argv[2])] error:&e];
    if (!vl || !fl) { printf("library: %s\n", e.description.UTF8String); return 1; }
    MTLRenderPipelineDescriptor *p = [MTLRenderPipelineDescriptor new];
    p.vertexFunction = [vl newFunctionWithName:@"main0"]; p.fragmentFunction = [fl newFunctionWithName:@"main0"]; p.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA32Float;
    id<MTLRenderPipelineState> ps = [d newRenderPipelineStateWithDescriptor:p error:&e]; if (!ps) { printf("pipeline: %s\n", e.description.UTF8String); return 1; }
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA32Float width:4 height:4 mipmapped:NO];
    td.usage = MTLTextureUsageRenderTarget; td.storageMode = MTLStorageModeShared; id<MTLTexture> t = [d newTextureWithDescriptor:td];
    id<MTLCommandBuffer> cb = [[d newCommandQueue] commandBuffer]; MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor new];
    rp.colorAttachments[0].texture = t; rp.colorAttachments[0].loadAction = MTLLoadActionClear; rp.colorAttachments[0].storeAction = MTLStoreActionStore;
    id<MTLRenderCommandEncoder> en = [cb renderCommandEncoderWithDescriptor:rp]; [en setRenderPipelineState:ps];
    [en drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3]; [en endEncoding]; [cb commit]; [cb waitUntilCompleted];
    float px[64]; [t getBytes:px bytesPerRow:64 fromRegion:MTLRegionMake2D(0, 0, 4, 4) mipmapLevel:0];
    printf("%g %g %g %g\n", px[20], px[21], px[22], px[23]); return 0; } }
"""


@unittest.skipUnless(os.environ.get('DMSH_TEST_GPU') == '1' and METAL_OK, 'set DMSH_TEST_GPU=1 (links and draws on the GPU)')
class OnTheGpu(unittest.TestCase):
    def draw(self, vs, fs):
        with tempfile.TemporaryDirectory() as d:
            libs = []
            for name, src in (('v', vs), ('f', fs)):
                f = Path(d, name + '.metal'); f.write_text(src); lib = f.with_suffix('.metallib'); libs.append(str(lib))
                r = subprocess.run(['xcrun', '-sdk', 'macosx', 'metal', str(f), '-o', str(lib)], capture_output=True, text=True); self.assertEqual(r.returncode, 0, r.stderr[-1500:])
            host = Path(d, 'h.m'); host.write_text(HOST); exe = Path(d, 'h')
            r = subprocess.run(['clang', '-fobjc-arc', '-framework', 'Metal', '-framework', 'Foundation', str(host), '-o', str(exe)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr[-1500:])
            r = subprocess.run([str(exe), *libs], capture_output=True, text=True)
            return r.returncode, r.stdout.strip()

    def test_narrowed_draws_the_same(self):
        rc, base = self.draw(VS, FS)
        self.assertEqual(rc, 0, base)
        rc, narrow = self.draw(px.producer(VS), px.consumer(FS)[0])
        self.assertEqual(rc, 0, narrow)
        self.assertEqual(narrow, base)
        self.assertEqual(base.split(), ['0.25', '0.5', '0.75', '0.375'])

    def test_float4_fragment_still_links(self):
        rc, out = self.draw(px.producer(VS), FS)
        self.assertEqual(rc, 0, out)

    def test_unconverted_producer_fails_to_link(self):   # why every vertex function must be converted
        rc, out = self.draw(VS, px.consumer(FS)[0])
        self.assertNotEqual(rc, 0, out)


if __name__ == '__main__':
    unittest.main()
