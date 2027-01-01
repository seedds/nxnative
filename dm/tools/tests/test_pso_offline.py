"""The pipeline archive made offline (dm/gfx/tools/pso_offline.py): the pairs as the host reads them, the stamp the host compares (pso_prebuild's pre_stamp), the function list of a
.metallib header, the bases the host's prebuild would make (pre_desc) and those it leaves out, the pipelines script, and the per-architecture reuse of metal-tt's archives.
No game files, Xcode or GPU needed (metal-tt is replaced; temporary files only in a temporary folder)."""
import contextlib
import errno
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest
import tracemalloc
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('pso_offline', REPO / 'dm/gfx/tools/pso_offline.py')
po = importlib.util.module_from_spec(spec); spec.loader.exec_module(po)
CHAIN = '0123456789ab'


def setUpModule():   # the trimmer is built here, before the tests replace subprocess.run; it refuses their made-up archives, which are published whole
    fixed = mock.patch.object(po.native_c, 'load', return_value=po.native_c.load(po.ARCH_TRIM))
    fixed.start(); unittest.addModuleCleanup(fixed.stop)


def tag(name, data): return name + struct.pack('<H', len(data)) + data


def metallib(funcs, layer=False):   # layer: the layer's name in the library, as a library with a function that writes it holds it
    """A .metallib header as the Metal compiler writes it: the function list (count, then per function its size counting the size field, NAME, ENDT) and the public metadata
    (per function its size not counting the size field, a CNST tag for a function with constants, ENDT); funcs: [(name, has constants)], or (name, (constant name, ...))"""
    fl = struct.pack('<I', len(funcs))
    for name, _ in funcs:
        body = tag(b'NAME', name.encode() + b'\0') + tag(b'TYPE', b'\0') + b'ENDT'
        fl += struct.pack('<I', 4 + len(body)) + body
    pm = b''
    for _, const in funcs:
        names = const if isinstance(const, tuple) else ('spvLinearTextureAlignmentOverride',) if const else ()
        cnst = struct.pack('<H', len(names)) + b''.join(n.encode() + b'\0\x35' + struct.pack('<H', 216 if n == 'dm_border_off' else 0xffff) + b'\0' for n in names)
        body = (tag(b'CNST', cnst) if names else b'') + b'ENDT'
        pm += struct.pack('<I', len(body)) + body
    fo = 0x58; po_ = fo + len(fl)
    head = b'MTLB' + b'\0' * 0x14 + struct.pack('<QQQQ', fo, len(fl), po_, len(pm))
    head += b'\0' * (fo - len(head))
    return head + fl + pm + (b'render_target_array_index' if layer else b'') + b'BC\xc0\xde'


class Pairs(unittest.TestCase):
    def test_read_pairs_as_the_host(self):
        text = b'# header\nv1\tf1\n\nv2\tf2\nv1\tf1\nv3\n v4\tf4\nv1\tf1\textra\n'
        self.assertEqual(po.read_pairs(text), [('v1', 'f1'), ('v2', 'f2'), (' v4', 'f4'), ('v1', 'f1')])   # the last: another line, the same pair (plan drops the base twice)

    def test_read_pairs_skips_cover_sections_and_resets_across_files(self):
        text = b'# kind: evidence\nv1\tf1\n# cover: single-stage padding pairs\nv2\tf2\n# kind: evidence\nv3\tf3\n# cover\nv4\tf4\n'
        self.assertEqual(po.read_pairs(text), [('v1', 'f1'), ('v3', 'f3')])
        with tempfile.TemporaryDirectory() as t:
            a, b = Path(t, 'shader_pairs.tsv'), Path(t, 'pso_pairs.tsv')
            a.write_bytes(b'# kind: evidence\nv1\tf1\n# cover: padding\nv2\tf2\n')
            b.write_bytes(b'v3\tf3\n')   # headerless second file must not be hidden by first file's # cover
            self.assertEqual(po.read_pairs_files([a, b]), [('v1', 'f1'), ('v3', 'f3')])

    def test_stamp_matches_the_hosts_format(self):
        text = b'a\tb\n' + b'c\td\n'
        self.assertEqual(po.stamp(CHAIN, False, text), f'chain\t{CHAIN}\ndepth\tnear=-w\npairs\t8\t{hashlib.sha256(text).hexdigest()[:16]}\n')
        self.assertIn('depth\tnear=0\n', po.stamp(CHAIN, True, text))

    def test_pair_text_joins_the_lists_and_skips_a_missing_one(self):
        with tempfile.TemporaryDirectory() as t:
            a, b = Path(t, 'shader_pairs.tsv'), Path(t, 'pso_pairs.tsv')
            a.write_bytes(b'v\tf\n'); self.assertEqual(po.pair_text([a, b]), b'v\tf\n')
            b.write_bytes(b'w\tg\n'); self.assertEqual(po.pair_text([a, b]), b'v\tf\nw\tg\n')

    def test_arch_names(self):
        self.assertEqual(po.arch_name('g18p'), 'applegpu_g18p')
        self.assertEqual(po.arch_name(' applegpu_g17p'), 'applegpu_g17p')


class Functions(unittest.TestCase):
    def test_function_list_and_constants(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t, 'x.metallib'); p.write_bytes(metallib([('main0', False), ('main0_z', False), ('fmain', True)]))
            self.assertEqual(po.functions(p), {'main0': False, 'main0_z': False, 'fmain': True})
            p.write_bytes(b'not a library'); self.assertRaises(ValueError, po.functions, p)
            p.write_bytes(metallib([('main0', False)])[:0x60]); self.assertRaises(ValueError, po.functions, p)

    def test_constant_names(self):   # the CNST tag as the Metal compiler writes it (Ocarina of Time's border-off libraries: count 1, "dm_border_off", bool 0x35, index 216, 0)
        with tempfile.TemporaryDirectory() as t:
            p = Path(t, 'x.metallib'); p.write_bytes(metallib([('main0', ('dm_border_off',)), ('main0_u', ('dm_border_off', 'spvLinearTextureAlignmentOverride')), ('vs', False)]))
            self.assertEqual(po.constants(p), {'main0': ('dm_border_off',), 'main0_u': ('dm_border_off', 'spvLinearTextureAlignmentOverride'), 'vs': ()})
            self.assertEqual(po.functions(p), {'main0': True, 'main0_u': True, 'vs': False})
            self.assertEqual(po.HOST_CONSTANTS['dm_border_off'], (216, True))   # dmsh_abi.h DMSH_BORDER_FC, set as nvn_mtl.m pre_fn sets it
            self.assertEqual(po.HOST_CONSTANTS['dm_bz_fc'], (217, 0x80000000))   # dmsh_abi.h DMSH_BLEND_ZERO_FC: BLEND_FC_DYNAMIC in the pair archive so hybrid stand-ins serve every blend state
            self.assertEqual(po.HOST_CONSTANTS['dm_rop_fc'], (221, 0x80000000))   # dmsh_abi.h DMSH_BLEND_ROUND_FC: BLEND_FC_DYNAMIC in the pair archive so hybrid stand-ins serve every ROP state
            self.assertEqual(po.HOST_CONSTANTS['dm_pool_mark_off'], (218, False))   # dmsh_abi.h DMSH_POOL_MARK_FC: false in the pair archive so hybrid stand-ins keep pool read marks
            self.assertEqual(po.HOST_CONSTANTS['dm_sparse_off'], (219, True))   # dmsh_abi.h DMSH_SPARSE_OFF_FC: true in the pair/compute archive to match the common non-sparse fast path (nvn_mtl.m pre_fn, warm_task)
            self.assertEqual(po.HOST_CONSTANTS['dm_sb_fits'], (223, 0xFFFFFFFF))   # dmsh_abi.h DMSH_SB_FITS_FC: all-fit bitmask in the pair/compute archive for eligible storage shaders (nvn_mtl.m pre_fn, warm_task)
            self.assertEqual(po.HOST_CONSTANTS['dm_mwa3_fc'], (220, False))   # dmsh_abi.h DMSH_MWA_FC: off by default (issue #3405; DM_NVN_METALWA=1 opts in)
            self.assertEqual(po.host_constants('macos', '27.0')['dm_mwa3_fc'], (220, False))
            self.assertEqual(po.host_constants('macos', '26.0')['dm_mwa3_fc'], (220, False))
            self.assertEqual(po.host_constants('ios', '27.0')['dm_mwa3_fc'], (220, False))

    @unittest.skipUnless(shutil.which('xcrun'), 'needs the Metal compiler')
    def test_a_real_library(self):
        src = ('#include <metal_stdlib>\nusing namespace metal;\nconstant bool k [[function_constant(0)]];\nstruct V { float4 p [[position]]; };\n'
               'vertex V vs(uint i [[vertex_id]]) { V o; o.p = float4(i); return o; }\nfragment float4 fs() { return is_function_constant_defined(k) ? 1 : 0; }\n')
        with tempfile.TemporaryDirectory() as t:
            m, air, lib = Path(t, 'a.metal'), Path(t, 'a.air'), Path(t, 'a.metallib'); m.write_text(src)
            r = subprocess.run(['xcrun', '-sdk', 'iphoneos', 'metal', '-c', m, '-o', air], capture_output=True)
            if r.returncode: self.skipTest('no iOS Metal compiler')
            subprocess.run(['xcrun', '-sdk', 'iphoneos', 'metallib', air, '-o', lib], check=True, capture_output=True)
            self.assertEqual(po.functions(lib), {'vs': False, 'fs': True})


class Plan(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp()) / f'b-{CHAIN}'; self.d.mkdir(); self.addCleanup(shutil.rmtree, self.d.parent)

    def shader(self, key, j, libs):   # reflection <key>_b.json and libraries {suffix: funcs or (funcs, layer)}
        (self.d / f'{key}_b.json').write_text(json.dumps(dict({'chain': CHAIN, 'entry': 'main0'}, **j)))
        for suf, f in libs.items():
            funcs, layer = f if isinstance(f, tuple) else (f, False)
            (self.d / f'{key}{suf}.metallib').write_bytes(metallib(funcs, layer))

    def test_bases_rest_and_left_out(self):
        vz = [('main0', False), ('main0_z', False)]
        self.shader('pull', {'entry_z': 'main0_z', 'pull': {'entry': 'main0'}, 'vertex_inputs': [{'location': 0}]}, {'_b': vz, '_bp': vz})
        self.shader('plain', {'entry_z': 'main0_z', 'vertex_inputs': []}, {'_b': vz})
        self.shader('inputs', {'vertex_inputs': [{'location': 0}]}, {'_b': vz})
        self.shader('layer', {'pull': {}, 'layer_out': True}, {'_b': (vz, True), '_bp': (vz, True)})   # main0 writes the layer: no base
        self.shader('other', {'chain': 'fedcba987654'}, {'_b': vz})
        self.shader('nolib', {'pull': {}}, {'_b': vz})   # no _bp
        self.shader('fs', {}, {'_b': [('main0', False)]})
        self.shader('fsc', {}, {'_b': [('main0', True)]})
        self.shader('fsx', {'entry': 'main1'}, {'_b': [('main0', False)]})
        self.shader('fsp', {'raster': {'primitive_id': 1}}, {'_b': [('main0', False)]})   # reads the primitive ID: no base
        self.shader('mesh', {'entry_z': 'main0_z', 'mesh_stage': {'kind': 'ms'}}, {'_b': vz})   # a mesh shader's pair (for its padding): built at the draw, no base
        # Layer entry points of its own (dmsh_entry.py vs_layer_entry): the library names the layer, but main0 writes none (no layer_out). Ocarina of Time's effect vertex shaders, with
        # no stage inputs and so no stand-in, were left out when the layer's name anywhere in the library counted, and compiled at their first draw
        self.shader('layered', {'entry_z': 'main0_z', 'entry_layer': 'main0_l', 'vertex_inputs': []}, {'_b': (vz + [('main0_l', False)], True)})
        pairs = [('pull', 'fs'), ('plain', 'fs'), ('inputs', 'fs'), ('layer', 'fs'), ('other', 'fs'), ('nolib', 'fs'), ('pull', 'fsc'), ('pull', 'fsx'), ('pull', 'gone'), ('pull', 'fs'),
                 ('plain', 'fsp'), ('mesh', 'fs'), ('layered', 'fs')]
        bases, rest, left = po.plan(self.d, CHAIN, pairs, False)
        self.assertEqual(bases, [('pull_bp', 'main0', 'fs_b', 'main0'), ('plain_b', 'main0', 'fs_b', 'main0'), ('layered_b', 'main0', 'fs_b', 'main0')])
        self.assertEqual(rest, [('pull', 'fsc')])
        self.assertEqual(left, {'reflection': 2, 'mesh': 1, 'stage inputs': 1, 'library': 1, 'layer': 1, 'primitive ID': 1, 'entry': 1})
        bases, _, _ = po.plan(self.d, CHAIN, pairs[:2], True)   # near = 0: the entry_z entries
        self.assertEqual(bases, [('pull_bp', 'main0_z', 'fs_b', 'main0'), ('plain_b', 'main0_z', 'fs_b', 'main0')])

    def test_fragment_early_depth_keeps_both_pipeline_bases(self):
        self.shader('vs', {}, {'_b': [('main0', False)]})
        self.shader('fs', {'entry_early': 'main0_early'}, {'_b': [('main0', False), ('main0_early', False)]})
        bases, rest, _ = po.plan(self.d, CHAIN, [('vs', 'fs')], False)
        self.assertEqual(bases, [('vs_b', 'main0', 'fs_b', 'main0'), ('vs_b', 'main0', 'fs_b', 'main0_early')])
        self.assertEqual(rest, [])

    def test_vertex_entry_is_the_name_the_reflection_gives_the_library(self):   # nvn_mtl.m side_entry, as shader_load and pre_desc take it
        own = {'entry': 'main0', 'entry_z': 'main0_z'}
        self.assertEqual([po.vertex_entry(own, z) for z in (False, True)], ['main0', 'main0_z'])   # no pulling library: the shader's own, in <key>_b
        named = dict(own, pull={'entry': 'main0_p', 'entry_z': 'main0_zp', 'slot': 16, 'inputs': [0]})
        self.assertEqual([po.vertex_entry(named, z) for z in (False, True)], ['main0_p', 'main0_zp'])
        for pull in ({}, {'entry': 'main0'}, {'entry': '', 'entry_z': None}, {'entry_z': 7}):   # names none for the depth mode: the shader's own (today's libraries repeat it)
            self.assertEqual(po.vertex_entry(dict(own, pull=pull), True), 'main0_z', pull)
        self.assertEqual(po.vertex_entry(dict(own, pull={'entry_z': 'main0_zp'}), False), 'main0')
        self.assertEqual(po.vertex_entry(dict(own, pull=True), False), 'main0')   # not a pulling library's record
        self.assertEqual(po.vertex_entry({'entry': 'main0', 'pull': {'entry': 'main0_p', 'entry_z': 'main0_zp'}}, True), 'main0_p')   # no near = 0 entry of its own: `entry`, as the host
        self.assertIsNone(po.vertex_entry({}, False))

    def test_a_pulling_library_with_names_of_its_own(self):   # one compile unit holding a shader's entry points and its pulling ones cannot name both main0
        vz = [('main0', False), ('main0_z', False)]
        refl = {'entry_z': 'main0_z', 'vertex_inputs': [{'location': 0}]}
        self.shader('unit', dict(refl, pull={'entry': 'main0_p', 'entry_z': 'main0_zp'}), {'_b': vz, '_bp': [('main0_p', False), ('main0_zp', ('dm_border_off',))]})
        self.shader('own', dict(refl, pull={'entry': 'main0', 'entry_z': 'main0_z'}), {'_b': vz, '_bp': vz})   # as dmsh_pull.variant names them today
        self.shader('stale', dict(refl, pull={'entry': 'main0_p', 'entry_z': 'main0_zp'}), {'_b': vz, '_bp': vz})   # names an entry point its library does not hold: no base
        self.shader('fs', {}, {'_b': [('main0', False)]})
        pairs = [('unit', 'fs'), ('own', 'fs'), ('stale', 'fs')]
        bases, rest, left = po.plan(self.d, CHAIN, pairs, False)
        self.assertEqual(bases, [('unit_bp', 'main0_p', 'fs_b', 'main0'), ('own_bp', 'main0', 'fs_b', 'main0')])
        self.assertEqual((rest, left['entry']), ([], 1))
        bases, rest, left = po.plan(self.d, CHAIN, pairs, True)
        self.assertEqual(bases, [('unit_bp', 'main0_zp', 'fs_b', 'main0'), ('own_bp', 'main0_z', 'fs_b', 'main0')])
        self.assertEqual((rest, left['entry']), ([], 1))
        self.assertEqual(po.cut_entries(self.d, bases), {('unit_bp', 'main0_zp')})   # specialized, and not its library's first function: from a library of its own, under that name

    def test_border_constant_is_specialized_as_the_host_does(self):   # pre_fn: dm_border_off true, every other constant at its default; a pair with another constant stays on the device
        vz = [('main0', False), ('main0_z', False)]
        self.shader('pull', {'entry_z': 'main0_z', 'pull': {'entry': 'main0'}, 'vertex_inputs': [{'location': 0}]}, {'_b': vz, '_bp': [('main0', ('dm_border_off',))]})
        self.shader('fb', {}, {'_b': [('main0', ('dm_border_off',))]})
        self.shader('fbs', {}, {'_b': [('main0', ('dm_border_off', 'spvLinearTextureAlignmentOverride'))]})
        self.shader('fs', {}, {'_b': [('main0', False)]})
        bases, rest, _ = po.plan(self.d, CHAIN, [('pull', 'fb'), ('pull', 'fbs'), ('pull', 'fs')], False)
        self.assertEqual(bases, [('pull_bp', 'main0', 'fb_b', 'main0'), ('pull_bp', 'main0', 'fs_b', 'main0')])
        self.assertEqual(rest, [('pull', 'fbs')])
        j = po.script(self.d, bases)
        spec = j['function_descriptors']['specialized_function_descriptors']
        self.assertEqual([(s['label'], s['function_descriptor']) for s in spec], [('pull_bp.main0.host', 'fnd:pull_bp.main0'), ('fb_b.main0.host', 'fnd:fb_b.main0')])
        self.assertEqual(spec[0]['constant_values'], [{'id_type': 'FunctionConstantIndex', 'id': {'data': 216}, 'value_type': 'ConstantBool', 'value': {'data': True}}])
        p = j['pipeline_descriptors']['render_pipeline_descriptors']
        self.assertEqual([(x['vertex_function_descriptor'], x['fragment_function_descriptor']) for x in p],
                         [('fnd:pull_bp.main0.host', 'fnd:fb_b.main0.host'), ('fnd:pull_bp.main0.host', 'fnd:fs_b.main0')])
        self.shader('plain', {}, {'_b': vz})
        self.assertNotIn('specialized_function_descriptors', po.script(self.d, [('plain_b', 'main0', 'fs_b', 'main0')])['function_descriptors'])   # none: the script as before
        self.shader('fbr', {}, {'_b': [('main0', ('dm_border_off', 'dm_bz_fc', 'dm_rop_fc'))]})
        jbr = po.script(self.d, [('plain_b', 'main0', 'fbr_b', 'main0')])
        self.assertEqual(jbr['function_descriptors']['specialized_function_descriptors'][0]['constant_values'], [
            {'id_type': 'FunctionConstantIndex', 'id': {'data': 216}, 'value_type': 'ConstantBool', 'value': {'data': True}},
            {'id_type': 'FunctionConstantIndex', 'id': {'data': 217}, 'value_type': 'ConstantUInt', 'value': {'data': 0x80000000}},
            {'id_type': 'FunctionConstantIndex', 'id': {'data': 221}, 'value_type': 'ConstantUInt', 'value': {'data': 0x80000000}},
        ])

    def test_sb_fits_specialized_once_per_pair_and_kernel(self):
        # Eligible c[0] storage shaders declare dm_sb_fits -> specialized True (one base per pulling pair, matching pre_fn and dm_sparse_off);
        # SBUFU / SBUFQ shaders do not declare dm_sb_fits -> untouched.
        fc = ('dm_border_off', 'dm_sb_fits')
        self.shader('pull', {'pull': {'entry': 'main0'}, 'vertex_inputs': [{'location': 0}]}, {'_b': [('main0', fc)], '_bp': [('main0', fc)]})
        self.shader('fs', {}, {'_b': [('main0', ('dm_border_off',))]})
        self.shader('ks', {'stage': 'cs'}, {'_b': [('main0', fc)]})
        bases, rest, _ = po.plan(self.d, CHAIN, [('pull', 'fs')], False)
        pipes, _ = po.plan_compute(self.d, CHAIN, ['ks_b'])
        self.assertEqual(rest, [])
        self.assertEqual(bases, [('pull_bp', 'main0', 'fs_b', 'main0')])
        self.assertEqual(pipes, [('ks_b', 'main0')])
        j = po.script(self.d, bases, pipes)
        specs = {s['label']: s['constant_values'] for s in j['function_descriptors']['specialized_function_descriptors']}
        want_sb = [
            {'id_type': 'FunctionConstantIndex', 'id': {'data': po.abi.BORDER_FC}, 'value_type': 'ConstantBool', 'value': {'data': True}},
            {'id_type': 'FunctionConstantIndex', 'id': {'data': po.abi.SB_FITS_FC}, 'value_type': 'ConstantUInt', 'value': {'data': 0xFFFFFFFF}},
        ]
        self.assertEqual(specs['pull_bp.main0.host'], want_sb)
        self.assertEqual(specs['ks_b.main0.host'], want_sb)
        self.assertEqual(specs['fs_b.main0.host'], want_sb[:1])

    def test_a_specialized_function_after_the_first_has_a_library_of_its_own(self):   # metal-tt fails on it ("cannot find private metadata at offset '8'"): needs_cut
        both = [('main0', ('dm_border_off',)), ('main0_z', ('dm_border_off',))]
        self.shader('pull', {'entry_z': 'main0_z', 'pull': {'entry': 'main0'}, 'vertex_inputs': [{'location': 0}]}, {'_b': both, '_bp': both})
        self.shader('fb', {}, {'_b': [('main0', ('dm_border_off',)), ('main0_u', ('dm_border_off',))]})
        self.shader('plainz', {'entry_z': 'main0_z', 'pull': {'entry': 'main0'}, 'vertex_inputs': [{'location': 0}]}, {'_b': both, '_bp': [('main0', False), ('main0_z', False)]})
        bases = [('pull_bp', 'main0_z', 'fb_b', 'main0'), ('pull_bp', 'main0', 'fb_b', 'main0'), ('plainz_bp', 'main0_z', 'fb_b', 'main0')]
        j = po.script(self.d, bases)
        d = self.d.resolve()
        self.assertEqual({l['label']: l['path'] for l in j['libraries']}, {'pull_bp@main0_z': str(d / 'pull_bp@main0_z.metallib'), 'fb_b': str(d / 'fb_b.metallib'),
                                                                          'pull_bp': str(d / 'pull_bp.metallib'), 'plainz_bp': str(d / 'plainz_bp.metallib')})
        fns = {f['label']: f['library'] for f in j['function_descriptors']['library_function_descriptors']}
        self.assertEqual(fns, {'pull_bp.main0_z': 'lib:pull_bp@main0_z', 'fb_b.main0': 'lib:fb_b', 'pull_bp.main0': 'lib:pull_bp', 'plainz_bp.main0_z': 'lib:plainz_bp'})   # the first function, and one unspecialized, stay
        self.assertEqual([s['label'] for s in j['function_descriptors']['specialized_function_descriptors']], ['pull_bp.main0_z.host', 'fb_b.main0.host', 'pull_bp.main0.host'])
        self.assertEqual(po.cut_entries(self.d, bases), {('pull_bp', 'main0_z')})
        self.assertFalse(po.needs_cut({}, 'main0')); self.assertFalse(po.needs_cut({'main0': ('dm_border_off',)}, 'main0'))

    @unittest.skipUnless(shutil.which('xcrun'), 'needs Xcode and Metal')
    def test_the_cut_library_holds_the_function_alone(self):   # real_libraries writes it, for a library in a folder as for one in an image
        src = '#include <metal_stdlib>\nusing namespace metal;\nconstant bool dm_border_off [[function_constant(216)]];\nstruct V { float4 p [[position]]; };\n' + ''.join(
            'vertex V %s(uint id [[vertex_id]]) { V o; o.p = float4(float(id), 0, is_function_constant_defined(dm_border_off) && dm_border_off ? %d.5 : 1, 1); return o; }\n' % (e, n)
            for n, e in enumerate(('main0', 'main0_z')))
        (self.d / 'v.metal').write_text(src)
        r = subprocess.run(['xcrun', '-sdk', 'macosx', 'metal', '-c', str(self.d / 'v.metal'), '-o', str(self.d / 'v.air')], capture_output=True, text=True)
        if r.returncode: self.skipTest('no Metal compiler: ' + r.stderr[-200:])
        subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(self.d / 'v.air'), '-o', str(self.d / 'v_bp.metallib')], check=True, capture_output=True)
        self.assertEqual(po.constants(self.d / 'v_bp.metallib'), {'main0': ('dm_border_off',), 'main0_z': ('dm_border_off',)})
        work = self.d.parent / 'work'
        real = po.real_libraries(self.d, [('v_bp', 'main0_z', 'v_bp', 'main0')], work)
        self.assertEqual(real, work / 'libraries')
        self.assertEqual(po.constants(real / 'v_bp@main0_z.metallib'), {'main0_z': ('dm_border_off',)})
        self.assertEqual((real / 'v_bp.metallib').read_bytes(), (self.d / 'v_bp.metallib').read_bytes())
        self.assertTrue((real / 'v_bp.metallib').is_symlink(), 'a library of a folder is linked, not copied')
        po.clear_real_libraries(work)
        self.assertEqual(po.real_libraries(self.d, [('v_bp', 'main0', 'v_bp', 'main0')], work), self.d, 'nothing to cut: the folder as it is')

    def test_script(self):
        j = po.script(self.d, [('v_bp', 'main0', 'f_b', 'main0'), ('w_bp', 'main0_z', 'f_b', 'main0')])
        self.assertEqual([l['label'] for l in j['libraries']], ['v_bp', 'f_b', 'w_bp'])
        self.assertEqual(j['libraries'][0]['path'], str(self.d.resolve() / 'v_bp.metallib'))
        fns = j['function_descriptors']['library_function_descriptors']
        self.assertEqual([(f['label'], f['library'], f['name']) for f in fns],
                         [('v_bp.main0', 'lib:v_bp', 'main0'), ('f_b.main0', 'lib:f_b', 'main0'), ('w_bp.main0_z', 'lib:w_bp', 'main0_z')])
        p = j['pipeline_descriptors']['render_pipeline_descriptors']
        self.assertEqual([(x['vertex_function_descriptor'], x['fragment_function_descriptor']) for x in p],
                         [('fnd:v_bp.main0', 'fnd:f_b.main0'), ('fnd:w_bp.main0_z', 'fnd:f_b.main0')])
        self.assertEqual(set(p[0]), {'vertex_function_descriptor', 'fragment_function_descriptor', 'color_attachments'})   # no vertex descriptor, one sample: the defaults
        self.assertEqual(len(p[0]['color_attachments']), 8)
        self.assertTrue(all(v == 'Unspecialized' for a in p[0]['color_attachments'] for v in a.values()))
        self.assertEqual(len(p[0]['color_attachments'][0]), 9)


class Compute(unittest.TestCase):
    """The compute pipelines: every compute shader of the shader map after the prewarm list's C rows, each from its function alone"""
    d: Path   # Plan.setUp's folder
    setUp, shader = Plan.setUp, Plan.shader
    def test_shaders_from_the_list_then_the_map(self):
        m, l = self.d / 'shader_map.tsv', self.d / 'pso_manifest.tsv'
        m.write_text('package\tindex\tstage\tdm_ctl_sha16\tsource\ncs\t0\tcompute\tc2\tx\nvs\t0\tvertex\tv\tx\ncs\t1\tcompute\tc1\tx\ncs\t2\tcompute\tc3\tx\n')
        l.write_text('# header\nS\tv_b\t0\nC\tc1_b\nR\t00ff\nC\told_b\nC\tc1_b\n')
        self.assertEqual(po.read_computes([m], [l]), ['c1_b', 'old_b', 'c2_b', 'c3_b'])   # recorded order first, each once; the map's own order after
        self.assertEqual(po.read_computes([m], [self.d / 'none.tsv']), ['c2_b', 'c1_b', 'c3_b'])   # a provisional profile: no list, the map's alone
        self.assertEqual(po.read_computes([], []), [])

    def test_pipelines_and_left_out(self):
        self.shader('c1', {'stage': 'cs'}, {'_b': [('main0', False)]})
        self.shader('c2', {'stage': 'cs'}, {'_b': [('main0', False)]})
        self.shader('c3', {'stage': 'cs'}, {'_b': [('main0', True)]})   # function constants: the host specializes it, MTLDevice
        self.shader('c4', {'stage': 'cs', 'entry': 'k'}, {'_b': [('main0', False)]})
        self.shader('c5', {'stage': 'cs', 'chain': 'fedcba987654'}, {'_b': [('main0', False)]})
        self.shader('c6', {'stage': 'cs'}, {})
        self.shader('v', {'stage': 'vs'}, {'_b': [('main0', False)]})
        keys = ['c1_b', 'c2_b', 'c3_b', 'c4_b', 'c5_b', 'c6_b', 'v_b', 'gone_b', 'c1_b']
        pipes, left = po.plan_compute(self.d, CHAIN, keys)
        self.assertEqual(pipes, [('c1_b', 'main0'), ('c2_b', 'main0')])   # each once
        self.assertEqual(left, {'reflection': 3, 'library': 1, 'entry': 1, 'constants': 1})

    def test_border_constant_kernel_is_specialized(self):   # host constants (border, KK3): specialized as cps_new looks up the common dispatch's pipeline (cps_new_b)
        self.shader('kb', {'stage': 'cs'}, {'_b': [('main0', ('dm_border_off',))]})
        self.shader('km', {'stage': 'cs'}, {'_b': [('main0', ('dm_mwa3_fc',))]})
        self.shader('kbm', {'stage': 'cs'}, {'_b': [('main0', ('dm_border_off', 'dm_mwa3_fc'))]})
        self.shader('kbs', {'stage': 'cs'}, {'_b': [('main0', ('dm_border_off', 'spvLinearTextureAlignmentOverride'))]})
        pipes, left = po.plan_compute(self.d, CHAIN, ['kb_b', 'km_b', 'kbm_b', 'kbs_b'])
        self.assertEqual(pipes, [('kb_b', 'main0'), ('km_b', 'main0'), ('kbm_b', 'main0')]); self.assertEqual(left['constants'], 1)
        j27 = po.script(self.d, [], pipes, po.host_constants('macos', '27.0'))
        self.assertEqual(j27['pipeline_descriptors']['compute_pipeline_descriptors'],
                         [{'compute_function_descriptor': 'fnd:kb_b.main0.host'}, {'compute_function_descriptor': 'fnd:km_b.main0.host'}, {'compute_function_descriptor': 'fnd:kbm_b.main0.host'}])
        specs27 = {s['label']: s['constant_values'] for s in j27['function_descriptors']['specialized_function_descriptors']}
        self.assertEqual(specs27['kb_b.main0.host'], [{'id_type': 'FunctionConstantIndex', 'id': {'data': 216}, 'value_type': 'ConstantBool', 'value': {'data': True}}])
        self.assertEqual(specs27['km_b.main0.host'], [{'id_type': 'FunctionConstantIndex', 'id': {'data': 220}, 'value_type': 'ConstantBool', 'value': {'data': False}}])
        self.assertEqual(specs27['kbm_b.main0.host'], [{'id_type': 'FunctionConstantIndex', 'id': {'data': 216}, 'value_type': 'ConstantBool', 'value': {'data': True}},
                                                       {'id_type': 'FunctionConstantIndex', 'id': {'data': 220}, 'value_type': 'ConstantBool', 'value': {'data': False}}])
        j26 = po.script(self.d, [], [('km_b', 'main0')], po.host_constants('macos', '26.0'))
        self.assertEqual(j26['function_descriptors']['specialized_function_descriptors'][0]['constant_values'],
                         [{'id_type': 'FunctionConstantIndex', 'id': {'data': 220}, 'value_type': 'ConstantBool', 'value': {'data': False}}])

    def test_pipelines_from_a_library_image(self):   # one-file libraries (b-<chain>.img, shader_lib.py), as dmsh_build.py writes them: read in place, as plan reads the bases
        self.shader('c1', {'stage': 'cs'}, {'_b': [('main0', False)]})
        self.shader('c3', {'stage': 'cs'}, {'_b': [('main0', True)]})
        self.assertTrue(po.shader_lib.pack(str(self.d), say=lambda m: None)); self.assertFalse(self.d.exists())
        pipes, left = po.plan_compute(po.shader_lib.view(str(self.d)), CHAIN, ['c1_b', 'c3_b'])
        self.assertEqual(pipes, [('c1_b', 'main0')])
        self.assertEqual(left, {'reflection': 0, 'library': 0, 'entry': 0, 'constants': 1})

    def test_script(self):
        j = po.script(self.d, [('v_bp', 'main0', 'f_b', 'main0')], [('c_b', 'main0'), ('d_b', 'main0')])
        self.assertEqual([l['label'] for l in j['libraries']], ['v_bp', 'f_b', 'c_b', 'd_b'])
        self.assertEqual(j['pipeline_descriptors']['compute_pipeline_descriptors'],   # the function alone: what the host's lookup names (cps_bundle)
                         [{'compute_function_descriptor': 'fnd:c_b.main0'}, {'compute_function_descriptor': 'fnd:d_b.main0'}])
        self.assertNotIn('compute_pipeline_descriptors', po.script(self.d, [('v_bp', 'main0', 'f_b', 'main0')])['pipeline_descriptors'])   # bases alone: the script as before

    def test_pool_mark_off_manifest_compute_dual_variant(self):
        # Manifest C shaders declaring dm_pool_mark_off emit both marks-on (probe/startup) and marks-off (steady-frame) variants;
        # map-only shaders and shaders without dm_pool_mark_off keep a single variant so undispatched kernels are not doubled (#4162).
        self.shader('cm', {'stage': 'cs'}, {'_b': [('main0', ('dm_border_off', 'dm_pool_mark_off', 'dm_sparse_off'))]})
        self.shader('cu', {'stage': 'cs'}, {'_b': [('main0', ('dm_pool_mark_off',))]})
        self.shader('cp', {'stage': 'cs'}, {'_b': [('main0', ('dm_border_off',))]})
        m, l = self.d / 'shader_map.tsv', self.d / 'pso_manifest.tsv'
        m.write_text('package\tindex\tstage\tdm_ctl_sha16\tsource\ncs\t0\tcompute\tcm\tx\ncs\t1\tcompute\tcu\tx\ncs\t2\tcompute\tcp\tx\n')
        l.write_text('C\tcm_b\nC\tcp_b\n')
        self.assertEqual(po.read_manifest_computes([l]), {'cm_b', 'cp_b'})
        shaders = po.read_computes([m], [l])
        pipes, left = po.plan_compute(self.d, CHAIN, shaders, pool_mark_off_shaders=po.read_manifest_computes([l]))
        self.assertEqual(pipes, [('cm_b', 'main0'), ('cm_b', 'main0', 'pool_mark_off'), ('cp_b', 'main0'), ('cu_b', 'main0')])
        self.assertEqual(left, {'reflection': 0, 'library': 0, 'entry': 0, 'constants': 0})
        j = po.script(self.d, [], pipes, po.host_constants('macos', '27.0'))
        self.assertEqual(j['pipeline_descriptors']['compute_pipeline_descriptors'], [
            {'compute_function_descriptor': 'fnd:cm_b.main0.host'},
            {'compute_function_descriptor': 'fnd:cm_b.main0.host.pm'},
            {'compute_function_descriptor': 'fnd:cp_b.main0.host'},
            {'compute_function_descriptor': 'fnd:cu_b.main0.host'},
        ])
        specs = {s['label']: s['constant_values'] for s in j['function_descriptors']['specialized_function_descriptors']}
        self.assertEqual(specs['cm_b.main0.host'], [
            {'id_type': 'FunctionConstantIndex', 'id': {'data': 216}, 'value_type': 'ConstantBool', 'value': {'data': True}},
            {'id_type': 'FunctionConstantIndex', 'id': {'data': 218}, 'value_type': 'ConstantBool', 'value': {'data': False}},
            {'id_type': 'FunctionConstantIndex', 'id': {'data': 219}, 'value_type': 'ConstantBool', 'value': {'data': True}},
        ])
        self.assertEqual(specs['cm_b.main0.host.pm'], [
            {'id_type': 'FunctionConstantIndex', 'id': {'data': 216}, 'value_type': 'ConstantBool', 'value': {'data': True}},
            {'id_type': 'FunctionConstantIndex', 'id': {'data': 218}, 'value_type': 'ConstantBool', 'value': {'data': True}},
            {'id_type': 'FunctionConstantIndex', 'id': {'data': 219}, 'value_type': 'ConstantBool', 'value': {'data': True}},
        ])
        # Distinct DMPSOIX3 keys, plus sparse_off_false fallback and failed/sparse file round-trips for 3-tuple compute items.
        keys = po.bundle_keys3(self.d, [], pipes, po.host_constants('macos', '27.0'))
        self.assertEqual(len(set(keys)), 4)
        sp_fb = {('c', ('cm_b', 'main0', 'pool_mark_off'))}
        j_fb = po.script(self.d, [], pipes, po.host_constants('macos', '27.0'), sparse_off_false=sp_fb)
        self.assertEqual(j_fb['pipeline_descriptors']['compute_pipeline_descriptors'][1], {'compute_function_descriptor': 'fnd:cm_b.main0.host.pm.sp'})
        keys_fb = po.bundle_keys3(self.d, [], pipes, po.host_constants('macos', '27.0'), sparse_off_false=sp_fb)
        self.assertNotEqual(keys_fb[1], keys[1])
        self.assertEqual(keys_fb[0], keys[0])
        po.write_failed(self.d, 'applegpu_g18p', [], [('cm_b', 'main0', 'pool_mark_off')])
        self.assertEqual(po.read_failed(self.d, 'applegpu_g18p'), ([], [('cm_b', 'main0', 'pool_mark_off')]))
        po.write_sparse_fallback(self.d, 'applegpu_g18p', sp_fb)
        self.assertEqual(po.read_sparse_fallback(self.d, 'applegpu_g18p'), sp_fb)

    def test_groups(self):
        b, c = [('v', f'e{i}', 'f', 'main0') for i in range(3)], [(f'c{i}_b', 'main0') for i in range(3)]
        self.assertEqual([(n, len(x), len(y)) for n, x, y in po.groups_of(b, c, 2, 2)], [('00001', 2, 0), ('00002', 1, 0), ('c00001', 0, 2), ('c00002', 0, 1)])
        self.assertEqual([(n, len(x), len(y)) for n, x, y in po.groups_of(b, [], 0, 0)], [('00001', 3, 0)])
        self.assertEqual([(n, len(x), len(y)) for n, x, y in po.groups_of([], c, 5, 0)], [('c00001', 0, 3)])


class BuildCase(unittest.TestCase):
    """A profile, its libraries and a fake metal-tt for main (Build, Prewarm)"""
    def setUp(self):
        self.t = Path(tempfile.mkdtemp()).resolve(); self.addCleanup(shutil.rmtree, self.t)
        self.lib = self.t / f'b-{CHAIN}'; self.lib.mkdir()
        for k, j, funcs in (('v', {'pull': {}, 'entry_z': 'main0_z'}, [('main0', False), ('main0_z', False)]), ('f', {}, [('main0', False)]), ('c', {}, [('main0', True)])):
            (self.lib / f'{k}_b.json').write_text(json.dumps(dict({'chain': CHAIN, 'entry': 'main0'}, **j)))
            (self.lib / f'{k}_b.metallib').write_bytes(metallib(funcs))
        (self.lib / 'v_bp.metallib').write_bytes(metallib([('main0', False), ('main0_z', False)]))
        (self.lib / 'inputs.tsv').write_text('game\tX\ninputs\tY\n')
        self.prof = self.t / 'games/0100000000001000'; self.prof.mkdir(parents=True)
        (self.prof / 'game.tsv').write_text('title_id\t0100000000001000\nname\tTest\ndepth_mode\tzero\n')
        (self.prof / 'shader_pairs.tsv').write_text('# pairs\nv\tf\nv\tc\n')
        self.out, self.work, self.calls = self.t / 'out', self.t / 'work', []
        self.compiler = 'AIR-TT 1.0'

    def fake_run(self, cmd, **kw):
        cmd = [str(c) for c in cmd]
        if '-version' in cmd: return subprocess.CompletedProcess(cmd, 0, self.compiler + '\n', '')
        if '--show-sdk-version' in cmd: return subprocess.CompletedProcess(cmd, 0, '27.1\n', '')
        self.calls.append(cmd); Path(cmd[cmd.index('-o') + 1]).write_bytes(b'archive ' + cmd[cmd.index('-arch') + 1].encode())
        return subprocess.CompletedProcess(cmd, 0)

    def main(self, *extra):
        args = ['--game', '0100000000001000', '--msl', str(self.lib), '--out', str(self.out), '--work', str(self.work), *(() if '--base-jobs' in extra else ('--base-jobs', '1')), *extra]
        with mock.patch.object(po.subprocess, 'run', self.fake_run), mock.patch.dict(os.environ, DM_GAMES_DIR=str(self.prof.parent)), contextlib.redirect_stdout(io.StringIO()):
            return po.main(args)


class LocalScratch(BuildCase):
    """Per-step local scratch (Scratch, publish) when --work or --msl is on vol_space.SLOW_SCRATCH_FS: persistent caches stay in --work so warm builds create no scratch and
    completed batches are immediately durable, while metal-tt and metal-pack run locally under WORK (else system temp) and clean up after each step."""
    def setUp(self):
        super().setUp()
        self.local = self.t / 'local'; self.local.mkdir()
        self.envs = []

    def fake_run(self, cmd, **kw):
        cmd = [str(c) for c in cmd]
        if '-version' in cmd: return subprocess.CompletedProcess(cmd, 0, self.compiler + '\n', '')
        if '--show-sdk-version' in cmd: return subprocess.CompletedProcess(cmd, 0, '27.1\n', '')
        self.calls.append(cmd); self.envs.append(kw.get('env') or {})
        out = Path(cmd[cmd.index('-o') + 1])
        if 'metal-pack' in cmd:
            inputs = cmd[cmd.index('1') + 1:cmd.index('-o')]
            out.write_bytes(b'+'.join(Path(p).read_bytes() for p in inputs))
        else:
            out.write_bytes(b'archive ' + cmd[cmd.index('-arch') + 1].encode())
        return subprocess.CompletedProcess(cmd, 0)

    def fs(self, path):
        p = str(Path(path))
        return 'smbfs' if p.startswith((str(self.work), str(self.lib))) else 'apfs'

    def on_share(self, *extra, stdout=None):
        buf = io.StringIO() if stdout is None else stdout
        args = ['--game', '0100000000001000', '--msl', str(self.lib), '--out', str(self.out), '--work', str(self.work), *(() if '--base-jobs' in extra else ('--base-jobs', '1')), *extra]
        with mock.patch.object(po.vol_space, 'fs_type', self.fs), mock.patch.dict(os.environ, WORK=str(self.local), DM_GAMES_DIR=str(self.prof.parent)), \
                mock.patch.object(po.subprocess, 'run', self.fake_run), contextlib.redirect_stdout(buf):
            return po.main(args)

    def test_single_and_warm_reuse_create_no_scratch_on_cache_hit(self):
        self.assertEqual(self.on_share('--gpu', 'g18p'), 0)
        self.assertEqual(len(self.calls), 1)
        out_arg = self.calls[0][self.calls[0].index('-o') + 1]
        self.assertTrue(out_arg.startswith(str(self.local)))
        self.assertTrue(self.envs[0]['TMPDIR'].startswith(str(self.local)))
        self.assertEqual((self.out / 'applegpu_g18p.mtl4a').read_bytes(), b'archive applegpu_g18p')
        self.assertTrue((self.work / 'key.applegpu_g18p').is_file())
        self.assertEqual(list(self.local.iterdir()), [])   # scratch cleaned up
        with mock.patch.object(po.tempfile, 'mkdtemp', side_effect=AssertionError('warm reuse must not allocate scratch')):
            self.assertEqual(self.on_share('--gpu', 'g18p'), 0)
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(po.shader_lib.pack(str(self.lib), say=lambda m: None))
        self.assertEqual(self.on_share('--gpu', 'g18p'), 0); self.assertTrue((self.work / 'run.key').is_file())
        with mock.patch.object(po.tempfile, 'mkdtemp', side_effect=AssertionError('run.key hit must not allocate scratch')):
            self.assertEqual(self.on_share('--gpu', 'g18p'), 0)
        self.assertEqual(len(self.calls), 1)

    def test_batched_compile_and_merge_run_locally_and_persist_batches_incrementally(self):
        (self.lib / 'f2_b.json').write_text(json.dumps({'chain': CHAIN, 'entry': 'main0'}))
        (self.lib / 'f2_b.metallib').write_bytes(metallib([('main0', False)]))
        (self.prof / 'shader_pairs.tsv').write_text('# pairs\nv\tf\nv\tf2\n')
        real_fake = self.fake_run
        def fail_second_batch(cmd, **kw):
            r = real_fake(cmd, **kw)
            if 'metal-tt' in cmd and len(self.calls) == 2:
                return subprocess.CompletedProcess(cmd, 1)
            return r
        with mock.patch.object(self, 'fake_run', fail_second_batch):
            with self.assertRaises(SystemExit): self.on_share('--gpu', 'g18p', '--batch-size', '1')
        # Batch 1 was published straight to persistent --work before batch 2 failed, and local scratch is cleaned up.
        self.assertTrue((self.work / 'batches.applegpu_g18p/00001/applegpu_g18p.mtl4a').is_file())
        self.assertTrue((self.work / 'batches.applegpu_g18p/00001/key.applegpu_g18p').is_file())
        self.assertEqual(list(self.local.iterdir()), [])
        self.calls.clear(); self.envs.clear()
        self.assertEqual(self.on_share('--gpu', 'g18p', '--batch-size', '1'), 0)
        # Only batch 2 compiled, then metal-pack merged both pieces locally.
        tt = [c for c in self.calls if 'metal-tt' in c]
        mp = [c for c in self.calls if 'metal-pack' in c]
        self.assertEqual(len(tt), 1); self.assertEqual(len(mp), 1)
        self.assertTrue(tt[0][tt[0].index('-o') + 1].startswith(str(self.local)))
        self.assertTrue(mp[0][mp[0].index('-o') + 1].startswith(str(self.local)))
        for inp in mp[0][mp[0].index('1') + 1:mp[0].index('-o')]:
            self.assertTrue(inp.startswith(str(self.local)))
        for env in self.envs:
            self.assertTrue(env['TMPDIR'].startswith(str(self.local)))
        self.assertEqual((self.out / 'applegpu_g18p.mtl4a').read_bytes(), b'archive applegpu_g18p+archive applegpu_g18p')
        self.assertEqual(list(self.local.iterdir()), [])

    def test_prewarm_batch_runs_locally_and_reuses_without_scratch(self):
        vlib = (self.lib / 'v_bp.metallib').read_bytes()
        flib = (self.lib / 'f_b.metallib').read_bytes()
        vh, fh = hashlib.sha256(vlib).hexdigest().upper(), hashlib.sha256(flib).hexdigest().upper()
        exp = self.work / 'prewarm/export'; exp.mkdir(parents=True)
        (exp / 'prewarm_export.json').write_text(json.dumps({
            'libraries': [{'label': vh, 'path': 'v_bp.metallib'}, {'label': fh, 'path': 'f_b.metallib'}],
            'function_descriptors': {'library_function_descriptors': [
                {'label': 'v', 'library': f'lib:{vh}', 'name': 'main0_z'},
                {'label': 'f', 'library': f'lib:{fh}', 'name': 'main0'},
            ]},
            'pipelines': [{'kind': 'render_pipeline_descriptors', 'key': '1', 'desc': {'vertex_function_descriptor': 'fnd:v', 'fragment_function_descriptor': 'fnd:f'}}],
        }))
        self.out.mkdir(parents=True, exist_ok=True)
        with mock.patch.object(po.vol_space, 'fs_type', self.fs), mock.patch.dict(os.environ, WORK=str(self.local)), \
                mock.patch.object(po.subprocess, 'run', self.fake_run), contextlib.redirect_stdout(io.StringIO()):
            with po.Scratch(self.work) as scratch:
                po.prewarm_compile(exp, self.out, ['applegpu_g18p'], 'ios', '27.0', self.compiler, self.work, self.lib, 1000, scratch=scratch)
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(self.calls[0][self.calls[0].index('-o') + 1].startswith(str(self.local)))
        self.assertEqual(list(self.local.iterdir()), [])
        self.assertTrue((self.out / 'applegpu_g18p-prewarm-00.mtl4a').is_file())
        with mock.patch.object(po.vol_space, 'fs_type', self.fs), mock.patch.dict(os.environ, WORK=str(self.local)), \
                mock.patch.object(po.subprocess, 'run', self.fake_run), contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(po.tempfile, 'mkdtemp', side_effect=AssertionError('reused prewarm must not allocate scratch')):
            with po.Scratch(self.work) as scratch:
                po.prewarm_compile(exp, self.out, ['applegpu_g18p'], 'ios', '27.0', self.compiler, self.work, self.lib, 1000, scratch=scratch)
        self.assertEqual(len(self.calls), 1)

    def test_a_local_work_folder_stays_as_it_is(self):
        with mock.patch.object(po.vol_space, 'fs_type', return_value='apfs'):
            self.assertEqual(self.main('--gpu', 'g18p'), 0)
        self.assertTrue(self.calls[0][self.calls[0].index('-o') + 1].startswith(str(self.work)))
        self.assertEqual(list(self.local.iterdir()), [])

    def test_loose_msl_folder_on_slow_fs_copies_libraries(self):
        w = self.t / 'apfs-work'; w.mkdir()
        fs = lambda p: 'smbfs' if str(Path(p)).startswith(str(self.lib)) else 'apfs'
        with mock.patch.object(po.vol_space, 'fs_type', fs):
            real = po.real_libraries(str(self.lib), [('v_bp', 'main0', 'f_b', 'main0')], w)
        self.assertEqual(real, w / 'libraries')
        self.assertTrue((real / 'v_bp.metallib').is_file() and not (real / 'v_bp.metallib').is_symlink())
        self.assertTrue((real / 'f_b.metallib').is_file() and not (real / 'f_b.metallib').is_symlink())

    def test_publish_across_volumes_and_cleanup_on_error(self):   # cross-volume publish uses copyfile (never copy2/chflags) and cleans .partial on error
        src, dst = self.t / 'a.mtl4a', self.t / 'b.mtl4a'; src.write_bytes(b'archive')
        real = os.replace
        def replace(s, d):
            if Path(s) == src: raise OSError(errno.EXDEV, 'Cross-device link')
            return real(s, d)
        with mock.patch.object(po.os, 'replace', replace), mock.patch.object(po.shutil, 'copy2', side_effect=AssertionError('publish must not use copy2')):
            po.publish(src, dst)
        self.assertEqual(dst.read_bytes(), b'archive'); self.assertFalse(src.exists()); self.assertFalse((self.t / 'b.mtl4a.partial').exists())
        src.write_bytes(b'new')
        with mock.patch.object(po.os, 'replace', replace), mock.patch.object(po.shutil, 'copyfile', side_effect=OSError('disk full')):
            with self.assertRaises(OSError): po.publish(src, dst)
        self.assertEqual(dst.read_bytes(), b'archive'); self.assertTrue(src.exists()); self.assertFalse((self.t / 'b.mtl4a.partial').exists())

    def test_low_space_fallback_warns_once_and_runs_on_work(self):
        out = io.StringIO()
        free = lambda p: 100 << 30 if str(Path(p)).startswith(str(self.work)) else 0
        with mock.patch.object(po.vol_space, 'free_bytes', free):
            self.assertEqual(self.on_share('--gpu', 'g18p', stdout=out), 0)
        self.assertIn('[RED] pso_offline:', out.getvalue())
        self.assertTrue(self.calls[0][self.calls[0].index('-o') + 1].startswith(str(self.work)))


class Build(BuildCase):
    """main: one archive per architecture, made again only when its key changes; the stamp, rest_pairs.tsv and archive.tsv beside them"""
    def test_large_script_memory_and_compatible_archive_key(self):
        # Share the two synthetic library files but give every base a distinct entry pair.
        bases = [('v_bp', f'vertex{i}', 'f_b', 'main0') for i in range(512)]
        at_compile = []
        compiler = self.fake_run
        def measure(cmd, **kwargs):
            if '-o' in cmd:
                at_compile.append(tracemalloc.get_traced_memory()[0])
            return compiler(cmd, **kwargs)
        with mock.patch.object(po, 'plan', return_value=(bases, [], {})), mock.patch.object(self, 'fake_run', measure):
            tracemalloc.start()
            try:
                self.main('--os-min', '27.0')
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
        path = self.work / 'bases.mtl4-json'
        self.assertFalse((self.work / 'bases.mtl4-json.partial').exists())
        self.assertLess(peak, 3 * path.stat().st_size, 'serializing descriptors must not retain multiple full JSON buffers')
        self.assertEqual(len(at_compile), 1)
        self.assertLess(at_compile[0], path.stat().st_size, 'the compiler only needs the script on disk')
        config = json.loads(path.read_bytes())
        self.assertEqual(len(config['pipeline_descriptors']['render_pipeline_descriptors']), len(bases))
        # Keys from earlier builds must continue to hit. Only library locations are normalized.
        for lib in config['libraries']:
            lib['path'] = lib['label'] + '.metallib'
        inputs = dict(format=1, configuration=config, libraries=po.library_digest(self.lib, bases),
                      arch='applegpu_g18p', platform='ios', os_min='27.0', toolchain=self.compiler)
        expected = hashlib.sha256(json.dumps(inputs, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        self.assertEqual((self.work / 'key.applegpu_g18p').read_text().strip(), expected)

    def test_build_reuse_and_stamp(self):
        self.assertEqual(self.main('--gpu', 'g18p'), 0)
        self.assertEqual(len(self.calls), 1)
        c = self.calls[0]
        self.assertEqual(c[:8], ['xcrun', '-sdk', 'iphoneos', 'metal-tt', '-arch', 'applegpu_g18p', '-ios-version-min', '27.0'])
        self.assertTrue(c[8].endswith('.mtl4-json'))   # the extension metal-tt takes the Metal 4 format from
        script = json.loads(Path(c[8]).read_text())
        self.assertEqual(script['pipeline_descriptors']['render_pipeline_descriptors'][0]['vertex_function_descriptor'], 'fnd:v_bp.main0_z')   # the profile's depth_mode zero
        self.assertEqual((self.out / 'applegpu_g18p.mtl4a').read_bytes(), b'archive applegpu_g18p')
        text = (self.prof / 'shader_pairs.tsv').read_bytes()
        self.assertEqual((self.out / 'prebuilt.tsv').read_text(), po.stamp(CHAIN, True, text))
        self.assertEqual((self.out / 'rest_pairs.tsv').read_text(), 'v\tc\n')
        self.assertIn('bases\t1\n', (self.out / 'archive.tsv').read_text())
        self.assertEqual(self.main('--gpu', 'g18p'), 0); self.assertEqual(len(self.calls), 1)   # unchanged: reused
        self.assertEqual(self.main('--gpu', 'g18p,applegpu_g17p'), 0)   # another architecture: only it is built
        self.assertEqual([x[5] for x in self.calls[1:]], ['applegpu_g17p'])
        self.assertEqual(self.main('--gpu', 'g17p', '--os-min', '26.0'), 0)   # another minimum: built again; g18p no longer asked for: removed
        self.assertEqual(self.calls[-1][7], '26.0')
        self.assertEqual(sorted(p.name for p in self.out.glob('*.mtl4a')), ['applegpu_g17p.mtl4a'])
        (self.prof / 'shader_pairs.tsv').write_text('v\tf\n')   # only a device-specialized pair removed: offline bases unchanged
        self.assertEqual(self.main('--gpu', 'g17p', '--os-min', '26.0'), 0)
        self.assertEqual(len(self.calls), 3)
        self.assertFalse((self.out / 'rest_pairs.tsv').exists())

    def reads(self, *args):   # a run → whether it read the library (plan), not only its name and time (run_key)
        with mock.patch.object(po, 'plan', side_effect=po.plan) as plan: self.assertEqual(self.main(*args), 0)
        return plan.called

    def test_a_library_image_and_lists_as_at_the_last_run_are_not_read_again(self):
        # Ocarina of Time: 26 s of every build that changed nothing went into reading 33,365 bases' libraries and reflections again to find the archive reused
        self.assertTrue(po.shader_lib.pack(str(self.lib), say=lambda m: None)); image = Path(po.shader_lib.image_of(str(self.lib)))
        self.assertTrue(self.reads()); self.assertEqual(len(self.calls), 1); self.assertTrue((self.work / 'run.key').is_file())
        state = lambda: {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in sorted(self.out.iterdir())}
        before = state()
        with mock.patch.object(po, 'library_digest', side_effect=AssertionError('the libraries were read')): self.assertFalse(self.reads())
        self.assertEqual(len(self.calls), 1); self.assertEqual(state(), before)
        st = image.stat(); os.utime(image, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))   # the image written again: read, and found to hold the same libraries
        self.assertTrue(self.reads()); self.assertEqual(len(self.calls), 1)
        self.assertEqual(state(), before)   # the lists and stamps it would write again hold the same text: left as they are, with their times (the Mac app's packer keys them by those)
        self.assertFalse(self.reads())
        pairs = self.prof / 'shader_pairs.tsv'; pairs.write_text(pairs.read_text() + '# a comment\n')   # a pair list
        self.assertTrue(self.reads()); self.assertFalse(self.reads()); self.assertEqual(len(self.calls), 1)
        self.assertEqual((self.out / 'prebuilt.tsv').read_text(), po.stamp(CHAIN, True, pairs.read_bytes()))
        (self.prof / 'shader_map.tsv').write_text('p\tn\tcompute\tc\n')   # the compute shaders
        self.assertTrue(self.reads()); self.assertFalse(self.reads())
        self.compiler = 'AIR-TT 2.0'   # the compiler
        self.assertTrue(self.reads()); self.assertFalse(self.reads())
        self.assertTrue(self.reads('--gpu', 'g18p,g17p')); self.assertFalse(self.reads('--gpu', 'g18p,g17p')); self.assertTrue(self.reads())   # the architectures
        made = len(self.calls)
        for name, change in (('applegpu_g18p.mtl4a', Path.unlink), ('prebuilt.tsv', lambda f: f.write_text('chain\tother\n')), ('archive.tsv', Path.unlink)):   # an output not as the run left it
            with self.subTest(output=name):
                self.assertFalse(self.reads()); change(self.out / name); self.assertTrue(self.reads())
        self.assertEqual(len(self.calls), made + 1)   # the archive that was gone is built again
        (self.work / 'key.applegpu_g18p').unlink(); self.assertTrue(self.reads()); self.assertFalse(self.reads())
        (self.work / 'run.key').write_text('not a key'); self.assertTrue(self.reads()); self.assertFalse(self.reads())

    def test_a_library_folder_is_read_each_run(self):   # its files have each their own time: no run.key
        self.assertTrue(self.reads()); self.assertTrue(self.reads()); self.assertFalse((self.work / 'run.key').exists())

    def test_a_changed_image_with_preserved_size_and_mtime_is_read_again(self):
        self.assertTrue(po.shader_lib.pack(str(self.lib), say=lambda m: None))
        image = Path(po.shader_lib.image_of(str(self.lib)))
        self.assertTrue(self.reads()); self.assertFalse(self.reads()); self.assertEqual(len(self.calls), 1)
        before = image.stat(); original = image.read_bytes()
        changed = original.replace(b'BC\xc0\xde', b'BC\xc0\xdf')   # the used synthetic metallibs, same length; all image metadata and reflections stay valid
        self.assertNotEqual(changed, original)
        image.write_bytes(changed); os.utime(image, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual((image.stat().st_size, image.stat().st_mtime_ns), (before.st_size, before.st_mtime_ns))
        self.assertTrue(self.reads()); self.assertEqual(len(self.calls), 2)
        self.assertFalse(self.reads())

    def test_macos_without_prewarm_host_clears_stale_prewarm(self):
        # Without --prewarm-host, macOS clears stale prewarm files just like iOS (no split ownership with build_ipa_from_nsp.py).
        self.main('--platform', 'macos', '--os-min', '27.0', '--gpu', 'g18p,g17p')
        for gpu in ('applegpu_g18p', 'applegpu_g17p'):
            (self.out / f'{gpu}-prewarm-00.mtl4a').write_bytes(b'bases')
            (self.out / f'{gpu}-prewarm-00.keys').write_bytes(b'index')
        (self.out / 'prewarm.tsv').write_text('stamp\n')
        self.main('--platform', 'macos', '--os-min', '27.0', '--gpu', 'g18p')
        self.assertEqual(sorted(p.name for p in self.out.glob('*.mtl4a')), ['applegpu_g18p.mtl4a'])
        self.assertFalse(list(self.out.glob('*-prewarm-*')))
        self.assertFalse((self.out / 'prewarm.tsv').exists())

    def test_chain_move_reuses_binary_and_refreshes_metadata_for_both_platforms(self):
        for platform in ('macos', 'ios'):
            with self.subTest(platform=platform):
                self.out, self.work = self.t / f'out-{platform}', self.t / f'work-{platform}'
                args = ('--platform', platform, '--os-min', '27.0')
                self.main(*args)
                archive = self.out / 'applegpu_g18p.mtl4a'
                identity = archive.stat().st_ino, archive.stat().st_mtime_ns, archive.read_bytes()
                before = len(self.calls)
                chain = 'fedcba987654' if platform == 'macos' else 'abcdef012345'
                moved = self.t / platform / f'b-{chain}'
                shutil.copytree(self.lib, moved)
                for p in moved.glob('*_b.json'):
                    j = json.loads(p.read_text()); j['chain'] = chain; p.write_text(json.dumps(j))
                (moved / 'inputs.tsv').write_text('game\tX\ninputs\tupdated-profile\n')
                self.lib = moved
                self.assertEqual(self.main(*args), 0)
                self.assertEqual(len(self.calls), before, 'chain-only move must not invoke metal-tt')
                self.assertEqual((archive.stat().st_ino, archive.stat().st_mtime_ns, archive.read_bytes()), identity)
                self.assertEqual((self.out / 'prebuilt.tsv').read_text(), po.stamp(chain, True, (self.prof / 'shader_pairs.tsv').read_bytes()))
                self.assertIn(str(moved), (self.work / 'bases.mtl4-json').read_text())

    def test_metadata_only_changes_reuse_but_refresh_runtime_lists(self):
        self.main()
        (self.lib / 'inputs.tsv').write_text('game\tX\ninputs\tnew-profile\n')
        pairs = b'# changed comment\nv\tf\nv\tf\n'
        (self.prof / 'shader_pairs.tsv').write_bytes(pairs)
        self.main()
        self.assertEqual(len(self.calls), 1)
        self.assertFalse((self.out / 'rest_pairs.tsv').exists())
        self.assertEqual((self.out / 'prebuilt.tsv').read_text(), po.stamp(CHAIN, True, pairs))

    def test_pipeline_entry_and_descriptor_changes_rebuild(self):
        self.main()
        self.main('--depth', 'gl')
        self.assertEqual(len(self.calls), 2)
        original = po.script
        def changed(lib_dir, bases, computes=(), constants_map=None):
            config = original(lib_dir, bases, computes, constants_map)
            config['pipeline_descriptors']['render_pipeline_descriptors'][0]['raster_sample_count'] = 4
            return config
        with mock.patch.object(po, 'script', changed):
            self.main('--depth', 'gl')
            self.assertEqual(len(self.calls), 3)
            self.main('--depth', 'gl')
            self.assertEqual(len(self.calls), 3)

    def test_platform_minimum_and_compiler_changes_rebuild(self):
        self.main('--platform', 'ios', '--os-min', '27.0')
        self.main('--platform', 'macos', '--os-min', '27.0')
        self.assertEqual(len(self.calls), 2)
        self.main('--platform', 'macos', '--os-min', '26.0')
        self.assertEqual(len(self.calls), 3)
        self.compiler = 'AIR-TT 2.0'
        self.main('--platform', 'macos', '--os-min', '26.0')
        self.assertEqual(len(self.calls), 4)

    def test_missing_archive_and_legacy_key_rebuild(self):
        self.main()
        (self.out / 'applegpu_g18p.mtl4a').unlink()
        self.main()
        self.assertEqual(len(self.calls), 2)
        (self.work / 'key.applegpu_g18p').write_text('legacy-cache-key\n')
        self.main()
        self.assertEqual(len(self.calls), 3)

    def test_stale_reflection_cannot_reuse_archive(self):
        self.main()
        p = self.lib / 'v_b.json'
        j = json.loads(p.read_text()); j['chain'] = 'stale'; p.write_text(json.dumps(j))
        with self.assertRaises(SystemExit): self.main()
        self.assertEqual(len(self.calls), 1)

    def test_macos_takes_this_macs_major_version(self):   # not the SDK's: Xcode 27.1's SDK is 27.0 on macOS 26.6, which cannot open a 27.0 archive (GitHub issue #673)
        def run(cmd, **kw):
            cmd = [str(c) for c in cmd]
            if cmd == ['sw_vers', '-productVersion']: return subprocess.CompletedProcess(cmd, 0, '26.6.2\n', '')
            return self.fake_run(cmd)
        with mock.patch.object(po.subprocess, 'run', run), mock.patch.dict(os.environ, DM_GAMES_DIR=str(self.prof.parent)), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(po.main(['--game', '0100000000001000', '--msl', str(self.lib), '--out', str(self.out), '--work', str(self.work), '--platform', 'macos', '--gpu', 'g16s']), 0)
        self.assertEqual(self.calls[0][:8], ['xcrun', '-sdk', 'macosx', 'metal-tt', '-arch', 'applegpu_g16s', '-macos-version-min', '26.0'])

    def test_depth_override_and_bad_key(self):
        self.main('--depth', 'gl', '--script-only')
        self.assertIn('depth\tnear=-w\n', (self.out / 'prebuilt.tsv').read_text()); self.assertEqual(self.calls, [])
        (self.prof / 'game.tsv').write_text('title_id\t0100000000001000\nname\tTest\ndepth_mode\tnear0\n')
        with self.assertRaises(SystemExit): self.main('--script-only')

    def test_profile_archives_match_observed_depth(self):
        # Issue #758 and its seven-game follow-up, then four found by reading the NSP script's check boots: these builds' NVN calls select near=0 (evidence in each game note).
        # Exercise the real profiles through the builder with synthetic pairs: an omitted key must not quietly build main0.
        profiles = ('01008CF01BAAC000', '010089C01E9CA000', '010056B015FE8000', '01007BB017812000',
                    '01003E601E324000', '010020400E1C2000', '0100429011144000', '010014C011146000',
                    '0100ACD0163D0000', '010040801A4C8000', '0100C49025D3E000', '0100A3900C3E2000',
                    '01006A800016E000',  # Super Smash Bros. Ultimate: a player's start log (its note)
                    '0400E88025B1A000',  # Star Fox: a Mac app's start log (its note)
                    '01005CA01580E000',  # Persona 5 Royal: an iPhone app's start log (its note)
                    '0100606026F12000')  # FINAL FANTASY RESONANCE: PR #1344 Mac app log (its note)
        for gid in profiles:
            with self.subTest(game=gid):
                self.main('--game', gid, '--pairs', str(self.prof / 'shader_pairs.tsv'), '--script-only')
                self.assertIn('depth\tnear=0\n', (self.out / 'prebuilt.tsv').read_text())
                script = json.loads(next(self.work.glob('*.mtl4-json')).read_text())
                self.assertEqual(script['pipeline_descriptors']['render_pipeline_descriptors'][0]['vertex_function_descriptor'], 'fnd:v_bp.main0_z')

    def test_library_digest_is_the_names_and_bytes_in_order(self):   # read on a few threads: the key every earlier build's archive has
        bases, computes = [('v_bp', 'main0_z', 'f_b', 'main0'), ('v_b', 'main0', 'c_b', 'main0')], [('c_b', 'main0')]
        h = hashlib.sha256()
        for name in ('c_b', 'f_b', 'v_b', 'v_bp'): h.update(name.encode() + b'\0'); h.update(hashlib.sha256((self.lib / f'{name}.metallib').read_bytes()).digest())
        self.assertEqual(po.library_digest(self.lib, bases, computes), h.hexdigest())
        digests = po._library_digests(self.lib, bases, computes)
        self.assertEqual(po.library_digest(self.lib, bases[:1], (), digests=digests), po.library_digest(self.lib, bases[:1], ()))

    def test_build_hashes_libraries_once_for_keys_and_batches(self):
        (self.lib / 'f2_b.json').write_text(json.dumps({'chain': CHAIN, 'entry': 'main0'}))
        (self.lib / 'f2_b.metallib').write_bytes(metallib([('main0', False)]) + b'f2')
        (self.prof / 'shader_pairs.tsv').write_text('v\tf\nv\tf2\n')
        (self.prof / 'shader_map.tsv').write_text('p\tn\tcompute\tf\n')
        bases = [('v_bp', 'main0_z', 'f_b', 'main0'), ('v_bp', 'main0_z', 'f2_b', 'main0')]
        computes = [('f_b', 'main0')]
        runner, _ = self.batched_runner()
        with mock.patch.object(self, 'fake_run', runner), mock.patch.object(po, '_library_digests', wraps=po._library_digests) as digest_calls:
            self.assertEqual(self.main('--batch-size', '1', '--gpu', 'g18p,g17p', '--os-min', '27.0'), 0)
            self.assertEqual(digest_calls.call_count, 1)
        cmap = po.host_constants('ios', '27.0')
        want_keys = po.bundle_keys3(self.lib, bases, computes, cmap)
        want_bytes = b'DMPSOIX3' + struct.pack(f'<II{len(want_keys)}Q', 1, len(want_keys), *want_keys)
        for arch in ('applegpu_g18p', 'applegpu_g17p'):
            self.assertEqual((self.out / f'{arch}.keys').read_bytes(), want_bytes)
            for name, gb, gc in (('00001', bases[:1], ()), ('00002', bases[1:], ()), ('c00001', (), computes)):
                cfg = po.script(self.lib, gb, gc, cmap)
                want_key = po.archive_key(cfg, po.library_digest(self.lib, gb, gc), arch, 'ios', '27.0', self.compiler)
                self.assertEqual((self.work / f'batches.{arch}' / name / f'key.{arch}').read_text().strip(), want_key)

    def test_library_content_invalidates_archive(self):
        self.main()
        for name in ('v_bp', 'f_b'):
            with self.subTest(library=name):
                lib = self.lib / f'{name}.metallib'
                lib.write_bytes(lib.read_bytes() + b'changed GPU program')   # same entries, reflection and profile inputs
                before = len(self.calls)
                self.main()
                self.assertEqual(len(self.calls), before + 1)
                self.main()
                self.assertEqual(len(self.calls), before + 1)   # unchanged bytes still reuse the archive

    def test_constant_only_pairs_are_left_to_device(self):
        self.main()   # remove the previous archive when no pair can be built offline anymore
        (self.prof / 'shader_pairs.tsv').write_text('v\tc\n')
        before = len(self.calls)
        self.assertEqual(self.main(), 0)
        self.assertEqual(len(self.calls), before)
        self.assertEqual(list(self.out.glob('*.mtl4a')), [])
        self.assertEqual((self.out / 'rest_pairs.tsv').read_text(), 'v\tc\n')
        self.assertEqual((self.out / 'prebuilt.tsv').read_text(), po.stamp(CHAIN, True, b'v\tc\n'))
        self.assertIn('bases\t0\n', (self.out / 'archive.tsv').read_text())

    def test_no_pairs_builds_nothing(self):   # GitHub issue #338: a header-only shader_pairs.tsv is nothing to build, not an error
        self.main()
        (self.prof / 'shader_pairs.tsv').write_text('# pairs\n')
        before = len(self.calls)
        self.assertEqual(self.main(), 0)
        self.assertEqual(len(self.calls), before)
        self.assertEqual(list(self.out.glob('*.mtl4a')), [])   # the old archive goes: mac_pso() then packs the app without one
        self.assertFalse((self.out / 'rest_pairs.tsv').exists())
        self.assertIn('bases\t0\n', (self.out / 'archive.tsv').read_text())

    def test_cover_only_pairs_skip_bases_and_keep_compute(self):
        (self.prof / 'shader_pairs.tsv').write_text('# kind: evidence\n# cover: single-stage padding pairs\nv\tf\n')
        (self.prof / 'shader_map.tsv').write_text('# map\npkg\t0\tcompute\tc\tsrc\n')
        (self.lib / 'c_b.metallib').write_bytes(metallib([('main0', False)]))
        self.assertEqual(self.main('--gpu', 'g18p'), 0)
        self.assertEqual(len(self.calls), 1)
        script = json.loads(next(self.work.glob('*.mtl4-json')).read_text())
        self.assertEqual(script['pipeline_descriptors'].get('render_pipeline_descriptors', []), [])
        self.assertEqual(len(script['pipeline_descriptors']['compute_pipeline_descriptors']), 1)
        self.assertIn('bases\t0\nrest\t0\ncompute\t1\n', (self.out / 'archive.tsv').read_text())

    def test_pairs_all_left_out_is_an_error(self):   # pairs whose libraries the host would not take: still a failure
        (self.prof / 'shader_pairs.tsv').write_text('x\ty\n')
        with self.assertRaises(SystemExit): self.main()

    def test_metal_tt_failure_leaves_no_archive(self):
        def fail(cmd, **kw):
            cmd = [str(c) for c in cmd]
            if '-version' in cmd or '--show-sdk-version' in cmd: return self.fake_run(cmd)
            return subprocess.CompletedProcess(cmd, 1)
        with mock.patch.object(po.subprocess, 'run', fail), mock.patch.dict(os.environ, DM_GAMES_DIR=str(self.prof.parent)), contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
            po.main(['--game', '0100000000001000', '--msl', str(self.lib), '--out', str(self.out), '--work', str(self.work)])
        self.assertEqual(list(self.out.glob('*.mtl4a')), [])

    def batched_runner(self, fail_compile=(), fail_merge=False):   # fail_compile: the vertex entries whose base metal-tt fails on
        original = self.fake_run
        observed = []
        def run(cmd, **kw):
            cmd = [str(c) for c in cmd]
            if 'metal-pack' in cmd:
                pieces = [Path(p) for p in cmd if p.endswith('.mtl4a')]
                observed.append(('merge', len(pieces)))
                Path(cmd[cmd.index('-o') + 1]).write_bytes(b''.join(p.read_bytes() for p in pieces))
                return subprocess.CompletedProcess(cmd, 1 if fail_merge else 0)
            if 'metal-tt' in cmd and '-o' in cmd:
                js = next(Path(p) for p in cmd if p.endswith('.mtl4-json'))
                config = json.loads(js.read_text())
                names = [f['name'] for f in config['function_descriptors']['library_function_descriptors'] if f['library'] == 'lib:v_bp']
                observed.append(('compile', names))
                if set(fail_compile) & set(names):
                    Path(cmd[cmd.index('-o') + 1]).write_bytes(b'partial')
                    return subprocess.CompletedProcess(cmd, 1)
            return original(cmd, **kw)
        return run, observed

    def test_batched_archive_reuses_pilot_and_normal_archive_key(self):
        bases = [('v_bp', f'vertex{i}', 'f_b', 'main0') for i in range(5)]
        runner, observed = self.batched_runner()
        with mock.patch.object(self, 'fake_run', runner), mock.patch.object(po, 'plan', return_value=(bases, [], {})):
            # An isolated pilot is the exact cache entry the complete build will consume.
            with mock.patch.object(po.subprocess, 'run', runner), contextlib.redirect_stdout(io.StringIO()):
                po.compile_batch(self.lib, bases[:2], self.work/'batches.applegpu_g18p/00001', 'applegpu_g18p', 'ios', '27.0', self.compiler)
            self.main('--batch-size', '2', '--os-min', '27.0')
            self.assertEqual(observed, [('compile',['vertex0','vertex1']),('compile',['vertex2','vertex3']),('compile',['vertex4']),('merge',3)])
            before = list(observed)
            self.main('--os-min', '27.0')
            self.assertEqual(observed, before, 'the normal packer must reuse the complete merged archive')
            self.assertIn('bases\t5\n', (self.out/'archive.tsv').read_text())

    def test_base_jobs_default_caps_by_cpu_and_memory(self):
        self.assertEqual(po._base_jobs_default(cpus=8, mem_bytes=8 << 30), 1)
        self.assertEqual(po._base_jobs_default(cpus=10, mem_bytes=16 << 30), 2)
        self.assertEqual(po._base_jobs_default(cpus=10, mem_bytes=24 << 30), 3)
        self.assertEqual(po._base_jobs_default(cpus=14, mem_bytes=48 << 30), 4)
        self.assertEqual(po._base_jobs_default(cpus=16, mem_bytes=64 << 30), 5)
        self.assertEqual(po._base_jobs_default(cpus=16, mem_bytes=0), 1)

    def test_groups_of_bases_compile_in_parallel_and_merge_in_order(self):
        bases = [('v_bp', f'vertex{i}', 'f_b', 'main0') for i in range(5)]
        runner, observed = self.batched_runner()
        merged, barrier = [], po.threading.Barrier(3, timeout=5)
        def recording(cmd, **kw):
            if 'metal-tt' in cmd and '-o' in cmd: barrier.wait()
            if 'metal-pack' in cmd: merged.append([Path(x).parent.name for x in cmd if x.endswith('.mtl4a') and '-o' != x and x != cmd[cmd.index('-o') + 1]])
            return runner(cmd, **kw)
        with mock.patch.object(self, 'fake_run', recording), mock.patch.object(po, 'plan', return_value=(bases, [], {})):
            self.main('--batch-size', '2', '--os-min', '27.0', '--base-jobs', '3')
        self.assertEqual(sorted(names for kind, names in observed if kind == 'compile'), [['vertex0', 'vertex1'], ['vertex2', 'vertex3'], ['vertex4']])
        self.assertEqual(merged, [['00001', '00002', '00003']])
        self.assertIn('bases\t5\n', (self.out/'archive.tsv').read_text())

    def test_parallel_base_failure_stops_unstarted_and_reports_real_error(self):
        bases = [('v_bp', f'vertex{i}', 'f_b', 'main0') for i in range(8)]
        runner, observed = self.batched_runner(fail_compile=('vertex0', 'vertex1', 'vertex2', 'vertex3'))
        barrier = po.threading.Barrier(2, timeout=5)
        def gated(cmd, **kw):
            if 'metal-tt' in cmd and '-o' in cmd:
                js = next(Path(p) for p in cmd if p.endswith('.mtl4-json'))
                names = [f['name'] for f in json.loads(js.read_text())['function_descriptors']['library_function_descriptors'] if f['library'] == 'lib:v_bp']
                if names in (['vertex0', 'vertex1'], ['vertex2', 'vertex3']): barrier.wait()
            return runner(cmd, **kw)
        out = io.StringIO()
        with mock.patch.object(po.subprocess, 'run', gated), mock.patch.object(po, 'plan', return_value=(bases, [], {})), \
                mock.patch.dict(os.environ, DM_GAMES_DIR=str(self.prof.parent)), contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as e:
            po.main(['--game', '0100000000001000', '--msl', str(self.lib), '--out', str(self.out), '--work', str(self.work), '--batch-size', '2', '--os-min', '27.0', '--base-jobs', '2', '--no-compute'])
        self.assertIn('metal-tt failed', str(e.exception))
        compiled = {n for kind, names in observed if kind == 'compile' for n in names}
        self.assertFalse(compiled & {'vertex4', 'vertex5', 'vertex6', 'vertex7'})
        self.assertNotIn('batch 3/4:', out.getvalue())
        self.assertNotIn('batch 4/4:', out.getvalue())
        self.assertFalse(list(self.out.glob('*.mtl4a')))

    def test_parallel_cancelled_earlier_batch_does_not_shadow_real_error(self):
        bases = [('v_bp', f'vertex{i}', 'f_b', 'main0') for i in range(4)]
        barrier = po.threading.Barrier(2, timeout=5)
        def fake_compile_batch(lib_dir, group, bdir, *a, **kw):
            barrier.wait()
            if bdir.name == '00001': raise po.concurrent.futures.CancelledError('00001')
            raise SystemExit('[RED] pso_offline: real batch 2 failure')
        with mock.patch.object(po, 'compile_batch', side_effect=fake_compile_batch), contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as e:
            po.compile_batches(self.lib, bases, self.work, self.work / 'p.partial', 'applegpu_g18p', 'ios', '27.0', self.compiler, 2, base_jobs=2)
        self.assertEqual(str(e.exception), '[RED] pso_offline: real batch 2 failure')

    def test_parallel_base_failures_keep_group_order_in_rest_pairs(self):
        bases = [
            ('v0_bp', 'main0', 'f0_b', 'main0'), ('v0_bp', 'main0', 'fbad0_b', 'main0'),
            ('v1_bp', 'main0', 'f1_b', 'main0'), ('v1_bp', 'main0', 'fbad1_b', 'main0'),
        ]
        for lib in ('v0_bp', 'v1_bp', 'f0_b', 'f1_b', 'fbad0_b', 'fbad1_b'):
            (self.lib / f'{lib}.metallib').write_bytes(metallib([('main0', False)]))
        original = self.fake_run
        batch2_done = po.threading.Event()
        def run(cmd, **kw):
            cmd = [str(c) for c in cmd]
            if 'metal-pack' in cmd:
                pieces = [Path(p) for p in cmd if p.endswith('.mtl4a')]
                Path(cmd[cmd.index('-o') + 1]).write_bytes(b''.join(p.read_bytes() for p in pieces))
                return subprocess.CompletedProcess(cmd, 0)
            if 'metal-tt' in cmd and '-o' in cmd:
                cfg = json.loads(next(Path(p) for p in cmd if p.endswith('.mtl4-json')).read_text())
                libs = {f['library'].removeprefix('lib:') for f in cfg['function_descriptors']['library_function_descriptors']}
                if 'v0_bp' in libs: batch2_done.wait(timeout=5)
                if libs & {'fbad0_b', 'fbad1_b'}:
                    if 'fbad1_b' in libs and 'f1_b' not in libs: batch2_done.set()
                    return subprocess.CompletedProcess(cmd, 1)
                Path(cmd[cmd.index('-o') + 1]).write_bytes(b'arc')
                return subprocess.CompletedProcess(cmd, 0)
            return original(cmd, **kw)
        with mock.patch.object(self, 'fake_run', run), mock.patch.object(po, 'plan', return_value=(bases, [], {})):
            self.main('--batch-size', '2', '--os-min', '27.0', '--base-jobs', '2', '--no-compute')
        self.assertEqual((self.out / 'rest_pairs.tsv').read_text(), 'v0\tfbad0\nv1\tfbad1\n')

    def test_batch_failure_preserves_completed_work_and_publishes_nothing(self):
        bases = [('v_bp', f'vertex{i}', 'f_b', 'main0') for i in range(5)]
        runner, observed = self.batched_runner(fail_compile=('vertex2', 'vertex3'))   # nothing of the group compiles: metal-tt's failure, not one pipeline's
        with mock.patch.object(self, 'fake_run', runner), mock.patch.object(po, 'plan', return_value=(bases, [], {})), self.assertRaises(SystemExit):
            self.main('--batch-size','2','--os-min','27.0')
        self.assertEqual(observed[:2], [('compile',['vertex0','vertex1']),('compile',['vertex2','vertex3'])])
        self.assertTrue(all(set(names) <= {'vertex2', 'vertex3'} for _, names in observed[2:]))   # the search for the pipelines it stops on
        self.assertFalse((self.out/'prebuilt.tsv').exists())
        self.assertFalse((self.work/'key.applegpu_g18p').exists())
        self.assertFalse(list(self.out.glob('*.mtl4a')))
        self.assertFalse(list(self.work.rglob('*.partial')))
        first = self.work/'batches.applegpu_g18p/00001/applegpu_g18p.mtl4a'
        self.assertTrue(first.is_file()); identity = first.stat().st_mtime_ns
        runner, observed = self.batched_runner()
        with mock.patch.object(self, 'fake_run', runner), mock.patch.object(po, 'plan', return_value=(bases, [], {})):
            self.main('--batch-size','2','--os-min','27.0')
        self.assertEqual(first.stat().st_mtime_ns, identity)
        self.assertEqual(observed, [('compile',['vertex2','vertex3']),('compile',['vertex4']),('merge',3)])

    def test_a_base_metal_tt_cannot_compile_is_left_to_the_device(self):   # PRAGMATA: one pixel shader the GPU compiler stops on cost the whole archive
        bases = [('v_bp', f'vertex{i}', 'f_b', 'main0') for i in range(5)]
        runner, observed = self.batched_runner(fail_compile=('vertex2',))
        out = io.StringIO()
        with mock.patch.object(po.subprocess, 'run', runner), mock.patch.object(po, 'plan', return_value=(bases, [('v', 'c')], {})), \
                mock.patch.dict(os.environ, DM_GAMES_DIR=str(self.prof.parent)), contextlib.redirect_stdout(out):
            po.main(['--game', '0100000000001000', '--msl', str(self.lib), '--out', str(self.out), '--work', str(self.work), '--os-min', '27.0', '--no-compute'])
        compiles = [names for kind, names in observed if kind == 'compile']
        self.assertEqual(compiles[0], [f'vertex{i}' for i in range(5)])
        self.assertEqual(compiles, [
            ['vertex0', 'vertex1', 'vertex2', 'vertex3', 'vertex4'],
            ['vertex0', 'vertex1'],
            ['vertex2'],
            ['vertex3', 'vertex4'],
        ])                                                                              # clean halves compiled once and merged (no recompile of all clean bases, no duplicate single try)
        self.assertIn(('merge', 2), observed)
        self.assertTrue((self.out / 'applegpu_g18p.mtl4a').is_file())
        self.assertEqual((self.out / 'rest_pairs.tsv').read_text(), 'v\tc\nv\tf\n')   # after the pairs with function constants
        self.assertIn('failed\t1 bases', (self.out / 'archive.tsv').read_text())
        self.assertIn('pso_offline: applegpu_g18p: metal-tt failed on 5 pipelines, isolating ...', out.getvalue())
        self.assertRegex(out.getvalue(), r'\[RED\] pso_offline: applegpu_g18p: metal-tt cannot compile the base of v \+ f \(v_bp\.vertex2, f_b\.main0\)')
        self.assertEqual(out.getvalue().count('[RED]'), 1)
        n = len(observed); out = io.StringIO()   # a second run reuses the archive and still names the pair
        (self.out / 'rest_pairs.tsv').unlink()
        with mock.patch.object(po.subprocess, 'run', runner), mock.patch.object(po, 'plan', return_value=(bases, [('v', 'c')], {})), \
                mock.patch.dict(os.environ, DM_GAMES_DIR=str(self.prof.parent)), contextlib.redirect_stdout(out):
            po.main(['--game', '0100000000001000', '--msl', str(self.lib), '--out', str(self.out), '--work', str(self.work), '--os-min', '27.0', '--no-compute'])
        self.assertEqual(len(observed), n)
        self.assertEqual((self.out / 'rest_pairs.tsv').read_text(), 'v\tc\nv\tf\n')

    def test_cross_batch_known_bad_function_pretests_and_clears_on_pass(self):
        # Batch 1 isolates bad pixel shader fbad_b (while vertex v0_bp also succeeds with fgood_b, so only fbad_b becomes known_bad).
        # Batch 2 pre-tests (v1_bp, fbad_b) alone and compiles the rest in one clean pass with zero full-batch failure or bisection.
        # Batch 3 has a pair-specific pass (v2_bp, fbad_b): pre-test passes, keeps it in the batch, and clears fbad_b from known_bad.
        bases = [
            ('v0_bp', 'main0', 'fgood_b', 'main0'),
            ('v0_bp', 'main0', 'fbad_b', 'main0'),
            ('v1_bp', 'main0', 'fgood_b', 'main0'),
            ('v1_bp', 'main0', 'fbad_b', 'main0'),
            ('v2_bp', 'main0', 'fgood_b', 'main0'),
            ('v2_bp', 'main0', 'fbad_b', 'main0'),
        ]
        for lib in ('v0_bp', 'v1_bp', 'v2_bp', 'fgood_b', 'fbad_b'):
            (self.lib / f'{lib}.metallib').write_bytes(metallib([('main0', False)]))
        original = self.fake_run
        observed = []
        def runner(cmd, **kw):
            cmd = [str(c) for c in cmd]
            if 'metal-pack' in cmd:
                pieces = [Path(p) for p in cmd if p.endswith('.mtl4a')]
                observed.append(('merge', len(pieces)))
                Path(cmd[cmd.index('-o') + 1]).write_bytes(b''.join(p.read_bytes() for p in pieces))
                return subprocess.CompletedProcess(cmd, 0)
            if 'metal-tt' in cmd and '-o' in cmd:
                cfg = json.loads(next(Path(p) for p in cmd if p.endswith('.mtl4-json')).read_text())
                fns = {f['label']: (f['library'].removeprefix('lib:'), f['name']) for f in cfg['function_descriptors']['library_function_descriptors']}
                pairs = [(fns[p['vertex_function_descriptor'].removeprefix('fnd:')][0], fns[p['fragment_function_descriptor'].removeprefix('fnd:')][0])
                         for p in cfg['pipeline_descriptors']['render_pipeline_descriptors']]
                observed.append(('compile', pairs))
                if any(f == 'fbad_b' and v != 'v2_bp' for v, f in pairs):
                    Path(cmd[cmd.index('-o') + 1]).write_bytes(b'partial')
                    return subprocess.CompletedProcess(cmd, 1)
                Path(cmd[cmd.index('-o') + 1]).write_bytes(b'arc')
                return subprocess.CompletedProcess(cmd, 0)
            return original(cmd, **kw)
        real_calls = []
        orig_real = po.real_libraries
        def count_real(*a, **kw):
            real_calls.append(a[1])
            return orig_real(*a, **kw)
        with mock.patch.object(self, 'fake_run', runner), mock.patch.object(po, 'plan', return_value=(bases, [], {})), \
                mock.patch.object(po, 'real_libraries', side_effect=count_real):
            self.main('--batch-size', '2', '--os-min', '27.0', '--no-compute')
        # Batch 1 bisected; Batch 2 pre-tested (v1, fbad) alone and compiled (v1, fgood) cleanly without crashing on the full batch;
        # Batch 3 pre-tested (v2, fbad) alone -> passed -> kept both bases in Batch 3's single compile.
        self.assertEqual(observed, [
            ('compile', [('v0_bp', 'fgood_b'), ('v0_bp', 'fbad_b')]),
            ('compile', [('v0_bp', 'fgood_b')]),
            ('compile', [('v0_bp', 'fbad_b')]),
            ('compile', [('v1_bp', 'fbad_b')]),
            ('compile', [('v1_bp', 'fgood_b')]),
            ('compile', [('v2_bp', 'fbad_b')]),
            ('compile', [('v2_bp', 'fgood_b'), ('v2_bp', 'fbad_b')]),
            ('merge', 3),
        ])
        self.assertEqual(len(real_calls), 3)   # staged once per batch, never re-staged during bisection
        self.assertEqual((self.out / 'rest_pairs.tsv').read_text(), 'v0\tfbad\nv1\tfbad\n')

        # Resumed run: remove batch 2's cache while keeping batch 1 cached; batch 1's reused failed.tsv must still seed known_bad for batch 2.
        shutil.rmtree(self.work / 'batches.applegpu_g18p/00002')
        (self.work / 'key.applegpu_g18p').unlink(missing_ok=True)
        (self.work / 'run.key').unlink(missing_ok=True)
        observed.clear()
        with mock.patch.object(self, 'fake_run', runner), mock.patch.object(po, 'plan', return_value=(bases, [], {})):
            self.main('--batch-size', '2', '--os-min', '27.0', '--no-compute')
        self.assertEqual(observed, [
            ('compile', [('v1_bp', 'fbad_b')]),
            ('compile', [('v1_bp', 'fgood_b')]),
            ('merge', 3),
        ])

    def test_isolate_non_repeating_and_max_failed_edges(self):
        # Failure that does not repeat on any single pipeline raises IsolateFailed.
        calls = []
        def pair_only_fail(sub):
            calls.append(list(sub))
            return 'boom' if len(sub) > 1 else None
        with self.assertRaisesRegex(po.IsolateFailed, 'does not repeat on one pipeline alone'):
            po.isolate(['a', 'b'], pair_only_fail)
        self.assertEqual(calls, [['a', 'b'], ['a'], ['b']])
        # Respects max_failed budget and reports the actual limit exceeded.
        with self.assertRaisesRegex(po.IsolateFailed, 'more than 1 pipelines'):
            po.isolate(['bad1', 'bad2', 'ok'], lambda sub: 'err' if any(x.startswith('bad') for x in sub) else None, max_failed=1)

    def test_isolate_intrabatch_known_bad_and_scaled_limits(self):
        # Limits stay at MAX_FAILED for small groups and scale gently for 1,000-base batches.
        self.assertEqual(po._fail_limits(16), (8, 8))
        self.assertEqual(po._fail_limits(40), (8, 10))
        self.assertEqual(po._fail_limits(200), (10, 50))
        self.assertEqual(po._fail_limits(1000), (50, 250))

        # Intra-batch known_bad: one crashing pixel shader appearing 12 times (> MAX_FAILED) in a 64-base batch is bisected once;
        # all 11 later pairs in the same batch are pre-tested alone with zero additional multi-item crashes.
        bad_idx = {5, 11, 17, 23, 29, 35, 41, 47, 53, 57, 60, 62}
        items = [(f'v{i}', 'fbad' if i in bad_idx else f'fgood{i}') for i in range(64)]
        calls, saved, merged = [], [], []
        def run(sub):
            calls.append(list(sub))
            return 'applegpu-nt crash' if any(f == 'fbad' for _, f in sub) else None
        bad = po.isolate(
            items, run,
            save_piece=lambda: (saved.append(len(saved)), len(saved) - 1)[1],
            merge_pieces=lambda ps: merged.append(list(ps)),
            item_fns=lambda it: it,
        )
        self.assertEqual([it for it, _ in bad], [items[i] for i in sorted(bad_idx)])
        self.assertEqual(len(merged), 1)
        # Only the single bisection path down to index 5 (depth <= 7) has multi-item failing runs; every other failure is a singleton pre-test.
        multi_fails = [c for c in calls if len(c) > 1 and any(f == 'fbad' for _, f in c)]
        self.assertLessEqual(len(multi_fails), 7)
        self.assertTrue(all(items[5] in c for c in multi_fails), f'unexpected multi-item failures after first fbad: {multi_fails}')

        # Cross-batch known_bad: 15 pairs (> MAX_FAILED) of an already-known-bad shader in a 100-base batch pre-test alone and compile the clean 85 in one pass.
        items100 = [(f'v{i}', 'fbad' if i < 15 else f'fgood{i}') for i in range(100)]
        calls.clear()
        kb, ec = {'fbad'}, set()
        bad = po.isolate(items100, run, item_fns=lambda it: it, known_bad=kb, ever_clean=ec)
        self.assertEqual(len(bad), 15)
        self.assertEqual(len(calls), 16)   # 15 singleton pre-tests + 1 clean compile of the remaining 85
        self.assertEqual(len(calls[-1]), 85)

        # Scaled bisection cap: 200 items allow 10 distinct bisected failures (5%) and stop at 11.
        distinct_ok = [(f'v{i}', f'f{i}') for i in range(200)]
        fail10 = {f'f{i * 19}' for i in range(10)}
        bad10 = po.isolate(distinct_ok, lambda sub: 'err' if any(f in fail10 for _, f in sub) else None, item_fns=lambda it: it)
        self.assertEqual(len(bad10), 10)
        fail11 = fail10 | {'f199'}
        with self.assertRaisesRegex(po.IsolateFailed, 'more than 10 pipelines'):
            po.isolate(distinct_ok, lambda sub: 'err' if any(f in fail11 for _, f in sub) else None, item_fns=lambda it: it)

        # Total-group cap: >25% failing still aborts even when all failures come from one known-bad shader.
        items_sys = [(f'v{i}', 'fbad' if i < 26 else f'fgood{i}') for i in range(100)]
        with self.assertRaisesRegex(po.IsolateFailed, 'more than 25 pipelines'):
            po.isolate(items_sys, run, item_fns=lambda it: it, known_bad={'fbad'}, ever_clean=set())

        # All items failing in pre-testing raises IsolateFailed (nothing compiled).
        all_bad = [(f'v{i}', 'fbad') for i in range(4)]
        with self.assertRaises(po.IsolateFailed):
            po.isolate(all_bad, run, item_fns=lambda it: it, known_bad={'fbad'}, ever_clean=set())

    def test_a_failing_base_in_one_group_keeps_the_other_groups(self):
        bases = [('v_bp', f'vertex{i}', 'f_b', 'main0') for i in range(5)]
        runner, observed = self.batched_runner(fail_compile=('vertex3',))
        with mock.patch.object(self, 'fake_run', runner), mock.patch.object(po, 'plan', return_value=(bases, [], {})):
            self.main('--batch-size', '2', '--os-min', '27.0', '--no-compute')
        self.assertEqual(observed[0], ('compile', ['vertex0', 'vertex1']))
        self.assertEqual(observed[-1], ('merge', 3))
        self.assertIn(('compile', ['vertex2']), observed)   # the second group's archive, without the base that fails
        self.assertEqual((self.out / 'rest_pairs.tsv').read_text(), 'v\tf\n')
        self.assertEqual(po.read_failed(self.work / 'batches.applegpu_g18p/00002', 'applegpu_g18p'), ([('v_bp', 'vertex3', 'f_b', 'main0')], []))

    def test_more_failing_bases_than_the_limit_stop_the_build(self):
        bases = [('v_bp', f'vertex{i}', 'f_b', 'main0') for i in range(40)]
        runner, observed = self.batched_runner(fail_compile=[f'vertex{i}' for i in range(0, 40, 2)])
        with mock.patch.object(self, 'fake_run', runner), mock.patch.object(po, 'plan', return_value=(bases, [], {})), self.assertRaises(SystemExit) as e:
            self.main('--os-min', '27.0', '--no-compute')
        self.assertIn(f'more than {po.MAX_FAILED} pipelines', str(e.exception))
        self.assertFalse(list(self.out.glob('*.mtl4a')))

    def test_merge_failure_never_publishes_partial_archive(self):
        bases = [('v_bp', f'vertex{i}', 'f_b', 'main0') for i in range(3)]
        runner, _ = self.batched_runner(fail_merge=True)
        with mock.patch.object(self, 'fake_run', runner), mock.patch.object(po, 'plan', return_value=(bases, [], {})), self.assertRaises(SystemExit):
            self.main('--batch-size','2','--os-min','27.0')
        self.assertFalse(list(self.out.glob('*.mtl4a')))
        self.assertFalse((self.out/'prebuilt.tsv').exists())
        self.assertFalse((self.work/'key.applegpu_g18p').exists())
        self.assertFalse(list(self.work.rglob('*.partial')))
        runner, observed = self.batched_runner()
        with mock.patch.object(self, 'fake_run', runner), mock.patch.object(po, 'plan', return_value=(bases, [], {})):
            self.main('--batch-size','2','--os-min','27.0')
        self.assertEqual(observed, [('merge',2)])

    @staticmethod
    def _fake_macho(pre_metallib, metallib_size, wrapped=False):   # minimal 64-bit Mach-O with __TEXT,__metallib for pre_metallib_bytes / macho_offsets_ok tests
        vmaddr = fileoff = 1024
        addr = pre_metallib + (1 << 32) if wrapped else pre_metallib
        off32 = pre_metallib & 0xFFFFFFFF
        sect = struct.pack('<16s16sQQIIIIIIII', b'__metallib', b'__TEXT', addr, metallib_size, off32, 4, 0, 0, 0, 0, 0, 0)
        seg = struct.pack('<II16sQQQQIIII', 0x19, 72 + len(sect), b'__TEXT', vmaddr, (addr - vmaddr) + metallib_size, fileoff, pre_metallib - fileoff + metallib_size, 1, 1, 1, 0) + sect
        hdr = struct.pack('<IIIIIIII', 0xFEEDFACF, 0x0100000C, 0, 12, 1, len(seg), 0, 0)
        return hdr + seg + b'\0' * max(0, pre_metallib + metallib_size - len(hdr) - len(seg))

    def test_parts_of(self):   # runs of pieces by object bytes, total bytes, and pipelines, in group order; a piece larger than a part alone
        d = self.t / 'pieces'; d.mkdir(); ps = []
        for i, n in enumerate((3, 3, 3, 9, 1)): p = d / f'{i}.mtl4a'; p.write_bytes(b'x' * n); ps.append(p)
        with mock.patch.object(po, 'PART_BYTES', 6), mock.patch.object(po, 'PART_OBJECT_BYTES', 6), mock.patch.object(po, 'PART_PIPELINES', 100):
            self.assertEqual([[p.stem for p in c] for c in po.parts_of(ps, [1] * 5)], [['0', '1'], ['2'], ['3'], ['4']])
        with mock.patch.object(po, 'PART_BYTES', 100), mock.patch.object(po, 'PART_OBJECT_BYTES', 100), mock.patch.object(po, 'PART_PIPELINES', 3):
            self.assertEqual([[p.stem for p in c] for c in po.parts_of(ps, [2, 1, 1, 1, 1])], [['0', '1'], ['2', '3', '4']])
        self.assertEqual(po.part_name('applegpu_g13s', 1), 'applegpu_g13s.mtl4a')
        self.assertEqual(po.part_name('applegpu_g13s', 1, 4), 'applegpu_g13s-part-01-of-04.mtl4a')
        self.assertEqual(po.part_name('applegpu_g13s', 2, 4), 'applegpu_g13s-part-02-of-04.mtl4a')
        # Mach-O pre-__metallib bytes bound 32-bit AIR_OBJECT / section_64 offsets independently of total size; wrapped section_64.offset and files >= 4 GiB are detected
        self.assertEqual(po.ARCHIVE_MAX_BYTES, 1 << 32)
        self.assertLess(po.PART_BYTES, po.ARCHIVE_MAX_BYTES)
        m1, m2, bad, over4g = d / 'm1.mtl4a', d / 'm2.mtl4a', d / 'bad.mtl4a', d / 'over4g.mtl4a'
        m1.write_bytes(self._fake_macho(2000, 1000))
        m2.write_bytes(self._fake_macho(2000, 1000))
        bad.write_bytes(self._fake_macho(2000, 1000, wrapped=True))
        over4g.write_bytes(self._fake_macho(2000, 1000))
        os.truncate(over4g, po.ARCHIVE_MAX_BYTES)
        self.assertEqual(po.pre_metallib_bytes(m1), 2000)
        self.assertTrue(po.macho_offsets_ok(m1))
        self.assertFalse(po.macho_offsets_ok(bad))
        self.assertFalse(po.macho_offsets_ok(over4g))
        over4g.unlink()
        with mock.patch.object(po, 'PART_BYTES', 10000), mock.patch.object(po, 'PART_OBJECT_BYTES', 3000), mock.patch.object(po, 'PART_PIPELINES', 100):
            self.assertEqual([[p.stem for p in c] for c in po.parts_of([m1, m2], [1, 1])], [['m1'], ['m2']])

    def test_groups_past_a_part_make_more_files(self):   # Metroid Prime 4 Beyond: one merge of its 131 groups opened, but Metal looked up none of its bases
        bases = [('v_bp', f'vertex{i}', 'f_b', 'main0') for i in range(5)]
        runner, observed = self.batched_runner()
        with mock.patch.object(self, 'fake_run', runner), mock.patch.object(po, 'plan', return_value=(bases, [], {})), mock.patch.object(po, 'PART_PIPELINES', 2):
            self.main('--batch-size', '2', '--os-min', '27.0', '--no-compute')
            self.assertEqual([x for x in observed if x[0] == 'merge'], [('merge', 1)] * 3)
            files = sorted(f.name for f in self.out.glob('*.mtl4a'))
            self.assertEqual(files, ['applegpu_g18p-part-01-of-03.mtl4a', 'applegpu_g18p-part-02-of-03.mtl4a', 'applegpu_g18p-part-03-of-03.mtl4a'])
            kfiles = sorted(f.name for f in self.out.glob('*.keys'))
            self.assertEqual(kfiles, ['applegpu_g18p-part-01-of-03.keys', 'applegpu_g18p-part-02-of-03.keys', 'applegpu_g18p-part-03-of-03.keys'])
            counts = []
            for kf in kfiles:
                kd = (self.out / kf).read_bytes()
                self.assertEqual(kd[:8], b'DMPSOIX3')
                comp, cnt = struct.unpack_from('<II', kd, 8)
                self.assertEqual(comp, 1); self.assertEqual(len(kd), 16 + cnt * 8)
                counts.append(cnt)
            self.assertEqual(counts, [2, 2, 1])
            self.assertEqual((self.work / 'parts.applegpu_g18p').read_text().split()[0], '3')
            self.assertIn('files\tapplegpu_g18p 3\n', (self.out / 'archive.tsv').read_text())
            self.assertFalse(list(self.work.glob('*.partial')))
            n = len(observed)
            self.main('--batch-size', '2', '--os-min', '27.0', '--no-compute')   # reused (a library folder has no run key: the archive key and every file)
            (self.work / 'run.key').unlink(missing_ok=True); self.main('--batch-size', '2', '--os-min', '27.0', '--no-compute')   # reused: the archive key and every file
            self.assertEqual(len(observed), n)
            (self.out / 'applegpu_g18p-part-03-of-03.mtl4a').unlink(); (self.work / 'run.key').unlink(missing_ok=True)   # a file missing: merged again from the cached groups
            self.main('--batch-size', '2', '--os-min', '27.0', '--no-compute')
            self.assertEqual(observed[n:], [('merge', 1)] * 3)
            # Removing parts.<arch> while multi-part files exist must re-merge all parts, never keep a truncated subset
            (self.work / 'parts.applegpu_g18p').unlink(); n = len(observed)
            self.assertEqual(po.published_parts(self.out, self.work, 'applegpu_g18p'), [])
            self.main('--batch-size', '2', '--os-min', '27.0', '--no-compute')
            self.assertEqual(observed[n:], [('merge', 1)] * 3)
            self.assertEqual(sorted(f.name for f in self.out.glob('*.mtl4a')),
                             ['applegpu_g18p-part-01-of-03.mtl4a', 'applegpu_g18p-part-02-of-03.mtl4a', 'applegpu_g18p-part-03-of-03.mtl4a'])
        with mock.patch.object(self, 'fake_run', runner), mock.patch.object(po, 'plan', return_value=(bases, [], {})):   # the default limits: merged again, into one file
            n = len(observed)
            self.main('--batch-size', '2', '--os-min', '27.0', '--no-compute')
            self.assertEqual(observed[n:], [('merge', 3)])
            self.assertEqual(sorted(f.name for f in self.out.glob('*.mtl4a')), ['applegpu_g18p.mtl4a'])
            self.assertEqual(sorted(f.name for f in self.out.glob('*.keys')), ['applegpu_g18p.keys'])
            self.assertEqual(struct.unpack_from('<II', (self.out / 'applegpu_g18p.keys').read_bytes(), 8), (1, 5))
            # Removing .keys on a reusable single-file archive regenerates .keys without recompiling or re-merging
            (self.out / 'applegpu_g18p.keys').unlink(); n = len(observed)
            self.main('--batch-size', '2', '--os-min', '27.0', '--no-compute')
            self.assertEqual(observed[n:], [])
            self.assertEqual(struct.unpack_from('<II', (self.out / 'applegpu_g18p.keys').read_bytes(), 8), (1, 5))
            self.assertEqual((self.work / 'parts.applegpu_g18p').read_text(), po.parts_text(1))
            self.assertNotIn('files\t', (self.out / 'archive.tsv').read_text())
            # One file within all limits and no parts.<arch> record (a build from before parts): kept, and parts.<arch> written
            (self.work / 'parts.applegpu_g18p').unlink(); n = len(observed)
            self.main('--batch-size', '2', '--os-min', '27.0', '--no-compute')
            self.assertEqual(observed[n:], [])
            self.assertEqual((self.work / 'parts.applegpu_g18p').read_text(), po.parts_text(1))
            # Pre-parts single file with --part-pipelines override: must split, not reuse
            (self.work / 'parts.applegpu_g18p').unlink(); n = len(observed)
            self.main('--batch-size', '2', '--part-pipelines', '2', '--os-min', '27.0', '--no-compute')
            self.assertEqual(observed[n:], [('merge', 1)] * 3)
            self.assertEqual(len(list(self.out.glob('*.mtl4a'))), 3)
            # Back to one file, then test pre-parts single file exceeding PART_PIPELINES or PART_BYTES: merged again into parts
            self.main('--batch-size', '2', '--os-min', '27.0', '--no-compute')
            (self.work / 'parts.applegpu_g18p').unlink(); n = len(observed)
            with mock.patch.object(po, 'PART_PIPELINES', 2): self.main('--batch-size', '2', '--os-min', '27.0', '--no-compute')
            self.assertEqual(observed[n:], [('merge', 1)] * 3)
            self.main('--batch-size', '2', '--os-min', '27.0', '--no-compute')
            (self.work / 'parts.applegpu_g18p').unlink(); n = len(observed)
            with mock.patch.object(po, 'PART_BYTES', 1), mock.patch.object(po, 'PART_OBJECT_BYTES', 1):
                self.main('--batch-size', '2', '--os-min', '27.0', '--no-compute')
            self.assertEqual(observed[n:], [('merge', 1)] * 3)
            self.assertEqual(len(list(self.out.glob('*.mtl4a'))), 3)

    def test_a_failed_part_merge_publishes_no_file(self):
        bases = [('v_bp', f'vertex{i}', 'f_b', 'main0') for i in range(5)]
        runner, _ = self.batched_runner()
        merges = []
        def run(cmd, **kw):
            if 'metal-pack' in [str(c) for c in cmd]:
                merges.append(cmd)
                if len(merges) == 2: return subprocess.CompletedProcess(cmd, 1)   # the second file
            return runner(cmd, **kw)
        with mock.patch.object(self, 'fake_run', run), mock.patch.object(po, 'plan', return_value=(bases, [], {})), mock.patch.object(po, 'PART_PIPELINES', 2), self.assertRaises(SystemExit):
            self.main('--batch-size', '2', '--os-min', '27.0', '--no-compute')
        self.assertFalse(list(self.out.glob('*.mtl4a')))
        self.assertFalse(list(self.work.rglob('*.partial')))
        self.assertFalse((self.work / 'key.applegpu_g18p').exists())
        # A merged output with a wrapped 32-bit Mach-O section offset is rejected before publication
        with mock.patch.object(self, 'fake_run', runner), mock.patch.object(po, 'plan', return_value=(bases, [], {})), mock.patch.object(po, 'macho_offsets_ok', return_value=False), self.assertRaises(SystemExit):
            self.main('--batch-size', '2', '--os-min', '27.0', '--no-compute')
        self.assertFalse(list(self.out.glob('*.mtl4a')))
        self.assertFalse(list(self.work.rglob('*.partial')))

    def test_groups_are_the_default_above_the_batch_size(self):
        bases = [('v_bp', f'vertex{i}', 'f_b', 'main0') for i in range(3)]
        for size, want in ((2, [('merge', 2)]), (3, [])):   # more bases than a group: groups, merged; as many: one compiler run, no merge
            shutil.rmtree(self.work, ignore_errors=True); shutil.rmtree(self.out, ignore_errors=True)
            runner, observed = self.batched_runner()
            with mock.patch.object(po, 'BATCH', size), mock.patch.object(po, 'plan', return_value=(bases, [], {})), mock.patch.object(self, 'fake_run', runner):
                self.main('--os-min', '27.0')
            self.assertEqual([x for x in observed if x[0] == 'merge'], want)
            self.assertTrue((self.out / 'applegpu_g18p.mtl4a').is_file())
        shutil.rmtree(self.work); shutil.rmtree(self.out)
        runner, observed = self.batched_runner()
        with mock.patch.object(po, 'BATCH', 2), mock.patch.object(po, 'plan', return_value=(bases, [], {})), mock.patch.object(self, 'fake_run', runner):
            self.main('--os-min', '27.0', '--batch-size', '0')   # 0: one compiler run
        self.assertEqual(observed, [('compile', ['vertex0', 'vertex1', 'vertex2'])])

    def test_groups_of_a_longer_list_are_removed(self):
        bases = [('v_bp', f'vertex{i}', 'f_b', 'main0') for i in range(4)]
        runner, _ = self.batched_runner()
        with mock.patch.object(po, 'plan', return_value=(bases, [], {})), mock.patch.object(self, 'fake_run', runner):
            self.main('--batch-size', '1', '--os-min', '27.0')
        groups = self.work / 'batches.applegpu_g18p'
        self.assertEqual(sorted(d.name for d in groups.iterdir()), ['00001', '00002', '00003', '00004'])
        with mock.patch.object(po, 'plan', return_value=(bases[:2], [], {})), mock.patch.object(self, 'fake_run', runner):
            self.main('--batch-size', '1', '--os-min', '27.0')
        self.assertEqual(sorted(d.name for d in groups.iterdir()), ['00001', '00002'])

    def test_compute_pipelines_are_groups_of_their_own(self):
        (self.prof / 'shader_map.tsv').write_text('package\tindex\tstage\tdm_ctl_sha16\tsource\ncs\t0\tcompute\tk\tx\ncs\t1\tcompute\tkc\tx\n')
        (self.prof / 'pso_manifest.tsv').write_text('# list\nC\tk_b\n')
        for k, const in (('k', False), ('kc', True)):
            (self.lib / f'{k}_b.json').write_text(json.dumps({'chain': CHAIN, 'stage': 'cs', 'entry': 'main0'}))
            (self.lib / f'{k}_b.metallib').write_bytes(metallib([('main0', const)]))
        runner, observed = self.batched_runner()
        def computes(): return [f['library'] for f in json.loads((self.work / 'bases.mtl4-json').read_text())['function_descriptors']['library_function_descriptors'] if f['library'].startswith('lib:k')]
        with mock.patch.object(self, 'fake_run', runner):
            self.main('--os-min', '27.0')
            self.assertEqual(observed, [('compile', ['main0_z']), ('compile', []), ('merge', 2)])   # the bases, the compute pipelines, one archive
            self.assertEqual(computes(), ['lib:k_b'])   # kc has function constants: left to the host
            self.assertIn('compute\t1\n', (self.out / 'archive.tsv').read_text())
            self.assertEqual(sorted(d.name for d in (self.work / 'batches.applegpu_g18p').iterdir()), ['00001', 'c00001'])
            observed.clear(); self.main('--os-min', '27.0'); self.assertEqual(observed, [])   # unchanged: the archive reused
            (self.prof / 'shader_pairs.tsv').write_text('v\tc\nv\tf\n')   # other pair lists, the same bases and compute pipelines: the archive reused
            observed.clear(); self.main('--os-min', '27.0'); self.assertEqual(observed, [])
            observed.clear(); self.main('--os-min', '27.0', '--depth', 'gl'); self.assertEqual(observed, [('compile', ['main0']), ('merge', 2)])   # other bases: the compute group kept
            (self.lib / 'k_b.metallib').write_bytes(metallib([('main0', False), ('other', False)]))   # another compute library: its group again, the bases kept
            observed.clear(); self.main('--os-min', '27.0', '--depth', 'gl'); self.assertEqual(observed, [('compile', []), ('merge', 2)])
            observed.clear(); self.main('--os-min', '27.0', '--depth', 'gl', '--no-compute'); self.assertEqual(observed, [('compile', ['main0'])])   # bases alone: one compiler run
            self.assertIn('compute\t0\n', (self.out / 'archive.tsv').read_text())

    def test_compute_pipelines_alone_make_an_archive(self):   # no base (every pair has function constants), but compute shaders: still an archive
        (self.prof / 'shader_pairs.tsv').write_text('v\tc\n')
        (self.prof / 'shader_map.tsv').write_text('p\ti\tstage\tkey\ts\ncs\t0\tcompute\tk\tx\n')
        (self.lib / 'k_b.json').write_text(json.dumps({'chain': CHAIN, 'stage': 'cs', 'entry': 'main0'})); (self.lib / 'k_b.metallib').write_bytes(metallib([('main0', False)]))
        self.assertEqual(self.main('--gpu', 'g18p'), 0)
        self.assertEqual(len(self.calls), 1)
        self.assertTrue((self.out / 'applegpu_g18p.mtl4a').is_file())
        self.assertEqual((self.out / 'rest_pairs.tsv').read_text(), 'v\tc\n')

    def test_render_and_compute_batches_report_separate_counts_atomically(self):
        bases = [('v_bp', f'vertex{i}', 'f_b', 'main0') for i in range(3)]
        computes = [('k_b', f'main{i}') for i in range(po.COMPUTE_BATCH * 2 + 1)]
        (self.lib / 'k_b.metallib').write_bytes(metallib([(f'main{i}', False) for i in range(len(computes))]))
        runner, _ = self.batched_runner()
        out = io.StringIO()
        args = ['--game', '0100000000001000', '--msl', str(self.lib), '--out', str(self.out), '--work', str(self.work),
                '--batch-size', '2', '--jobs', '4', '--os-min', '27.0']
        with mock.patch.object(po, 'plan', return_value=(bases, [], {})), \
             mock.patch.object(po, 'plan_compute', return_value=(computes, {})), mock.patch.object(po.subprocess, 'run', runner), \
             mock.patch.dict(os.environ, DM_GAMES_DIR=str(self.prof.parent)), contextlib.redirect_stdout(out):
            self.assertEqual(po.main(args), 0)
        lines = out.getvalue().splitlines()
        self.assertTrue(all(ln.count('pso_offline:') <= 1 for ln in lines), lines)
        self.assertIn('pso_offline: applegpu_g18p: render batch 1/2: 2 bases, compiling or checking cache', lines)
        self.assertIn('pso_offline: applegpu_g18p: render batch 2/2: ready (compiled)', lines)
        for i, count in ((1, po.COMPUTE_BATCH), (2, po.COMPUTE_BATCH), (3, 1)):
            self.assertIn(f'pso_offline: applegpu_g18p: compute batch {i}/3: {count} compute pipelines, compiling or checking cache', lines)
            self.assertIn(f'pso_offline: applegpu_g18p: compute batch {i}/3: ready (compiled)', lines)
        self.assertIn('pso_offline: applegpu_g18p: merging 5 batches', lines)
        # Verify _say serializes concurrent workers even when write() yields mid-call.
        chunks = []
        class YieldingStream:
            def write(self, s):
                chunks.append(s[:10]); po.time.sleep(0.001); chunks.append(s[10:]); return len(s)
            def flush(self): pass
        with contextlib.redirect_stdout(YieldingStream()):
            with po.concurrent.futures.ThreadPoolExecutor(4) as pool:
                list(pool.map(lambda i: po._say(f'pso_offline: g18p: compute batch {i}/8: ready (compiled)'), range(1, 9)))
        self.assertEqual(sorted(''.join(chunks).splitlines()),
                         [f'pso_offline: g18p: compute batch {i}/8: ready (compiled)' for i in range(1, 9)])

    def test_only_changed_batch_is_recompiled(self):
        bases = [('v_bp', f'vertex{i}', 'f_b', 'main0') for i in range(5)]
        runner, observed = self.batched_runner()
        with mock.patch.object(self, 'fake_run', runner), mock.patch.object(po, 'plan', return_value=(bases, [], {})):
            self.main('--batch-size','2','--os-min','27.0')
            observed.clear(); bases[0] = ('v_bp','changed','f_b','main0')
            self.main('--batch-size','2','--os-min','27.0')
        self.assertEqual(observed, [('compile',['changed','vertex1']),('merge',3)])

    def test_low_disk_space_stops_before_metal_tt(self):   # Cruis'n Blast: a full volume made metal-tt fail with only "applegpu-nt command failed"
        self.work.mkdir(parents=True); (self.work / 'translate-0001').write_bytes(b'x'); (self.work / 'a.airp').write_bytes(b'x')
        with mock.patch.object(po.vol_space, 'free_bytes', return_value=300 << 20), \
                self.assertRaises(SystemExit) as e: self.main()
        self.assertIn('GB free', str(e.exception)); self.assertEqual(self.calls, [])
        self.assertEqual(sorted(p.name for p in self.work.iterdir()), ['bases.mtl4-json'])   # a failed run's temporaries cleared

    def failed_run(self, free_with_temporaries):   # metal-tt passes the check with plenty free, then fails having written its temporaries, which take the free space down until they are cleared; the error text and what is left in the work folder
        def fail(cmd, **kw):
            cmd = [str(c) for c in cmd]
            if '-version' in cmd or '--show-sdk-version' in cmd: return self.fake_run(cmd)
            (self.work / 'translate-0001').mkdir(); (self.work / 'translate-0001/x').write_bytes(b'x'); (self.work / 'a.airp').write_bytes(b'x')
            return subprocess.CompletedProcess(cmd, 1)
        raw_free = lambda _: free_with_temporaries if (self.work / 'a.airp').exists() else 100 << 30
        with mock.patch.object(po.subprocess, 'run', fail), mock.patch.object(po.vol_space, 'free_bytes', return_value=100 << 30), mock.patch.object(po.vol_space, 'raw_free_bytes', side_effect=raw_free), \
                mock.patch.dict(os.environ, DM_GAMES_DIR=str(self.prof.parent)), contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as e:
            po.main(['--game', '0100000000001000', '--msl', str(self.lib), '--out', str(self.out), '--work', str(self.work)])
        return str(e.exception), {p.name for p in self.work.iterdir()}

    def test_metal_tt_failure_on_a_full_volume_says_so(self):   # the free space as it failed, not after its temporaries are cleared: clearing them brings it back above the estimate
        text, left = self.failed_run(100 << 20)
        self.assertIn('0.1 GB free', text); self.assertIn('likely out of disk space', text)
        self.assertFalse({'translate-0001', 'a.airp'} & left)

    def test_metal_tt_failure_with_room_does_not_blame_the_disk(self):
        text, left = self.failed_run(10 << 30)
        self.assertNotIn('out of disk space', text); self.assertIn('metal-tt failed', text)
        self.assertFalse({'translate-0001', 'a.airp'} & left)


class Prewarm(BuildCase):
    """--prewarm-host: the host's prebuild tool makes the prewarm lists' R and M rows here (a fake host below, writing what the bundle form writes), from the profile's tables without the
    pair lists; metal-tt compiles each period's script for each --gpu as <arch>-prewarm-<NN>.mtl4a beside the period's index; both cached; a failure leaves the archive as it is"""
    MAC = 'applegpu_g16g'

    def setUp(self):
        super().setUp()
        (self.prof / 'shader_map.tsv').write_text('# map\n')
        (self.prof / 'c1_full.tsv').write_text('c1\n')
        (self.prof / 'pso_manifest.tsv').write_text('# list\nS\tv\t0\nR\tr1\nC\tc_b\nM\t-\tm1\nR\tr1\nR\tr2\n')
        self.host = self.t / 'dmhost'; self.host.write_bytes(b'host 1')
        self.vbp = hashlib.sha256((self.lib / 'v_bp.metallib').read_bytes()).hexdigest().upper()
        self.host_runs, self.tt, self.host_exit, self.tt_fail, self.extra_pipelines = [], [], 0, (), []

    def _export_doc(self, vbp_hash, f_hash=None):
        libs = [{'label': vbp_hash, 'path': 'v_bp.metallib'}]
        lfns = [{'label': f'F{i}', 'name': 'main0', 'library': vbp_hash} for i in range(4)]
        pipes = [
            {'kind': 'render_pipeline_descriptors', 'key': '0000000000000011', 'desc': {'vertex_function_descriptor': 'fnd:F0', 'label': 'p00'}},
            {'kind': 'render_pipeline_descriptors', 'key': '0000000000000012', 'desc': {'vertex_function_descriptor': 'fnd:F1', 'label': 'p01'}},
            {'kind': 'render_pipeline_descriptors', 'key': '0000000000000013', 'desc': {'vertex_function_descriptor': 'fnd:F2', 'label': 'p02'}},
            {'kind': 'mesh_render_pipeline_descriptors', 'key': '0000000000000014', 'desc': {'mesh_function_descriptor': 'fnd:F0', 'label': 'm0'}},
        ]
        if f_hash:
            libs.append({'label': f_hash, 'path': 'f_b.metallib'})
            lfns.append({'label': 'FF', 'name': 'main0', 'library': f_hash})
            pipes.append({'kind': 'render_pipeline_descriptors', 'key': '0000000000000015', 'desc': {'vertex_function_descriptor': 'fnd:FF', 'label': 'p_fb'}})
        pipes.extend(self.extra_pipelines)
        return {'format': 1, 'chain': 'X', 'depth': 'near=0', 'lines': len(pipes),
                'libraries': libs, 'function_descriptors': {'library_function_descriptors': lfns}, 'pipelines': pipes}

    def fake_run(self, cmd, **kw):
        cmd = [str(c) for c in cmd]
        if cmd == ['sysctl', '-n', 'kern.osversion']: return subprocess.CompletedProcess(cmd, 0, '25A1\n', '')
        if cmd == [str(self.host)]:   # DM_PSO_PREBUILD=export: writes prewarm_export.json and prewarm.tsv without compiling
            env = kw['env']; self.host_runs.append(env); made = Path(env['DM_PSO_PREBUILD_OUT']); made.mkdir(parents=True, exist_ok=True)
            if not self.host_exit:
                vbp_h = hashlib.sha256((self.lib / 'v_bp.metallib').read_bytes()).hexdigest().upper() if (self.lib / 'v_bp.metallib').is_file() else self.vbp
                fb_h = hashlib.sha256((self.lib / 'f_b.metallib').read_bytes()).hexdigest().upper() if (self.lib / 'f_b.metallib').is_file() and getattr(self, 'include_fb', False) else None
                doc = self._export_doc(vbp_h, fb_h)
                (made / 'prewarm_export.json').write_text(json.dumps(doc))
                (made / 'prewarm.tsv').write_text(f'chain\tX\ndepth\tnear=0\nlines\t{doc["lines"]}\npipelines\t{len(doc["pipelines"])}\n')
                print(f'[dm] [nvn-mtl] pipeline prebuild: exported {len(doc["pipelines"])} unique pipelines from {doc["lines"]} prewarm lines in 0.1 s', file=kw['stdout'])
            return subprocess.CompletedProcess(cmd, self.host_exit)
        if 'metal-tt' in cmd and ('-ios-version-min' in cmd or '-macos-version-min' in cmd) and ('run.mtl4-json' in cmd[8] or 'pipelines.mtl4-json' in cmd[8]):
            d = json.loads(Path(cmd[8]).read_text()); labels = [x['label'] for k in po.PIPELINE_KINDS for x in d['pipeline_descriptors'].get(k, [])]
            self.tt.append((cmd[5], labels)); self.assertTrue(Path(d['libraries'][0]['path']).is_file())   # the library found by its bytes
            if set(labels) & set(self.tt_fail): return subprocess.CompletedProcess(cmd, 1)
            Path(cmd[cmd.index('-o') + 1]).write_bytes(f'archive {cmd[5]}'.encode())
            return subprocess.CompletedProcess(cmd, 0)
        if 'metal-pack' in cmd: self.tt.append(('pack', len(cmd) - 8)); Path(cmd[cmd.index('-o') + 1]).write_bytes(b'packed'); return subprocess.CompletedProcess(cmd, 0)
        return super().fake_run(cmd, **kw)

    def main(self, *extra):
        return super().main('--os-min', '27.0', *extra)

    def test_rows(self):
        self.assertEqual(po.prewarm_rows([self.prof / 'pso_manifest.tsv', self.t / 'none.tsv']), 'R\tr1\nM\t-\tm1\nR\tr2\n')
        import gzip
        gz = self.prof / 'pso_manifest.tsv.gz'
        gz.write_bytes(gzip.compress((self.prof / 'pso_manifest.tsv').read_bytes(), compresslevel=6, mtime=0))
        self.assertEqual(po.prewarm_rows([gz]), 'R\tr1\nM\t-\tm1\nR\tr2\n')
        self.assertEqual(po.read_computes([], [gz]), ['c_b'])

    def test_cached_publication_preserves_ipa_reuse_metadata(self):
        for copy_only in (False, True):
            with self.subTest(copy_only=copy_only), contextlib.ExitStack() as stack:
                if copy_only: stack.enter_context(mock.patch.object(po.os, 'link', side_effect=OSError('no hard links')))
                self.main('--prewarm-host', str(self.host))
                def state():
                    return {p.name: (p.stat().st_size, p.stat().st_mtime_ns, p.stat().st_ctime_ns, p.stat().st_ino) for p in self.out.iterdir()}
                before = state()
                self.main('--prewarm-host', str(self.host))
                self.assertEqual(state(), before)
            shutil.rmtree(self.out)

    def test_prewarm_only_bundle_keeps_cached_files_without_pair_archives(self):
        (self.prof / 'shader_pairs.tsv').write_text('# no pulling bases\n')
        self.main('--no-compute', '--prewarm-host', str(self.host))
        archive = self.out / 'applegpu_g18p-prewarm-00.mtl4a'; before = archive.stat()
        self.main('--no-compute', '--prewarm-host', str(self.host))
        self.assertEqual((archive.stat().st_ino, archive.stat().st_ctime_ns), (before.st_ino, before.st_ctime_ns))

    def test_files_beside_the_archive_and_reuse(self):
        with mock.patch.dict(os.environ, DM_SAVE='/x/save', DM_PSO_PREBUILD_THREADS='3'):
            self.assertEqual(self.main('--gpu', 'g18p,g17p', '--batch-size', '2', '--prewarm-host', str(self.host)), 0)
        env = self.host_runs[0]
        self.assertEqual((env['DM_PSO_PREBUILD'], env['DM_PSO_ARCHIVE'], env['DM_PSO_BUNDLE'], env['DM_PSO_PREBUILD_DEPTH'], env['DM_MSL_DIR']),
                         ('export', 'off', 'off', 'zero', str(self.t)))
        self.assertEqual(Path(env['DM_PSO_MANIFEST']).read_text(), 'R\tr1\nM\t-\tm1\nR\tr2\n')   # the M rows' mesh pipelines too
        self.assertEqual(sorted(p.name for p in Path(env['DM_NVN_SHMAP']).parent.iterdir()), ['c1_full.tsv', 'shader_map.tsv'])   # no pair list: those are the archive's
        self.assertFalse(any(k in env for k in ('DM_SAVE', 'DM_PSO_USER')))
        self.assertEqual(env.get('DM_PSO_PREBUILD_THREADS'), '3')
        self.assertEqual(env.get('DM_NVN_ROP_F16'), '1')
        names = sorted(p.name for p in self.out.iterdir())
        for arch in ('applegpu_g17p', 'applegpu_g18p'):
            for k in range(2):
                self.assertIn(f'{arch}-prewarm-{k:02d}.mtl4a', names)
                kdata = (self.out / f'{arch}-prewarm-{k:02d}.keys').read_bytes()
                self.assertEqual(kdata[:8], b'DMPSOIX2')
                self.assertEqual(struct.unpack('<II', kdata[8:16]), (1, 2))
        self.assertEqual((self.out / 'applegpu_g18p-prewarm-01.mtl4a').read_bytes(), b'archive applegpu_g18p')
        self.assertIn('applegpu_g18p.mtl4a', names); self.assertIn('prewarm.tsv', names)
        self.assertEqual(sorted(a for a, _ in self.tt), ['applegpu_g17p'] * 2 + ['applegpu_g18p'] * 2)
        self.assertEqual(self.tt[0][1], ['p00', 'p01'])
        self.assertIn('prewarm\t4 files', (self.out / 'archive.tsv').read_text())
        self.host_runs.clear(); self.tt.clear()
        self.main('--gpu', 'g18p,g17p', '--batch-size', '2', '--prewarm-host', str(self.host))
        self.assertEqual((self.host_runs, self.tt), ([], []))   # inputs unchanged: nothing runs
        self.main('--gpu', 'g18p', '--batch-size', '2', '--prewarm-host', str(self.host))
        self.assertEqual((self.host_runs, self.tt), ([], []))
        self.assertFalse(list(self.out.glob('applegpu_g17p*')))   # a GPU no longer asked for
        # Host binary changes without changing exported descriptors: re-exports in seconds, 0 metal-tt compiles!
        self.host.write_bytes(b'host 2')
        self.main('--gpu', 'g18p', '--batch-size', '2', '--prewarm-host', str(self.host))
        self.assertEqual((len(self.host_runs), len(self.tt)), (1, 0))
        self.host_runs.clear()
        # Appending new rows to the manifest compiles ONLY the new tail batch, reusing earlier batches!
        self.extra_pipelines = [{'kind': 'render_pipeline_descriptors', 'key': '0000000000000099', 'desc': {'vertex_function_descriptor': 'fnd:F3', 'label': 'p_new'}}]
        (self.prof / 'pso_manifest.tsv').write_text('R\tr1\nM\t-\tm1\nR\tr2\nR\tr3\n')
        self.main('--gpu', 'g18p', '--batch-size', '2', '--prewarm-host', str(self.host))
        self.assertEqual(len(self.host_runs), 1)
        self.assertEqual(self.tt, [('applegpu_g18p', ['p_new'])])
        self.assertTrue((self.out / 'applegpu_g18p-prewarm-02.mtl4a').is_file())
        self.main('--gpu', 'g18p')
        self.assertFalse(list(self.out.glob('*-prewarm-*')) + list(self.out.glob('prewarm.tsv')))   # without a host: none, not stale ones
        self.assertTrue((self.out / 'applegpu_g18p.mtl4a').is_file())

    def test_prewarm_key_matches_streaming_encoder(self):
        cfg = {'libraries': [], 'pipeline_descriptors': {'render_pipeline_descriptors': [{'label': 'test'}]}}
        args = (cfg, self.MAC, 'macos', '27.0', self.compiler)
        key = po.prewarm_batch_key(*args)
        with mock.patch.object(po, 'BATCH', 0):
            self.assertEqual(po.prewarm_batch_key(*args), key)

    def test_prewarm_insert_preserves_full_batches(self):
        args = ('--gpu', 'g18p', '--batch-size', '2', '--prewarm-host', str(self.host))
        self.assertEqual(self.main(*args), 0)
        self.tt.clear()
        doc = self._export_doc(self.vbp)
        pipes = doc['pipelines']
        pipes.insert(1, {'kind': pipes[0]['kind'], 'key': '99', 'desc': dict(pipes[0]['desc'], label='new')})
        with mock.patch.object(self, '_export_doc', return_value=doc):
            self.host.write_bytes(b'host 2')
            self.assertEqual(self.main(*args), 0)
            self.assertEqual(self.tt, [('applegpu_g18p', ['new'])])
            self.tt.clear()
            pipes[0]['desc']['label'] = 'changed'
            self.host.write_bytes(b'host 3')
            self.assertEqual(self.main(*args), 0)
            self.assertEqual(self.tt, [('applegpu_g18p', ['changed', 'p01'])])

    def test_prewarm_recovers_inserted_batches_after_losing_publication(self):
        args = ('--gpu', 'g18p,g17p', '--batch-size', '2', '--prewarm-host', str(self.host))
        self.main(*args)
        doc = self._export_doc(self.vbp)
        pipes = doc['pipelines']
        pipes.insert(1, {'kind': pipes[0]['kind'], 'key': '99', 'desc': dict(pipes[0]['desc'], label='new')})
        with mock.patch.object(self, '_export_doc', return_value=doc):
            self.host.write_bytes(b'host 2')
            self.main(*args)
            indexes = {p.name: p.read_bytes() for p in self.out.glob('*-prewarm-*.keys')}
            self.assertEqual(len(indexes), 6)
            self.tt.clear()
            self.host.write_bytes(b'host 3')
            self.host_exit = 1
            self.main(*args)
            self.assertFalse(list(self.out.glob('*-prewarm-*')))
            self.host_exit = 0
            self.main(*args)
            self.assertEqual(self.tt, [])
            self.assertEqual({p.name: p.read_bytes() for p in self.out.glob('*-prewarm-*.keys')}, indexes)
            self.main('--gpu', 'g18p,g17p')
            self.assertFalse(list(self.out.glob('*-prewarm-*')))
            self.main(*args)
            self.assertEqual(self.tt, [])
            self.assertEqual({p.name: p.read_bytes() for p in self.out.glob('*-prewarm-*.keys')}, indexes)

    def test_prewarm_cached_binary_uses_current_host_keys(self):
        args = ('--batch-size', '4', '--prewarm-host', str(self.host))
        self.main(*args)
        index = self.out / 'applegpu_g18p-prewarm-00.keys'
        self.tt.clear()
        doc = self._export_doc(self.vbp)
        doc['pipelines'][2]['key'] = 'ff'
        with mock.patch.object(self, '_export_doc', return_value=doc):
            self.host.write_bytes(b'changed key')
            self.main(*args)
        expected = b'DMPSOIX2' + struct.pack('<II4Q', 1, 4, 0x11, 0x12, 0xff, 0x14)
        self.assertEqual(index.read_bytes(), expected)
        index.write_bytes(expected[:-8] + struct.pack('<Q', 0x77))
        self.main(*args)
        self.assertEqual(index.read_bytes(), expected)
        self.assertEqual(self.tt, [])

    def test_prewarm_cached_omission_follows_its_kind_when_keys_change(self):
        args = ('--batch-size', '4', '--prewarm-host', str(self.host))
        self.tt_fail = ('p01',)
        self.main(*args)
        self.tt.clear()
        doc = self._export_doc(self.vbp)
        pipes = doc['pipelines']
        pipes[1]['key'] = 'ee'
        pipes[2]['key'] = 'ff'
        # F0 is already in use, so moving the mesh row in front of p01 keeps the Metal script identical.
        pipes.insert(1, pipes.pop())
        with mock.patch.object(self, '_export_doc', return_value=doc):
            self.host.write_bytes(b'new keys')
            self.main(*args)
        self.assertEqual(self.tt, [])
        self.assertEqual((self.out / 'applegpu_g18p-prewarm-00.keys').read_bytes(),
                         b'DMPSOIX2' + struct.pack('<II3Q', 1, 3, 0x11, 0x14, 0xff))
        self.assertIn('1 pipelines left out', (self.out / 'archive.tsv').read_text())

    def test_legacy_omissions_recompile_only_the_incomplete_batch_once(self):
        args = ('--batch-size', '2', '--prewarm-host', str(self.host))
        self.tt_fail = ('p01',)
        self.main(*args)
        failed, = [p for p in (self.work / 'prewarm/applegpu_g18p').glob('*.failed') if p.stat().st_size]
        failed.write_text('render_pipeline_descriptors\terror\n')
        self.tt.clear()
        self.main(*args)
        self.assertEqual([labels for _, labels in self.tt], [['p00', 'p01'], ['p00'], ['p01']])
        self.assertEqual((self.out / 'applegpu_g18p-prewarm-00.keys').read_bytes(),
                         b'DMPSOIX2' + struct.pack('<IIQ', 1, 1, 0x11))
        self.tt.clear()
        self.main(*args)
        self.assertEqual(self.tt, [])

    def test_cached_prewarm_index_loses_some_then_all_keys(self):
        args = ('--batch-size', '4', '--prewarm-host', str(self.host))
        self.main(*args)
        index = self.out / 'applegpu_g18p-prewarm-00.keys'
        self.tt.clear()
        doc = self._export_doc(self.vbp)
        with mock.patch.object(self, '_export_doc', return_value=doc):
            doc['pipelines'][2]['key'] = ''
            self.host.write_bytes(b'one missing')
            self.main(*args)
            self.assertEqual(index.read_bytes(), b'DMPSOIX2' + struct.pack('<II3Q', 0, 3, 0x11, 0x12, 0x14))
            for e in doc['pipelines']: e['key'] = ''
            self.host.write_bytes(b'all missing')
            self.main(*args)
            self.assertFalse(index.exists())
            self.assertEqual(self.tt, [])

    def test_identical_metal_batches_publish_distinct_host_indexes(self):
        doc = self._export_doc(self.vbp)
        pipes = doc['pipelines']
        pipes[1]['desc'] = pipes[0]['desc']
        with mock.patch.object(self, '_export_doc', return_value=doc):
            self.main('--batch-size', '1', '--prewarm-host', str(self.host))
        for i in range(4):
            self.assertEqual((self.out / f'applegpu_g18p-prewarm-{i:02d}.keys').read_bytes(),
                             b'DMPSOIX2' + struct.pack('<IIQ', 1, 1, 0x11 + i))

    def partial_build(self, doc, gpu='g16g', size=10):
        self.host.write_bytes(json.dumps(doc).encode())
        self.tt.clear()
        with mock.patch.object(self, '_export_doc', return_value=doc):
            self.assertEqual(self.main('--platform', 'macos', '--gpu', gpu, '--batch-size', str(size), '--prewarm-host', str(self.host)), 0)
        return [label for gpu, labels in self.tt if gpu != 'pack' for label in labels]

    def full_group(self, size=10):
        doc = self._export_doc(self.vbp)
        pipes = doc['pipelines']
        for i in range(size - len(pipes)):
            pipes.append(dict(pipes[0], key=f'{32+i:016x}', desc=dict(pipes[0]['desc'], label=f'extra{i}')))
        self.partial_build(doc, size=size)
        return doc

    def test_partial_prewarm_keeps_the_binary_but_only_publishes_current_keys(self):
        doc = self.full_group()
        archive = self.out / 'applegpu_g16g-prewarm-00.mtl4a'
        original = archive.stat().st_ino
        pipes = doc['pipelines']
        old = pipes.pop(0)
        pipes.append(dict(old, key='100', desc=dict(old['desc'], label='new')))
        self.assertEqual(self.partial_build(doc), ['new'])
        self.assertEqual(archive.stat().st_ino, original)
        self.assertEqual(po.prewarm_index(archive.with_suffix('.keys'), 9), tuple(int(e['key'], 16) for e in pipes[:-1]))
        self.assertEqual(self.partial_build(doc), [])
        pipes[-1] = old
        self.assertEqual(self.partial_build(doc), [])
        self.assertEqual(archive.stat().st_ino, original)
        self.assertEqual(len(po.prewarm_index(archive.with_suffix('.keys'), 10)), 10)

    def test_partial_prewarm_keeps_batch_positions_when_the_new_tail_is_full(self):
        doc = self.full_group()
        pipes = doc['pipelines']
        old = pipes.pop()
        pipes.extend(dict(old, key=f'{256+i:x}', desc=dict(old['desc'], label=f'new{i}')) for i in range(11))
        self.assertEqual(len(self.partial_build(doc)), 11)
        def published():
            return {p.name: p.stat().st_ino for p in self.out.glob('*-prewarm-*')}
        before = published()
        self.assertEqual(self.partial_build(doc), [])
        self.assertEqual(published(), before)

    def test_partial_prewarm_populates_members_on_full_cache_hit(self):
        doc = self.full_group()
        members = self.work / 'prewarm/applegpu_g16g/batch-00.members'
        members.unlink()
        self.assertEqual(self.partial_build(doc), [])
        self.assertTrue(members.is_file())
        doc['pipelines'].pop()
        self.assertEqual(self.partial_build(doc), [])

    def test_partial_prewarm_does_not_rehash_valid_members_on_unchanged_repeat(self):
        doc = self.full_group()
        with mock.patch.object(po, 'prewarm_member_digest') as digest:
            self.assertEqual(self.partial_build(doc), [])
            digest.assert_not_called()

    def test_partial_prewarm_refreshes_members_when_host_keys_change_with_same_metal_batch(self):
        doc = self.full_group()
        for i, e in enumerate(doc['pipelines']):
            e['key'] = f'{0x1000 + i:016x}'
        self.assertEqual(self.partial_build(doc), [])
        doc['pipelines'].pop(0)
        self.assertEqual(self.partial_build(doc), [])
        self.assertEqual(po.prewarm_index(self.out / 'applegpu_g16g-prewarm-00.keys', 9),
                         tuple(int(e['key'], 16) for e in doc['pipelines']))

    def test_partial_prewarm_rechecks_inputs_and_compacts_sparse_archives(self):
        doc = self.full_group()
        pipes = doc['pipelines']
        pipes.pop(0)
        self.assertEqual(self.partial_build(doc), [])
        pipes[0]['desc']['label'] = 'changed'
        self.assertCountEqual(self.partial_build(doc), [p['desc']['label'] for p in pipes])

    def test_partial_prewarm_recompiles_a_changed_function_with_the_same_host_key(self):
        doc = self.full_group(size=20)
        pipes = doc['pipelines']
        pipes.pop(0)
        doc['function_descriptors']['library_function_descriptors'][1]['name'] = 'other'
        self.assertEqual(self.partial_build(doc, size=20), ['p01'])
        # One pipeline disappeared. Only the changed one must move to the new archive.
        archive = self.out / 'applegpu_g16g-prewarm-00.keys'
        self.assertEqual(po.prewarm_index(archive, 18), tuple(int(e['key'], 16) for e in pipes[1:]))
        self.assertEqual(po.prewarm_index(self.out / 'applegpu_g16g-prewarm-01.keys', 1), (0x12,))
        self.assertEqual(self.partial_build(doc, size=20), [])

    def test_partial_prewarm_rejects_incomplete_or_unverifiable_archives(self):
        self.tt_fail = ('p01',)
        doc = self.full_group()
        self.tt_fail = ()
        self.assertFalse((self.work / 'prewarm/applegpu_g16g/batch-00.members').exists())
        doc['pipelines'].pop(1)
        self.assertEqual(len(self.partial_build(doc)), 9)

    def test_partial_prewarm_rejects_an_archive_with_sparse_fallbacks(self):
        doc = self.full_group()
        key, = (self.work / 'prewarm/applegpu_g16g').glob('*.key')
        key.with_suffix('.sparse').write_text('0\trender_pipeline_descriptors\n')
        doc['pipelines'].pop()
        self.assertEqual(len(self.partial_build(doc)), 9)
        self.assertEqual(self.partial_build(doc), [])

    def test_partial_prewarm_discards_damaged_member_index(self):
        doc = self.full_group()
        doc['pipelines'].pop()
        self.assertEqual(self.partial_build(doc), [])
        index = self.work / 'prewarm/applegpu_g16g/batch-00.members'
        data = index.read_bytes()
        index.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        self.assertEqual(len(self.partial_build(doc)), 9)

    def test_partial_prewarm_does_not_project_across_gpus(self):
        doc = self.full_group()
        doc['pipelines'].pop()
        self.assertEqual(len(self.partial_build(doc, 'g16g,g17p')), 18)

    def test_partial_prewarm_survives_cancelled_update_and_tail_interrupt(self):
        doc = self.full_group()
        pipes = doc['pipelines']
        old = pipes.pop(0)
        with mock.patch.object(po, 'prewarm_compile', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt): self.partial_build(doc)
        pipes.append(dict(old, key='100', desc=dict(old['desc'], label='new')))
        with mock.patch.object(po, 'compile_prewarm_batch', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt): self.partial_build(doc)
        po.clear_prewarm(self.out)
        self.assertEqual(self.partial_build(doc), ['new'])
        self.assertEqual(self.partial_build(doc), [])

    def test_partial_prewarm_rechecks_compiler_on_a_later_build(self):
        doc = self.full_group()
        doc['pipelines'].pop()
        self.assertEqual(self.partial_build(doc), [])
        self.compiler = 'another compiler'
        self.assertEqual(len(self.partial_build(doc)), 9)

    def test_partial_prewarm_cannot_shrink_past_the_original_threshold(self):
        doc = self.full_group()
        pipes = doc['pipelines']
        old = pipes.pop()
        self.assertEqual(self.partial_build(doc), [])
        pipes.pop()
        self.assertEqual(len(self.partial_build(doc)), 8)
        self.assertFalse(list((self.work / 'prewarm/applegpu_g16g').glob('*.members')))
        pipes.append(old)
        self.assertEqual(len(self.partial_build(doc)), 9)

    def test_prewarm_removal_keeps_last_full_batch(self):
        args = ('--gpu', 'g18p', '--batch-size', '2', '--prewarm-host', str(self.host))
        self.assertEqual(self.main(*args), 0)
        self.tt.clear()
        doc = self._export_doc(self.vbp)
        doc['pipelines'].pop(0)   # [p01, p02, m0] still contains the old second batch [p02, m0]
        with mock.patch.object(self, '_export_doc', return_value=doc):
            self.host.write_bytes(b'host 2')
            self.assertEqual(self.main(*args), 0)
        self.assertEqual(self.tt, [('applegpu_g18p', ['p01'])])

    def test_shader_change_recompiles_only_affected_batch(self):
        self.include_fb = True
        self.assertEqual(self.main('--gpu', 'g18p', '--batch-size', '2', '--prewarm-host', str(self.host)), 0)
        self.assertEqual(len(self.tt), 3)   # [p00,p01], [p02,m0], [p_fb]
        self.tt.clear(); self.host_runs.clear()
        (self.lib / 'f_b.metallib').write_bytes(metallib([('main0', False), ('changed', False)]))
        self.assertEqual(self.main('--gpu', 'g18p', '--batch-size', '2', '--prewarm-host', str(self.host)), 0)
        self.assertEqual(len(self.host_runs), 1)
        self.assertEqual(self.tt, [('applegpu_g18p', ['p_fb'])])   # only the batch using f_b.metallib recompiled

    def test_groups_and_a_pipeline_metal_tt_cannot_compile(self):
        self.tt_fail = ('p01',)
        self.assertEqual(self.main('--batch-size', '4', '--prewarm-host', str(self.host)), 0)
        self.assertEqual(self.tt, [
            ('applegpu_g18p', ['p00', 'p01', 'p02', 'm0']),
            ('applegpu_g18p', ['p00', 'p01']),
            ('applegpu_g18p', ['p00']),
            ('applegpu_g18p', ['p01']),
            ('applegpu_g18p', ['p02', 'm0']),
            ('pack', 2),
        ])
        self.assertIn('1 pipelines left out', (self.out / 'archive.tsv').read_text())
        # Exact index: complete=1 with ONLY the 3 compiled keys (omitted p01 key 0x12 is excluded, never shadowing device capture)
        kdata = (self.out / 'applegpu_g18p-prewarm-00.keys').read_bytes()
        self.assertEqual(kdata[:8], b'DMPSOIX2')
        complete, count = struct.unpack('<II', kdata[8:16])
        self.assertEqual((complete, count), (1, 3))
        keys = struct.unpack('<3Q', kdata[16:])
        self.assertEqual(keys, (0x11, 0x13, 0x14))
        self.tt.clear()
        self.main('--batch-size', '4', '--prewarm-host', str(self.host))
        self.assertEqual(self.tt, [])
        self.assertEqual((self.out / 'applegpu_g18p-prewarm-00.keys').read_bytes(), kdata)

    def test_library_changes_invalidate_host_cache_without_a_new_stamp(self):
        args = (self.host, 'R\tr1\n', [self.prof / 'shader_map.tsv'], self.lib, False, 'OS')
        key = po.prewarm_host_key(*args)
        lib = self.lib / 'v_bp.metallib'; st = lib.stat()
        lib.write_bytes(metallib([('main0', False), ('changed', False)]))
        os.utime(lib, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertNotEqual(po.prewarm_host_key(*args), key)

    def test_ios_prewarm_takes_the_targets_rop_f16(self):
        self.assertEqual((po.rop_f16_for('ios'), po.rop_f16_for('macos')), ('1', None))
        args = (self.host, 'R\tr1\n', [self.prof / 'shader_map.tsv'], self.lib, False, 'OS', False)
        self.assertNotEqual(po.prewarm_host_key(*args, rop_f16='1'), po.prewarm_host_key(*args, rop_f16=None))

    def test_relative_host_and_child_paths(self):
        with contextlib.chdir(self.t):
            self.assertEqual(self.main('--msl', self.lib.name, '--out', 'out', '--work', 'work', '--prewarm-host', 'dmhost'), 0)
        env = self.host_runs[0]
        for name in ('DM_PSO_PREBUILD_OUT', 'DM_PSO_MANIFEST', 'DM_MSL_DIR', 'DM_NVN_SHMAP'):
            self.assertTrue(Path(env[name]).is_absolute(), name)

    def test_host_launch_error_keeps_pair_archive(self):
        runner = self.fake_run
        def fail(cmd, **kw):
            if list(map(str, cmd)) == [str(self.host)]: raise OSError('host cannot execute')
            return runner(cmd, **kw)
        with mock.patch.object(self, 'fake_run', fail):
            self.assertEqual(self.main('--prewarm-host', str(self.host)), 0)
        self.assertTrue((self.out / 'applegpu_g18p.mtl4a').is_file())
        self.assertFalse(list(self.out.glob('*-prewarm-*')))
        self.assertIn('prewarm\tnone (failed)', (self.out / 'archive.tsv').read_text())

    def test_pair_fast_path_still_builds_refreshes_repairs_and_removes_prewarm(self):
        po.shader_lib.pack(str(self.lib))
        self.main()   # populate the pair archive's image fast path without a prewarm host
        with mock.patch.object(po, 'plan', side_effect=AssertionError('pair archive must stay on its fast path')):
            self.main('--prewarm-host', str(self.host))
            self.assertEqual(len(self.host_runs), 1)
            self.host_runs.clear(); self.tt.clear()
            (self.prof / 'pso_manifest.tsv').write_text('C\tc_b\nR\tr3\nM\t-\tm2\n')
            self.main('--prewarm-host', str(self.host))
            self.assertEqual(len(self.host_runs), 1)
            archive = self.out / 'applegpu_g18p-prewarm-00.mtl4a'; archive.unlink()
            self.main('--prewarm-host', str(self.host))
            self.assertTrue(archive.is_file())
            self.assertEqual(self.tt, [])   # repaired from the prewarm cache
            self.main()
            self.assertFalse(list(self.out.glob('*-prewarm-*')) + list(self.out.glob('prewarm.tsv')))

    def test_macos_prewarm_compiles_via_cached_metal_tt_and_adds_other_gpus(self):
        self.assertEqual(self.main('--platform', 'macos', '--gpu', 'g16g', '--batch-size', '2', '--prewarm-host', str(self.host)), 0)
        self.assertEqual(sorted(a for a, _ in self.tt), ['applegpu_g16g'] * 2)
        archive = self.out / 'applegpu_g16g-prewarm-00.mtl4a'
        self.assertEqual(archive.read_bytes(), b'archive applegpu_g16g')
        before = (archive.stat().st_ino, archive.stat().st_ctime_ns)
        self.host_runs.clear(); self.tt.clear()
        self.assertEqual(self.main('--platform', 'macos', '--gpu', 'g16g', '--batch-size', '2', '--prewarm-host', str(self.host)), 0)
        self.assertEqual((self.host_runs, self.tt), ([], []))
        self.assertEqual((archive.stat().st_ino, archive.stat().st_ctime_ns), before)
        # Adding another Mac GPU compiles only that GPU's batches and preserves g16g's published files.
        self.assertEqual(self.main('--platform', 'macos', '--gpu', 'g16g,g17p', '--batch-size', '2', '--prewarm-host', str(self.host)), 0)
        self.assertEqual(sorted(a for a, _ in self.tt), ['applegpu_g17p'] * 2)
        self.assertEqual((self.out / 'applegpu_g17p-prewarm-00.mtl4a').read_bytes(), b'archive applegpu_g17p')
        self.assertEqual((archive.stat().st_ino, archive.stat().st_ctime_ns), before)
        # Dropping --prewarm-host clears prewarm files while keeping the pair archive.
        self.assertEqual(self.main('--platform', 'macos', '--gpu', 'g16g'), 0)
        self.assertEqual(sorted(p.name for p in self.out.glob('*.mtl4a')), ['applegpu_g16g.mtl4a'])
        self.assertFalse(list(self.out.glob('*-prewarm-*')) + list(self.out.glob('prewarm.tsv')))

    def test_macos_prewarm_only_bundle(self):
        (self.prof / 'shader_pairs.tsv').write_text('# cover: single-stage padding pairs\nv\tf\n')
        self.out.mkdir(parents=True, exist_ok=True)
        (self.out / 'applegpu_g16g-prewarm-99.mtl4a').write_bytes(b'stale')
        self.assertEqual(self.main('--platform', 'macos', '--gpu', 'g16g', '--batch-size', '2', '--no-compute', '--prewarm-host', str(self.host)), 0)
        self.assertEqual(sorted(p.name for p in self.out.glob('*.mtl4a')), ['applegpu_g16g-prewarm-00.mtl4a', 'applegpu_g16g-prewarm-01.mtl4a'])
        self.assertTrue((self.out / 'prebuilt.tsv').is_file())
        self.assertTrue((self.out / 'prewarm.tsv').is_file())
        # Without --prewarm-host on a 0-base profile, stale prewarm files are cleared completely.
        self.assertEqual(self.main('--platform', 'macos', '--gpu', 'g16g', '--no-compute'), 0)
        self.assertEqual(list(self.out.glob('*.mtl4a')), [])
        self.assertFalse((self.out / 'prewarm.tsv').exists())

    def test_macos_other_gpu_prewarm_failure_keeps_working_gpu_files(self):
        def fail_g17p(cmd, **kw):
            cmd_s = [str(c) for c in cmd]
            if 'metal-tt' in cmd_s and 'applegpu_g17p' in cmd_s and ('run.mtl4-json' in cmd_s[8]):
                return subprocess.CompletedProcess(cmd_s, 1)
            return self.fake_run(cmd, **kw)
        out = io.StringIO()
        with mock.patch.object(po.subprocess, 'run', fail_g17p), mock.patch.dict(os.environ, DM_GAMES_DIR=str(self.prof.parent)), contextlib.redirect_stdout(out):
            r = po.main(['--game', '0100000000001000', '--msl', str(self.lib), '--out', str(self.out), '--work', str(self.work), '--platform', 'macos', '--gpu', 'g16g,g17p', '--batch-size', '2', '--os-min', '27.0', '--prewarm-host', str(self.host)])
        self.assertEqual(r, 0)
        self.assertEqual(sorted(p.name for p in self.out.glob('*-prewarm-*.mtl4a')), ['applegpu_g16g-prewarm-00.mtl4a', 'applegpu_g16g-prewarm-01.mtl4a'])
        self.assertIn('[RED] pso_offline: prewarm: applegpu_g17p:', out.getvalue())

    def test_a_failed_host_leaves_the_archive_and_keeps_prior_export(self):
        self.main('--prewarm-host', str(self.host))
        prior_export = (self.work / 'prewarm/export/prewarm_export.json').read_text()
        self.host.write_bytes(b'broken host'); self.host_exit = 1
        out = io.StringIO()
        with mock.patch.object(po.subprocess, 'run', self.fake_run), mock.patch.dict(os.environ, DM_GAMES_DIR=str(self.prof.parent)), contextlib.redirect_stdout(out):
            r = po.main(['--game', '0100000000001000', '--msl', str(self.lib), '--out', str(self.out), '--work', str(self.work), '--os-min', '27.0', '--prewarm-host', str(self.host)])
        self.assertEqual(r, 0)
        self.assertIn('[RED] pso_offline: prewarm: the host\'s prebuild exporter failed', out.getvalue())
        self.assertEqual(sorted(p.name for p in self.out.glob('*.mtl4a')), ['applegpu_g18p.mtl4a'])
        self.assertIn('prewarm\tnone (failed)', (self.out / 'archive.tsv').read_text())
        self.assertEqual((self.work / 'prewarm/export/prewarm_export.json').read_text(), prior_export)   # staging failure did not wipe prior export
        self.host.write_bytes(b'fixed host'); self.host_exit = 0; self.host_runs.clear(); self.tt.clear()
        self.main('--prewarm-host', str(self.host))
        self.assertEqual(len(self.host_runs), 1)
        self.assertEqual(self.tt, [])   # cached metal-tt batches survived the failed export!
        self.assertTrue((self.out / 'applegpu_g18p-prewarm-00.mtl4a').is_file())

    @unittest.skipUnless(shutil.which('xcrun'), 'needs Xcode and Metal')
    def test_metal_tt_takes_a_mesh_pipeline(self):   # the M rows: a native mesh pipeline descriptor, as the host's script writes it, compiles for an iPhone's GPU
        src = ('#include <metal_stdlib>\nusing namespace metal;\nstruct V { float4 p [[position]]; };\nusing M = metal::mesh<V, void, 3, 1, topology::triangle>;\n'
               '[[mesh]] void m0(M out, uint t [[thread_index_in_threadgroup]]) { if (t == 0) { out.set_primitive_count(1); for (uint i = 0; i < 3; i++) { V v; '
               'v.p = float4(float(i), 0, 0, 1); out.set_vertex(i, v); out.set_index(i, i); } } }\nfragment float4 f0() { return float4(1); }\n')
        (self.t / 'm.metal').write_text(src)
        r = subprocess.run(['xcrun', '-sdk', 'iphoneos', 'metal', '-c', str(self.t / 'm.metal'), '-o', str(self.t / 'm.air')], capture_output=True, text=True)
        if r.returncode: self.skipTest('no Metal compiler: ' + r.stderr[-200:])
        subprocess.run(['xcrun', '-sdk', 'iphoneos', 'metallib', str(self.t / 'm.air'), '-o', str(self.t / 'm.metallib')], check=True, capture_output=True)
        if subprocess.run(['xcrun', '-sdk', 'iphoneos', 'metal-tt', '-version'], capture_output=True).returncode: self.skipTest('no metal-tt')
        h = hashlib.sha256((self.t / 'm.metallib').read_bytes()).hexdigest().upper()
        cfg = {'libraries': [{'label': h, 'path': str(self.t / 'm.metallib')}],
               'function_descriptors': {'library_function_descriptors': [{'label': 'M', 'name': 'm0', 'library': h}, {'label': 'F', 'name': 'f0', 'library': h}]},
               'pipeline_descriptors': {'mesh_render_pipeline_descriptors': [{'mesh_function_descriptor': 'fnd:M', 'fragment_function_descriptor': 'fnd:F',
                                                                              'max_total_threads_per_mesh_threadgroup': 32, 'color_attachments': [{'pixel_format': 'RGBA8Unorm'}]}]}}
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(po.compile_script(cfg, self.t / 'm.mtl4a', self.t / 'mw', 'applegpu_g18p', 'ios', '27.0', 1000), [])
        self.assertGreater((self.t / 'm.mtl4a').stat().st_size, 0)

    def test_a_missing_host_is_a_warning(self):
        out = io.StringIO()
        with mock.patch.object(po.subprocess, 'run', self.fake_run), mock.patch.dict(os.environ, DM_GAMES_DIR=str(self.prof.parent)), contextlib.redirect_stdout(out):
            self.assertEqual(po.main(['--game', '0100000000001000', '--msl', str(self.lib), '--out', str(self.out), '--work', str(self.work), '--os-min', '27.0',
                                      '--prewarm-host', str(self.t / 'nothing')]), 0)
        self.assertIn('[RED] pso_offline: prewarm: no host at', out.getvalue())

    def test_prewarm_sparse_off_fallback_updates_keys_and_caches(self):
        # A prewarm pipeline whose fragment shader declares dm_sparse_off = true crashes metal-tt and compiles with false:
        # recovered into the archive with sparse_fallback_key in the published .keys while batch-00.keys keeps the original export keys.
        sp_lib = self.lib / 'fsp_b.metallib'
        sp_bytes = metallib([('main0', ('dm_sparse_off',))])
        sp_lib.write_bytes(sp_bytes)
        sp_h = hashlib.sha256(sp_bytes).hexdigest().upper()
        base_doc = self._export_doc(self.vbp)
        base_doc['libraries'].append({'label': sp_h, 'path': str(sp_lib)})
        base_doc['function_descriptors']['library_function_descriptors'].append({'label': 'lf_sp', 'library': f'lib:{sp_h}', 'name': 'main0'})
        base_doc['function_descriptors']['specialized_function_descriptors'] = [{
            'label': 'sf_sp', 'function_descriptor': 'fnd:lf_sp',
            'constant_values': [{'id_type': 'FunctionConstantIndex', 'id': {'data': po.abi.SPARSE_OFF_FC}, 'value_type': 'ConstantBool', 'value': {'data': True}}],
        }]
        base_doc['pipelines'].append({
            'kind': 'render_pipeline_descriptors', 'key': '0000000000000099', 'sparse_fallback_key': '00000000000000aa',
            'desc': {'label': 'p_sp', 'vertex_function_descriptor': 'fnd:v0', 'fragment_function_descriptor': 'fnd:sf_sp'},
        })
        seen_sp = []
        orig_fake = self.fake_run
        def sparse_crash_run(cmd, **kw):
            cmd_s = [str(c) for c in cmd]
            if 'metal-tt' in cmd_s and '-version' not in cmd_s:
                cfg = json.loads(Path(cmd_s[cmd_s.index('-o') - 1]).read_text())
                sfns = {s['label']: s for s in cfg.get('function_descriptors', {}).get('specialized_function_descriptors', ())}
                for d in cfg.get('pipeline_descriptors', {}).get('render_pipeline_descriptors', ()):
                    ref = d.get('fragment_function_descriptor', '')
                    if ref.startswith('fnd:') and ref[4:] in sfns:
                        for cv in sfns[ref[4:]].get('constant_values', ()):
                            if (cv.get('id') or {}).get('data') == po.abi.SPARSE_OFF_FC:
                                val = (cv.get('value') or {}).get('data')
                                seen_sp.append(val)
                                if val is True:
                                    if kw.get('stdout') is not None: kw['stdout'].write('air-tt: air-tt command failed\n')
                                    return subprocess.CompletedProcess(cmd_s, 1)
            return orig_fake(cmd, **kw)
        out = io.StringIO()
        with mock.patch.object(self, '_export_doc', return_value=base_doc), mock.patch.object(po.subprocess, 'run', sparse_crash_run), \
             mock.patch.dict(os.environ, DM_GAMES_DIR=str(self.prof.parent)), contextlib.redirect_stdout(out):
            r = po.main(['--game', '0100000000001000', '--msl', str(self.lib), '--out', str(self.out), '--work', str(self.work),
                         '--batch-size', '8', '--os-min', '27.0', '--prewarm-host', str(self.host)])
        self.assertEqual(r, 0)
        self.assertIn(True, seen_sp); self.assertIn(False, seen_sp)
        self.assertIn('0 pipelines left out', (self.out / 'archive.tsv').read_text())
        self.assertIn('with dm_sparse_off=false after compiler failure', out.getvalue())
        self.assertNotIn('[RED]', out.getvalue())
        kdata = (self.out / 'applegpu_g18p-prewarm-00.keys').read_bytes()
        complete, count = struct.unpack('<II', kdata[8:16])
        self.assertEqual((complete, count), (1, 5))
        keys = struct.unpack('<5Q', kdata[16:])
        self.assertIn(0xaa, keys)
        self.assertNotIn(0x99, keys)
        # Cached reuse preserves the sparse_fallback_key in the published .keys without invoking metal-tt again.
        seen_sp.clear()
        with mock.patch.object(self, '_export_doc', return_value=base_doc), mock.patch.object(po.subprocess, 'run', sparse_crash_run), \
             mock.patch.dict(os.environ, DM_GAMES_DIR=str(self.prof.parent)), contextlib.redirect_stdout(io.StringIO()):
            r = po.main(['--game', '0100000000001000', '--msl', str(self.lib), '--out', str(self.out), '--work', str(self.work),
                         '--batch-size', '8', '--os-min', '27.0', '--prewarm-host', str(self.host)])
        self.assertEqual(r, 0)
        self.assertEqual(seen_sp, [])
        self.assertEqual((self.out / 'applegpu_g18p-prewarm-00.keys').read_bytes(), kdata)


class SparseOffFallback(unittest.TestCase):
    """dm_sparse_off = true -> false fallback in compile_isolating / compile_batches / bundle_keys3 (issue #4112)."""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.t = Path(self.td.name)
        self.lib = self.t / f'b-{CHAIN}'; self.lib.mkdir()
        self.out = self.t / 'out'; self.work = self.t / 'work'
        for v in ('v1', 'v2', 'v3'):
            (self.lib / f'{v}_bp.metallib').write_bytes(metallib([('main0', False)]))
            (self.lib / f'{v}_b.json').write_text(json.dumps({'chain': CHAIN, 'entry': 'main0', 'pull': {'slot': 16}}))
        for f, consts in (('fok', ('dm_sparse_off',)), ('fcrash', ('dm_sparse_off',)), ('fplain', False)):
            (self.lib / f'{f}_b.metallib').write_bytes(metallib([('main0', consts)]))
            (self.lib / f'{f}_b.json').write_text(json.dumps({'chain': CHAIN, 'entry': 'main0'}))
        (self.lib / 'ccrash_b.metallib').write_bytes(metallib([('main0', ('dm_sparse_off',))]))
        (self.lib / 'ccrash_b.json').write_text(json.dumps({'chain': CHAIN, 'stage': 'cs', 'entry': 'main0'}))
        self.pairs = self.t / 'shader_pairs.tsv'
        self.pairs.write_text('v1\tfok\nv1\tfcrash\nv2\tfplain\nv2\tfcrash\n')
        self.shmap = self.t / 'shader_map.tsv'
        self.shmap.write_text('p\t0\tcompute\tccrash\ts\n')

    def tearDown(self): self.td.cleanup()

    def _run_build(self, extra_args=()):
        calls = []
        def fake_run(cmd, **kw):
            cmd_s = [str(c) for c in cmd]
            if 'metal-tt' in cmd_s and '-version' in cmd_s:
                return subprocess.CompletedProcess(cmd_s, 0, stdout='AIR-TT 32023.922\n')
            if 'metal-pack' in cmd_s:
                dst = Path(cmd_s[cmd_s.index('-o') + 1])
                dst.write_bytes(b'PACK' + b''.join(Path(p).read_bytes() for p in cmd_s if p.endswith('.mtl4a')))
                return subprocess.CompletedProcess(cmd_s, 0)
            if 'metal-tt' in cmd_s:
                oi = cmd_s.index('-o')
                cfg = json.loads(Path(cmd_s[oi - 1]).read_text())
                sfns = {s['label']: s for s in cfg.get('function_descriptors', {}).get('specialized_function_descriptors', ())}
                def sp_val(ref):
                    sd = sfns.get(ref.removeprefix('fnd:'))
                    if not sd: return None
                    for cv in sd.get('constant_values', ()):
                        if (cv.get('id') or {}).get('data') == po.abi.SPARSE_OFF_FC:
                            return (cv.get('value') or {}).get('data')
                    return None
                rpipes = [(p['vertex_function_descriptor'], p['fragment_function_descriptor'], sp_val(p['fragment_function_descriptor']))
                          for p in cfg.get('pipeline_descriptors', {}).get('render_pipeline_descriptors', ())]
                cpipes = [(p['compute_function_descriptor'], sp_val(p['compute_function_descriptor']))
                          for p in cfg.get('pipeline_descriptors', {}).get('compute_pipeline_descriptors', ())]
                calls.append((rpipes, cpipes))
                if any('fcrash_b' in f and sv is True for _, f, sv in rpipes) or any('ccrash_b' in c and sv is True for c, sv in cpipes):
                    if kw.get('stdout') is not None: kw['stdout'].write('air-tt: air-tt command failed\n')
                    return subprocess.CompletedProcess(cmd_s, 1)
                Path(cmd_s[oi + 1]).write_bytes(b'ARC' + json.dumps([rpipes, cpipes]).encode())
                return subprocess.CompletedProcess(cmd_s, 0)
            raise AssertionError(f'unexpected subprocess: {cmd_s}')
        out = io.StringIO()
        argv = ['--msl', str(self.lib), '--pairs', str(self.pairs), '--shader-map', str(self.shmap),
                '--out', str(self.out), '--work', str(self.work), '--platform', 'macos', '--gpu', 'g17g', '--os-min', '27.0', *extra_args]
        with mock.patch.object(po.subprocess, 'run', fake_run), contextlib.redirect_stdout(out):
            rc = po.main(argv)
        return rc, calls, out.getvalue()

    def test_recovers_base_and_compute_cross_batch_and_writes_matching_keys3(self):
        # Batch 1 has (v1,fok) + (v1,fcrash); batch 2 has (v2,fplain) + (v2,fcrash); compute batch has ccrash (1 pipeline).
        rc, calls, log = self._run_build(('--batch-size', '2', '--jobs', '1', '--base-jobs', '1'))
        self.assertEqual(rc, 0)
        self.assertNotIn('[RED]', log)
        self.assertFalse((self.out / 'rest_pairs.tsv').exists())
        self.assertIn('failed\t0 bases, 0 compute pipelines', (self.out / 'archive.tsv').read_text())
        # Batch 2 must skip crashing on (v2,fcrash) via cross-batch sparse_bad_fns: v2+fcrash is only ever compiled with dm_sparse_off=False.
        v2_fcrash_vals = [sv for rpipes, _ in calls for v, f, sv in rpipes if 'v2_bp' in v and 'fcrash_b' in f]
        self.assertEqual(v2_fcrash_vals, [False])
        # Compute batch of size 1 recovered via dm_sparse_off=False instead of raising IsolateFailed.
        ccrash_vals = [sv for _, cpipes in calls for c, sv in cpipes if 'ccrash_b' in c]
        self.assertEqual(ccrash_vals, [True, False])
        # DMPSOIX3 keys must match dm_sparse_off=True for (v1,fok) and dm_sparse_off=False for (v1,fcrash), (v2,fcrash), and ccrash.
        bases = [('v1_bp', 'main0', 'fok_b', 'main0'), ('v1_bp', 'main0', 'fcrash_b', 'main0'),
                 ('v2_bp', 'main0', 'fplain_b', 'main0'), ('v2_bp', 'main0', 'fcrash_b', 'main0')]
        computes = [('ccrash_b', 'main0')]
        fb_set = {('b', ('v1_bp', 'main0', 'fcrash_b', 'main0')), ('b', ('v2_bp', 'main0', 'fcrash_b', 'main0')), ('c', ('ccrash_b', 'main0'))}
        cmap = po.host_constants('macos', '27.0')
        want_keys = po.bundle_keys3(self.lib, bases, computes, cmap, sparse_off_false=fb_set)
        wrong_keys = po.bundle_keys3(self.lib, bases, computes, cmap)
        self.assertNotEqual(want_keys, wrong_keys)
        kdata = (self.out / 'applegpu_g17g.keys').read_bytes()
        self.assertEqual(kdata[:8], b'DMPSOIX3')
        self.assertEqual(list(struct.unpack(f'<{len(want_keys)}Q', kdata[16:])), want_keys)

    def test_legacy_failed_batch_retries_while_clean_batch_reuses(self):
        # Populate a clean build first, then simulate a pre-fallback cached failure in batch 1 only.
        self.pairs.write_text('v1\tfok\nv2\tfplain\n')
        rc, _, _ = self._run_build(('--batch-size', '1', '--no-compute'))
        self.assertEqual(rc, 0)
        # Replace batch 1's shader pair with fcrash and plant a legacy failed.applegpu_g17g.tsv without SPARSE_FALLBACK_TAG.
        self.pairs.write_text('v1\tfcrash\nv2\tfplain\n')
        b1 = self.work / 'batches.applegpu_g17g/00001'
        b1.mkdir(parents=True, exist_ok=True)
        cfg1 = po.script(self.lib, [('v1_bp', 'main0', 'fcrash_b', 'main0')], (), po.host_constants('macos', '27.0'))
        key1 = po.archive_key(cfg1, po.library_digest(self.lib, [('v1_bp', 'main0', 'fcrash_b', 'main0')], ()), 'applegpu_g17g', 'macos', '27.0', 'AIR-TT 32023.922')
        (b1 / 'applegpu_g17g.mtl4a').write_bytes(b'OLD')
        (b1 / 'key.applegpu_g17g').write_text(key1 + '\n')
        (b1 / 'failed.applegpu_g17g.tsv').write_text('base\tv1_bp\tmain0\tfcrash_b\tmain0\n')   # legacy format, no header
        (self.work / 'key.applegpu_g17g').unlink(missing_ok=True)
        (self.work / 'run.key').unlink(missing_ok=True)
        rc, calls, _ = self._run_build(('--batch-size', '1', '--no-compute'))
        self.assertEqual(rc, 0)
        # Only batch 1 (legacy failed) ran metal-tt; batch 2 (v2+fplain, clean) reused from cache!
        compiled_pairs = [(v, f) for rpipes, _ in calls for v, f, _ in rpipes]
        self.assertTrue(all('fcrash_b' in f for _, f in compiled_pairs), compiled_pairs)
        self.assertFalse((b1 / 'failed.applegpu_g17g.tsv').exists())
        self.assertEqual(po.read_sparse_fallback(b1, 'applegpu_g17g'), {('b', ('v1_bp', 'main0', 'fcrash_b', 'main0'))})

    def test_parallel_sparse_fallback_does_not_pollute_ever_clean_functions(self):
        # Batch 1 proves vshared_bp clean with fplain while Batch 2 (started concurrently, before seeing vshared_bp in ever_clean) recovers (vshared_bp, fcrash) with dm_sparse_off=False.
        # Batch 3 runs on worker 1 after Batch 1 finishes, releasing Batch 2's retry so Batch 4 (worker 2) starts strictly after both Batch 1 and Batch 2 update shared state:
        # vshared_bp must not stay in sparse_bad_fns ((vshared_bp, fok) uses dm_sparse_off=True), while fcrash_b must propagate ((v2_bp, fcrash) skips crashing and uses False).
        (self.lib / 'vshared_bp.metallib').write_bytes(metallib([('main0', ('dm_sparse_off',))]))
        (self.lib / 'vshared_b.json').write_text(json.dumps({'chain': CHAIN, 'entry': 'main0', 'pull': {'slot': 16}}))
        self.pairs.write_text('vshared\tfplain\nvshared\tfcrash\nv1\tfplain\nvshared\tfok\nv2\tfcrash\n')
        barrier = po.threading.Barrier(2, timeout=5)
        batch3_started, batch4_started = po.threading.Event(), po.threading.Event()
        calls = []
        def fake_run(cmd, **kw):
            cmd_s = [str(c) for c in cmd]
            if 'metal-tt' in cmd_s and '-version' in cmd_s:
                return subprocess.CompletedProcess(cmd_s, 0, stdout='AIR-TT 32023.922\n')
            if 'metal-pack' in cmd_s:
                dst = Path(cmd_s[cmd_s.index('-o') + 1])
                dst.write_bytes(b'PACK' + b''.join(Path(p).read_bytes() for p in cmd_s if p.endswith('.mtl4a')))
                return subprocess.CompletedProcess(cmd_s, 0)
            if 'metal-tt' in cmd_s:
                oi = cmd_s.index('-o')
                cfg = json.loads(Path(cmd_s[oi - 1]).read_text())
                sfns = {s['label']: s for s in cfg.get('function_descriptors', {}).get('specialized_function_descriptors', ())}
                def sp_val(ref):
                    sd = sfns.get(ref.removeprefix('fnd:'))
                    if not sd: return None
                    for cv in sd.get('constant_values', ()):
                        if (cv.get('id') or {}).get('data') == po.abi.SPARSE_OFF_FC:
                            return (cv.get('value') or {}).get('data')
                    return None
                rpipes = [(p['vertex_function_descriptor'], p['fragment_function_descriptor'], sp_val(p['vertex_function_descriptor']), sp_val(p['fragment_function_descriptor']))
                          for p in cfg.get('pipeline_descriptors', {}).get('render_pipeline_descriptors', ())]
                if any('vshared_bp' in v and ('fplain_b' in f or ('fcrash_b' in f and fv is True)) for v, f, _, fv in rpipes):
                    barrier.wait()
                if any('v1_bp' in v and 'fplain_b' in f for v, f, _, _ in rpipes):
                    batch3_started.set()
                    batch4_started.wait(timeout=5)
                if any('vshared_bp' in v and 'fcrash_b' in f and fv is False for v, f, _, fv in rpipes):
                    batch3_started.wait(timeout=5)
                if any('vshared_bp' in v and 'fok_b' in f for v, f, _, _ in rpipes):
                    batch4_started.set()
                calls.append(rpipes)
                if any('fcrash_b' in f and fv is True for _, f, _, fv in rpipes):
                    return subprocess.CompletedProcess(cmd_s, 1)
                Path(cmd_s[oi + 1]).write_bytes(b'ARC')
                return subprocess.CompletedProcess(cmd_s, 0)
            raise AssertionError(f'unexpected subprocess: {cmd_s}')
        argv = ['--msl', str(self.lib), '--pairs', str(self.pairs), '--out', str(self.out), '--work', str(self.work),
                '--platform', 'macos', '--gpu', 'g17g', '--os-min', '27.0', '--batch-size', '1', '--base-jobs', '2', '--no-compute']
        with mock.patch.object(po.subprocess, 'run', fake_run), contextlib.redirect_stdout(io.StringIO()):
            rc = po.main(argv)
        self.assertEqual(rc, 0)
        fok_vals = [(vv, fv) for rpipes in calls for v, f, vv, fv in rpipes if 'vshared_bp' in v and 'fok_b' in f]
        self.assertEqual(fok_vals, [(True, True)])
        v2_fcrash_vals = [fv for rpipes in calls for v, f, _, fv in rpipes if 'v2_bp' in v and 'fcrash_b' in f]
        self.assertEqual(v2_fcrash_vals, [False])


class IpaFallback(unittest.TestCase):
    """build_ipa.sh's own archive step with a pso_offline.py that fails: a [RED] line, no archive folder, and the build goes on (an optimization: the device builds the bases)"""

    def step(self, python, host_game=None, make_exit=0, selected_python=None, **extra):
        lines = (REPO / 'dm/ios/tools/build_ipa.sh').read_text().splitlines()
        i = next(n for n, ln in enumerate(lines) if ln.startswith('if [ "$GFXAPI" = nvn ] && [ -n "$GPUS" ]'))
        j = next(n for n, ln in enumerate(lines) if n > i and ln.startswith('else [ "$GFXAPI" != nvn ]'))
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'bin').mkdir(); stub = Path(d) / 'bin/python3'; stub.write_text('#!/bin/sh\n' + python); stub.chmod(0o755)
            (Path(d) / 'shader_pairs.tsv').write_text('v\tf\n')
            if host_game:
                host = Path(d) / f'dm/host/gen/{host_game}/dmhost'; host.parent.mkdir(parents=True); host.write_text('#!/bin/sh\nexit 0\n'); host.chmod(0o755)
                make = Path(d) / 'bin/make'; make.write_text('#!/bin/sh\nprintf "%s\\n" "$*" > "$W/make.args"\nexit ' + str(make_exit) + '\n'); make.chmod(0o755)
            env = dict({k: v for k, v in os.environ.items() if k not in ('DM_PSO_HOST', 'DM_PYTHON')}, PATH=f'{d}/bin:{os.environ["PATH"]}', W=d, GD=d, GAME='G', DM='dm', MSL_IOS='m', V='0', GPUS='g18p', GFXAPI='nvn', **extra)
            if selected_python is not None:
                selected = Path(d) / 'selected python'
                selected.write_text('#!/bin/sh\n' + selected_python)
                selected.chmod(0o755)
                env['DM_PYTHON'] = str(selected)
            if host_game: env['DM'] = str(Path(d) / 'dm')
            script = 'die() { echo "FAIL: $*"; exit 1; }\nt() { echo "$*"; }\nDM_PSO_IOS_MIN=\n' + '\n'.join(lines[i:j]) + '\nfi\necho "PSO=[$PSO]"\n[ -d "$W/build/ios/pso/bundle" ] && echo folder\n[ ! -f "$W/make.args" ] || cat "$W/make.args"\necho went on\n'
            return subprocess.run(['bash', '-c', 'set -u\n' + script], env=env, capture_output=True, text=True).stdout

    def test_failed_archive_is_a_warning(self):
        out = self.step('mkdir -p "$W/build/ios/pso/bundle"; echo half; exit 1\n')
        self.assertIn('[RED] pipeline archive: pso_offline.py failed', out); self.assertIn('PSO=[]', out); self.assertNotIn('folder', out); self.assertIn('went on', out)
        self.assertNotIn('FAIL', out)

    def test_archive_uses_the_packagers_python(self):
        out = self.step('echo system Python; exit 1\n',
                        selected_python='echo selected Python; mkdir -p "$W/build/ios/pso/bundle"\n')
        self.assertIn('selected Python', out)
        self.assertIn('folder', out)
        self.assertNotIn('system Python', out)

    def test_prewarm_host(self):   # DM_PSO_HOST names the Mac host the prewarm files are made with; none, or no host of this game in the tree: none, with a line saying how
        out = self.step('echo "ARGS $*"; exit 0\n', DM_PSO_HOST='/x/dmhost')
        self.assertIn('--prewarm-host /x/dmhost', out); self.assertNotIn('no Mac host', out)
        for setting in ('none', None):
            out = self.step('echo "ARGS $*"; exit 0\n', DM_PSO_HOST=setting) if setting else self.step('echo "ARGS $*"; exit 0\n')
            self.assertNotIn('--prewarm-host', out); self.assertIn('prewarm pipelines: no Mac host of this game', out); self.assertNotIn('FAIL', out)

    def test_made_archive_goes_into_the_app(self):
        out = self.step('mkdir -p "$W/build/ios/pso/bundle"; exit 0\n')
        self.assertNotIn('[RED]', out); self.assertIn('/build/ios/pso/bundle]', out); self.assertIn('folder', out)

    def test_current_per_game_host_is_discovered_without_the_old_stamp(self):
        out = self.step('echo "ARGS $*"; exit 0\n', host_game='G')
        self.assertIn('/dm/host/gen/G/dmhost', out); self.assertIn('GAME=G gen/G/dmhost', out)
        self.assertNotIn('no Mac host', out)
        out = self.step('echo "ARGS $*"; exit 0\n', host_game='other')
        self.assertNotIn('--prewarm-host', out); self.assertIn('no Mac host', out)
        out = self.step('mkdir -p "$W/build/ios/pso/bundle"; exit 0\n', host_game='G', make_exit=1)
        self.assertIn('prewarm pipelines: make', out); self.assertNotIn('--prewarm-host', out); self.assertIn('folder', out)


class Default(unittest.TestCase):
    """Which games get an iOS offline archive: build_ipa.sh's own line (game.py pso-gpus) defaults to none when DM_PSO_GPUS is unset,
    and validates and returns explicit DM_PSO_GPUS (including '' or 'none')."""

    def lines(self):
        lines = (REPO / 'dm/ios/tools/build_ipa.sh').read_text().splitlines()
        i = next(n for n, ln in enumerate(lines) if ln.startswith('PSO=;'))
        j = next(n for n in range(i, len(lines)) if lines[n].startswith('if [ "$GFXAPI" = nvn ]'))
        return 'die() { echo "FAIL: $*"; exit 1; }\nt() { echo "$*" >&2; }\n' + '\n'.join(lines[i:j])

    def gpus(self, **env):
        e = {k: v for k, v in os.environ.items() if k != 'DM_PSO_GPUS'}
        e.update(env, DM=str(REPO / 'dm'), GD=str(REPO / 'dm/games/01007EF00011E000'))
        r = subprocess.run(['bash', '-c', self.lines() + '\necho "$GPUS"'], env=e, capture_output=True, text=True)
        return r.stdout, r.stderr, r.returncode

    def test_build_ipa_sh_pso_gpus(self):
        out, err, rc = self.gpus()
        self.assertEqual((rc, out.strip(), err), (0, 'none', ''))
        for val in ('g17p', 'applegpu_g19p,g18p', 'none', ''):
            out, err, rc = self.gpus(DM_PSO_GPUS=val)
            self.assertEqual((rc, out.strip(), err), (0, val, ''), val)
        for bad in ('g19p none', 'g19p;id', 'g19p,', ',g19p', 'applegpu_none', 'g'):
            out, err, rc = self.gpus(DM_PSO_GPUS=bad)
            self.assertNotEqual(rc, 0, bad)
            self.assertIn('DM_PSO_GPUS', out + err, bad)

    def test_nsp_ios_gpus(self):
        nsp_spec = importlib.util.spec_from_file_location('build_ipa_from_nsp_pso_test', REPO / 'scripts/build_ipa_from_nsp.py')
        assert nsp_spec and nsp_spec.loader
        nsp = importlib.util.module_from_spec(nsp_spec)
        nsp_spec.loader.exec_module(nsp)
        for explicit, setting, want in [
            ('', '', 'none'), ('g17p', '', 'g17p'), ('none', '', 'none'), ('', 'g16p', 'g16p'),
            ('applegpu_g19p,g18p', '', 'applegpu_g19p,g18p'),
        ]:
            with self.subTest(gpu=explicit, setting=setting):
                self.assertEqual(nsp.ios_gpus((explicit or setting).strip()), want)
        for bad in ('g19p none', 'g19p;id', 'applegpu_none'):
            with self.subTest(bad_gpu=bad):
                with self.assertRaises(nsp.BuildError):
                    nsp.ios_gpus(bad)


class ArchiveTrim(unittest.TestCase):
    """Unit tests for dm/gfx/nvn/nvn_arch_trim.c and pso_offline.py's trim_state / trim_archive / reuse integration."""

    @staticmethod
    def _mtlb29(air_bytes=b'BC\xc0\xde' + b'A' * 252, tail=b'REFL_DATA_123456', ext_override=None, magic=b'MTLB\x01\x80\x02\x00\x09\x00', fn_extra=b''):
        pub, priv = b'PUB!', b'PRIV'
        rec_body = (tag(b'NAME', b'vs\0') + tag(b'OFFT', struct.pack('<QQQ', 0, 0, 0))
                    + tag(b'MDSZ', struct.pack('<Q', len(air_bytes))) + fn_extra + b'ENDT')
        fn_rec = struct.pack('<I', 4 + len(rec_body)) + rec_body
        fn_block = struct.pack('<I', 1) + fn_rec
        # Header extension: HSRP pointing at tail right after air_bytes
        ext_len = len(ext_override) if ext_override is not None else len(tag(b'HSRP', b'\0' * 16) + b'ENDT')
        fn_off = 88
        pub_off = fn_off + len(fn_block) + ext_len
        priv_off = pub_off + len(pub)
        air_off = priv_off + len(priv)
        tail_off = air_off + len(air_bytes)
        total = tail_off + len(tail)
        ext = ext_override if ext_override is not None else (tag(b'HSRP', struct.pack('<QQ', tail_off, len(tail))) + b'ENDT')
        head = magic + b'\0' * (16 - len(magic)) + struct.pack(
            '<9Q', total, fn_off, len(fn_rec), pub_off, len(pub), priv_off, len(priv), air_off, len(air_bytes),
        )
        return head + fn_block + ext + pub + priv + air_bytes + tail

    @classmethod
    def _archive(cls, libs, wrapped=False, extra_slice=b'', pad_byte=b'\0', extra_cmd=b'', note_owner=b'AIR_METALLIB', extra_seg=b'', swap_sects=False):
        def up16(v): return (v + 15) & ~15
        ncmds = 4 + bool(extra_cmd) + bool(extra_seg)
        seg_air_sz = 72
        seg_txt_sz = 72 + 2 * 80
        note_sz = 40
        sizeofcmds = seg_air_sz + seg_txt_sz + 2 * note_sz + len(extra_cmd) + len(extra_seg)
        hdr_end = 32 + sizeofcmds
        air_data_off = up16(hdr_end)
        note1_off = air_data_off                    # AIR_METALLIB: {table_off, count}
        note2_off = note1_off + 16                  # AIR_PIPELINE: {0, 0}
        table_off = note2_off + 16
        table_sz = len(libs) * 40
        air_data_sz = up16((table_off + table_sz) - air_data_off)
        vtx_off = air_data_off + air_data_sz
        vtx_bytes = b'\xde\xad\xbe\xef' * 4         # 16 bytes of GPU code
        libs_off = up16(vtx_off + len(vtx_bytes))
        cur = libs_off
        rows = bytearray()
        lib_blob = bytearray()
        for i, lib in enumerate(libs):
            pad = up16(cur) - cur
            if pad:
                lib_blob += pad_byte * pad
                cur += pad
            rows += bytes([i + 1]) * 16 + struct.pack('<QQ', cur, len(lib)) + b'\x55' * 8
            lib_blob += lib
            cur += len(lib)
        tail_pad = up16(cur) - cur
        if tail_pad:
            lib_blob += pad_byte * tail_pad
            cur += tail_pad
        img_sz = cur
        mh = struct.pack('<IiiIIIII', 0xFEEDFACF, 0, 0, 0xD, ncmds, sizeofcmds, 0, 0)
        seg_air = struct.pack('<II16sQQQQIIII', 0x19, seg_air_sz, b'__AIR_DATA', air_data_off, air_data_sz, air_data_off, air_data_sz, 0, 0, 0, 0)
        s_vtx = struct.pack('<16s16sQQIIIIIIII', b'__vertex', b'__TEXT', vtx_off, len(vtx_bytes), vtx_off, 4, 0, 0, 0, 0, 0, 0)
        s_lib = struct.pack('<16s16sQQIIIIIIII', b'__metallib', b'__TEXT', libs_off, len(lib_blob), libs_off, 4, 0, 0, 0, 0, 0, 0)
        sects = (s_lib + s_vtx) if swap_sects else (s_vtx + s_lib)
        seg_txt = struct.pack('<II16sQQQQIIII', 0x19, seg_txt_sz, b'__TEXT', vtx_off, img_sz - vtx_off, vtx_off, img_sz - vtx_off, 0, 0, 2, 0) + sects
        n1 = struct.pack('<II16sQQ', 0x31, note_sz, note_owner, note1_off, 16)
        n2 = struct.pack('<II16sQQ', 0x31, note_sz, b'AIR_PIPELINE', note2_off, 16)
        buf = bytearray(mh + seg_air + seg_txt + n1 + n2 + extra_cmd + extra_seg)
        buf += b'\0' * (air_data_off - len(buf))
        buf += struct.pack('<QQ', table_off, len(libs))
        buf += struct.pack('<QQ', 0, 0)
        buf += rows
        buf += b'\0' * (vtx_off - len(buf))
        buf += vtx_bytes
        buf += b'\0' * (libs_off - len(buf))
        buf += lib_blob
        assert len(buf) == img_sz
        img = bytes(buf)
        if not wrapped:
            return img
        slices = [img, libs[0]]
        if extra_slice:
            slices.append(extra_slice)
        off = up16(8 + 20 * len(slices))
        fat = bytearray(struct.pack('>II', 0xCBFEBABE, len(slices)))
        body = bytearray()
        for s in slices:
            fat += struct.pack('>IIIII', 0, 0, off, len(s), 4)
            body += s
            off += len(s)
        fat += b'\0' * (up16(len(fat)) - len(fat))
        return bytes(fat + body)

    def _lib(self):
        lib = po.native_c.load(po.ARCH_TRIM)
        if lib is None:
            self.skipTest('no C compiler for nvn_arch_trim.c')
        lib.arch_trim.argtypes = (po.ctypes.c_char_p, po.ctypes.c_char_p)
        lib.arch_trim.restype = po.ctypes.c_char_p
        return lib

    def test_arch_trim_strips_air_and_wrapper(self):
        lib = self._lib()
        l1 = self._mtlb29(b'BC\xc0\xde' + b'X' * 508, b'REFLECTION_ONE!!')
        layr = tag(b'LAYR', b'\x21')   # the Metal compiler's tag of a vertex function that writes render_target_array_index
        l2 = self._mtlb29(b'BC\xc0\xde' + b'Y' * 1020, b'REFLECTION_TWO!!', fn_extra=layr)
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            for wrapped in (False, True):
                src = td / f'in_{int(wrapped)}.mtl4a'
                dst = td / f'out_{int(wrapped)}.mtl4a'
                src.write_bytes(self._archive([l1, l2], wrapped=wrapped))
                why = lib.arch_trim(os.fsencode(src), os.fsencode(dst))
                self.assertIsNone(why, f'wrapped={wrapped}: {why}')
                self.assertTrue(dst.is_file())
                self.assertTrue(po.macho_offsets_ok(dst))
                out = dst.read_bytes()
                self.assertEqual(struct.unpack_from('<I', out, 0)[0], 0xFEEDFACF)   # bare GPU image
                self.assertLess(len(out), src.stat().st_size - 1400)
                # Both trimmed libraries have 16 zero bytes of AIR, shifted HSRP offsets, and intact reflection tails.
                self.assertIn(b'REFLECTION_ONE!!', out)
                self.assertIn(b'REFLECTION_TWO!!', out)
                self.assertNotIn(b'XXXX', out)
                self.assertNotIn(b'YYYY', out)
                self.assertEqual(out.count(layr + b'ENDT'), 1)
                # Verify AIR_METALLIB table entries point at valid 16-byte-aligned MTLB headers with air_size == 16.
                ncmds = struct.unpack_from('<I', out, 16)[0]
                pos = 32
                table_off = count = 0
                for _ in range(ncmds):
                    cmd, cmdsize = struct.unpack_from('<II', out, pos)
                    if cmd == 0x31:
                        owner, noff, _ = struct.unpack_from('<16sQQ', out, pos + 8)
                        if owner.rstrip(b'\0') == b'AIR_METALLIB':
                            table_off, count = struct.unpack_from('<QQ', out, noff)
                    pos += cmdsize
                self.assertEqual(count, 2)
                for idx, want_tail in enumerate((b'REFLECTION_ONE!!', b'REFLECTION_TWO!!')):
                    loff, lsz = struct.unpack_from('<QQ', out, table_off + idx * 40 + 16)
                    self.assertEqual(loff % 16, 0)
                    sz, fn, fn_sz, pub, pub_sz, priv, priv_sz, air, air_sz = struct.unpack_from('<9Q', out, loff + 16)
                    self.assertEqual(sz, lsz)
                    self.assertEqual(air_sz, 16)
                    self.assertEqual(out[loff + air:loff + air + 16], b'\0' * 16)
                    self.assertEqual(out[loff + air + 16:loff + sz], want_tail)

    def test_arch_trim_refuses_unexpected_layouts(self):
        lib = self._lib()
        good = self._mtlb29()
        # Extension list whose uint64 size wraps around to hit h->size if addition is unchecked.
        base_tail = 88 + 4 + (4 + 6 + 3 + 6 + 24 + 6 + 8 + 4) + (6 + 16 + 6 + 16 + 4) + 4 + 4 + 256
        wrap_ext = (tag(b'HSRP', struct.pack('<QQ', base_tail, (1 << 64) - 8))
                    + tag(b'HDYN', struct.pack('<QQ', base_tail - 8, 24)) + b'ENDT')
        cases = [
            ('too_short', b'MTLB'),
            ('bad_container', b'CAFEBABE' + b'\0' * 64),
            ('unknown_slice', self._archive([good], wrapped=True, extra_slice=b'JUNK' * 16)),
            ('two_gpu_slices', self._archive([good], wrapped=True, extra_slice=self._archive([good]))),
            ('unknown_cmd', self._archive([good], extra_cmd=struct.pack('<II', 0x2, 8))),
            ('unknown_note', self._archive([good], note_owner=b'AIR_UNKNOWN')),
            ('swapped_sections', self._archive([good], swap_sects=True)),
            ('wrong_mtlb_ver', self._archive([self._mtlb29(magic=b'MTLB\x01\x80\x02\x00\x08\x00')])),
            ('unknown_fn_tag', self._archive([self._mtlb29(fn_extra=tag(b'ZZZZ', b'\0'))])),
            ('unknown_ext_tag', self._archive([self._mtlb29(ext_override=tag(b'ZZZZ', b'\0') + b'ENDT')])),
            ('list_overflow_wrap', self._archive([self._mtlb29(ext_override=wrap_ext)])),
            ('nonzero_tail_pad', self._archive([self._mtlb29(b'BC\xc0\xde' + b'A' * 253, b'T')], pad_byte=b'\x01')),
        ]
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            for name, payload in cases:
                with self.subTest(case=name):
                    src, dst = td / f'{name}.mtl4a', td / f'{name}.out'
                    src.write_bytes(payload)
                    why = lib.arch_trim(os.fsencode(src), os.fsencode(dst))
                    self.assertIsNotNone(why, name)
                    self.assertFalse(dst.exists(), name)

    def test_trim_state_and_published_parts(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('DM_PSO_ARCH_TRIM', None)
            self.assertEqual(po.trim_state('ios'), '')
            mac_trim = po.trim_state('macos')
            self.assertTrue(mac_trim.startswith('trim-'))
        with mock.patch.dict(os.environ, {'DM_PSO_ARCH_TRIM': '0'}):
            self.assertEqual(po.trim_state('macos'), '')
        self._lib()
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            out, work = td / 'out', td / 'work'
            out.mkdir(); work.mkdir()
            src, dst = td / 'a.mtl4a', out / 'applegpu_g16s.mtl4a'
            src.write_bytes(self._archive([self._mtlb29()], wrapped=True))
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop('DM_PSO_ARCH_TRIM', None)
                self.assertFalse(po.trim_archive(src, dst, 'ios'))
                self.assertTrue(po.trim_archive(src, dst, 'macos'))
                self.assertLess(dst.stat().st_size, src.stat().st_size)
                po.parts_record(work, 'applegpu_g16s').write_text(po.parts_text(1, trim=mac_trim))
                self.assertEqual(po.published_parts(out, work, 'applegpu_g16s', trim=mac_trim), [dst])
                # Toggling trim off or changing trimmer digest invalidates published_parts reuse.
                self.assertEqual(po.published_parts(out, work, 'applegpu_g16s', trim=''), [])
                self.assertEqual(po.published_parts(out, work, 'applegpu_g16s', trim='trim-other'), [])
            with mock.patch.dict(os.environ, {'DM_PSO_ARCH_TRIM': '0'}):
                self.assertFalse(po.trim_archive(src, td / 'disabled.mtl4a', 'macos'))


if __name__ == '__main__':
    unittest.main()
