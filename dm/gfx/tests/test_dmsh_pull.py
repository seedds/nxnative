"""Pulling vertex inputs (dm/gfx/tools/dmsh_pull.py): small vertex shaders in the translator's MSL shape, no game needed. The variant must drop [[stage_in]] from main0 and main0_z,
add the layout block at buffer 16 and the vertex / instance / base instance ids it lacks (keeping the ones the shader declares), fill every input through dm_fetch with as_type to
its declared type, add the wide-line entries (main0_wl, main0_z_wl: the body as a function run for both endpoints of the corner's segment, its outputs interpolated when the
segment is clipped; no entries when a parameter or an output is one it cannot handle), leave the other entry points out, decline shaders it does not fit, and compile with the
Metal compiler for macOS and iOS (temporary files only in a temporary folder). t_wline.m draws with the wide-line entry on the GPU."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import dmsh_pull

def shader(types, extra='', ids='', tf=False, gs=False, ret=False):
    """types: the MSL type of each input in location order ('float4' / 'uint4' / 'int4'); ids: extra parameters of main0 / main0_z (e.g. a [[vertex_id]]); ret: more outputs
    (an interpolated one before the position, a flat one, clip distances) and an early return"""
    ins = ''.join(f'    {t} m_{l} [[attribute({l})]];\n' for l, t in enumerate(types))
    use = ''.join(f'    acc += float4(as_type<float4>(in.m_{l}));\n' if t != 'float4' else f'    acc += in.m_{l};\n' for l, t in enumerate(types))
    early = '    if (acc.x > 5.0)\n    {\n        return out;\n    }\n    out.c = acc;\n    out.f = acc;\n    out.gl_ClipDistance[1] = acc.y;\n' if ret else ''
    main = lambda name: (f'\nvertex main0_out {name}(main0_in in [[stage_in]], constant float4& u [[buffer(0)]]{ids})\n{{\n    main0_out out = {{}};\n    float4 acc = u;\n{use}{early}'
                         f'    out.gl_Position = acc;\n    return out;\n}}\n')
    outs = ('    float4 c [[user(locn0)]];\n    float4 gl_Position [[position, invariant]];\n    float4 f [[user(locn1), flat]];\n    float gl_ClipDistance [[clip_distance]] [2];\n'
            if ret else '    float4 gl_Position [[position, invariant]];\n')
    src = ('#include <metal_stdlib>\n#include <simd/simd.h>\n\nusing namespace metal;\n\nstruct main0_out\n{\n' + outs + '};\n\n'
           'struct main0_in\n{\n' + ins.rstrip('\n') + '\n};\n' + extra)
    src += main('main0') + main('main0_z')
    if tf: src += '\nvertex void main0_tf(main0_in in [[stage_in]], constant float4& u [[buffer(0)]], uint dm_vid [[vertex_id]], device uint* dm_tf0 [[buffer(8)]])\n{\n    dm_tf0[dm_vid] = 0u;\n}\n'
    if gs: src += '\nvertex void main0_gs(main0_in in [[stage_in]], constant float4& u [[buffer(0)]], uint dm_vid [[vertex_id]])\n{\n    (void)in;\n}\n'
    return src

class PullingInputs(unittest.TestCase):
    def compiles(self, msl):
        with tempfile.TemporaryDirectory(prefix='dmsh_pull_test_') as d:
            p = Path(d) / 'v.metal'; p.write_text(msl)
            for sdk in ('macosx', 'iphoneos'):
                r = subprocess.run(['xcrun', '-sdk', sdk, 'metal', '-c', '-fpreserve-invariance', str(p), '-o', str(Path(d) / f'v.{sdk}.air')], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, f'{sdk}: {r.stderr[:600]}')

    def test_inputs_through_the_layout_block(self):
        v, info = dmsh_pull.variant(shader(['float4', 'uint4', 'int4']))
        self.assertEqual(info, {'entry': 'main0', 'entry_z': 'main0_z', 'slot': 16, 'inputs': [0, 1, 2], 'entry_wl': 'main0_wl', 'entry_z_wl': 'main0_z_wl'})
        self.assertNotIn('[[stage_in]]', v)
        self.assertNotIn('[[attribute(', v)
        self.assertEqual(v.count('constant dm_vlayout& dm_lay [[buffer(16)]]'), 4)   # main0 and main0_z, and their wide-line entries
        self.assertEqual(v.count('    in.m_1 = as_type<uint4>(dm_fetch(dm_lay, 1u, dm_vid, dm_iid, dm_bi));'), 2)
        self.assertEqual(v.count('    in.m_2 = as_type<int4>(dm_fetch(dm_lay, 2u, dm_vid, dm_iid, dm_bi));'), 2)
        self.assertEqual(v.count('    in.m_2 = as_type<int4>(dm_fetch(dm_lay, 2u, dm_v, dm_i, dm_b));'), 1)   # dm_wl_in, which both wide-line entries call
        self.assertEqual(v.count('uint dm_vid [[vertex_id]], uint dm_iid [[instance_id]], uint dm_bi [[base_instance]]'), 2)
        self.compiles(v)

    def test_keeps_the_ids_the_shader_declares(self):
        v, info = dmsh_pull.variant(shader(['float4'], ids=', uint gl_InstanceIndex [[instance_id]], uint gl_BaseInstance [[base_instance]], uint gl_VertexIndex [[vertex_id]]'))
        self.assertEqual(v.count('dm_fetch(dm_lay, 0u, gl_VertexIndex, gl_InstanceIndex, gl_BaseInstance)'), 2)
        self.assertEqual(v.count('dm_wlb_main0(dm_wl_in(dm_lay, dm_e.x, gl_InstanceIndex, gl_BaseInstance), u, gl_InstanceIndex, gl_BaseInstance, dm_e.x, dm_lay)'), 1)   # the shader's own ids, its vertex ID the endpoint's
        self.assertNotIn('uint dm_vid [[vertex_id]]', v); self.assertNotIn('uint dm_iid [[instance_id]]', v); self.assertNotIn('uint dm_bi [[base_instance]]', v)   # no second id
        self.compiles(v)

    def test_wide_line_entry(self):
        v, info = dmsh_pull.variant(shader(['float4', 'uint4'], ret=True))
        self.assertEqual((info['entry_wl'], info['entry_z_wl']), ('main0_wl', 'main0_z_wl'))
        for e in ('main0', 'main0_z'):
            f = v[v.index(f'vertex main0_out {e}_wl('):]; f = f[:f.index('\n}\n')]
            self.assertIn('uint dm_wcorner [[vertex_id]]', f); self.assertEqual(f.count('[[vertex_id]]'), 1)   # the corner, not the endpoint
            self.assertIn('constant dm_wline& dm_wl [[buffer(15)]]', f)
            self.assertIn(f'main0_out out = dm_wlb_{e}(dm_wl_in(dm_lay, dm_e.x, dm_iid, dm_bi), u, dm_lay, dm_e.x, dm_iid, dm_bi), dm_o = dm_wlb_{e}(dm_wl_in(dm_lay, dm_e.y, dm_iid, dm_bi)', f)
            self.assertIn('if (dm_t.x > 0.0f) out = dm_wl_mix(out, dm_o, dm_t.x);', f)
            self.assertIn('out.gl_Position = dm_wl_offset(out.gl_Position, mix(dm_q, dm_p, dm_t.y), dm_wl, dm_e.z);', f)
            g = v[v.index(f'static inline main0_out dm_wlb_{e}(main0_in in, constant float4& u, constant dm_vlayout& dm_lay, uint dm_vid, uint dm_iid, uint dm_bi)\n{{'):]
            self.assertEqual(g[:g.index('\n}\n')].count('return out;'), 2)   # the body unchanged, its early return included
        self.assertIn('    r.c = mix(a.c, b.c, t);\n    r.gl_Position = mix(a.gl_Position, b.gl_Position, t);\n', v)
        self.assertIn('for (int i = 0; i < 2; i++) r.gl_ClipDistance[i] = mix(a.gl_ClipDistance[i], b.gl_ClipDistance[i], t);', v)
        self.assertNotIn('r.f =', v)   # a flat output keeps its own endpoint's value
        self.assertEqual(v.count('struct dm_wline'), 1); self.assertEqual(v.count('static inline main0_in dm_wl_in('), 1)
        self.compiles(v)

    def test_wide_line_template_parameter(self):
        v, info = dmsh_pull.variant(shader(['float4'], ids=', array<texture2d<float>, 2> t [[texture(0)]], sampler s [[sampler(0)]]'))
        self.assertEqual(info['entry_wl'], 'main0_wl')
        self.assertIn('constant float4& u, array<texture2d<float>, 2> t, sampler s, constant dm_vlayout& dm_lay', v)
        self.compiles(v)

    def test_no_wide_line_entry(self):
        v, info = dmsh_pull.variant(shader(['float4'], ids=', uint gl_ViewIndex [[amplification_id]]'))   # a parameter the entry cannot pass on
        self.assertEqual(info['entry'], 'main0'); self.assertNotIn('entry_wl', info); self.assertNotIn('_wl(', v)
        self.compiles(v)

    def test_other_entry_points_left_out(self):
        v, info = dmsh_pull.variant(shader(['float4', 'float4'], tf=True, gs=True))
        self.assertNotIn('main0_tf', v); self.assertNotIn('main0_gs', v)
        self.compiles(v)

    def test_declined(self):
        no_input = shader(['float4']).replace('struct main0_in\n{\n    float4 m_0 [[attribute(0)]];\n};\n', '').replace('main0_in in [[stage_in]], ', '')
        self.assertEqual(dmsh_pull.variant(no_input), (None, 'no stage input'))
        self.assertEqual(dmsh_pull.variant(shader(['float4'], extra='constant float4& x [[buffer(16)]];\n'))[1], 'buffer 16 is taken')
        self.assertEqual(dmsh_pull.variant(shader(['float4']).replace('[[attribute(0)]]', '[[attribute(32)]]'))[1], 'an input at attribute 32 or above')

    def test_attributes_past_16(self):   # NVN2's attributes 16-31 (Unreal Engine 5's vertex factories use 16): read through the layout block like the others
        v, info = dmsh_pull.variant(shader(['float4', 'uint4']).replace('[[attribute(1)]]', '[[attribute(16)]]'))
        self.assertIsNotNone(v, info); self.assertEqual(info['inputs'], [0, 16]); self.assertIn('dm_fetch(dm_lay, 16u,', v)
        self.compiles(v)

    def test_fetch_fast_paths_present(self):
        v, info = dmsh_pull.variant(shader(['float4']))
        self.assertIsNotNone(v, info)
        # Divisor 0 and 1 avoid 32-bit integer division; common formats skip dm_ftab/switch
        self.assertIn('if (div == 0u) idx = vid;', v)
        self.assertIn('else if (div == 1u) idx = iid;', v)
        for fmt in ('0x22u', '0x2eu', '0x16u', '0x29u', '0x11u', '0x25u'):
            self.assertIn(f'if (fmt == {fmt})', v)
        self.compiles(v)

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS Metal GPU test')
    def test_fast_paths_match_dm_decode_bit_for_bit_on_gpu(self):
        import os, shutil
        if os.environ.get('DMSH_TEST_GPU') != '1' or not shutil.which('xcrun') or not shutil.which('clang'):
            self.skipTest('set DMSH_TEST_GPU=1 on macOS')
        msl = '#include <metal_stdlib>\nusing namespace metal;\n' + dmsh_pull.FETCH + '''
kernel void check_pull(constant dm_vlayout& L [[buffer(0)]], device uint4* got [[buffer(1)]], device uint4* ref [[buffer(2)]],
                       constant uint& attr_idx [[buffer(3)]], constant uint& bi [[buffer(4)]], uint tid [[thread_position_in_grid]])
{
    uint vid = tid & 63u, iid = bi + (tid >> 6u);
    got[tid] = dm_fetch(L, attr_idx, vid, iid, bi);
    uint w = L.attr[attr_idx], off = (w >> 8) & 0x7ffffu, st = w >> 27;
    if ((w & 0xffu) == 0u) { ref[tid] = uint4(0u, 0u, 0u, 0x3f800000u); return; }
    if (st >= 16u || L.s[st].base == nullptr) { ref[tid] = uint4(0u); return; }
    uint stride = L.s[st].stride, div = L.s[st].divisor;
    uint idx = stride == 0u ? 0u : (div != 0u ? (iid - bi) / div + bi : vid);
    uint rel = idx * stride + off;
    ref[tid] = dm_decode(L.s[st].base + rel, w & 0xffu, (rel & 3u) == 0u);
}
'''
        host = r'''#import <Metal/Metal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef struct { uint64_t base; uint32_t stride, divisor; } vs;
typedef struct { vs s[16]; uint32_t attr[32]; } vl;
int main(int ac, char **av) { @autoreleasepool {
    id<MTLDevice> d = MTLCreateSystemDefaultDevice(); if (!d) return 77;
    NSError *e = nil;
    id<MTLLibrary> l = [d newLibraryWithURL:[NSURL fileURLWithPath:@(av[1])] error:&e];
    if (!l) { fprintf(stderr, "%s\n", e.localizedDescription.UTF8String); return 1; }
    id<MTLComputePipelineState> ps = [d newComputePipelineStateWithFunction:[l newFunctionWithName:@"check_pull"] error:&e];
    if (!ps) { fprintf(stderr, "%s\n", e.localizedDescription.UTF8String); return 1; }
    id<MTLBuffer> vb = [d newBufferWithLength:65536 options:MTLResourceStorageModeShared];
    uint8_t *p = vb.contents; srand(42);
    for (int i = 0; i < 65536; i++) p[i] = (uint8_t)rand();
    // Inject special half and float bit patterns
    static const uint16_t H[16] = { 0x0000, 0x8000, 0x0001, 0x03ff, 0x0400, 0x7bff, 0x7c00, 0xfc00, 0x7e00, 0x7d01, 0xfe00, 0x3c00, 0xbc00, 0x8001, 0x7fff, 0xffff };
    for (int i = 0; i < 16; i++) memcpy(p + i * 2, &H[i], 2);
    static const uint32_t F[8] = { 0x7fc12345, 0x7f800001, 0x00000001, 0x80000000, 0x7f800000, 0xff800000, 0x807fffff, 0x3f800000 };
    for (int i = 0; i < 8; i++) memcpy(p + 64 + i * 4, &F[i], 4);
    id<MTLBuffer> lay = [d newBufferWithLength:sizeof(vl) options:MTLResourceStorageModeShared];
    id<MTLBuffer> got = [d newBufferWithLength:512 * 16 options:MTLResourceStorageModeShared];
    id<MTLBuffer> ref = [d newBufferWithLength:512 * 16 options:MTLResourceStorageModeShared];
    id<MTLCommandQueue> q = [d newCommandQueue];
    const struct { uint32_t fmt, stride, off, div; } cases[] = {
        {0x22, 16, 0, 0}, {0x22, 12, 64, 1}, {0x22, 16, 0, 2}, {0x22, 0, 64, 0},
        {0x2e, 16, 64, 0}, {0x2e, 20, 4, 1}, {0x2e, 16, 0, 3},
        {0x16, 8, 64, 0}, {0x16, 12, 4, 1},
        {0x29, 8, 0, 0}, {0x29, 10, 2, 0}, {0x29, 10, 6, 1},   // aligned + 2-byte-aligned half4
        {0x11, 4, 0, 0}, {0x11, 6, 2, 0}, {0x11, 6, 2, 2},     // aligned + 2-byte-aligned half2
        {0x25, 4, 0, 0}, {0x25, 5, 1, 0}, {0x25, 6, 2, 1}, {0x25, 7, 3, 3}, // aligned + odd unorm8x4
        {0x26, 4, 0, 0}, {0x3d, 4, 0, 1}, {0x3e, 4, 0, 0}, {0x3f, 4, 0, 2}, {0x00, 0, 0, 0},
    };
    for (unsigned c = 0; c < sizeof cases / sizeof *cases; c++) {
        vl L; memset(&L, 0, sizeof L);
        L.s[0].base = vb.gpuAddress; L.s[0].stride = cases[c].stride; L.s[0].divisor = cases[c].div;
        L.attr[0] = cases[c].fmt | (cases[c].off << 8);
        memcpy(lay.contents, &L, sizeof L);
        uint32_t aidx = 0, bi = 5;
        id<MTLCommandBuffer> cb = [q commandBuffer];
        id<MTLComputeCommandEncoder> ce = [cb computeCommandEncoder];
        [ce setComputePipelineState:ps];
        [ce setBuffer:lay offset:0 atIndex:0]; [ce setBuffer:got offset:0 atIndex:1]; [ce setBuffer:ref offset:0 atIndex:2];
        [ce setBytes:&aidx length:4 atIndex:3]; [ce setBytes:&bi length:4 atIndex:4];
        [ce useResource:vb usage:MTLResourceUsageRead];
        [ce dispatchThreads:MTLSizeMake(512, 1, 1) threadsPerThreadgroup:MTLSizeMake(32, 1, 1)];
        [ce endEncoding]; [cb commit]; [cb waitUntilCompleted];
        if (cb.error) { fprintf(stderr, "case %u: %s\n", c, cb.error.localizedDescription.UTF8String); return 1; }
        if (memcmp(got.contents, ref.contents, 512 * 16) != 0) {
            const uint32_t *g = got.contents, *r = ref.contents;
            for (int i = 0; i < 512 * 4; i++) if (g[i] != r[i]) {
                fprintf(stderr, "case %u (fmt=%#x stride=%u off=%u div=%u) elem %d comp %d: got %08x ref %08x\n",
                        c, cases[c].fmt, cases[c].stride, cases[c].off, cases[c].div, i / 4, i % 4, g[i], r[i]);
                return 1;
            }
        }
    }
    return 0;
} }
'''
        with tempfile.TemporaryDirectory(prefix='dmsh_pull_gpu_') as d:
            d = Path(d)
            (d / 'k.metal').write_text(msl)
            r = subprocess.run(['xcrun', '-sdk', 'macosx', 'metal', '-c', '-O1', '-fpreserve-invariance', str(d / 'k.metal'), '-o', str(d / 'k.air')], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(d / 'k.air'), '-o', str(d / 'k.metallib')], check=True)
            (d / 'h.m').write_text(host)
            subprocess.run(['clang', '-fobjc-arc', '-framework', 'Metal', '-framework', 'Foundation', str(d / 'h.m'), '-o', str(d / 'h')], check=True)
            out = subprocess.run([str(d / 'h'), str(d / 'k.metallib')], capture_output=True, text=True)
            if out.returncode == 77:
                self.skipTest('no Metal device')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)

if __name__ == '__main__':
    unittest.main()
