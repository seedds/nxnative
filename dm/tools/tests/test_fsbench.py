#!/usr/bin/env python3
# dm/gfx/tools/fsbench/fsbench.py: CPU-only tests for source variants, sampler mapping,
# fragment/compute/synthetic scene generation, driver block layout, and CLI parsing.
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('fsbench', REPO / 'dm/gfx/tools/fsbench/fsbench.py')
assert spec is not None and spec.loader is not None
fsbench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fsbench)


class VariantsTest(unittest.TestCase):
    def test_v_fast_and_nonan_and_nanfmax(self):
        src = 'float2 uv = select(_1, float2(0.0), isnan(_1));\nfloat3 c = select(_2, float3(0.0), isnan(_2));\nfloat x = precise::min(a, precise::max(b, precise::clamp(c, 0.0, 1.0)));\n'
        self.assertIn('fast::min(a, fast::max(b, fast::clamp(c, 0.0, 1.0)))', fsbench.v_fast(src))
        self.assertEqual(fsbench.v_nonan(src).splitlines()[:2], ['float2 uv = _1;', 'float3 c = _2;'])
        fmax2 = fsbench.v_nanfmax(src)
        self.assertIn('fmax(_1, float2(-FLT_MAX))', fmax2)
        self.assertIn('select(_2, float3(0.0), isnan(_2))', fmax2)
        fmax_all = fsbench.v_nanfmaxall(src)
        self.assertIn('fmax(_1, float2(-FLT_MAX))', fmax_all)
        self.assertIn('fmax(_2, float3(-FLT_MAX))', fmax_all)

    def test_v_nomark_mark1_noclamp_uidx_nobs_sconst_guard(self):
        pool_fn = 'uint dm_pool_mark(constant P* p, uint i)\n{\n    atomic_fetch_or_explicit(p->seen, 1u, memory_order_relaxed);\n    return i;\n}\n'
        self.assertEqual(fsbench.v_nomark(pool_fn), 'uint dm_pool_mark(constant P* p, uint i)\n{\n    return i;\n}\n')
        m1 = fsbench.v_mark1(pool_fn)
        self.assertIn('simd_broadcast_first(i)', m1)
        self.assertIn('if (simd_all(i == f) && !simd_is_first()) return i;', m1)

        idx = 'auto t = spvDescriptorSet0.pool->e[min(uint(int(_42)), spvDescriptorSet0.pool->n)];\n'
        self.assertIn('[uint(int(_42))]', fsbench.v_noclamp(idx))
        self.assertIn('simd_broadcast_first(min(uint(int(_42)), spvDescriptorSet0.pool->n))', fsbench.v_uidx(idx))

        bs = 'V dm_bs(V r, constant dm_border_t* b, uint i, T t, sampler w, A... a)\n{\n    if (b->mask >> i & 1u) r = dm_bmix(r, t.sample(w, a...), b->k[i]);\n    return r;\n}\n'
        self.assertNotIn('dm_bmix', fsbench.v_nobs(bs))

        sc = 'const device _buf* fp_s0 = (const device packed_uint4*)&(*spvDescriptorSet0.fp_s0);\n'
        sc_out = fsbench.v_sconst(sc)
        self.assertIn('constant _buf* fp_s0 ', sc_out)
        self.assertIn('(constant packed_uint4*)&(*spvDescriptorSet0.fp_s0)', sc_out)

        loop = 'void f()\n{\n    for (;;)\n    {\n        break;\n    }\n}\n'
        guarded = fsbench.v_guard(loop)
        self.assertIn('    uint dm_lg = 0u;', guarded)
        self.assertIn('for (; ++dm_lg < 262144u;)', guarded)

    def test_cli_variants_composition(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d) / 'sh.metal'
            base.write_text('float2 uv = select(_1, float2(0.0), isnan(_1));\nfloat x = precise::min(a, b);\n')
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                fsbench.main(['variants', str(base), d, 'nonan+fast'])
            res = (Path(d) / 'sh.nonan+fast.metal').read_text()
            self.assertIn('float2 uv = _1;', res)
            self.assertIn('fast::min(a, b)', res)
            self.assertIn('2 lines changed', out.getvalue())


class SamplerTest(unittest.TestCase):
    def test_sampler_filters_wraps_and_compare(self):
        s = fsbench.sampler({'min': '5', 'mag': '1', 'wrap': '1,6,7', 'aniso': '8', 'lod': '0.0..12.0', 'cmpe': '1', 'cmpf': '4'})
        self.assertEqual(s, {'cmp': 3, 'min': True, 'mag': True, 'mip': 2, 'wrap': [0, 1, 2], 'aniso': 8, 'lodmin': 0.0, 'lodmax': 12.0})
        s_nocmp = fsbench.sampler({'min': '0', 'mag': '0', 'wrap': '5,2,0', 'aniso': '1', 'lod': '1.0..4.0', 'cmpe': '0', 'cmpf': '4'})
        self.assertNotIn('cmp', s_nocmp)
        self.assertEqual((s_nocmp['min'], s_nocmp['mag'], s_nocmp['mip'], s_nocmp['wrap']), (False, False, 0, [3, 4, 2]))


class SceneAndDriverBlockTest(unittest.TestCase):
    def _make_frag_fixture(self, tmp):
        key = '1122334455667788'
        msl = tmp / f'{key}_b.metal'
        msl.write_text(
            'struct main0_out { float4 c0 [[color(0)]]; uint4 c1 [[color(1)]]; int4 c2 [[color(2)]]; };\n'
            'struct spvDescriptorSetBuffer0 {\n'
            '    texturecube_array<float> tex0 [[id(4)]];\n'
            '    depth2d<float> tex1 [[id(5)]];\n'
            '};\n'
        )
        refl = tmp / f'{key}_b.json'
        refl.write_text(json.dumps({
            'c1': 'deadbeef',
            'bindings': [
                {'arg_id': 0, 'kind': 'support', 'msl_name': 'sup'},
                {'arg_id': 1, 'kind': 'cbuf', 'reg': 2, 'msl_name': 'cb2'},
                {'arg_id': 2, 'kind': 'c1', 'msl_name': 'c1'},
                {'arg_id': 3, 'kind': 'drvcb', 'msl_name': 'c0'},
                {'arg_id': 4, 'kind': 'tex', 'reg': 0, 'msl_name': 'tex0'},
                {'arg_id': 5, 'kind': 'tex', 'reg': 1, 'msl_name': 'tex1'},
                {'arg_id': 6, 'kind': 'samp_tex', 'reg': 0, 'msl_name': 'samp0'},
                {'arg_id': 7, 'kind': 'sbuf', 'reg': 0, 'msl_name': 'sb0'},
                {'arg_id': 8, 'kind': 'sbuf', 'reg': 1, 'msl_name': 'sb1'},
                {'arg_id': 9, 'kind': 'sbuf', 'reg': 2, 'msl_name': 'sb2'},
                {'arg_id': 10, 'kind': 'sbuf', 'reg': 3, 'msl_name': 'sb3'},
                {'arg_id': 11, 'kind': 'cbsize', 'msl_name': 'cbsize'},
                {'arg_id': 12, 'kind': 'border', 'msl_name': 'border'},
            ],
        }))
        cbdir = tmp / 'cb'
        cbdir.mkdir()
        (cbdir / 'F10_p3_st1_cb2_1000.bin').write_bytes(b'\xaa' * 64)
        log = tmp / 'game.log'
        log.write_text('\n'.join([
            '[pass] F10 P 3 c0 fmt=115 1280x720',
            f'[pass] F10 K 3 st1 key={key}',
            '[pass] F10 B 3 st1 cb reg2 addr=0x1000 size=64',
            '[pass] F10 B 3 st1 tex reg0 fmt=70 256x256x1 view_lv=0+5 array=12 target=3',
            '[pass] F10 B 3 st1 tex reg1 fmt=252 512x512x1 view_lv=0+1 array=1 target=2',
            '[pass] F10 B 3 st1 samp reg0 sid=1 mag=1 min=5 wrap=1,1,1 border=0 lod=0.0..10.0 bias=0.0 aniso=4 cmp=1/2',
            '[pass] F10 B 3 st1 sbufp reg0 rw addr=0x112233445566 size=192',
            '[pass] F10 B 3 st1 sbufp reg1 rw addr=0x223344556677 size=384',
            '[pass] F10 B 3 st1 sbufp reg2 ro addr=0x334455667788 size=64',
            '[pass] F10 B 3 st1 sbufp reg3 ro addr=0x445566778899 size=64',
            f'[pass] F10 d 3 fs={key}',
        ]) + '\n')
        return key, msl, refl, cbdir, log

    def test_scene_generic_rich_and_drvcb_and_cubea(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            key, msl, refl, cbdir, log = self._make_frag_fixture(tmp)
            out_json = tmp / 'scene.json'
            with contextlib.redirect_stdout(io.StringIO()):
                fsbench.main(['scene', '--log', str(log), '--frame', '10', '--pass', '3', '--key', key,
                              '--json', str(refl), '--msl', str(msl), '--cb', str(cbdir), '--out', str(out_json)])
            sc = json.loads(out_json.read_text())
            self.assertEqual((sc['w'], sc['h'], sc['color'], sc['lights']), (1280, 720, [115], 0))
            by_id = {a['id']: a for a in sc['args']}
            self.assertEqual(by_id[4]['type'], 'cubea')
            self.assertEqual(by_id[4]['d'], 12)
            # Driver block: point size 2047.0 at 0x610 and pixel sbuf table at 0x510 + 16*r
            dv = Path(by_id[3]['file']).read_bytes()
            self.assertEqual(struct.unpack_from('<f', dv, 0x610)[0], 2047.0)
            self.assertEqual(struct.unpack_from('<QI', dv, 0x510)[0], 0x112233445566)
            self.assertEqual(struct.unpack_from('<QI', dv, 0x510)[1], 192)
            self.assertEqual(struct.unpack_from('<QI', dv, 0x520), (0x223344556677, 384))
            # cbsize table: 1024 words of 65536
            cbs = struct.unpack('<1024I', Path(by_id[11]['file']).read_bytes())
            self.assertTrue(all(v == 65536 for v in cbs))
            # Generic --fill rich (without --lights) uses finite floats for all sbuf slots, not clustered-lighting handles
            sb0 = Path(by_id[7]['file']).read_bytes()
            sb3 = Path(by_id[10]['file']).read_bytes()
            self.assertAlmostEqual(struct.unpack_from('<f', sb0, 0)[0], 0.125)
            self.assertAlmostEqual(struct.unpack_from('<f', sb3, 0)[0], 0.125)

    def test_scene_explicit_lights_preset_and_zero_fill(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            key, msl, refl, cbdir, log = self._make_frag_fixture(tmp)
            out_lights = tmp / 'lights.json'
            with contextlib.redirect_stdout(io.StringIO()):
                fsbench.main(['scene', '--log', str(log), '--frame', '10', '--pass', '3', '--key', key,
                              '--json', str(refl), '--msl', str(msl), '--cb', str(cbdir), '--lights', '3', '--out', str(out_lights)])
            sc = json.loads(out_lights.read_text())
            self.assertEqual(sc['lights'], 3)
            by_id = {a['id']: a for a in sc['args']}
            sb0 = Path(by_id[7]['file']).read_bytes()
            sb1 = Path(by_id[8]['file']).read_bytes()
            sb2 = Path(by_id[9]['file']).read_bytes()
            sb3 = Path(by_id[10]['file']).read_bytes()
            self.assertEqual(struct.unpack_from('<2I', sb0, 0), (3, 0))
            self.assertEqual(struct.unpack_from('<I', sb1, 16)[0], 1)
            self.assertAlmostEqual(struct.unpack_from('<f', sb2, 0)[0], 0.577, places=3)
            self.assertEqual(struct.unpack_from('<I', sb3, 0)[0], (1 << 20) | 1)

            out_zero = tmp / 'zero.json'
            with contextlib.redirect_stdout(io.StringIO()):
                fsbench.main(['scene', '--log', str(log), '--frame', '10', '--pass', '3', '--key', key,
                              '--json', str(refl), '--msl', str(msl), '--cb', str(cbdir), '--fill', 'zero', '--lights', '3', '--out', str(out_zero)])
            scz = json.loads(out_zero.read_text())
            by_idz = {a['id']: a for a in scz['args']}
            self.assertEqual(Path(by_idz[7]['file']).read_bytes(), bytes(192))

    def test_synth_scene_reflection_and_fill(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            key, msl, refl, _, _ = self._make_frag_fixture(tmp)
            out_rich = tmp / 'synth_rich.json'
            with contextlib.redirect_stdout(io.StringIO()):
                fsbench.main(['synth', '--key', key, '--json', str(refl), '--msl', str(msl), '--w', '640', '--h', '360', '--out', str(out_rich)])
            sc = json.loads(out_rich.read_text())
            self.assertEqual((sc['w'], sc['h'], sc['fill'], sc['color']), (640, 360, 'synthetic', [115, 123, 124]))
            by_id = {a['id']: a for a in sc['args']}
            self.assertEqual((by_id[4]['type'], by_id[4]['d']), ('cubea', 6))
            self.assertEqual((by_id[5]['fmt'], by_id[5]['mips']), (252, 1))
            self.assertAlmostEqual(struct.unpack_from('<f', Path(by_id[1]['file']).read_bytes(), 0)[0], 1.0)

            out_zero = tmp / 'synth_zero.json'
            with contextlib.redirect_stdout(io.StringIO()):
                fsbench.main(['synth', '--key', key, '--json', str(refl), '--msl', str(msl), '--fill', 'zero', '--out', str(out_zero)])
            scz = json.loads(out_zero.read_text())
            self.assertEqual(scz['fill'], 'synthetic-zero')
            by_idz = {a['id']: a for a in scz['args']}
            self.assertEqual(struct.unpack_from('<I', Path(by_idz[1]['file']).read_bytes(), 0)[0], 0)
            self.assertEqual(struct.unpack_from('<I', Path(by_idz[7]['file']).read_bytes(), 0)[0], 0)

    def test_cscene_direct_and_indirect_driver_block(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            key = 'aabbccddeeff0011'
            msl = tmp / f'{key}_b.metal'
            msl.write_text('kernel void main0() {}\n')
            refl = tmp / f'{key}_b.json'
            refl.write_text(json.dumps({
                'threadgroup_size': [8, 8, 1],
                'bindings': [
                    {'arg_id': 0, 'kind': 'drvcb', 'msl_name': 'c0'},
                    {'arg_id': 1, 'kind': 'cbuf', 'reg': 1, 'msl_name': 'cb1'},
                    {'arg_id': 2, 'kind': 'sbuf', 'reg': 0, 'msl_name': 'sb0'},
                    {'arg_id': 3, 'kind': 'img', 'reg': 0, 'msl_name': 'img0'},
                    {'arg_id': 4, 'kind': 'cbsize', 'msl_name': 'cbsize'},
                ],
            }))
            log = tmp / 'compute.log'
            log.write_text('\n'.join([
                f'[pass] F7 g 5 dispatch {key} 16x9x1 indirect=0',
                f'[pass] F7 K 5 st5 key={key}',
                '[pass] F7 B 5 st5 cb reg1 addr=0x2000 size=32 f=1.5,2.5,3.5,4.5',
                '[pass] F7 B 5 st5 sbufp reg0 buf addr=0x778899aabb size=4096 rw',
                '[pass] F7 W 5 st5 reg0 fmt=115 128x64 array=1 target=2',
            ]) + '\n')
            out_json = tmp / 'cscene.json'
            with contextlib.redirect_stdout(io.StringIO()):
                fsbench.main(['cscene', '--log', str(log), '--frame', '7', '--key', key,
                              '--json', str(refl), '--msl', str(msl), '--out', str(out_json)])
            sc = json.loads(out_json.read_text())
            self.assertEqual((sc['kind'], sc['groups'], sc['tg']), ('compute', [16, 9, 1], [8, 8, 1]))
            by_id = {a['id']: a for a in sc['args']}
            dv = Path(by_id[0]['file']).read_bytes()
            self.assertEqual(struct.unpack_from('<3I', dv, 0x200), (16, 9, 1))
            self.assertEqual(struct.unpack_from('<QI', dv, 0x310), (0x778899aabb, 4096))
            cb1 = Path(by_id[1]['file']).read_bytes()
            self.assertEqual(struct.unpack_from('<4f', cb1, 0), (1.5, 2.5, 3.5, 4.5))
            self.assertTrue(by_id[2]['out'])
            self.assertTrue(by_id[3]['write'] and by_id[3]['out'])

    def test_cli_missing_subcommand_exits(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                fsbench.main([])
        self.assertEqual(cm.exception.code, 2)

    @unittest.skipUnless(sys.platform == 'darwin', 'fsbench.m builds with macOS clang/Metal frameworks')
    def test_tool_builds_fsbench_binary(self):
        with tempfile.TemporaryDirectory() as d:
            bin_path = Path(d) / 'fsbench'
            with contextlib.redirect_stdout(io.StringIO()):
                fsbench.main(['tool', '--bin', str(bin_path)])
            self.assertTrue(bin_path.is_file())
            r = subprocess.run([str(bin_path)], capture_output=True, text=True, check=False)
            self.assertEqual(r.returncode, 2)
            self.assertIn('usage: fsbench', r.stderr)


if __name__ == '__main__':
    unittest.main()
