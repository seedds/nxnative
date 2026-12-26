"""Tessellation without a Metal tessellator (nvn_tess.inc, dmsh_tess.py): the host's expansion kernel and the domain prologue share one
text of the layout (dmsh_tess.TESS_MSL), and with DM_TEST_TESS (the t_tess executable) the layout and the expansion kernel are checked on
the GPU. `python3 test_dmsh_tess.py --fixture <dir>` writes <dir>/tess_test.metal for t_tess (make check_t_tess)."""
import ast
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

GFX = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GFX / 'tools'))
import dmsh_chain   # noqa: E402
import dmsh_tess   # noqa: E402

HEAD = '#include <metal_stdlib>\nusing namespace metal;\n'
# Test kernels: every triangle of a patch in mode md (dm_tcount entries of 6 vertices, at most 4096 entries a patch) and the cull decision
TEST_KERNELS = r'''
kernel void t_tris(device const half* lev [[buffer(0)]], device float4* out [[buffer(1)]], device uint* cnt [[buffer(2)]],
    constant float& lmax [[buffer(3)]], constant uint& md [[buffer(4)]], uint p [[thread_position_in_grid]])
{
    device const half* L = lev + p * 6u;
    uint c = dm_tcount(L, lmax, md); cnt[p] = c;
    for (uint e = 0; e < c && e < 4096u; e++) for (uint k = 0; k < 6u; k++) out[p * 24576u + e * 6u + k] = float4(dm_tvert(e, k, L, lmax, md), 0.0f);
}
kernel void t_cull(device const half* lev [[buffer(0)]], device uint* out [[buffer(1)]], constant uint& md [[buffer(2)]], uint p [[thread_position_in_grid]]) { out[p] = dm_tcull(lev + p * 6u, md) ? 1u : 0u; }
'''


# Domain shaders that read the patch's vertex count, as SPIRV-Cross writes them: the inputs' structs, main0's parameter, what gl_in belongs to, and the shader's own read.
# gl_in is a member of main0_patchIn only when the shader reads a control point, and with no input at all there is no main0_patchIn: the size is then read from variable 0
COUNT_DOMAINS = {
    'no input': ('', '', '_0', 'float4(0.0)'),
    'patch input': ('struct main0_patchIn\n{\n    float4 m_19 [[attribute(3)]];\n};\n\n', 'main0_patchIn patchIn [[stage_in]], ', 'patchIn', 'patchIn.m_19'),
    'control point': ('struct main0_in\n{\n    float4 m_17 [[attribute(2)]];\n};\n\nstruct main0_patchIn\n{\n    float4 m_19 [[attribute(3)]];\n    patch_control_point<main0_in> gl_in;\n};\n\n',
                      'main0_patchIn patchIn [[stage_in]], ', 'patchIn', 'patchIn.gl_in[1].m_17 + patchIn.m_19'),
}
COUNT_DOMAIN = HEAD + '''
struct main0_out
{
    float4 gl_Position [[position]];
};

%s[[ patch(triangle, 0) ]] vertex main0_out main0(%sfloat3 gl_TessCoord [[position_in_patch]])
{
    main0_out out = {};
    uint gl_PatchVerticesIn = %s.gl_in.size();
    out.gl_Position = float4(gl_TessCoord, float(gl_PatchVerticesIn)) + %s;
    return out;
}
'''


def count_domain(kind):
    """dmsh_tess.domain's source for one of COUNT_DOMAINS, whose inputs are variable 17 (location 2) and the patch's 19 (location 3)."""
    words = [0x07230203, 0x10000, 0, 20, 0]
    for op in ((71, 17, 30, 2), (71, 19, 30, 3), (71, 19, 15), (59, 1, 17, 1), (59, 1, 19, 1)):   # OpDecorate Location / Patch, OpVariable Input
        words += [len(op) << 16 | op[0], *op[1:]]
    with tempfile.TemporaryDirectory() as scratch:
        spv = Path(scratch, 'domain.spv')
        spv.write_bytes(struct.pack(f'<{len(words)}I', *words))
        return dmsh_tess.domain(COUNT_DOMAIN % COUNT_DOMAINS[kind], spv, {'mode': 'triangles', 'spacing': 'equal', 'winding': 'ccw'})[0]


def host_kernel():
    """The text of nvn_tess.inc's k_tess_msl, as the host compiles it."""
    inc = (GFX / 'nvn' / 'nvn_tess.inc').read_text()
    m = re.search(r'static const char \*k_tess_msl = (.*?);\n', inc, re.S)
    return ''.join(ast.literal_eval(s) for s in re.findall(r'"(?:[^"\\]|\\.)*"', m.group(1)))


def fixture(out):
    path = Path(out, 'tess_test.metal')
    path.write_text(host_kernel() + TEST_KERNELS)
    return path


class TessText(unittest.TestCase):
    def test_domain_control_layouts(self):
        expected = {'mode': 'quads', 'spacing': 'equal', 'winding': 'ccw'}
        nvn1 = bytearray(0x880)
        struct.pack_into('<2I', nvn1, 0, 0x98761234, 1)
        struct.pack_into('<4I', nvn1, 0x738, 0x0007, 0x0202, 0, 0x0901)
        self.assertEqual(dmsh_tess.control_mode(nvn1, 'ds'), expected)
        self.assertEqual(dmsh_tess.control_mode(nvn1, 'hs'), {})
        self.assertIsNone(dmsh_tess.control_mode(nvn1[:0x747], 'ds'))

        nvn2 = bytearray(0xe0)
        struct.pack_into('<2I', nvn2, 0, 0x98761234, 0xc9)
        struct.pack_into('<8I', nvn2, 0x58, 0x0007, 0x0202, 0, 0x0901, 1, 1, 0, 1)
        self.assertEqual(dmsh_tess.control_mode(nvn2, 'ds'), expected)
        self.assertIsNone(dmsh_tess.control_mode(nvn2[:0x77], 'ds'))

    def test_nvn2_hull_domain_mode_resolution(self):
        # HLSL-origin NVN2 pair (The Witcher 3 Switch 2): hull declares quads/fractional_even/cw, domain only declares quads
        hs = bytearray(0xe0)
        struct.pack_into('<2I', hs, 0, 0x98761234, 0xc9)
        struct.pack_into('<8I', hs, 0x58, 0x0007, 0x8E7C, 0, 0x0900, 1, 1, 0, 1)
        ds = bytearray(0xe0)
        struct.pack_into('<2I', ds, 0, 0x98761234, 0xc9)
        struct.pack_into('<8I', ds, 0x58, 0x0007, 0x0202, 0, 0x0901, 1, 0, 0, 0)
        hm = dmsh_tess.control_mode(hs, 'hs')
        dm = dmsh_tess.control_mode(ds, 'ds')
        self.assertEqual(hm, {'mode': 'quads', 'spacing': 'fractional_even', 'winding': 'cw'})
        self.assertEqual(dm, {'mode': 'quads'})
        hs_md, hs_mask = dmsh_tess.mode_bits_mask(hm)
        ds_md, ds_mask = dmsh_tess.mode_bits_mask(dm)
        self.assertEqual(dmsh_tess.resolve_mode(ds_md, ds_mask, hs_md, hs_mask), 0x0c)   # quads, fractional_even, cw

        # GLSL-origin NVN2 pair (Elden Ring / Welcome Tour): hull declares nothing, domain declares all
        hs0 = bytearray(0xe0)
        struct.pack_into('<2I', hs0, 0, 0x98761234, 0xc9)
        struct.pack_into('<8I', hs0, 0x58, 0x0004, 0x0202, 0, 0x0901, 0, 0, 0, 0)
        ds_all = bytearray(0xe0)
        struct.pack_into('<2I', ds_all, 0, 0x98761234, 0xc9)
        struct.pack_into('<8I', ds_all, 0x58, 0x0004, 0x8E7B, 0, 0x0900, 1, 1, 0, 1)
        hm0 = dmsh_tess.control_mode(hs0, 'hs')
        dm_all = dmsh_tess.control_mode(ds_all, 'ds')
        self.assertEqual(hm0, {})
        self.assertEqual(dm_all, {'mode': 'triangles', 'spacing': 'fractional_odd', 'winding': 'cw'})
        self.assertEqual(dmsh_tess.resolve_mode(*dmsh_tess.mode_bits_mask(dm_all), *dmsh_tess.mode_bits_mask(hm0)), 0x0b)

        # Domain overrides hull when both declare a field; neither declared falls back to OpenGL default (triangles, equal, ccw)
        self.assertEqual(dmsh_tess.resolve_mode(*dmsh_tess.mode_bits_mask(dm_all), hs_md, hs_mask), 0x0b)
        self.assertEqual(dmsh_tess.resolve_mode(0, 0, 0, 0), 0x01)

        # Isolines and point mode propagate through the mask unless overridden by the domain stage
        iso_md, iso_mask = dmsh_tess.mode_bits_mask({'mode': 'isolines'})
        self.assertTrue(dmsh_tess.resolve_mode(0, 0, iso_md, iso_mask) & 0x10)
        self.assertFalse(dmsh_tess.resolve_mode(ds_md, ds_mask, iso_md, iso_mask) & 0x10)
        pt_md, pt_mask = dmsh_tess.mode_bits_mask({'point_mode': True})
        self.assertTrue(dmsh_tess.resolve_mode(ds_md, ds_mask, pt_md, pt_mask) & 0x20)
        no_pt_md, no_pt_mask = dmsh_tess.mode_bits_mask({'point_mode': False})
        self.assertFalse(dmsh_tess.resolve_mode(no_pt_md, no_pt_mask, pt_md, pt_mask) & 0x20)

    def test_host_kernel_starts_with_the_shared_layout(self):
        self.assertTrue(host_kernel().startswith(HEAD + dmsh_tess.TESS_MSL),
                        'nvn_tess.inc k_tess_msl must start with dmsh_tess.TESS_MSL: the expansion kernel and the domain prologue would disagree on the layout')

    def test_kernel_and_helpers_are_there(self):
        k = host_kernel()
        for name in ('kernel void dm_tess_expand', 'dm_tcount', 'dm_tvert', 'dm_tcull'):
            self.assertIn(name, k)

    def test_domain_without_patch_attributes_uses_generated_coordinates(self):
        src = HEAD + '''
struct main0_out
{
    float4 gl_Position [[position]];
};

[[ patch(triangle, 0) ]] vertex main0_out main0(float3 gl_TessCoord [[position_in_patch]])
{
    main0_out out;
    out.gl_Position = float4(gl_TessCoord, 1.0);
    return out;
}
'''
        mode = {'mode': 'quads', 'spacing': 'equal', 'winding': 'ccw'}
        with tempfile.TemporaryDirectory() as scratch:
            spv = Path(scratch, 'domain.spv')
            spv.write_bytes(struct.pack('<5I', 0x07230203, 0x10000, 0, 1, 0))
            rewritten, facts = dmsh_tess.domain(src, spv, mode)
        self.assertEqual(facts['mode'], 'quads')
        self.assertEqual(facts['md'], 0)
        self.assertEqual(facts['md_mask'], 0x1f)
        self.assertIn('float3 gl_TessCoord = dm_tvert(dm_e & 4095u, dm_k, dm_lev, float(dm_tinfo[1].w), dm_tinfo[1].z);', rewritten)
        self.assertIn('out.gl_Position = float4(gl_TessCoord, 1.0);', rewritten)
        self.assertNotIn('[[position_in_patch]]', rewritten)
        self.assertNotIn('patchIn', rewritten)

    def test_patch_vertex_count_without_control_point_inputs(self):
        for kind in ('no input', 'patch input'):   # the count is the info block's; nothing is left of a gl_in the shader does not have
            with self.subTest(kind):
                rewritten = count_domain(kind)
                self.assertIn('    uint gl_PatchVerticesIn = dm_tinfo[0].y;\n', rewritten)
                self.assertNotIn('.gl_in', rewritten)
        self.assertIn('    patchIn.m_19 = dm_pp[3u];\n', count_domain('patch input'))
        rewritten = count_domain('control point')   # there gl_in holds the count
        for line in ('uint dm_ncp = dm_tinfo[0].y;', 'patchIn.gl_in.n = dm_ncp;', 'patchIn.gl_in.e[dm_i].m_17 = dm_cp[dm_i * 33u + 2u];', 'patchIn.m_19 = dm_pp[3u];',
                     'uint gl_PatchVerticesIn = patchIn.gl_in.size();'):
            self.assertIn(f'    {line}\n', rewritten)

    @unittest.skipUnless(shutil.which('xcrun'), 'requires the Metal compiler')
    def test_patch_vertex_count_compiles(self):
        with tempfile.TemporaryDirectory() as scratch:
            for kind in COUNT_DOMAINS:
                with self.subTest(kind):
                    msl = Path(scratch, 'domain.metal')
                    msl.write_text(count_domain(kind))
                    r = subprocess.run([*dmsh_chain.MAC_METAL, str(msl), '-o', str(msl.with_suffix('.air'))], capture_output=True, text=True)
                    self.assertEqual(r.returncode, 0, r.stderr)


@unittest.skipUnless(os.environ.get('DM_TEST_TESS'), 'set DM_TEST_TESS to the t_tess executable (make check_t_tess)')
class TessGpu(unittest.TestCase):
    def test_layout_and_expansion_on_the_gpu(self):
        with tempfile.TemporaryDirectory() as d:
            for seed in ('20261104', '7'):
                r = subprocess.run([os.environ['DM_TEST_TESS'], str(fixture(d)), seed], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn('ALL PASSED', r.stdout)


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--fixture':
        fixture(sys.argv[2])
        sys.exit(0)
    unittest.main()
