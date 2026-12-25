"""Projective samples in the readable-tile version (dmsh_fetch.py): a sample at in.m_X.xy / in.m_X.w is rewritten like one at an interpolated output and marked 'proj', in its
spellings (a product with 1.0 / w either way round, a quotient) and not when a name is assigned twice or the components come from different outputs; screen_varyings finds the
clip → screen varying ((x + w) / 2, (w − y) / 2, ·, w) of gl_Position in every vertex entry point, after branches, and not with a flipped y, another w, an assignment in a branch,
an early return or a uniform coefficient; a sample at gl_FragCoord.xy [/ render scale] times a uniform is marked 'frag_pos' with its uniform references, and not at another
position, scale or uniform; the readable-tile version main0_f compiles for the Mac and the iPhone, beside the other entry points calling main0's body (main0_d, a compile unit's), with
only the body rewritten and main0 without function constants. With --fixture <dir>, writes t_feedback.m's tile-read shaders: fb_vs.metal, fb_fs.metal, the readable-tile library
fedcba9876543210_bf.metallib (main0_f, cut from the shader's compile as the build cuts it) and facts.json (the vertex shader's screen varyings and the fragment shader's calls), the
pixel-position shader fb_pos.metal with fedcba9876543211_bf.metallib and pos.json, and the output-mapping-only fedcba9876543212_bf.metallib with om.json"""
import json, pathlib, subprocess, sys, tempfile, unittest
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'tools'))
import dmsh_abi, dmsh_fetch, dmsh_rewrite, dmsh_side, pso_offline

# Breath of the Wild's decal vertex shader 095cd6ad97fd779a as spirv-cross writes it, cut down (a full-screen triangle with w = 2 in place of the decal box), and a branch first,
# as Tears of the Kingdom's bb19fab2f950e587 has
VS = '''#include <metal_stdlib>
using namespace metal;

struct main0_out
{
    float4 m_45 [[user(locn4)]];
    float4 m_47 [[user(locn5)]];
    float4 gl_Position [[position]];
};

vertex main0_out main0(uint gl_VertexIndex [[vertex_id]])
{
    main0_out out = {};
    out.m_45 = float4(0.0, 0.0, 0.0, 1.0);
    out.m_47 = float4(0.0, 0.0, 0.0, 1.0);
    out.gl_Position.x = 0.0;
    out.gl_Position.y = 0.0;
    out.gl_Position.z = 0.0;
    out.gl_Position.w = 1.0;
    bool _81 = gl_VertexIndex == 1u;
    float _90 = -1.0;
    if (_81)
    {
        _90 = 3.0;
        out.m_47.x = 1.0;
    }
    float _92 = (gl_VertexIndex == 2u) ? 3.0 : -1.0;
    float _313 = 2.0;
    float _309 = _90 * _313;
    float _311 = _92 * _313;
    out.gl_Position.x = _309;
    out.gl_Position.y = _311;
    out.gl_Position.w = _313;
    out.m_45.w = _313;
    float _327 = _309 + _313;
    float _329 = -_311;
    float _331 = _329 + _313;
    float _361 = _327 * 0.5;
    float _363 = _331 * 0.5;
    out.m_45.x = _361;
    out.m_45.y = _363;
    out.m_47.w = _313;
    out.m_47.x = fma(out.gl_Position.x, 0.5, out.gl_Position.w * 0.5);
    out.m_47.y = fma(-out.gl_Position.y, 0.5, out.gl_Position.w * 0.5);
    out.gl_Position.z = fma(out.gl_Position.z, 0.5, out.gl_Position.w * 0.5);
    return out;
}
'''
# The decal fragment shader's G-buffer read (4d3d5a4408c2e8d9), its colours rotated into its output: green from blue, blue from red, red from green
FS = '''#include <metal_stdlib>
using namespace metal;

struct spvDescriptorSetBuffer0
{
    texture2d<float> fp_t_tcb_8 [[id(0)]];
    sampler fp_t_tcb_8Smplr [[id(1)]];
};

struct main0_out
{
    float4 m_46 [[color(0)]];
};

struct main0_in
{
    float4 m_35 [[user(locn4)]];
};

fragment main0_out main0(main0_in in [[stage_in]], constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]])
{
    main0_out out = {};
    float _57 = in.m_35.w;
    float _59 = in.m_35.x;
    float _61 = in.m_35.y;
    float _67 = 1.0 / _57;
    float _69 = _59 * _67;
    float _71 = _61 * _67;
    float2 _309 = float2(_69, _71);
    float4 _84 = spvDescriptorSet0.fp_t_tcb_8.sample(spvDescriptorSet0.fp_t_tcb_8Smplr, select(_309, float2(0.0), isnan(_309))).xyzw;
    out.m_46 = float4(_84.y, _84.z, _84.x, 1.0);
    return out;
}
'''
BINDINGS = [{'kind': dmsh_abi.KIND_TEX, 'msl_name': 'fp_t_tcb_8', 'reg': 0}]
FS_KEY = 'fedcba9876543210'
# A sample at a screen-derived UV that the static proof cannot follow (Xenoblade Chronicles: Definitive Edition's decals project through emulated round-toward-zero products):
# auto-detected as a 'tiled' call without bf_want.tsv; non-screen computed UVs still require om_only_ok (bf_want.tsv); every tiled sample of one slot shares its call
FS_TILED = FS.replace('float _67 = 1.0 / _57;', 'float _67 = 2.0 / _57;')
TILED_KEY = 'fedcba9876543213'
FS_NON_SCREEN = FS.replace(
    '    float _57 = in.m_35.w;\n    float _59 = in.m_35.x;\n    float _61 = in.m_35.y;\n    float _67 = 1.0 / _57;\n    float _69 = _59 * _67;\n    float _71 = _61 * _67;\n',
    '    float _59 = in.m_35.x;\n    float _61 = in.m_35.y;\n    float _69 = _59 * 2.0 + 0.5;\n    float _71 = _61 * 2.0 + 0.5;\n',
)
FS_RTZ_PROJ = FS.replace(
    '    float _69 = _59 * _67;\n    float _71 = _61 * _67;\n',
    '    uint _100 = as_type<uint>(_67) & 2147483647u;\n'
    '    bool _101 = _100 < 8388608u;\n'
    '    uint _102 = as_type<uint>(_67) & 2147483648u;\n'
    '    float _103 = as_type<float>(_101 ? _102 : as_type<uint>(_67));\n'
    '    float _104 = _59 * _103;\n'
    '    uint _105 = as_type<uint>(_104) - 1u;\n'
    '    bool _106 = _100 != 0u;\n'
    '    float _69 = as_type<float>(_106 ? _105 : as_type<uint>(_104));\n'
    '    float _107 = _61 * _103;\n'
    '    uint _108 = as_type<uint>(_107) - 1u;\n'
    '    float _71 = as_type<float>(_106 ? _108 : as_type<uint>(_107));\n',
)


class TiledSample(unittest.TestCase):
    def test_auto_detected_for_rtz_and_screen_uvs(self):
        for why, src in (
            ('emulated RTZ projective decal', FS_RTZ_PROJ),
            ('scaled reciprocal projective', FS_TILED),
            ('gl_FragCoord with offset', FS_POS.replace('float2 _286 = float2(_55, _57);', 'float _58 = _55 + 0.5;\n    float2 _286 = float2(_58, _57);')),
            # the clip w computed in the shader from varyings (Xenoblade Chronicles: Definitive Edition's map decals: a matrix product, then 1 / w)
            ('reciprocal of a computed clip w', FS_RTZ_PROJ.replace('    float _57 = in.m_35.w;\n', '    float _56 = in.m_35.z * 0.5;\n    float _57 = fma(in.m_35.x, 0.25, _56);\n')),
            ('direct division by varying component', FS.replace('    float _57 = in.m_35.w;\n', '').replace('1.0 / _57', '1.0 / in.m_35.z')),
        ):
            with self.subTest(why=why):
                v, meta = dmsh_fetch.fold(src, BINDINGS)
                self.assertIsNotNone(v, meta)
                self.assertEqual(meta['calls'], [{'fc': 0, 'tex_reg': 0, 'tiled': 1}])
                self.assertIn('(fx0 == 0 ? fb0 : ', v)

    def test_non_screen_uv_refused_without_flag_and_accepted_with_flag(self):
        self.assertEqual(dmsh_fetch.fold(FS_NON_SCREEN, BINDINGS), (None, 'no rewritable sample'))
        v, meta = dmsh_fetch.fold(FS_NON_SCREEN, BINDINGS, om_only_ok=True)
        self.assertEqual(meta['calls'], [{'fc': 0, 'tex_reg': 0, 'tiled': 1}])
        self.assertIn('(fx0 == 0 ? fb0 : ', v)

    def test_dither_only_fragcoord_does_not_taint_mesh_uv(self):
        dither = FS_NON_SCREEN.replace(
            '    float _59 = in.m_35.x;\n',
            '    float _43 = gl_FragCoord.x;\n    float _49 = gl_FragCoord.y;\n    bool _44 = (_43 + _49) > 1.0;\n    float _59 = _44 ? in.m_35.x : 0.25;\n',
        )
        self.assertEqual(dmsh_fetch.fold(dither, BINDINGS), (None, 'no rewritable sample'))

    def test_constant_or_uniform_divisor_not_tainted(self):
        const_div = FS.replace('float _57 = in.m_35.w;', 'float _57 = 4.0;')
        self.assertEqual(dmsh_fetch.fold(const_div, BINDINGS), (None, 'no rewritable sample'))

    def test_proven_proj_prioritized_above_32_tiled_slots(self):
        extra_decls = ''.join(f'    texture2d<float> t_{k} [[id({2 + 2 * k})]];\n    sampler t_{k}Smplr [[id({3 + 2 * k})]];\n' for k in range(32))
        extra_samples = (
            '    float _900 = in.m_35.z * 0.5;\n    float _901 = 1.0 / _900;\n'
            '    float _902 = in.m_35.x * _901;\n    float _903 = in.m_35.y * _901;\n'
            '    float2 _904 = float2(_902, _903);\n'
            + ''.join(f'    float4 _{910 + k} = spvDescriptorSet0.t_{k}.sample(spvDescriptorSet0.t_{k}Smplr, select(_904, float2(0.0), isnan(_904))).xyzw;\n' for k in range(32))
        )
        src = FS.replace('    sampler fp_t_tcb_8Smplr [[id(1)]];\n', '    sampler fp_t_tcb_8Smplr [[id(1)]];\n' + extra_decls).replace(
            '    float _57 = in.m_35.w;\n', extra_samples + '    float _57 = in.m_35.w;\n'
        )
        bindings = BINDINGS + [{'kind': dmsh_abi.KIND_TEX, 'msl_name': f't_{k}', 'reg': k + 1} for k in range(32)]
        v, meta = dmsh_fetch.fold(src, bindings)
        self.assertIsNotNone(v, meta)
        self.assertEqual(len(meta['calls']), 32)
        self.assertEqual(meta['calls'][0], {'fc': 0, 'tex_reg': 0, 'varying_locn': 4, 'proj': 1})
        self.assertEqual(meta['mixed_regs'], [32])

    def test_samples_of_one_slot_share_a_call(self):
        sample = 'float4 _84 = spvDescriptorSet0.fp_t_tcb_8.sample(spvDescriptorSet0.fp_t_tcb_8Smplr, select(_309, float2(0.0), isnan(_309))).xyzw;'
        src = FS_TILED.replace(sample, sample + '\n    ' + sample.replace('_84', '_85')).replace('_84.x, 1.0', '_85.x, 1.0')
        v, meta = dmsh_fetch.fold(src, BINDINGS)
        self.assertEqual(meta['calls'], [{'fc': 0, 'tex_reg': 0, 'tiled': 1}])
        self.assertEqual(v.count('(fx0 == 0 ? fb0 : '), 2)
        self.assertEqual(meta['mixed_regs'], [])

    def test_tiled_prioritized_above_32_plain_uv_slots(self):
        extra_decls = ''.join(f'    texture2d<float> t_{k} [[id({2 + 2 * k})]];\n    sampler t_{k}Smplr [[id({3 + 2 * k})]];\n' for k in range(33))
        extra_samples = '    float _900 = in.m_35.x;\n    float _901 = in.m_35.y;\n    float2 _902 = float2(_900, _901);\n' + ''.join(
            f'    float4 _{910 + k} = spvDescriptorSet0.t_{k}.sample(spvDescriptorSet0.t_{k}Smplr, select(_902, float2(0.0), isnan(_902))).xyzw;\n' for k in range(33)
        )
        src = FS_RTZ_PROJ.replace('    sampler fp_t_tcb_8Smplr [[id(1)]];\n', '    sampler fp_t_tcb_8Smplr [[id(1)]];\n' + extra_decls).replace(
            '    float _57 = in.m_35.w;\n', extra_samples + '    float _57 = in.m_35.w;\n'
        )
        bindings = BINDINGS + [{'kind': dmsh_abi.KIND_TEX, 'msl_name': f't_{k}', 'reg': k + 1} for k in range(33)]
        v, meta = dmsh_fetch.fold(src, bindings)
        self.assertIsNotNone(v, meta)
        self.assertEqual(len(meta['calls']), 32)
        self.assertEqual(meta['calls'][0], {'fc': 0, 'tex_reg': 0, 'tiled': 1})
        self.assertEqual(meta['mixed_regs'], [32, 33])

    def test_five_outputs(self):
        outs = ''.join(f'    float4 m_{50 + j} [[color({j})]];\n' for j in range(1, 5))
        src = FS_RTZ_PROJ.replace('    float4 m_46 [[color(0)]];\n', '    float4 m_46 [[color(0)]];\n' + outs)
        v, meta = dmsh_fetch.fold(src, BINDINGS)
        self.assertEqual([o['color'] for o in meta['outputs']], [0, 1, 2, 3, 4])
        self.assertEqual(meta['calls'], [{'fc': 0, 'tex_reg': 0, 'tiled': 1}])
        with tempfile.TemporaryDirectory() as d:
            for sdk in ('macosx', 'iphoneos'):
                with self.subTest(sdk=sdk):
                    try: compile_lib(v, pathlib.Path(d), 'fs_tiled_' + sdk, sdk)
                    except subprocess.CalledProcessError as e: self.fail(e.stderr)
# Splatoon Raiders' ink stamp (6a5b76a60670e513), cut down: its ink map sampled at gl_FragCoord over the render scale times c[6].xy (1 / the map's size), through the border colour
# correction; the read's channels rotated into its output (red from green, green from blue plus one minus alpha): red where it read green, black where it read red, and green
# wherever a missing channel of an R or RG map read other than 0, 0, 1
FS_POS = """#include <metal_stdlib>
using namespace metal;

template<typename V, typename T, typename... A> static inline __attribute__((always_inline)) V dm_bs(V r, constant uint* b, uint i, T t, sampler w, A... a) { return r; }

struct _10
{
    float4 _m0[5];
    float4 _m5[1];
};

struct _16
{
    float4 _m0[16];
};

struct spvDescriptorSetBuffer0
{
    texture2d<float> fp_t_tcb_8 [[id(0)]];
    sampler fp_t_tcb_8Smplr [[id(1)]];
    constant _10* support_buffer [[id(2)]];
    constant _16* fp_c3 [[id(3)]];
    constant uint* dm_border [[id(4)]];
    sampler fp_t_tcb_8Smplr_w [[id(5)]];
};

struct main0_out
{
    float4 m_46 [[color(0)]];
};

fragment main0_out main0(constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]], float4 gl_FragCoord [[position]])
{
    main0_out out = {};
    float _43 = gl_FragCoord.x;
    float _45 = (*spvDescriptorSet0.support_buffer)._m5[0].x;
    float _47 = _43 / _45;
    float _49 = gl_FragCoord.y;
    float _51 = (*spvDescriptorSet0.support_buffer)._m5[0].x;
    float _53 = _49 / _51;
    float _55 = _47 * (*spvDescriptorSet0.fp_c3)._m0[6].x;
    float _57 = _53 * (*spvDescriptorSet0.fp_c3)._m0[6].y;
    float2 _286 = float2(_55, _57);
    float4 _59 = dm_bs(spvDescriptorSet0.fp_t_tcb_8.sample(spvDescriptorSet0.fp_t_tcb_8Smplr, select(_286, float2(0.0), isnan(_286))), spvDescriptorSet0.dm_border, 0u, spvDescriptorSet0.fp_t_tcb_8, spvDescriptorSet0.fp_t_tcb_8Smplr_w, select(_286, float2(0.0), isnan(_286))).xyzw;
    out.m_46 = float4(_59.y, _59.z + (1.0 - _59.w), _59.x, 1.0);
    return out;
}
"""
POS_KEY = 'fedcba9876543211'

# Output-mapping-only: no rewritable sample, but the host still needs a readable-tile version so colour
# outputs can move (bf_want.tsv / om_only_ok). Magenta on color(0); main0_f remaps it through OM_0_k.
FS_OM = """#include <metal_stdlib>
using namespace metal;

struct main0_out
{
    float4 m_46 [[color(0)]];
};

fragment main0_out main0()
{
    main0_out out = {};
    out.m_46 = float4(1.0, 0.0, 1.0, 1.0);
    return out;
}
"""
OM_KEY = 'fedcba9876543212'



def compile_lib(src, root, name, sdk='macosx'):   # → the library path; CalledProcessError with the compiler's message
    msl = root / (name + '.metal'); msl.write_text(src); air = root / (name + '.' + sdk + '.air'); lib = root / (name + '.metallib')
    for cmd in (['xcrun', '-sdk', sdk, 'metal', '-c', '-fmodules-cache-path=' + str(root / 'mc'), str(msl), '-o', str(air)], ['xcrun', '-sdk', sdk, 'metallib', str(air), '-o', str(lib)]):
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode: raise subprocess.CalledProcessError(r.returncode, cmd, r.stdout, r.stderr)
    return lib


class ProjectiveSample(unittest.TestCase):
    def calls(self, src):
        v, meta = dmsh_fetch.fold(src, BINDINGS)
        return meta if v is None else meta['calls']

    def test_product_with_reciprocal(self):
        self.assertEqual(self.calls(FS), [{'fc': 0, 'tex_reg': 0, 'varying_locn': 4, 'proj': 1}])

    def test_reciprocal_first_and_quotient(self):
        self.assertEqual(self.calls(FS.replace('_59 * _67', '_67 * _59'))[0].get('proj'), 1)
        self.assertEqual(self.calls(FS.replace('float _69 = _59 * _67;', 'float _69 = _59 / _57;').replace('float _71 = _61 * _67;', 'float _71 = _61 / _57;'))[0].get('proj'), 1)

    def test_rewritten_like_a_plain_sample(self):
        v, _ = dmsh_fetch.fold(FS, BINDINGS)
        self.assertIn('(fx0 == 0 ? fb0 : ', v)
        self.assertIn('float4 fb0 [[color(0), function_constant(FB_0)]]', v)
        self.assertIn('fragment main0_out_f main0_f(', v)
        self.assertIn('static __attribute__((always_inline)) main0_out dm_body_main0(', v)

    def test_not_rewritten(self):
        for why, src, want in (('a name assigned twice', FS.replace('    float2 _309', '    _69 = 0.5;\n    float2 _309'), 'no rewritable sample'),
                               # divided by a varying's .z: no proof, but a reciprocal of a value from varyings, so a 'tiled' call as the two below (read from the tile only after ORDER_FRAGMENTS_TILED)
                               ('w from another output', FS.replace('float _57 = in.m_35.w;', 'float _57 = in.m_35.z;'), [{'fc': 0, 'tex_reg': 0, 'tiled': 1}]),
                               ('x from another output', FS.replace('float4 m_35 [[user(locn4)]];', 'float4 m_35 [[user(locn4)]];\n    float4 m_36 [[user(locn5)]];').replace('float _59 = in.m_35.x;', 'float _59 = in.m_36.x;'), [{'fc': 0, 'tex_reg': 0, 'tiled': 1}]),
                               ('not divided by w', FS.replace('float _67 = 1.0 / _57;', 'float _67 = 2.0 / _57;'), [{'fc': 0, 'tex_reg': 0, 'tiled': 1}])):
            with self.subTest(why=why):
                got = self.calls(src)
                self.assertEqual(got, want)
                if isinstance(got, list): self.assertFalse(any(c.get('proj') for c in got))

    def test_compiles_on_both_platforms(self):
        v, _ = dmsh_fetch.fold(FS, BINDINGS)
        with tempfile.TemporaryDirectory() as d:
            for sdk in ('macosx', 'iphoneos'):
                with self.subTest(sdk=sdk):
                    try: compile_lib(v, pathlib.Path(d), 'fs_' + sdk, sdk)
                    except subprocess.CalledProcessError as e: self.fail(e.stderr)


class PixelPositionSample(unittest.TestCase):
    def calls(self, src):
        v, meta = dmsh_fetch.fold(src, BINDINGS)
        return meta if v is None else meta['calls']

    def test_over_the_render_scale(self):
        self.assertEqual(self.calls(FS_POS), [{'fc': 0, 'tex_reg': 0, 'frag_pos': [[0, 6, 0], [0, 6, 1]]}])

    def test_without_the_render_scale_and_uniform_first(self):
        src = FS_POS.replace('    float _47 = _43 / _45;\n', '').replace('_47 * (*spvDescriptorSet0.fp_c3)._m0[6].x', '(*spvDescriptorSet0.fp_c3)._m0[6].x * _43')
        self.assertEqual(self.calls(src)[0]['frag_pos'], [[0, 6, 0], [0, 6, 1]])

    def test_not_rewritten(self):
        tiled = [{'fc': 0, 'tex_reg': 0, 'tiled': 1}]
        for why, src, want in (('y from x', FS_POS.replace('float _49 = gl_FragCoord.y;', 'float _49 = gl_FragCoord.x;'), 'no rewritable sample'),
                               ('divided by a uniform', FS_POS.replace('float _45 = (*spvDescriptorSet0.support_buffer)._m5[0].x;', 'float _45 = (*spvDescriptorSet0.fp_c3)._m0[1].x;'), tiled),
                               ('a constant scale', FS_POS.replace('_47 * (*spvDescriptorSet0.fp_c3)._m0[6].x', '_47 * 0.25'), tiled),
                               ('a driver constant bank', FS_POS.replace('(*spvDescriptorSet0.fp_c3)._m0[6].x', '(*spvDescriptorSet0.fp_c2)._m0[6].x'), tiled),
                               ('an offset', FS_POS.replace('float2 _286 = float2(_55, _57);', 'float _58 = _55 + 0.5;\n    float2 _286 = float2(_58, _57);'), tiled),
                               ('a name assigned twice', FS_POS.replace('    float2 _286', '    _55 = 0.5;\n    float2 _286'), 'no rewritable sample')):
            with self.subTest(why=why):
                got = self.calls(src)
                self.assertEqual(got, want)
                if isinstance(got, list): self.assertFalse(any('frag_pos' in c for c in got))

    def test_compiles_on_both_platforms(self):
        v, _ = dmsh_fetch.fold(FS_POS, BINDINGS)
        with tempfile.TemporaryDirectory() as d:
            for sdk in ('macosx', 'iphoneos'):
                with self.subTest(sdk=sdk):
                    try: compile_lib(v, pathlib.Path(d), 'pos_' + sdk, sdk)
                    except subprocess.CalledProcessError as e: self.fail(e.stderr)


# A read at a computed offset, as spirv-cross writes the translator's: the size comparison (with the slot's size in words from the size table, bank DMSH_CBSIZE_BANK) a value of its
# own, which chooses row 0 for the index and 0 for the value when out of bounds. Reads at fixed offsets are not bounded in the shader (the host's zeros, GitHub issue #2066)
COMPUTED = ('bool _5 = ((uint(_3) << 2u) | uint(_4)) < ((*spvDescriptorSet0.fp_c%d)._m0[2].w >> 2u);\n'
            'float _6 = _5 ? (*spvDescriptorSet0.fp_c14)._m0[_5 ? _3 : 0][_4] : 0.0;' % dmsh_abi.CBSIZE_BANK)

class UniformBounds(unittest.TestCase):
    def test_select_guards_at_a_computed_offset(self):   # a load and a select (GitHub PR #2127); the index keeps its row-0 choice, so the load is inside the binding without a branch
        row = '(*spvDescriptorSet0.fp_c14)._m0[_5 ? _3 : 0]'
        got = dmsh_rewrite.select_guards(COMPUTED)
        self.assertEqual(got.split('\n')[1], 'float _6 = select(0.0, %s[_4], _5);' % row)
        self.assertEqual(dmsh_rewrite.select_guards(got), got, 'a second pass changes nothing')
        for why, a, b in (('in parentheses', 'float _6 = _5 ? %s[_4] : 0.0;' % row, 'float _6 = _7 * (_5 ? %s[_4] : 0.0);' % row),
                          ('a fixed component', '[_4] : 0.0;', '.z : 0.0;'), ('an unsigned word', '[_4] : 0.0;', '[_4] : 0u;')):
            with self.subTest(why=why):
                got = dmsh_rewrite.select_guards(COMPUTED.replace(a, b))
                self.assertNotIn(' : 0.0', got); self.assertNotIn(' : 0u', got); self.assertEqual(got.count('select('), 1)
        other = COMPUTED + '\nfloat _9 = _8 ? (*spvDescriptorSet0.fp_c14)._m0[_8 ? _3 : 0][_4] : 0.0;'   # _8 is no size comparison: the game's own choice
        self.assertTrue(dmsh_rewrite.select_guards(other).endswith(other.split('\n')[2]))

    def test_select_guards_leaves_none(self):   # a bounded read in a form it does not know is an error, not a branch left in the shader
        fixed = '((117u < ((*spvDescriptorSet0.fp_c%d)._m0[0].x >> 2u)) ? (*spvDescriptorSet0.fp_c5)._m0[29].y : 0.0)' % dmsh_abi.CBSIZE_BANK   # the translator bounds no fixed offset now
        for why, src in (('a fixed offset compared in the shader', 'float _1 = %s;' % fixed),
                         ('a computed offset with another index', COMPUTED.replace('[_5 ? _3 : 0]', '[_3]')),
                         ('another zero', COMPUTED.replace(': 0.0', ': -0.0')),
                         ('a size comparison used as a choice elsewhere', COMPUTED + '\nfloat _9 = _5 ? _7 : 0.0;')):
            with self.subTest(why=why):
                with self.assertRaisesRegex(ValueError, 'not written as a select'): dmsh_rewrite.select_guards(src)
        self.assertEqual(dmsh_rewrite.select_guards('float _1 = _2 ? _3 : 0.0;'), 'float _1 = _2 ? _3 : 0.0;', 'no descriptor set')
        bare = 'float _1 = (*spvDescriptorSet0.fp_c5)._m0[29].y;'
        self.assertEqual(dmsh_rewrite.select_guards(bare), bare, 'a read at a fixed offset is left as it is')
        other = bare + '\nfloat _9 = _8 ? _1 : 0.0;'
        self.assertEqual(dmsh_rewrite.select_guards(other), other, 'an ordinary choice without any size comparison is left as it is')

    def test_select_guards_a_bounded_storage_read(self):   # TranslationFlags.MetalStorageBounds (GitHub issue #2618): the same choice, the index word 0 out of bounds
        t = '(*spvDescriptorSet0.cp_c%d)._m0[1]' % dmsh_abi.SBLEN_BANK
        src = ('int _96 = int(_49);\nbool _100 = (uint(_96) + %s.z) < %s.w;\nfloat _51 = as_type<float>(_100 ? (*spvDescriptorSet0.cp_s3)._m0[_100 ? _96 : 0] : 0u);\n'
               'uint _52 = _100 ? (*spvDescriptorSet0.cp_s3)._m0[_100 ? _96 : 0] : 0u;\nif (_100)\n{\n    (*spvDescriptorSet0.cp_s3)._m0[_100 ? _96 : 0] = _52;\n}') % (t, t)
        got = dmsh_rewrite.select_guards(src)
        self.assertIn('float _51 = as_type<float>(select(0u, (*spvDescriptorSet0.cp_s3)._m0[_100 ? _96 : 0], _100));', got)
        self.assertIn('uint _52 = select(0u, (*spvDescriptorSet0.cp_s3)._m0[_100 ? _96 : 0], _100);', got)
        self.assertIn('if (_100)\n{\n    (*spvDescriptorSet0.cp_s3)._m0[_100 ? _96 : 0] = _52;', got, 'a store stays inside its test')
        self.assertEqual(dmsh_rewrite.select_guards(got), got, 'a second pass changes nothing')
        with self.assertRaisesRegex(ValueError, 'not written as a select'):
            dmsh_rewrite.select_guards(src.replace('[_100 ? _96 : 0] : 0u);', '[_96] : 0u);', 1))   # an index without its choice would read outside the binding

class ScreenVaryings(unittest.TestCase):
    def test_dead_early_exit(self):
        def early(condition, remap=''):
            return VS.replace('    float _92', f'    if ({condition})\n    {{\n{remap}        return out;\n    }}\n    float _92')

        # The depth rewrite leaves the early return indented like the final one.
        main = early('false', '        out.gl_Position.z = fma(out.gl_Position.z, 0.5, out.gl_Position.w * 0.5);\n').replace('        return out;', '    return out;')
        z = early('false').replace('main0(', 'main0_z(')
        self.assertEqual(dmsh_fetch.screen_varyings(main + '\n' + z), [4, 5])
        for cond in ('true', '_81', 'false || _81'):
            with self.subTest(cond=cond):
                self.assertEqual(dmsh_fetch.screen_varyings(main + '\n' + z.replace('if (false)', f'if ({cond})')), [])
        self.assertEqual(dmsh_fetch.screen_varyings(main.replace('    float _92', '    else\n    {\n        return out;\n    }\n    float _92')), [])
        self.assertNotIn(4, dmsh_fetch.screen_varyings(main.replace('out.m_45.w = _313;', 'out.m_45.w = 1.0;')))

    def test_both_spellings_after_a_branch(self):
        self.assertEqual(dmsh_fetch.screen_varyings(VS), [4, 5])

    def test_every_entry_point(self):
        z = VS.split('vertex main0_out main0(')[1].replace('out.m_45.x = _361;', 'out.m_45.x = _363;')
        self.assertEqual(dmsh_fetch.screen_varyings(VS + '\nvertex main0_out main0_z(' + z), [5])

    def test_not_a_screen_varying(self):
        for why, src in (('y not flipped', VS.replace('float _329 = -_311;', 'float _329 = _311;')),
                         ('another w', VS.replace('out.m_45.w = _313;', 'out.m_45.w = 1.0;')),
                         ('assigned in a branch', VS.replace('    out.m_45.y = _363;\n', '    if (_81)\n    {\n        out.m_45.y = _363;\n    }\n')),
                         ('a uniform coefficient', VS.replace('float _361 = _327 * 0.5;', 'float _361 = _327 * spvDescriptorSet0.s;')),
                         ('a position read before its final value', VS.replace('float _327 = _309 + _313;', 'float _327 = out.gl_Position.x + _313;').replace('    out.gl_Position.x = _309;\n', '').replace('    out.m_45.x = _361;\n', '    out.m_45.x = _361;\n    out.gl_Position.x = _309;\n'))):
            with self.subTest(why=why): self.assertNotIn(4, dmsh_fetch.screen_varyings(src))
        early = VS.replace('    float _92', '    if (_81)\n    {\n        return out;\n    }\n    float _92')
        self.assertEqual(dmsh_fetch.screen_varyings(early), [], 'an early return')


class OutputMappingOnly(unittest.TestCase):
    def test_refused_without_the_flag(self):
        v, meta = dmsh_fetch.fold(FS_OM, [])
        self.assertIsNone(v)
        self.assertEqual(meta, 'no rewritable sample')

    def test_folded_with_the_flag(self):
        v, meta = dmsh_fetch.fold(FS_OM, [], om_only_ok=True)
        self.assertIsNotNone(v)
        self.assertEqual(meta['calls'], [])
        self.assertEqual(meta['outputs'], [{'color': 0, 'type': 'float4'}])
        self.assertIn('fragment main0_out_f main0_f(', v)
        self.assertIn('static __attribute__((always_inline)) main0_out dm_body_main0(', v)
        self.assertIn('constant bool OM_0_0 [[function_constant(64)]]', v)
        self.assertIn('constant bool OM_0_1 [[function_constant(65)]]', v)
        self.assertIn('if (OM_0_1) out.m_46_at1 = r.m_46;', v)
        self.assertNotIn('constant int FX_0', v)

    def test_compiles_on_both_platforms(self):
        v, _ = dmsh_fetch.fold(FS_OM, [], om_only_ok=True)
        with tempfile.TemporaryDirectory() as d:
            for sdk in ('macosx', 'iphoneos'):
                with self.subTest(sdk=sdk):
                    try: compile_lib(v, pathlib.Path(d), 'om_' + sdk, sdk)
                    except subprocess.CalledProcessError as e: self.fail(e.stderr)


def tile_library(src, root, name, side=frozenset(), sdk='macosx'):
    """The libraries ps_libraries cuts from a folded source: (base, side..., main0_f) as files root/<name>_<i>.metallib; raises AssertionError unless main0_f, alone in the last, declares
    function constants and the base's entry points none (the logic operation entry points have their own)"""
    lib = compile_lib(src, root, name, sdk); libs = []
    for i, piece in enumerate(dmsh_side.cut(lib.read_bytes(), *([side] if side else []), {'main0_f'})):
        libs.append(root / f'{name}_{i}.metallib'); libs[-1].write_bytes(piece)
    base, tile = pso_offline.functions(libs[0]), pso_offline.functions(libs[-1])
    assert list(tile) == ['main0_f'] and tile['main0_f'], f'{name}: the readable-tile library {tile}'
    assert 'main0' in base and not any(base.values()), f'{name}: the base library {base}'
    return libs


# A pixel shader with two outputs, as the dual-source entry point main0_d wants (dmsh_entry.py fs_dual), with FS's projective sample
FS2 = FS.replace('    float4 m_46 [[color(0)]];\n', '    float4 m_46 [[color(0)]];\n    float4 m_47 [[color(1)]];\n').replace('    return out;', '    out.m_47 = _84;\n    return out;')


class OtherEntryPoints(unittest.TestCase):
    def dual(self):   # as dmsh_build.py finish writes it: main0's body shared, main0_d calling it
        e = dmsh_side.entry(FS2, 'main0')
        return dmsh_side.shared_body(FS2) + '\nstruct main0_out_d\n{\n    float4 m_46 [[color(0)]];\n    float4 m_47 [[color(0), index(1)]];\n};\n\n' + \
            dmsh_side.calling(e, 'main0_d', 'main0_out_d', 'return main0_out_d{out.m_46, out.m_47};')

    def test_only_the_body_is_rewritten(self):
        v, meta = dmsh_fetch.fold(self.dual(), BINDINGS)
        self.assertIsNotNone(v, meta)
        self.assertEqual(len(meta['calls']), 1)
        self.assertEqual(v.count('fx0 == 0 ? fb0 : '), 1)
        self.assertEqual(v.count('dm_body_main0(in, spvDescriptorSet0, -1, float4(0.0)'), 2)   # main0 and main0_d turn the tile read off

    def test_a_copy_of_the_body_is_left_alone(self):   # main0_d as a copy of main0 (fs_dual before it called the body): its sample has no fb0 to read
        copy = FS2 + '\nstruct main0_out_d\n{\n    float4 m_46 [[color(0)]];\n    float4 m_47 [[color(0), index(1)]];\n};\n\n' + \
            FS2[FS2.index('fragment main0_out main0('):].replace('fragment main0_out main0(', 'fragment main0_out_d main0_d(').replace('return out;', 'return main0_out_d{out.m_46, out.m_47};')
        v, meta = dmsh_fetch.fold(copy, BINDINGS)
        self.assertEqual((len(meta['calls']), v.count('fx0 == 0 ? fb0 : ')), (1, 1))
        with tempfile.TemporaryDirectory() as d:
            try: tile_library(v, pathlib.Path(d), 'copy')
            except subprocess.CalledProcessError as e: self.fail(e.stderr)

    def test_builds_beside_a_dual_source_entry_point(self):
        v, _ = dmsh_fetch.fold(self.dual(), BINDINGS)
        with tempfile.TemporaryDirectory() as d:
            try: tile_library(v, pathlib.Path(d), 'dual')
            except subprocess.CalledProcessError as e: self.fail(e.stderr)

    def test_builds_in_a_compile_unit(self):   # the base, the alpha test and logic operation entry points and main0_f from one compile
        for name, src in (('unit', FS), ('unit_dual', self.dual())):
            with self.subTest(name):
                u, info = dmsh_side.unit(src)
                self.assertIsNotNone(u, info)
                v, meta = dmsh_fetch.fold(u, BINDINGS)
                self.assertIsNotNone(v, meta)
                with tempfile.TemporaryDirectory() as d:
                    for sdk in ('macosx', 'iphoneos'):
                        try: tile_library(v, pathlib.Path(d), name + sdk, set(info['alpha'] + info['logic']), sdk)
                        except subprocess.CalledProcessError as e: self.fail(e.stderr)


def fixture(out):
    out = pathlib.Path(out); out.mkdir(parents=True, exist_ok=True)
    (out / 'fb_vs.metal').write_text(VS); (out / 'fb_fs.metal').write_text(FS); (out / 'fb_pos.metal').write_text(FS_POS); (out / 'fb_tiled.metal').write_text(FS_TILED)
    for src, key, name, facts, om, bind in ((FS, FS_KEY, 'v', 'facts.json', False, BINDINGS), (FS_POS, POS_KEY, 'vp', 'pos.json', False, BINDINGS),
                                            (FS_OM, OM_KEY, 'vom', 'om.json', True, []), (FS_TILED, TILED_KEY, 'vt', 'tiled.json', False, BINDINGS)):
        v, meta = dmsh_fetch.fold(src, bind, om_only_ok=om)
        tile_library(v, out, name)[-1].rename(out / f'{key}_bf.metallib')
        (out / facts).write_text(json.dumps({**({'screen': dmsh_fetch.screen_varyings(VS)} if src is FS else {}), 'calls': meta['calls'], 'outputs': meta['outputs']}))

if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--fixture': fixture(sys.argv[2])
    else: unittest.main()
