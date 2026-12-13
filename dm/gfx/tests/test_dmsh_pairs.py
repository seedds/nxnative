"""Both shader-pair tables must feed vertex padding, its cache dependencies and every vertex variant (#283, #276)."""
import ast
import collections
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest

TOOLS = Path(__file__).resolve().parents[1] / 'tools'
sys.path.insert(0, str(TOOLS))
import dmsh_chain
import dmsh_pull
import pso_offline


def builder():
    # Use production functions without the CLI's translator/profile initialization.
    names = {'load_pairs', 'partner_inputs', 'vs_pad', 'shader_key', 'pair_keyed'}
    tree = ast.parse((TOOLS / 'dmsh_build.py').read_text())
    import dmsh_entry
    ns = dict(collections=collections, os=os, re=re, sys=sys, hashlib=hashlib, vs_depth=dmsh_entry.vs_depth)
    exec(compile(ast.Module(body=[n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names],
                            type_ignores=[]), str(TOOLS / 'dmsh_build.py'), 'exec'), ns)
    return ns


VS = '''#include <metal_stdlib>
using namespace metal;
struct main0_out
{
    float4 gl_Position [[position]];
    float4 v0 [[user(locn0)]];
};
struct main0_in
{
    float4 m_0 [[attribute(0)]];
};
vertex main0_out main0(main0_in in [[stage_in]], uint vid [[vertex_id]])
{
    main0_out out = {};
    out.gl_Position = float4(float2((vid << 1) & 2, vid & 2) * 2.0 - 1.0, 0.0, 1.0);
    out.v0 = in.m_0;
    return out;
}
'''


def pixel(loc):
    return f'''#include <metal_stdlib>
using namespace metal;
struct main0_in
{{
    float4 v0 [[user(locn0)]];
    float4 missing [[user(locn{loc})]];
}};
fragment float4 main0(main0_in in [[stage_in]]) {{ return in.v0 + in.missing; }}
'''


class Pairing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.profile = self.root / 'profile'; self.profile.mkdir()
        self.package = self.root / 'shader/pkg'; self.package.mkdir(parents=True)
        self.g = types.SimpleNamespace(table=lambda n: self.profile / n, rows=[])
        self.g.table('shader_pairs.tsv').write_text('# BNSH\nv\tf0\n')
        self.extra = self.package.parent / 'pso_pairs.tsv'
        self.extra.write_text('# BAHS\nv\tf1\nv\tf6\nv\tf1\n\n')
        self.ns = builder()
        # output(): a finished shader's file as dmsh_build.py reads it back (from the compile cache there; from the folder here)
        self.ns.update(out=str(self.root), PAIRS=self.ns['load_pairs'](self.g, self.package),
                       output=lambda target, name: (self.root / name).read_bytes() if (self.root / name).is_file() else None)
        for key, loc in [('f0', 0), ('f1', 1), ('f6', 6)]:
            src = pixel(loc)
            if not loc: src = src.replace('    float4 missing [[user(locn0)]];\n', '').replace('in.v0 + in.missing', 'in.v0')
            (self.root / f'{key}_b.metal').write_text(src)

    def test_split_fallback_union_and_defaults(self):
        self.assertEqual(self.ns['PAIRS'], {'v': {'f0', 'f1', 'f6'}})
        # Padding readers must still include # cover rows even though pso_offline/pso_prebuild skip them.
        self.g.table('shader_pairs.tsv').write_text('# kind: evidence\nv\tf0\n# cover: single-stage padding pairs\nv\tf6\n')
        self.assertEqual(self.ns['load_pairs'](self.g, self.package), {'v': {'f0', 'f1', 'f6'}})
        self.assertEqual(pso_offline.read_pairs(self.g.table('shader_pairs.tsv').read_bytes()), [('v', 'f0')])
        src, pad = self.ns['vs_pad']('v', VS)
        self.assertEqual(pad, [1, 6])
        for loc in pad:
            self.assertIn(f'float4 dm_pad{loc} [[user(locn{loc})]];', src)
            self.assertIn(f'out.dm_pad{loc} = float4(0.0, 0.0, 0.0, 1.0);', src)
        self.assertEqual(src.count('float4 v0 [[user(locn0)]];'), 1)
        self.assertEqual(self.ns['vs_pad']('v', src), (src, []))

    def test_profile_table_wins_and_optional_table(self):
        self.g.table('pso_pairs.tsv').write_text('v\tf6\n')
        self.assertEqual(self.ns['load_pairs'](self.g, self.package), {'v': {'f0', 'f6'}})
        self.g.table('pso_pairs.tsv').unlink(); self.extra.unlink()
        self.assertEqual(self.ns['load_pairs'](self.g, self.package), {'v': {'f0'}})
        self.assertEqual(self.ns['vs_pad']('unpaired', VS), (VS, []))

    def test_profile_input_stamp_changes(self):
        missing = dmsh_chain.inputs(self.g)
        self.g.table('pso_pairs.tsv').write_text('v\tf6\n')
        present = dmsh_chain.inputs(self.g)
        self.g.table('pso_pairs.tsv').write_text('v\tf1\n')
        self.assertNotEqual(missing, present)
        self.assertNotEqual(present, dmsh_chain.inputs(self.g))

    def test_mesh_pairs_from_record_and_hand_table(self):
        manifest = self.g.table('pso_manifest.tsv')
        self.assertEqual(dmsh_chain.mesh_pairs(self.g), set())
        before = dmsh_chain.inputs(self.g)
        manifest.write_text('# prewarm list\nS\tv_b\t0\nR\t00ff\nM\t-\t00ff\n')   # no G rows: the digest stays, so recording other pipelines again rebuilds nothing
        self.assertEqual(dmsh_chain.inputs(self.g), before)
        manifest.write_text('S\tv_b\t0\nG\t1111111111111111\t2222222222222222\nG\t1111111111111111\t2222222222222222\n')
        self.g.table('geo_mesh.tsv').write_text('# kind: evidence  hand rows\n3333333333333333\t2222222222222222\n')
        self.assertEqual(dmsh_chain.mesh_pairs(self.g), {('1111111111111111', '2222222222222222'), ('3333333333333333', '2222222222222222')})
        recorded = dmsh_chain.inputs(self.g)
        self.assertNotEqual(recorded, before)
        manifest.write_text('G\t1111111111111111\t2222222222222222\nS\tv_b\t0\nR\t00ff\n')   # order and other rows do not count
        self.assertEqual(dmsh_chain.inputs(self.g), recorded)
        import gzip
        gz = self.g.table('pso_manifest.tsv.gz')
        gz.write_bytes(gzip.compress(manifest.read_bytes(), compresslevel=6, mtime=0))
        manifest.unlink()
        self.assertEqual(dmsh_chain.mesh_pairs(self.g), {('1111111111111111', '2222222222222222'), ('3333333333333333', '2222222222222222')})
        self.assertEqual(dmsh_chain.inputs(self.g), recorded)   # compressed manifest produces identical profile input digest

    def test_rt_modules_table(self):
        before = dmsh_chain.inputs(self.g)
        self.assertEqual(dmsh_chain.rt_modules(self.g), set())
        table = self.g.table('rt_modules.tsv')
        table.write_text('# recorded with DM_NVN_RT_KEYS\n')   # no key: the digest stays
        self.assertEqual(dmsh_chain.inputs(self.g), before)
        table.write_text('# recorded\n1111111111111111\n2222222222222222\tnote\n333\n')
        self.assertEqual(dmsh_chain.rt_modules(self.g), {'1111111111111111', '2222222222222222'})
        recorded = dmsh_chain.inputs(self.g)
        self.assertNotEqual(recorded, before)
        table.write_text('2222222222222222\n1111111111111111\n')
        self.assertEqual(dmsh_chain.inputs(self.g), recorded)

    def test_mesh_pairs_from_the_split_geometry_pairs(self):   # every vertex / geometry pair of a variation (geo_pairs.tsv): the profile's, else the split's copy beside the package
        split_copy = self.package.parent / 'geo_pairs.tsv'
        split_copy.write_text('# kind: evidence  split\n4444444444444444\t2222222222222222\n')
        self.assertEqual(dmsh_chain.mesh_pairs(self.g), set())   # no package named: the profile only
        self.assertEqual(dmsh_chain.mesh_pairs(self.g, str(self.package)), {('4444444444444444', '2222222222222222')})
        before = dmsh_chain.inputs(self.g)
        self.g.table('geo_pairs.tsv').write_text('5555555555555555\t2222222222222222\n')
        self.assertEqual(dmsh_chain.mesh_pairs(self.g, str(self.package)), {('5555555555555555', '2222222222222222')})   # the profile's table wins
        self.assertNotEqual(dmsh_chain.inputs(self.g), before)

    def test_vertex_cache_depends_on_extra_pairs_and_pixel_code(self):
        self.ns.update(FACTS={}, MAP_ROWS={}, MAP_CONFLICT_ROWS={}, TOOL_FP=b'tools', CODE_FP='code',
                       PROFILE_ROWS=b'', shader_rule_source=lambda name: b'')
        key = self.ns['shader_key']
        v1 = key('v', 'pkg.bin', b'vertex')
        self.ns['PAIRS']['v'].remove('f6')
        self.assertNotEqual(v1, key('v', 'pkg.bin', b'vertex'))
        f1, f2 = key('f1', 'pkg.bin', b'pixel'), key('f1', 'pkg.bin', b'changed pixel')
        self.assertNotEqual(self.ns['pair_keyed'](v1, [f1]), self.ns['pair_keyed'](v1, [f2]))

    @unittest.skipUnless(shutil.which('xcrun'), 'needs the Metal compiler')
    def test_metal_archive_with_padded_regular_and_pulling_entries(self):
        probe = subprocess.run(['xcrun', '-sdk', 'macosx', 'metal-tt', '-version'], capture_output=True)
        if probe.returncode: self.skipTest('no Metal toolchain')
        src, _ = self.ns['vs_pad']('v', VS)
        _, full = self.ns['vs_depth'](src)
        pull, meta = dmsh_pull.variant(full)
        self.assertIsNotNone(pull, meta)
        for name, text in [('v_b', full), ('v_bp', pull), ('f1_b', pixel(1)), ('f6_b', pixel(6))]:
            msl, air, lib = [self.root / (name + ext) for ext in ('.metal', '.air', '.metallib')]
            msl.write_text(text)
            for sdk in ('iphoneos', 'macosx'):
                r = subprocess.run(['xcrun', '-sdk', sdk, 'metal', '-c', '-fpreserve-invariance', '-fmodules-cache-path=' + str(self.root / 'modules'), msl, '-o', air], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)
            # The archive below consumes the Mac libraries.
            subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', air, '-o', lib], check=True, capture_output=True)
        bases = [(v, entry, f, 'main0') for v in ('v_b', 'v_bp') for entry in ('main0', 'main0_z') for f in ('f1_b', 'f6_b')]
        plan = pso_offline.script(self.root, bases)
        for base, desc in zip(bases, plan['pipeline_descriptors']['render_pipeline_descriptors']):
            if base[0] == 'v_b':
                desc['vertex_descriptor'] = {'attributes': [{'format': 'Float4', 'offset': 0, 'buffer_index': 0}],
                                             'layouts': [{'stride': 16, 'step_function': 'PerVertex', 'step_rate': 1}]}
        script = self.root / 'bases.mtl4-json'; script.write_text(json.dumps(plan))
        archive = self.root / 'pairs.mtl4a'
        osmin = pso_offline.os_min_default('macos')
        r = subprocess.run(['xcrun', '-sdk', 'macosx', 'metal-tt', '-arch', 'applegpu_g13s', '-macos-version-min', osmin, script, '-o', archive],
                           env=dict(os.environ, TMPDIR=str(self.root)), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(archive.is_file())


class VariationPairs(unittest.TestCase):
    def test_mesh_pairs_with_its_pixel_shader(self):   # NVN2: Ocarina of Time's foliage variations hold a mesh (with or without task / pixel) shader, no vertex shader
        import shader_split as split
        sh = lambda tag: (bytes([tag]) * 0x40, bytes([tag]) * 0x40)
        found = [('a.bfsha#BNSH@0x10#var0', 'vs', *sh(1)), ('a.bfsha#BNSH@0x10#var0', 'ps', *sh(2)),
                 ('a.bfsha#BNSH@0x10#var1', 'ms', *sh(3)), ('a.bfsha#BNSH@0x10#var1', 'ps', *sh(4)),
                 ('a.bfsha#BNSH@0x10#var2', 'ms', *sh(5)),   # depth-only mesh: no 2-col pair, emits depth-only mesh triple
                 ('a.bfsha#BNSH@0x10#var3', 'ts', *sh(6)), ('a.bfsha#BNSH@0x10#var3', 'ms', *sh(7)), ('a.bfsha#BNSH@0x10#var3', 'ps', *sh(8))]
        k = lambda tag: split.skey(*sh(tag))
        self.assertEqual(split.var_pairs(found), {
            (k(1), k(2)), (k(3), k(4)), (k(7), k(8)),
            ('-', k(3), k(4), 'mesh'), ('-', k(5), '-', 'mesh'), (k(6), k(7), k(8), 'mesh'),
        })

    def test_geometry_pairs(self):   # a variation with a vertex and a geometry shader: (vertex, geometry, 'geo'), for geo_pairs.tsv and its mesh library
        import shader_split as split
        sh = lambda tag: (bytes([tag]) * 0x40, bytes([tag]) * 0x40)
        found = [('a.bfsha#BNSH@0x10#var28', 'vs', *sh(1)), ('a.bfsha#BNSH@0x10#var28', 'gs', *sh(2)), ('a.bfsha#BNSH@0x10#var28', 'ps', *sh(3)),
                 ('a.bfsha#BNSH@0x10#var29', 'gs', *sh(4))]   # no vertex shader: no pair
        k = lambda tag: split.skey(*sh(tag))
        self.assertEqual(split.var_pairs(found), {(k(1), k(3)), (k(1), k(2), 'geo')})

    def test_single_stage_bnsh_cover(self):
        import struct
        import shader_split as split

        def nvn1(tag, reads=()):
            ctl = bytes([tag]) * 0x40
            sph = bytearray(0x80)
            for loc in reads:
                off = 0x18 + (loc // 4) * 4
                word = struct.unpack_from('<I', sph, off)[0]
                word |= 0xff << ((loc % 4) * 8)
                struct.pack_into('<I', sph, off, word)
            return ctl, bytes(0x30) + bytes(sph)

        # Single-stage BNSH programs (Bayonetta 2, Bayonetta, Hades II): unpaired VS + unpaired PS get a greedy cover.
        vs1, vs2 = nvn1(1), nvn1(2)
        ps1, ps2 = nvn1(3, (0, 9)), nvn1(4, (0, 10))
        found = [('/shader.dat/a.vso#BNSH@0x0#var0', 'vs', *vs1), ('/shader.dat/b.vso#BNSH@0x0#var0', 'vs', *vs2),
                 ('/shader.dat/c.pso#BNSH@0x0#var0', 'ps', *ps1), ('/shader.dat/d.pso#BNSH@0x0#var0', 'ps', *ps2)]
        keys = split.uniq_keys(found)
        kv1, kv2, kp1, kp2 = (split.skey(*s) for s in (vs1, vs2, ps1, ps2))
        self.assertEqual(split.var_pairs(found), set())
        pairs, cover = split.separable_pairs(keys, split.var_pairs(found))
        self.assertEqual(set(cover), {kp1, kp2})
        self.assertEqual(pairs, {(kv1, kp1), (kv1, kp2), (kv2, kp1), (kv2, kp2)})

        # Multi-stage BNSH with a depth-only VS variation: no unpaired BNSH PS, so depth-only VS stays unpadded.
        multi = [('/m.bfsha#BNSH@0x0#var0', 'vs', *vs1), ('/m.bfsha#BNSH@0x0#var0', 'ps', *ps1),
                 ('/m.bfsha#BNSH@0x0#var1', 'vs', *vs2)]
        mkeys = split.uniq_keys(multi)
        mpairs = split.var_pairs(multi)
        self.assertEqual(split.separable_pairs(mkeys, mpairs), (set(), []))
        self.assertEqual(split.separable_pairs(mkeys), (set(), []))

        # Mixed: paired multi-stage BNSH stays excluded; only unpaired BNSH VS gets a cover of unpaired BNSH PS.
        mixed = multi + [('/solo.pso#BNSH@0x0#var0', 'ps', *ps2)]
        xkeys = split.uniq_keys(mixed)
        xpairs = split.var_pairs(mixed)
        self.assertEqual(split.separable_pairs(xkeys, xpairs), ({(kv2, kp2)}, [kp2]))
        # Duplicate-key case: paired set still excludes keys whose chosen representative label differs.
        dup_keys = {kv1: ('/other.bfsha#BNSH@0x0#var9', 'vs', *vs1), kp1: ('/other.bfsha#BNSH@0x0#var8', 'ps', *ps1),
                    kv2: ('/m.bfsha#BNSH@0x0#var1', 'vs', *vs2)}
        self.assertEqual(split.separable_pairs(dup_keys, {(kv1, kp1)}), (set(), []))


if __name__ == '__main__': unittest.main()
