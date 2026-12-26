"""Compiler changes must invalidate every cache that can restore compiled shader libraries.
Exercise the builder's real key/restore functions without game files or Xcode.
"""
import ast
import collections
import concurrent.futures as cf
import contextlib
import errno
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
from typing import Any
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
TOOLS = REPO / 'dm/gfx/tools'
sys.path.insert(0, str(TOOLS))
import dmsh_chain  # noqa: E402
import dmsh_mtlcache  # noqa: E402
import dmsh_rewrite  # noqa: E402
import dmsh_rt_compile  # noqa: E402
import shader_cache  # noqa: E402
sys.path.insert(0, str(REPO / 'dm/tools'))
import romfs  # noqa: E402
import shader_lib  # noqa: E402

spec = importlib.util.spec_from_file_location('nsp_toolchain_cache', REPO / 'scripts/build_ipa_from_nsp.py')
assert spec and spec.loader
nsp = importlib.util.module_from_spec(spec); spec.loader.exec_module(nsp)


class ShaderCache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.ns: dict[str, Any] = dict(hashlib=hashlib, os=os, errno=errno, sys=sys, json=json, re=re, threading=threading,
                       subprocess=subprocess, dmsh_chain=dmsh_chain, SPIRV_CROSS='converter',
                       XC=['--msl'], MAC_RECORD='mac flags', IOSOUT=None, TARGETS={'mac'},
                       ios_metal=types.SimpleNamespace(RECORD='ios flags'), METAL_FP='tested Metal and SDK',
                       FACTS={}, MAP_ROWS={}, MAP_CONFLICT_ROWS={}, CODE_FP='source', PROFILE_ROWS=b'', PAIRS={},
                       BF_WANT=set(), STORE=shader_cache.Store(root / 'cas.db'), out=str(root / 'out'),
                       CHAIN='test-chain', clone=shutil.copyfile, shader_rule_source=lambda name: b'',
                       STAGE='stage/test', STAGE_DIR={}, want=set(), OUT_KEY=re.compile(r'([0-9a-f]{16})_b'), OLD_IMAGE={}, shader_lib=shader_lib, romfs=romfs, shutil=shutil,
                       STAMP_BEFORE={'mac': None}, INPUTS='inputs', dmsh_rt_compile=dmsh_rt_compile, BUILD_RT=False, RT_KEYS=set())
        (root / 'out').mkdir()
        names = {'tool_fingerprint', 'shader_key', 'cache_path', 'cache_outputs', 'restore_cache', 'publish_cache', 'atomic_json', 'cache_meta_path',
                 'vs_pad', 'partner_inputs', 'label_dir', 'stage_dir', 'output', 'commit', 'publish_library', 'owned_output', 'submit', 'results'}
        tree = ast.parse((TOOLS / 'dmsh_build.py').read_text())
        self.tree = tree
        nodes: list[ast.stmt] = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
        self.assertEqual({n.name for n in nodes if isinstance(n, ast.FunctionDef)}, names)
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(TOOLS / 'dmsh_build.py'), 'exec'), self.ns)

    def digest(self):
        with mock.patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, 'same revision', '')):
            self.ns['TOOL_FP'] = self.ns['tool_fingerprint']().encode()
        return self.ns['shader_key']('key', 'shader', b'original shader')

    def test_shader_no_opt_changes_only_the_listed_shaders_key(self):
        before = self.digest(); other = self.ns['shader_key']('other', 'shader', b'original shader')
        self.ns['NO_OPT'] = {'key'}
        self.assertNotEqual(self.digest(), before)
        self.assertEqual(self.ns['shader_key']('other', 'shader', b'original shader'), other)

    def test_matching_shader_survives_a_chain_change(self):
        root = Path(self.tmp.name) / 'generations'
        digest = self.digest()
        old = shader_cache.for_chain(root, '111111111111')
        for ext, data in [('json', b'{"chain":"old"}'), ('metal', b'MSL'), ('metallib', b'library')]:
            old.put(f'shader/{digest}/mac/key_b.{ext}', data)
        old.put('metallib/mac/base.metallib', b'library')
        old.put('metallib/mac/unused.metallib', b'unused')
        old.close()
        current = shader_cache.for_chain(root, '222222222222')
        current.put('metallib/mac/side.metallib', b'side')
        self.ns.update(STORE=current, CHAIN='new')
        try:
            for field, changed in [('CODE_FP', 'changed translator'), ('METAL_FP', 'other compiler'), ('PROFILE_ROWS', b'other profile')]:
                with mock.patch.dict(self.ns, {field: changed}):
                    self.assertFalse(self.ns['restore_cache']('key', self.digest()))
            self.assertTrue(self.ns['restore_cache']('key', self.digest()))
            out = Path(self.ns['out'])
            self.assertEqual(json.loads((out / 'key_b.json').read_text()), {'chain': 'new'})
            self.assertEqual((out / 'key_b.metallib').read_bytes(), b'library')
        finally: current.close()
        shader_cache.drop_generations(root, '222222222222')
        local = shader_cache.for_chain(root, '222222222222')
        self.addCleanup(local.close)
        self.assertEqual(local.get(f'shader/{digest}/mac/key_b.metal'), b'MSL')
        self.assertEqual(local.get('metallib/mac/base.metallib'), b'library')
        self.assertFalse(local.has('metallib/mac/unused.metallib'))

    def test_typed_output_location_is_decided_again_on_restore(self):
        out = Path(self.ns['out'])
        (out / 'key_b.metal').write_text('MSL')
        (out / 'key_b.metallib').write_bytes(b'base')
        reflection = out / 'key_b.json'
        reflection.write_text(json.dumps({'stage': 'ps', 'entry_u': 'main0_u', 'entry_u_side': True}))
        self.ns['publish_cache']('key', 'digest', 'rule', 'source')
        reflection.unlink()
        self.assertTrue(self.ns['restore_cache']('key', 'digest'))
        # If ps_libraries falls back to the base, its empty result must leave main0_u there.
        self.assertEqual(json.loads(reflection.read_text()), {'stage': 'ps', 'entry_u': 'main0_u'})

    def test_return_to_tested_compiler_does_not_restore_override_libraries(self):
        for ios in (False, True):
            with self.subTest(ios=ios):
                ios_dir = Path(self.tmp.name) / 'ios'
                self.ns['IOSOUT'] = str(ios_dir) if ios else None
                self.ns['TARGETS'] = {'mac', 'ios'} if ios else {'mac'}
                if ios: ios_dir.mkdir(exist_ok=True)
                self.ns['METAL_FP'] = 'override Metal and SDK'
                old = self.digest()
                for target in ('mac', 'ios') if ios else ('mac',):
                    d = self.ns['cache_path'](old) + '/' + target
                    self.ns['STORE'].put(d + '/key_b.metallib', b'untested compiled library')
                    self.ns['STORE'].put(d + '/key_b.json', b'{}')
                    if target == 'mac': self.ns['STORE'].put(d + '/key_b.metal', b'MSL')
                self.assertTrue(self.ns['restore_cache']('key', old))
                self.ns['METAL_FP'] = 'tested Metal and SDK'
                self.assertFalse(self.ns['restore_cache']('key', self.digest()))

    def test_unchanged_compiler_reuses_key(self):
        self.assertEqual(self.digest(), self.digest())

    def test_ios_cache_restores_analysis_files_and_geometry_without_mac_libraries(self):
        self.ns.update(TARGETS={'ios'}, IOSOUT=str(Path(self.tmp.name) / 'ios'))
        mac, ios = Path(self.ns['out']), Path(self.ns['IOSOUT']); ios.mkdir()
        # Geometry's side outputs are restored; vertex and fragment side libraries are regenerated from the base MSL.
        expected = {}
        for suffix in ('_b', '_bg0', '_bg1', '_bg2', '_bg3', '_bg4', '_bgv', '_bl0', '_bl1', '_bl3'):
            for d, extensions in ((mac, ('.metal', '.json')), (ios, ('.metallib', '.json'))):
                for ext in extensions:
                    p = d / ('key' + suffix + ext)
                    p.write_text(json.dumps({'chain': 'test-chain', 'stage': 'gs'}, indent=1) if ext == '.json' else suffix + ext)
                    expected[p] = p.read_bytes()
        self.ns['publish_cache']('key', 'digest', 'rule', 'source')
        for p in expected: p.unlink()
        self.assertTrue(self.ns['restore_cache']('key', 'digest'))
        self.assertEqual({p: p.read_bytes() for p in expected}, expected)
        self.assertEqual(list(mac.glob('*.metallib')), [])
        # A later dual-target run needs the missing Mac libraries, rather than accepting analysis files as a Mac hit.
        self.ns['TARGETS'] = {'mac', 'ios'}
        self.assertFalse(self.ns['restore_cache']('key', 'digest'))

    def test_an_entry_pruned_during_a_restore_is_a_miss(self):   # another build sharing the cache removed it after the look at its names
        root = self.ns['cache_path']('digest')
        for name, data in (('key_b.json', b'{}'), ('key_b.metal', b'MSL'), ('key_b.metallib', b'library')): self.ns['STORE'].put(f'{root}/mac/{name}', data)
        real = self.ns['STORE'].get
        self.ns['STORE'].get = lambda name: None if name.endswith('key_b.json') else real(name)
        self.addCleanup(lambda: setattr(self.ns['STORE'], 'get', real))
        self.assertFalse(self.ns['restore_cache']('key', 'digest'))

    def test_cache_without_analysis_source_is_a_miss(self):
        self.ns.update(TARGETS={'ios'}, IOSOUT=str(Path(self.tmp.name) / 'ios'))
        root = self.ns['cache_path']('digest')
        for label in ('mac', 'ios'): self.ns['STORE'].put(f'{root}/{label}/key_b.json', b'{}')
        self.ns['STORE'].put(f'{root}/ios/key_b.metallib', b'library')
        self.assertFalse(self.ns['restore_cache']('key', 'digest'))

    def test_dual_target_cache_restores_only_requested_ios_libraries(self):
        root = self.ns['cache_path']('digest')
        for label in ('mac', 'ios'):
            self.ns['STORE'].put(f'{root}/{label}/key_b.json', b'{}')
            self.ns['STORE'].put(f'{root}/{label}/key_b.metallib', label.encode())
        self.ns['STORE'].put(f'{root}/mac/key_b.metal', b'MSL')
        self.ns.update(TARGETS={'ios'}, IOSOUT=str(Path(self.tmp.name) / 'ios'))
        Path(self.ns['IOSOUT']).mkdir()
        self.assertTrue(self.ns['restore_cache']('key', 'digest'))
        self.assertEqual((Path(self.ns['out']) / 'key_b.metal').read_text(), 'MSL')
        self.assertFalse((Path(self.ns['out']) / 'key_b.metallib').exists())

    def selected_keys(self, want, locations, pairs):
        functions: list[ast.stmt] = [n for n in self.tree.body if isinstance(n, ast.FunctionDef) and n.name == 'build_keys']
        self.assertEqual(len(functions), 1, 'the partial build needs its paired-pixel dependency selection')
        exec(compile(ast.Module(body=functions, type_ignores=[]), str(TOOLS / 'dmsh_build.py'), 'exec'), self.ns)
        return self.ns['build_keys'](want, locations, pairs)

    def test_partial_selection_adds_known_pairs_and_full_selection_keeps_every_shader(self):
        locations = {'vertex': None, 'pixel': None, 'other': None}
        pairs = {'vertex': {'pixel', 'not-in-package'}}
        self.assertEqual(self.selected_keys({'vertex'}, locations, pairs), ['pixel', 'vertex'])
        self.assertEqual(self.selected_keys(set(), locations, pairs), ['other', 'pixel', 'vertex'])

    def test_partial_cleanup_removes_dependency_outputs_before_rebuilding(self):
        vertex, pixel, other = '1' * 16, '2' * 16, '3' * 16
        locations, pairs = dict.fromkeys((vertex, pixel, other)), {vertex: {pixel}}
        self.selected_keys({vertex}, locations, pairs)
        out = Path(self.ns['out'])
        for key in locations: (out / (key + '_b.metal')).write_text('stale source')
        (out / (pixel + '_bf.metallib')).write_bytes(b'stale dependency variant')
        # Execute the real selection and cleanup block, stopping before temporary jobs or tools start.
        start = next(i for i, n in enumerate(self.tree.body) if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'keys' for t in n.targets))
        end = next(i for i, n in enumerate(self.tree.body) if i > start and isinstance(n, ast.FunctionDef) and n.name == 'sweep_work')   # not the sweep of the working folders
        self.ns.update(want={vertex}, loc=locations, PAIRS=pairs, INPUTS='inputs', SOURCE_ONLY=False)
        exec(compile(ast.Module(body=self.tree.body[start:end], type_ignores=[]), str(TOOLS / 'dmsh_build.py'), 'exec'), self.ns)
        self.assertEqual(self.ns['want'], {vertex, pixel})
        self.assertFalse((out / (vertex + '_b.metal')).exists())
        self.assertFalse((out / (pixel + '_b.metal')).exists())
        self.assertFalse((out / (pixel + '_bf.metallib')).exists())
        self.assertEqual((out / (other + '_b.metal')).read_text(), 'stale source')

    def test_missing_paired_pixel_source_cannot_publish_a_vertex_cache_entry(self):
        out = Path(self.ns['out'])
        self.ns['PAIRS'] = {'vertex': {'available-pixel', 'missing-pixel'}}
        (out / 'available-pixel_b.metal').write_text('one dependency is present')
        (out / 'vertex_b.metal').write_text('un-padded vertex')
        (out / 'vertex_b.metallib').write_bytes(b'un-padded library')
        (out / 'vertex_b.json').write_text(json.dumps({'stage': 'vs', 'vs_pad': []}))
        self.ns['publish_cache']('vertex', 'digest', 'rule', 'source')
        self.assertFalse(self.ns['STORE'].has(self.ns['cache_meta_path']('vertex')))
        self.assertFalse(self.ns['restore_cache']('vertex', 'digest'))

    def test_vertex_only_request_retains_padding_on_subsequent_full_cache_reuse(self):
        vertex, pixel = '1' * 16, '2' * 16   # lexical order puts the vertex first; the real phase ordering must put its pixel first.
        locations, pairs = dict.fromkeys((vertex, pixel)), {vertex: {pixel}}
        keys = self.selected_keys({vertex}, locations, pairs)
        self.ns['PAIRS'] = pairs
        out, built = Path(self.ns['out']), []
        vertex_source = ('struct main0_out\n{\n    float4 value [[user(locn0)]];\n};\n'
                         'vertex main0_out main0()\n{\n    main0_out out = {};\n    return out;\n}\n')
        pixel_source = 'struct main0_in\n{\n    float4 value [[user(locn7)]];\n};\n'

        def finish_key(key):
            built.append(key)
            if key == pixel: src, refl = pixel_source, {'stage': 'ps'}
            else:
                src, padded = self.ns['vs_pad'](key, vertex_source)
                refl = {'stage': 'vs', 'vs_pad': padded}
            (out / (key + '_b.metal')).write_text(src)
            # Substitute only the Metal compiler; selection, padding, publication and restoration are the real builder functions.
            (out / (key + '_b.metallib')).write_bytes(b'compiled:' + src.encode())
            (out / (key + '_b.json')).write_text(json.dumps(refl))
            self.ns['publish_cache'](key, key + '-digest', 'rule', 'source')
            return key, 'ok', '', refl

        # the batches, then the loop that translates and finishes them (the translator and fin substituted)
        start = next(i for i, n in enumerate(self.tree.body) if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'batches' for t in n.targets))
        end = next(i for i, n in enumerate(self.tree.body) if i > start and isinstance(n, ast.Try)) + 1
        work = Path(self.tmp.name) / 'work'
        def translate(batch): work.mkdir(exist_ok=True); return str(work)
        self.ns.update(cf=cf, NJ=1, BATCH=1, keys=keys, fin=lambda key, wb: finish_key(key), translate=translate, px=None)   # finished in threads (DMSH_PROCS=0)
        exec(compile(ast.Module(body=self.tree.body[start:end], type_ignores=[]), str(TOOLS / 'dmsh_build.py'), 'exec'), self.ns)
        self.assertEqual(built, [pixel, vertex])
        self.assertIn('dm_pad7 [[user(locn7)]]', (out / (vertex + '_b.metal')).read_text())
        expected = {p.name: json.loads(p.read_text()) if p.suffix == '.json' else p.read_bytes() for p in out.iterdir()}
        for path in out.iterdir(): path.unlink()
        # A later full build restores the vertex before the pixel, as the cache lookup loop does.
        for key in self.selected_keys(set(), locations, pairs):
            self.assertTrue(self.ns['restore_cache'](key, key + '-digest'))
        self.assertEqual({p.name: json.loads(p.read_text()) if p.suffix == '.json' else p.read_bytes() for p in out.iterdir()}, expected)
        self.assertEqual(json.loads((out / (vertex + '_b.json')).read_text())['vs_pad'], [7])


    def test_finished_shaders_leave_the_disk_and_the_image_holds_them(self):
        # commit moves a finished shader's files into the cache's stage; output reads them back; publish_library writes the image and removes the folder and the stage
        out, a, b = Path(self.ns['out']), '1' * 16, '2' * 16
        for key in (a, b):
            (out / (key + '_b.metal')).write_text(key + ' source'); (out / (key + '_b.metallib')).write_bytes(key.encode())
        (out / (a + '_b.metal.tmp-1-2')).write_text('a write in progress')   # not a finished file: stays
        self.ns['commit'](a)
        self.assertEqual(sorted(p.name for p in out.iterdir()), sorted([a + '_b.metal.tmp-1-2', b + '_b.metal', b + '_b.metallib']))
        self.assertEqual(self.ns['output']('mac', a + '_b.metal'), (a + ' source').encode())   # from the stage
        self.assertEqual(self.ns['output']('mac', b + '_b.metal'), (b + ' source').encode())   # still on disk
        self.assertIsNone(self.ns['output']('mac', '3' * 16 + '_b.metal'))
        (out / 'inputs.tsv').write_text('game\tid\ninputs\tinputs\n')
        self.ns['publish_library']('mac')
        self.assertFalse(out.exists())
        self.assertEqual(self.ns['STORE'].names('stage/'), set())
        img = shader_lib.view(out)
        self.assertEqual(sorted(p.name for p in img.iterdir()), sorted([a + '_b.metal', a + '_b.metallib', b + '_b.metal', b + '_b.metallib', 'inputs.tsv']))
        self.assertEqual((img / (a + '_b.metallib')).read_bytes(), a.encode())

    def test_a_stage_the_cache_cannot_take_leaves_every_file_on_disk(self):   # a full drive: the stage's batch is rolled back, earlier writes too, so none of its files may go
        out, key = Path(self.ns['out']), '1' * 16
        (out / (key + '_b.json')).write_text('{}'); (out / (key + '_b.metallib')).write_bytes(os.urandom(200000))
        store = self.ns['STORE']; store.put('before', b'0')
        n = store.db.execute('PRAGMA page_count').fetchone()[0]; store.db.execute(f'PRAGMA max_page_count={n + 2}')
        with mock.patch('builtins.print'): self.ns['commit'](key)
        self.assertTrue(store.full); self.assertEqual(store.names('stage/'), set())
        self.assertEqual(sorted(p.name for p in out.iterdir()), [key + '_b.json', key + '_b.metallib'])
        (out / 'inputs.tsv').write_text('game\tid\ninputs\tinputs\n')
        self.ns['publish_library']('mac')
        self.assertEqual(sorted(p.name for p in shader_lib.view(out).iterdir()), sorted([key + '_b.json', key + '_b.metallib', 'inputs.tsv']))

    def test_first_build_preserves_deduplication_from_staging_to_image(self):
        out = Path(self.ns['out']); payload = b'compiled library' * 1024
        names = [f'{i:016x}_b.metallib' for i in range(12)]
        for name in names:
            (out / name).write_bytes(payload)
            self.ns['commit'](name.split('_')[0])
        store = self.ns['STORE']
        self.assertEqual(store.db.execute('SELECT count(*) FROM blob').fetchone()[0], 1)
        real_get, gets = store.get, []
        def counted_get(name): gets.append(name); return real_get(name)
        with mock.patch.object(store, 'get', side_effect=counted_get):
            self.ns['publish_library']('mac')
        self.assertEqual(len(gets), 1, 'duplicate staged blobs must not be fetched more than once')
        image = romfs.Image(shader_lib.image_of(str(out)))
        self.assertEqual(len({image.entry(image.find(n))[:2] for n in names}), 1,
                         'publishing must not expand one staged blob into a copy per shader key')
        for name in names: self.assertEqual((shader_lib.view(out) / name).read_bytes(), payload)
        self.assertFalse(out.exists())
        self.assertEqual(store.names('stage/'), set())

    def test_disk_override_and_partial_build_keep_remaining_sharing(self):
        out = Path(self.ns['out']); payload = b'compiled library' * 256
        a, b, c = '1' * 16, '2' * 16, '3' * 16
        for key in (a, b, c):
            (out / f'{key}_b.metallib').write_bytes(payload)
            self.ns['commit'](key)
        (out / f'{a}_b.metallib').write_bytes(b'disk override')
        self.ns['publish_library']('mac')
        img_path = shader_lib.image_of(str(out))
        image = romfs.Image(img_path)
        self.assertEqual(image.entry(image.find(f'{b}_b.metallib'))[:2], image.entry(image.find(f'{c}_b.metallib'))[:2])
        self.assertNotEqual(image.entry(image.find(f'{a}_b.metallib'))[:2], image.entry(image.find(f'{b}_b.metallib'))[:2])
        self.assertEqual((shader_lib.view(out) / f'{a}_b.metallib').read_bytes(), b'disk override')
        out.mkdir()
        self.ns.update(want={a}, OLD_IMAGE={'mac': romfs.Path(img_path)}, STAMP_BEFORE={'mac': 'inputs'}, INPUTS='inputs')
        (out / f'{a}_b.metallib').write_bytes(b'rebuilt a'); self.ns['commit'](a)
        self.ns['publish_library']('mac')
        image = romfs.Image(img_path)
        self.assertEqual(image.entry(image.find(f'{b}_b.metallib'))[:2], image.entry(image.find(f'{c}_b.metallib'))[:2])
        self.assertEqual((shader_lib.view(out) / f'{a}_b.metallib').read_bytes(), b'rebuilt a')
        self.assertEqual((shader_lib.view(out) / f'{b}_b.metallib').read_bytes(), payload)

    def test_partial_build_keeps_the_image_less_the_keys_it_builds(self):
        out, built, kept = Path(self.ns['out']), '1' * 16, '2' * 16
        shader_lib.write({built + '_b.metal': b'old', built + '_bf.metallib': b'old variant', kept + '_b.metal': b'kept', 'inputs.tsv': b'game\tid\ninputs\told\n'},
                         shader_lib.image_of(str(out)))
        self.ns.update(want={built}, OLD_IMAGE={'mac': romfs.Path(shader_lib.image_of(str(out)))}, STAMP_BEFORE={'mac': 'old'}, INPUTS='new')
        self.assertIsNone(self.ns['output']('mac', built + '_b.metal'), 'a key this build makes has no older outputs')
        self.assertEqual(self.ns['output']('mac', kept + '_b.metal'), b'kept')
        (out / (built + '_b.metal')).write_text('new'); self.ns['commit'](built)
        self.ns['publish_library']('mac')
        img = shader_lib.view(out)
        self.assertEqual({p.name: p.read_bytes() for p in img.iterdir()}, {built + '_b.metal': b'new', kept + '_b.metal': b'kept'})   # the old variant and the stale stamp are gone

    def test_an_image_that_cannot_be_written_leaves_a_whole_folder(self):
        out, key = Path(self.ns['out']), '1' * 16
        (out / (key + '_b.metal')).write_text('source'); self.ns['commit'](key)
        self.ns['shader_lib'] = types.SimpleNamespace(image_of=shader_lib.image_of, write=mock.Mock(side_effect=OSError('No space left on device')))
        self.ns['publish_library']('mac')
        self.assertEqual((out / (key + '_b.metal')).read_text(), 'source')
        self.assertFalse(os.path.exists(shader_lib.image_of(str(out))))

    def test_full_disk_during_full_publish_skips_folder_unpack_unlinks_stamp_and_exits_once(self):
        out, key = Path(self.ns['out']), '1' * 16
        (out / (key + '_b.metal')).write_text('source')
        self.ns['commit'](key)
        (out / dmsh_chain.STAMP).write_text('game\tid\ninputs\tinputs\n')
        store = self.ns['STORE']
        for name, data in ((key + '_b.metal', b'source'), (key + '_b.json', b'{"chain":"old"}'), (key + '_b.metallib', b'compiled')):
            store.put(f'shader/d/mac/{name}', data)
        self.ns['shader_lib'] = types.SimpleNamespace(image_of=shader_lib.image_of, write=mock.Mock(side_effect=OSError(errno.ENOSPC, 'No space left on device')))
        output = io.StringIO()
        with mock.patch.object(store, 'to_file') as to_file, contextlib.redirect_stdout(output):
            with self.assertRaises(SystemExit) as raised: self.ns['publish_library']('mac')
        to_file.assert_not_called()
        self.assertEqual(output.getvalue(), '')
        self.assertNotEqual(raised.exception.code, 0)
        self.assertEqual(str(raised.exception.code).count('[RED]'), 1)
        self.assertIn(shader_lib.image_of(str(out)), str(raised.exception.code))
        self.assertIn('No space left on device', str(raised.exception.code))
        self.assertIn('free space on the drive and build again', str(raised.exception.code))
        self.assertFalse((out / dmsh_chain.STAMP).exists())
        self.assertFalse((out / (key + '_b.metal')).exists())
        self.assertEqual(store.get(f'stage/test/mac/{key}_b.metal'), b'source')
        store.delete_prefix('stage/test/')
        self.assertTrue(self.ns['restore_cache'](key, 'd'))
        self.assertEqual((out / (key + '_b.metallib')).read_bytes(), b'compiled')

    def test_partial_build_enospc_restores_staged_files_into_folder(self):
        out, built, kept = Path(self.ns['out']), '1' * 16, '2' * 16
        shader_lib.write({kept + '_b.metal': b'kept', 'inputs.tsv': b'game\tid\ninputs\tinputs\n'}, shader_lib.image_of(str(out)))
        self.ns.update(want={built}, OLD_IMAGE={'mac': romfs.Path(shader_lib.image_of(str(out)))}, STAMP_BEFORE={'mac': 'inputs'}, INPUTS='inputs')
        (out / (built + '_b.metal')).write_text('new'); self.ns['commit'](built)
        self.ns['shader_lib'] = types.SimpleNamespace(image_of=shader_lib.image_of, write=mock.Mock(side_effect=OSError(errno.ENOSPC, 'No space left on device')))
        output = io.StringIO()
        with contextlib.redirect_stdout(output): self.ns['publish_library']('mac')
        self.assertEqual(output.getvalue().count('[RED]'), 1)
        self.assertEqual((out / (built + '_b.metal')).read_text(), 'new')

    def test_failed_folder_restore_cleans_written_files_keeps_disk_files_and_exits_once(self):
        out, a, b, disk = Path(self.ns['out']), '1' * 16, '2' * 16, '3' * 16
        for key in (a, b):
            (out / (key + '_b.metal')).write_text(key); self.ns['commit'](key)
        store = self.ns['STORE']; store.full = True
        (out / (disk + '_b.metal')).write_text('on disk only')
        (out / dmsh_chain.STAMP).write_text('game\tid\ninputs\tinputs\n')
        self.ns['shader_lib'] = types.SimpleNamespace(image_of=shader_lib.image_of, write=mock.Mock(side_effect=OSError(errno.ENOSPC, 'No space left on device')))
        real_to_file = store.to_file; calls = 0
        def fail_second(name, path):
            nonlocal calls; calls += 1
            if calls == 2: raise OSError(errno.ENOSPC, 'No space left on device')
            return real_to_file(name, path)
        output = io.StringIO()
        with mock.patch.object(store, 'to_file', side_effect=fail_second), contextlib.redirect_stdout(output):
            with self.assertRaises(SystemExit) as raised: self.ns['publish_library']('mac')
        self.assertEqual(output.getvalue(), '')
        self.assertEqual(str(raised.exception.code).count('[RED]'), 1)
        self.assertIn('shader cache filled up earlier', str(raised.exception.code))
        self.assertIn('free space on the drive and build again', str(raised.exception.code))
        self.assertEqual(sorted(p.name for p in out.iterdir()), [disk + '_b.metal'])   # newly restored file and stamp are gone; pre-existing disk file stays

    def test_full_disk_with_no_staged_files_keeps_folder_as_is(self):
        out, key = Path(self.ns['out']), '1' * 16
        self.ns['STORE'].full = True
        (out / (key + '_b.metal')).write_text('on disk'); (out / dmsh_chain.STAMP).write_text('game\tid\ninputs\tinputs\n')
        self.ns['shader_lib'] = types.SimpleNamespace(image_of=shader_lib.image_of, write=mock.Mock(side_effect=OSError(errno.ENOSPC, 'No space left on device')))
        output = io.StringIO()
        with contextlib.redirect_stdout(output): self.ns['publish_library']('mac')
        self.assertEqual(output.getvalue().count('[RED]'), 1)
        self.assertEqual(sorted(p.name for p in out.iterdir()), sorted([key + '_b.metal', dmsh_chain.STAMP]))

    def test_mid_build_cache_reset_keeps_commit_files_and_refuses_to_publish(self):
        # A cache reset during staging wipes earlier staged outputs; commit keeps files on disk and publish_library fails closed instead of writing an incomplete stamped image.
        out, a, b = Path(self.ns['out']), '1' * 16, '2' * 16
        store = self.ns['STORE']
        (out / (a + '_b.metal')).write_text('first')
        self.ns['commit'](a)
        self.assertFalse((out / (a + '_b.metal')).exists())
        # Simulate damage during the second shader's commit(): files must remain on disk, and publish_library must refuse to write out.img or leave a stamp.
        (out / (b + '_b.metal')).write_text('second')
        real_put_file = store.put_file
        def reset_on_put(name, path):
            store._damage(shader_cache.sqlite3.DatabaseError('database disk image is malformed'))
            return real_put_file(name, path)
        with mock.patch.object(store, 'put_file', side_effect=reset_on_put):
            self.ns['commit'](b)
        self.assertTrue((out / (b + '_b.metal')).exists())
        (out / dmsh_chain.STAMP).write_text('game\tid\ninputs\tinputs\n')
        with self.assertRaises(SystemExit) as raised: self.ns['publish_library']('mac')
        self.assertIn('[RED]', str(raised.exception.code))
        self.assertIn('reset during this build', str(raised.exception.code))
        self.assertFalse(os.path.exists(shader_lib.image_of(str(out))))
        self.assertFalse((out / dmsh_chain.STAMP).exists())
        # A reset that happened before staging began (recorded in STAGE_RESETS) does not block publishing.
        self.ns['STAGE_RESETS'] = store.resets
        self.ns['commit'](b)
        self.ns['publish_library']('mac')
        self.assertTrue(os.path.exists(shader_lib.image_of(str(out))))

    def test_cache_reset_during_image_write_fails_closed(self):
        out, key = Path(self.ns['out']), '1' * 16
        store = self.ns['STORE']
        (out / (key + '_b.metal')).write_text('source')
        self.ns['commit'](key)
        (out / dmsh_chain.STAMP).write_text('game\tid\ninputs\tinputs\n')
        def reset_on_get(name):
            store._damage(shader_cache.sqlite3.DatabaseError('database disk image is malformed'))
            return None
        with mock.patch.object(store, 'get', side_effect=reset_on_get):
            with self.assertRaises(SystemExit) as raised: self.ns['publish_library']('mac')
        self.assertIn('[RED]', str(raised.exception.code))
        self.assertIn('reset during this build', str(raised.exception.code))
        self.assertFalse(os.path.exists(shader_lib.image_of(str(out))))
        self.assertFalse((out / dmsh_chain.STAMP).exists())

    def test_stage_dir_keeps_inflight_files_out_of_output_folder(self):
        # When STAGE_DIR points into WORK, per-shader scratch and restores never touch out/; publish_library writes out.img directly and falls back to out/ only on image write error.
        out = Path(self.ns['out'])
        shutil.rmtree(out)   # destination folder does not exist yet
        sd = Path(self.tmp.name) / 'work-stage'; sd.mkdir()
        self.ns['STAGE_DIR'] = {'mac': str(sd)}
        key = '1' * 16
        (sd / (key + '_b.metal')).write_text('msl')
        (sd / (key + '_b.json')).write_text(json.dumps({'chain': 'test-chain', 'stage': 'ps'}))
        (sd / (key + '_b.metallib')).write_bytes(b'lib')
        self.ns['publish_cache'](key, 'd', 'rule', 'source')
        self.ns['commit'](key)
        self.assertFalse(out.exists())
        self.assertEqual(list(sd.iterdir()), [])
        self.assertTrue(self.ns['restore_cache'](key, 'd'))
        self.assertFalse(out.exists())
        self.assertTrue((sd / (key + '_b.metallib')).is_file())
        self.ns['commit'](key)
        (sd / dmsh_chain.STAMP).write_text('game\tid\ninputs\tinputs\n')
        self.ns['publish_library']('mac')
        self.assertFalse(out.exists())
        self.assertEqual(sorted(p.name for p in shader_lib.view(out).iterdir()), sorted([key + '_b.metal', key + '_b.json', key + '_b.metallib', dmsh_chain.STAMP]))

    def test_stage_dir_fallback_copies_unstaged_and_staged_files_to_out(self):
        out = Path(self.ns['out'])
        shutil.rmtree(out)
        sd = Path(self.tmp.name) / 'work-stage-fb'; sd.mkdir()
        self.ns['STAGE_DIR'] = {'mac': str(sd)}
        a, b = '1' * 16, '2' * 16
        (sd / (a + '_b.metal')).write_text('staged'); self.ns['commit'](a)
        self.ns['STORE'].full = True
        (sd / (b + '_b.metal')).write_text('on-stage-disk')   # left in STAGE_DIR after STORE.full
        (sd / dmsh_chain.STAMP).write_text('game\tid\ninputs\tinputs\n')
        self.ns['shader_lib'] = types.SimpleNamespace(image_of=shader_lib.image_of, write=mock.Mock(side_effect=OSError(errno.ENOSPC, 'No space left on device')))
        with contextlib.redirect_stdout(io.StringIO()): self.ns['publish_library']('mac')
        self.assertEqual((out / (a + '_b.metal')).read_text(), 'staged')
        self.assertEqual((out / (b + '_b.metal')).read_text(), 'on-stage-disk')
        self.assertTrue((out / dmsh_chain.STAMP).is_file())


class TargetSelection(unittest.TestCase):
    def test_mesh_compiles_only_requested_targets(self):
        tree = ast.parse((TOOLS / 'dmsh_build.py').read_text())
        function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'mesh_finish')
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); ios = root / 'ios'; ios.mkdir()
            (root / 'vertex_b.metal').write_text('vertex source')
            (root / 'geometry_bl3.metal').write_text('geometry source')
            (root / 'geometry_bl3.json').write_text(json.dumps({'geometry': {'capture_reads': [36]}}))
            for targets in ({'mac'}, {'ios'}, {'mac', 'ios'}):
                with self.subTest(targets=targets):
                    compile_target = mock.Mock()
                    compose = mock.Mock(return_value='mesh source')
                    def output(label, name, td=td):
                        p = Path(td) / name
                        return p.read_bytes() if p.is_file() else None
                    ns: dict[str, Any] = dict(os=os, json=json, subprocess=subprocess, out=td, w=td, TARGETS=targets,
                              IOSOUT=str(ios) if 'ios' in targets else None, MESH_STATS=collections.Counter(),
                              stage_dir=lambda label, td=td, ios=str(ios), targets=targets: td if label == 'mac' else (ios if 'ios' in targets else ''),
                              MTL=types.SimpleNamespace(compile=compile_target), dmsh_mesh=types.SimpleNamespace(compose=compose),
                              dmsh_rewrite=dmsh_rewrite, output=output, commit=mock.Mock())
                    exec(compile(ast.Module(body=[function], type_ignores=[]), '<mesh targets>', 'exec'), ns)
                    ns['mesh_finish'](('vertex', 'geometry'))
                    compose.assert_called_once_with('vertex source', 'geometry source', [36])
                    self.assertEqual([call.args[0] for call in compile_target.call_args_list], [t for t in ('mac', 'ios') if t in targets])
                    self.assertEqual(ns['MESH_STATS']['built'], 1)
                    ns['commit'].assert_called_once_with(names=['vertex_geometry_m3.metallib'])   # its library staged as a shader's outputs are

    def selection(self, env):
        tree = ast.parse((TOOLS / 'dmsh_build.py').read_text())
        start = next(i for i, n in enumerate(tree.body) if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'IOSOUT' for t in n.targets))
        end = next(i for i, n in enumerate(tree.body) if i > start and isinstance(n, ast.If) and isinstance(n.test, ast.Name) and n.test.id == 'IOSOUT')
        ns = dict(os=os, sys=sys, SOURCE_ONLY=False)
        with mock.patch.dict(os.environ, env, clear=True):
            exec(compile(ast.Module(body=tree.body[start:end], type_ignores=[]), '<target selection>', 'exec'), ns)
        return ns['TARGETS'], ns['IOSOUT']

    def test_defaults_and_explicit_targets(self):
        for env, targets, ios in (({}, {'mac'}, None), ({'IOSOUT': 'phone'}, {'mac', 'ios'}, 'phone'),
                                  ({'DMSH_TARGETS': 'mac', 'IOSOUT': 'phone'}, {'mac'}, None),
                                  ({'DMSH_TARGETS': 'ios', 'IOSOUT': 'phone'}, {'ios'}, 'phone')):
            with self.subTest(env=env): self.assertEqual(self.selection(env), (targets, ios))

    def test_invalid_targets(self):
        for env in ({'DMSH_TARGETS': 'ios'}, {'DMSH_TARGETS': 'other'}, {'DMSH_TARGETS': ', '}):
            with self.subTest(env=env), self.assertRaises(SystemExit): self.selection(env)


class StageCache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def key(self, env, version='tested Metal', sdk='SDK build'):
        def run(cmd, **kwargs):
            text = version if 'metal' in cmd else sdk if '--show-sdk-build-version' in cmd else 'unchanged tool'
            return subprocess.CompletedProcess(cmd, 0, text, '')
        with mock.patch.object(nsp.subprocess, 'run', side_effect=run), mock.patch.dict(os.environ, env, clear=True):
            return nsp.fingerprint(*nsp.toolchain(REPO), env=env)

    def test_selected_converter_content_invalidates_reuse(self):
        converter = self.root / 'spirv-cross'; converter.write_bytes(b'converter A'); converter.chmod(0o755)
        env = dict(os.environ, SPIRV_CROSS=str(converter))
        before = self.key(env)
        converter.write_bytes(b'converter B')
        self.assertNotEqual(before, self.key(env))

    def test_actual_metal_or_sdk_change_invalidates_reuse(self):
        env = dict(os.environ)
        before = self.key(env)
        self.assertNotEqual(before, self.key(env, version='override Metal'))
        self.assertNotEqual(before, self.key(env, sdk='different SDK build'))

    def test_metal_remount_preserves_reuse(self):   # Xcode 26+ mounts the Metal toolchain cryptex at a boot-random path reported in InstalledDir:
        mnt = '/private/var/run/com.apple.security.cryptexd/mnt/com.apple.MobileAsset.MetalToolchain-v27.2.47.0.'
        def version(suffix, ver='32023.922'):
            return (f'Apple metal version {ver} (metalfe-{ver}.4)\nTarget: air64-apple-darwin27.0.0\nThread model: posix\n'
                    f'InstalledDir: {mnt}{suffix}/Metal.xctoolchain/usr/metal/current/bin\n')
        env = dict(os.environ)
        first = self.key(env, version=version('em8TI5'))
        self.assertEqual(first, self.key(env, version=version('Xq3ZpA')))
        self.assertNotEqual(first, self.key(env, version=version('em8TI5', '32023.950')))


def metal_version(target='air64-apple-darwin27.0.0', installed='/private/var/run/com.apple.security.cryptexd/mnt/Metal-A/usr/metal/current/bin', version='32023.922 (metalfe-32023.922.4)'):
    return f'Apple metal version {version}\nTarget: {target}\nThread model: posix\nInstalledDir: {installed}\n'


class CompilerIdentity(unittest.TestCase):
    """compiler_id (the per-shader keys' Metal fingerprint and the compile cache's ident) is the compiler and SDK, not the machine: Target names the build Mac's macOS (the default
    triple, which no compile here uses: each names both its deployment target and its SDK explicitly) and InstalledDir the toolchain's mount. Another Metal, linker or SDK must still key apart"""
    def ident(self, **kw):
        tool = {'metal': metal_version(**{k: v for k, v in kw.items() if k in ('target', 'installed', 'version')}), 'metallib': kw.get('linker', 'AIR-LLD 32023.922 (metalfe-32023.922.4)\n'),
                '--show-sdk-version': kw.get('sdk', '27.2\n'), '--show-sdk-build-version': kw.get('sdk_build', '26B118\n')}
        def run(cmd, **_):
            return subprocess.CompletedProcess(cmd, 0, tool[next(a for a in cmd[3:] if a in tool)], '')
        with mock.patch.object(dmsh_mtlcache.subprocess, 'run', side_effect=run):
            return dmsh_mtlcache.compiler_id('macosx')

    def test_another_host_macos_or_mount_keeps_the_identity(self):   # the iMac shader builder (macOS 26.6, its kit's toolchain) against an M2 Air (macOS 27.0, the cryptex mount)
        self.assertEqual(self.ident(), self.ident(target='air64-apple-darwin25.6.0', installed='/Users/someone/kit/toolchain/Metal.xctoolchain/usr/metal/current/bin'))
        self.assertNotIn('Target', self.ident()); self.assertNotIn('InstalledDir', self.ident())

    def test_another_toolchain_or_sdk_changes_the_identity(self):
        base = self.ident()
        for kw in ({'version': '32023.930 (metalfe-32023.930.1)'}, {'linker': 'AIR-LLD 32023.930 (metalfe-32023.930.1)\n'}, {'sdk': '27.3\n'}, {'sdk_build': '26C55\n'}):
            with self.subTest(**kw): self.assertNotEqual(base, self.ident(**kw))


class StageKeyHost(unittest.TestCase):
    """The NSP script's shader step key (toolchain()) takes the Metal tools' version text as compiler_id does: another macOS or a remount keeps the step's reuse, another Metal does not"""
    def key(self, **kw):
        def run(cmd, **_):
            return subprocess.CompletedProcess(cmd, 0, metal_version(**kw) if 'metal' in cmd else 'unchanged tool', '')
        with mock.patch.object(nsp.subprocess, 'run', side_effect=run):
            return nsp.fingerprint(*nsp.toolchain(REPO), env=dict(os.environ))

    def test_host_lines_do_not_change_the_step_key(self):
        self.assertEqual(self.key(), self.key(target='air64-apple-darwin25.6.0', installed='/elsewhere/Metal.xctoolchain/usr/metal/current/bin'))

    def test_another_metal_changes_the_step_key(self):
        self.assertNotEqual(self.key(), self.key(version='32023.930 (metalfe-32023.930.1)'))

    def test_cmd_items_keep_their_target_line(self):   # 'cmd' (clang for the host build) still keys its Target: only the Metal tools' text drops it
        def fp(target):
            with mock.patch.object(nsp.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, f'clang\nTarget: {target}\n', '')):
                return nsp.fingerprint(('cmd', ['clang', '--version']))
        self.assertNotEqual(fp('arm64-apple-darwin27.0.0'), fp('arm64-apple-darwin25.6.0'))


class RegressToolchainHost(unittest.TestCase):
    """regress.py's toolchain_fp (in every chain key of a regression run) takes the Metal compiler's text as compiler_id does: the Air and the iMac on another macOS, or a remount,
    share their chain builds; another Metal, SDK build or spirv-cross does not, and another tool's text stays whole"""
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location('regress_toolchain_host', REPO / 'scripts/regress.py')
        assert spec and spec.loader
        cls.regress = importlib.util.module_from_spec(spec); spec.loader.exec_module(cls.regress)

    def fp(self, spirv='spirv-cross version 2024-01\n', sdk_build='26B118\n', **kw):
        def sh(cmd, **_):
            return subprocess.CompletedProcess(cmd, 0, metal_version(**kw) if 'metal' in cmd else spirv if cmd[0] == 'spirv-cross' else sdk_build, '')
        with mock.patch.object(self.regress, 'sh', side_effect=sh):
            return self.regress.toolchain_fp()

    def test_host_lines_do_not_change_the_fingerprint(self):   # the iMac (macOS 26.6, its kit's toolchain) against the Air (macOS 27.0, the cryptex mount)
        self.assertEqual(self.fp(), self.fp(target='air64-apple-darwin25.6.0', installed='/Users/someone/kit/toolchain/Metal.xctoolchain/usr/metal/current/bin'))

    def test_another_toolchain_changes_the_fingerprint(self):
        base = self.fp()
        for kw in ({'version': '32023.930 (metalfe-32023.930.1)'}, {'sdk_build': '26C55\n'}, {'spirv': 'spirv-cross version 2025-02\n'}):
            with self.subTest(**kw): self.assertNotEqual(base, self.fp(**kw))

    def test_other_tools_keep_their_target_line(self):   # only the Metal compiler's text drops host lines
        self.assertNotEqual(self.fp(spirv='spirv-cross\nTarget: a\n'), self.fp(spirv='spirv-cross\nTarget: b\n'))


class MetalSdkSelection(unittest.TestCase):
    """Dropping Target: from cache keys is safe only if every Metal compile names both its SDK (-isysroot or xcrun -sdk) and its deployment target (-mmacosx-version-min /
    -mios-version-min). Verify that invariant across NVN (Mac and iOS), Vulkan, and OpenGL compile paths."""
    @staticmethod
    def _exec_dmsh_build_mac_run(run_mock):
        tree = ast.parse((TOOLS / 'dmsh_build.py').read_text())
        nodes: list[ast.stmt] = [
            n for n in tree.body if (isinstance(n, ast.FunctionDef) and n.name == 'xcrun_out') or
            (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in ('MAC_RUN', 'MAC_LINK') for t in n.targets))
        ]
        ns: dict[str, Any] = {'subprocess': types.SimpleNamespace(run=run_mock), 'SOURCE_ONLY': False, 'dmsh_chain': dmsh_chain}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(TOOLS / 'dmsh_build.py'), 'exec'), ns)
        return ns['MAC_RUN'], ns['MAC_LINK']

    def test_dmsh_build_mac_run_selects_sdk_and_deployment_target(self):
        fake = {('-f', 'metal'): '/dev/metal\n', ('--show-sdk-path',): '/dev/MacOSX.sdk\n', ('-f', 'metallib'): '/dev/metallib\n'}
        calls = []
        def run(cmd, **kw):
            self.assertTrue(kw.get('check'), f'xcrun_out must check return code: {cmd}')
            self.assertEqual(cmd[:3], ['xcrun', '-sdk', 'macosx'])
            calls.append(tuple(cmd[3:]))
            return subprocess.CompletedProcess(cmd, 0, fake[tuple(cmd[3:])], '')
        mac_run, mac_link = self._exec_dmsh_build_mac_run(run)
        self.assertIn(('--show-sdk-path',), calls)
        self.assertEqual(mac_run[:3], ['/dev/metal', '-isysroot', '/dev/MacOSX.sdk'])
        self.assertIn(dmsh_chain.MAC_MIN_FLAG, mac_run)
        self.assertEqual(mac_link, ['/dev/metallib'])

    def test_dmsh_build_mac_run_fails_rather_than_omitting_sdk(self):
        def run(cmd, **kw):
            if '--show-sdk-path' in cmd: raise subprocess.CalledProcessError(1, cmd)
            return subprocess.CompletedProcess(cmd, 0, '/dev/tool\n', '')
        with self.assertRaises(subprocess.CalledProcessError):
            self._exec_dmsh_build_mac_run(run)

    def test_ios_metal_tools_never_runs_bare_metal_without_sdk(self):
        sys.path.insert(0, str(REPO / 'dm/ios/tools'))
        import ios_metal
        fake = {('-f', 'metal'): '/dev/metal\n', ('--show-sdk-path',): '/dev/iPhoneOS.sdk\n', ('-f', 'metallib'): '/dev/metallib\n'}
        def run_ok(cmd, **kw):
            self.assertEqual(cmd[:3], ['xcrun', '-sdk', 'iphoneos'])
            return subprocess.CompletedProcess(cmd, 0, fake[tuple(cmd[3:])], '')
        with mock.patch.dict(ios_metal._tools, {}, clear=True), mock.patch.object(ios_metal.subprocess, 'run', side_effect=run_ok):
            metal, mlib = ios_metal.tools()
        self.assertEqual(metal[:3], ['/dev/metal', '-isysroot', '/dev/iPhoneOS.sdk'])
        self.assertIn(ios_metal.IOS_MIN_FLAG, metal)
        self.assertEqual(mlib, ['/dev/metallib'])

        # If --show-sdk-path returns empty, ios_metal.tools() must fall back to xcrun -sdk iphoneos (METAL), never direct metal without -isysroot.
        def run_empty_sdk(cmd, **kw):
            out = '' if '--show-sdk-path' in cmd else '/dev/tool\n'
            return subprocess.CompletedProcess(cmd, 0, out, '')
        with mock.patch.dict(ios_metal._tools, {}, clear=True), mock.patch.object(ios_metal.subprocess, 'run', side_effect=run_empty_sdk):
            metal_fb, mlib_fb = ios_metal.tools()
        self.assertEqual((metal_fb, mlib_fb), (ios_metal.METAL, ios_metal.METALLIB))
        self.assertEqual(metal_fb[:4], ['xcrun', '-sdk', 'iphoneos', 'metal'])
        self.assertIn(ios_metal.IOS_MIN_FLAG, metal_fb)

    def test_vk_and_gl_compiles_select_sdk_and_deployment_target(self):
        sys.path.insert(0, str(REPO / 'dm/ios/tools'))
        import ios_metal
        import gl_shaders
        import vk_shaders
        with tempfile.TemporaryDirectory() as td:
            msl = str(Path(td) / 's.metal'); Path(msl).write_text('#include <metal_stdlib>\n')
            for mod in (vk_shaders, gl_shaders):
                for sdk, extra, min_flag in (('macosx', [dmsh_chain.MAC_MIN_FLAG], dmsh_chain.MAC_MIN_FLAG),
                                             ('iphoneos', list(ios_metal.IOS_FLAGS), ios_metal.IOS_MIN_FLAG)):
                    seen = []
                    def run(cmd, seen=seen, **kw):
                        seen.append(cmd)
                        return subprocess.CompletedProcess(cmd, 0, '', '')
                    with self.subTest(mod=mod.__name__, sdk=sdk), mock.patch.object(mod.subprocess, 'run', side_effect=run):
                        mod.metallib([msl], str(Path(td) / f'{mod.__name__}-{sdk}'), sdk, extra)
                    compiles = [c for c in seen if len(c) >= 4 and c[3] == 'metal']
                    self.assertEqual(len(compiles), 1)
                    self.assertEqual(compiles[0][:4], ['xcrun', '-sdk', sdk, 'metal'])
                    self.assertIn(min_flag, compiles[0])


class MetalPrefill(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name); self.old = self.root / 'b-old'; self.old.mkdir()
        def compile_current(msl, air, lib): Path(lib).write_bytes(b'TESTED ' + Path(msl).read_bytes())
        with mock.patch.object(dmsh_mtlcache, 'compiler_id', return_value='tested compiler and SDK'):
            self.cache = dmsh_mtlcache.Cache(shader_cache.Store(self.root / 'cas.db'), {'mac': ('macosx', 'flags', compile_current)}, str(self.root))

    def earlier_libraries(self, third_identity):
        for i in range(3):
            stem = f'{i:016x}_b'; src = f'MSL {i}'.encode()
            (self.old / (stem + '.metal')).write_bytes(src)
            (self.old / ('._' + stem + '.metal')).write_bytes(b'\0\x05\x16\x07' + b'\xa0' * 4092)   # an exFAT drive's AppleDouble: no shader of its own
            (self.old / (stem + '.metallib')).write_bytes(b'TESTED ' + src if i < 2 else b'WRONG OVERRIDE LIBRARY')
            meta = {'chain_metal': 'flags', 'stage': 'ps', 'chain_compiler': self.cache.ident['mac'].hex()}
            if i == 2:
                if third_identity is None: meta.pop('chain_compiler')
                else: meta['chain_compiler'] = third_identity
            (self.old / (stem + '.json')).write_text(json.dumps(meta))

    def test_every_prefilled_library_requires_matching_compiler_identity(self):
        for identity in (None, 'other compiler'):
            with self.subTest(identity=identity):
                self.cache.store = shader_cache.Store(self.root / f'cas-{identity}.db')
                self.earlier_libraries(identity)
                self.cache.fill(str(self.old))
                result = self.root / 'result.metallib'
                self.cache.compile('mac', str(self.old / f'{2:016x}_b.metal'), str(result))
                self.assertEqual(result.read_bytes(), b'TESTED MSL 2')

    def test_matching_compiler_libraries_still_prefill(self):
        self.earlier_libraries(self.cache.ident['mac'].hex())
        (self.old / f'{2:016x}_b.metallib').write_bytes(b'TESTED MSL 2')
        self.cache.fill(str(self.old))
        self.assertEqual(self.cache.stats['mac', 'filled'], 3)

    def test_unrequested_target_is_not_sample_compiled(self):
        self.earlier_libraries(self.cache.ident['mac'].hex())
        with mock.patch.object(self.cache, '_compile') as compile_sample:
            self.cache.fill(str(self.old), targets={'ios'})
        compile_sample.assert_not_called()
        self.assertEqual(self.cache.stats['mac', 'filled'], 0)

    def test_legacy_cache_entries_cannot_restore_misclassified_libraries(self):
        src = b'MSL'; msl = self.root / 'shader.metal'; msl.write_bytes(src)
        old_ident = hashlib.sha256(b'dmsh_mtlcache 1\0flags\0tested compiler and SDK').digest()
        digest = hashlib.sha256(old_ident + b'\0' + src).hexdigest()
        self.cache.store.put(f'metallib/mac/{digest}.metallib', b'WRONG OVERRIDE LIBRARY')
        result = self.root / 'result.metallib'; self.cache.compile('mac', str(msl), str(result))
        self.assertEqual(result.read_bytes(), b'TESTED MSL')

    def test_a_library_cut_from_another_source_does_not_prefill(self):   # its .metal is the plain source, and its library came from the compile unit (dmsh_side.py)
        self.earlier_libraries(self.cache.ident['mac'].hex())
        (self.old / f'{2:016x}_b.metallib').write_bytes(b'CUT FROM ANOTHER SOURCE'); (self.old / f'{2:016x}_bx.metallib').write_bytes(b'SIDE')
        notes = self.cache.fill(str(self.old))
        self.assertEqual(self.cache.stats['mac', 'filled'], 2, notes)

    def test_a_library_cut_with_a_readable_tile_version_does_not_prefill(self):   # main0_f came from the same compile as its base (dmsh_fetch.fold)
        self.earlier_libraries(self.cache.ident['mac'].hex())
        (self.old / f'{2:016x}_b.metallib').write_bytes(b'CUT FROM ANOTHER SOURCE'); (self.old / f'{2:016x}_bf.metallib').write_bytes(b'TILE')
        notes = self.cache.fill(str(self.old))
        self.assertEqual(self.cache.stats['mac', 'filled'], 2, notes)

    def test_a_vertex_library_beside_a_pulling_or_shadow_input_library_does_not_prefill(self):   # it may be a piece of the vertex unit (dmsh_side.vs_unit), not the compile of its .metal
        for side in ('_bp', '_bv'):
            with self.subTest(side=side):
                self.cache.store = shader_cache.Store(self.root / f'cas{side}.db'); self.cache.stats.clear()
                self.earlier_libraries(self.cache.ident['mac'].hex())
                (self.old / f'{2:016x}_b.metallib').write_bytes(b'CUT FROM ANOTHER SOURCE'); (self.old / f'{2:016x}{side}.metallib').write_bytes(b'SIDE')
                notes = self.cache.fill(str(self.old))
                self.assertEqual(self.cache.stats['mac', 'filled'], 2, notes)
                (self.old / f'{2:016x}{side}.metallib').unlink()

    def test_a_cut_library_is_told_in_its_own_targets_folder(self):   # an iPhone-only build: the Mac folder holds the sources and no library that would tell
        ios = self.root / 'ios-old'; ios.mkdir()
        def compile_current(msl, air, lib): Path(lib).write_bytes(b'TESTED ' + Path(msl).read_bytes())
        with mock.patch.object(dmsh_mtlcache, 'compiler_id', return_value='tested compiler and SDK'):
            cache = dmsh_mtlcache.Cache(shader_cache.Store(self.root / 'cas-ios.db'), {'ios': ('iphoneos', 'flags', compile_current)}, str(self.root))
        for i in range(3):
            stem = f'{i:016x}_b'; src = f'MSL {i}'.encode()
            (self.old / (stem + '.metal')).write_bytes(src)
            (ios / (stem + '.metallib')).write_bytes(b'TESTED ' + src if i < 2 else b'CUT FROM ANOTHER SOURCE')
            (ios / (stem + '.json')).write_text(json.dumps({'chain_metal': 'flags', 'stage': 'vs', 'chain_compiler': cache.ident['ios'].hex()}))
        (ios / f'{2:016x}_bp.metallib').write_bytes(b'PULLING')
        notes = cache.fill(str(self.old), str(ios))
        self.assertEqual(cache.stats['ios', 'filled'], 2, notes)

    def test_a_cut_ios_base_cannot_prefill_after_packing_omits_its_pulling_library(self):
        ios = self.root / 'b-ios'; ios.mkdir()

        def compile_current(msl, air, lib):
            Path(lib).write_bytes(b'TESTED ' + Path(msl).read_bytes())

        with mock.patch.object(dmsh_mtlcache, 'compiler_id', return_value='tested compiler and SDK'):
            cache = dmsh_mtlcache.Cache(shader_cache.Store(self.root / 'cas-ios.db'), {'ios': ('iphoneos', 'flags', compile_current)}, str(self.root))
        for i in range(3):
            stem = f'{i:016x}_b'
            src = f'MSL {i}'.encode()
            (self.old / (stem + '.metal')).write_bytes(src)
            (ios / (stem + '.metallib')).write_bytes(b'TESTED ' + src if i < 2 else b'CUT FROM ANOTHER SOURCE')
            reflection = cache.with_compiler('ios', {'stage': 'vs'})
            if i == 2: reflection['chain_metal_cut'] = True
            (ios / (stem + '.json')).write_text(json.dumps(reflection))
        (ios / f'{2:016x}_bp.metallib').write_bytes(b'PULLING')
        self.assertTrue(shader_lib.pack(ios, leave_out=True))
        self.assertTrue(shader_lib.left_out_pulling(ios))

        notes = cache.fill(str(self.old), str(ios))
        self.assertEqual(cache.stats['ios', 'filled'], 2, notes)
        result = self.root / 'result.metallib'
        cache.compile('ios', str(self.old / f'{2:016x}_b.metal'), str(result))
        self.assertEqual(result.read_bytes(), b'TESTED MSL 2')

    def test_compile_split_keeps_every_piece(self):
        msl = self.root / 'unit.metal'; msl.write_bytes(b'UNIT'); a, b = self.root / 'a.metallib', self.root / 'b.metallib'
        split = lambda lib: (lib[:6], lib[6:])
        self.cache.compile_split('mac', str(msl), [str(a), str(b)], split)
        self.assertEqual((a.read_bytes(), b.read_bytes()), (b'TESTED', b' UNIT'))
        self.assertEqual(self.cache.stats['mac', 'compiled'], 1)
        a.unlink(); b.unlink()
        self.cache.compile_split('mac', str(msl), [str(a), str(b)], lambda lib: self.fail('a second compile'))
        self.assertEqual((a.read_bytes(), b.read_bytes()), (b'TESTED', b' UNIT'))
        self.assertEqual(self.cache.stats['mac', 'reused'], 1)
        c = self.root / 'c.metallib'; msl.write_bytes(b'FOLDED UNIT')   # three pieces: base, side and readable-tile libraries
        self.cache.compile_split('mac', str(msl), [str(a), str(b), str(c)], lambda lib: (lib[:6], lib[6:13], lib[13:]))
        a.unlink(); b.unlink(); c.unlink()
        self.cache.compile_split('mac', str(msl), [str(a), str(b), str(c)], lambda lib: self.fail('a second compile'))
        self.assertEqual((a.read_bytes(), b.read_bytes(), c.read_bytes()), (b'TESTED', b' FOLDED', b' UNIT'))

    def test_compile_split_failure_leaves_nothing(self):
        msl = self.root / 'unit.metal'; msl.write_bytes(b'UNIT'); a, b = self.root / 'a.metallib', self.root / 'b.metallib'
        def refuse(lib): raise ValueError('not a library')
        with self.assertRaises(ValueError): self.cache.compile_split('mac', str(msl), [str(a), str(b)], refuse)
        with self.assertRaises(ValueError): self.cache.compile_split('mac', str(msl), [str(a), str(b)], lambda lib: (lib,))   # fewer pieces than libraries
        self.assertEqual(sorted(p.name for p in self.root.glob('a.metallib*')), [])
        self.assertFalse(b.exists()); self.assertEqual(self.cache.stats['mac', 'compiled'], 0)

    def _damaged_older_split_cache(self, name, corrupt_index, compile_fn):
        msl = self.root / f'{name}.metal'; msl.write_bytes(b'UNIT')
        old_db = self.root / f'cas-{name}-old.db'
        old_store = shader_cache.Store(old_db)
        with mock.patch.object(dmsh_mtlcache, 'compiler_id', return_value='tested compiler and SDK'):
            seed = dmsh_mtlcache.Cache(old_store, {'mac': ('macosx', 'flags', lambda m, air, lib: Path(lib).write_bytes(b'TESTED ' + Path(m).read_bytes()))}, str(self.root))
        p0 = seed.path('mac', b'UNIT')
        p1 = f'{p0[:-len(".metallib")]}_x.metallib'
        old_store.put(p0, b'TESTED')
        old_store.put(p1, b' UNIT')
        corrupt_name = (p0, p1)[corrupt_index]
        old_store.db.execute('UPDATE blob SET codec=?, payload=? WHERE id=(SELECT blob FROM entry WHERE name=?)', (shader_cache.ZSTD, b'not-valid-zstd', corrupt_name))
        old_store.db.commit()
        old_store.close()
        cur_store = shader_cache.Store(self.root / f'cas-{name}-cur.db', older=[old_db], say=lambda *_a, **_kw: None)
        self.addCleanup(cur_store.close)
        with mock.patch.object(dmsh_mtlcache, 'compiler_id', return_value='tested compiler and SDK'):
            cache = dmsh_mtlcache.Cache(cur_store, {'mac': ('macosx', 'flags', compile_fn)}, str(self.root))
        return cache, msl, (p0, p1)

    def test_compile_split_damaged_older_generation_recompiles_and_replaces_stale(self):
        split = lambda lib: (lib[:6], lib[6:])
        compile_ok = lambda m, air, lib: Path(lib).write_bytes(b'TESTED ' + Path(m).read_bytes())
        for corrupt_index, stale in ((0, False), (1, False), (1, True)):
            with self.subTest(corrupt_index=corrupt_index, stale=stale):
                tag = f'dmg-{corrupt_index}-{int(stale)}'
                cache, msl, (p0, _p1) = self._damaged_older_split_cache(tag, corrupt_index, compile_ok)
                a, b = self.root / f'{tag}-a.metallib', self.root / f'{tag}-b.metallib'
                if stale:
                    a.write_bytes(b'STALE A'); b.write_bytes(b'STALE B')
                got_keys = []
                orig_get = cache.store.get
                def spy_get(key, _orig=orig_get, _seen=got_keys):
                    _seen.append(key)
                    return _orig(key)
                with mock.patch.object(cache.store, 'get', side_effect=spy_get):
                    cache.compile_split('mac', str(msl), [str(a), str(b)], split)
                self.assertEqual((a.read_bytes(), b.read_bytes()), (b'TESTED', b' UNIT'))
                self.assertEqual(cache.stats['mac', 'compiled'], 1)
                self.assertEqual(cache.stats['mac', 'reused'], 0)
                if corrupt_index == 0:
                    self.assertEqual(got_keys, [p0])   # stops on first miss without fetching later pieces
                a.unlink(); b.unlink()
                cache.compile_split('mac', str(msl), [str(a), str(b)], lambda lib: self.fail('should reuse repaired cache'))
                self.assertEqual((a.read_bytes(), b.read_bytes()), (b'TESTED', b' UNIT'))
                self.assertEqual(cache.stats['mac', 'reused'], 1)

    def test_compile_split_damaged_older_generation_failed_fallback_preserves_destinations(self):
        def fail_compile(m, air, lib):
            Path(lib).write_bytes(b'PARTIAL')
            raise subprocess.CalledProcessError(1, ['metal'])
        cache, msl, _ = self._damaged_older_split_cache('fail-fallback', 1, fail_compile)
        a, b = self.root / 'ff-a.metallib', self.root / 'ff-b.metallib'
        a.write_bytes(b'EXISTING A'); b.write_bytes(b'EXISTING B')
        with self.assertRaises(subprocess.CalledProcessError):
            cache.compile_split('mac', str(msl), [str(a), str(b)], lambda lib: (lib[:6], lib[6:]))
        self.assertEqual((a.read_bytes(), b.read_bytes()), (b'EXISTING A', b'EXISTING B'))
        self.assertEqual(sorted(p.name for p in self.root.glob('ff-a.metallib.tmp-*')), [])
        self.assertEqual(cache.stats['mac', 'compiled'], 0)
        self.assertEqual(cache.stats['mac', 'reused'], 0)


class BuildProgress(unittest.TestCase):
    """dmsh_build.py's DMSH_PROGRESS reporting through ShaderWatch: throttling, final flush, mesh pairs, single/dual library images, and table steps."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.tree = ast.parse((TOOLS / 'dmsh_build.py').read_text())

    def load_progress(self, progress_path):
        start = next(i for i, n in enumerate(self.tree.body) if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == '_prog' for t in n.targets))
        end = next(i for i, n in enumerate(self.tree.body) if i > start and isinstance(n, ast.FunctionDef) and n.name == 'progress') + 1
        ns: dict[str, Any] = dict(os=os, json=json, time=time, threading=threading, PROGRESS=str(progress_path))
        exec(compile(ast.Module(body=self.tree.body[start:end], type_ignores=[]), str(TOOLS / 'dmsh_build.py'), 'exec'), ns)
        return ns

    def test_progress_throttles_same_step_and_flushes_step_change_or_force(self):
        prog = self.root / 'progress.json'
        ns = self.load_progress(prog)
        now = [100.0]
        ns['time'] = types.SimpleNamespace(time=lambda: now[0])
        ns['progress']('compiling', 1, 10, cached=10, misses=0)
        self.assertEqual(json.loads(prog.read_text())['done'], 1)
        now[0] = 100.1
        ns['progress']('compiling', 2, 10, cached=10, misses=0)
        self.assertEqual(json.loads(prog.read_text())['done'], 1)   # within 0.5 s for the same step
        ns['progress']('compiling', 10, 10, force=True, cached=10, misses=0)
        self.assertEqual(json.loads(prog.read_text())['done'], 10)   # forced final count flushes immediately
        ns['progress']('c1 guard')
        self.assertEqual(json.loads(prog.read_text()), {'step': 'c1 guard'})   # step change flushes without waiting 0.5 s

    def test_finished_flushes_final_count_and_mesh_reports_pairs(self):
        prog = self.root / 'progress.json'
        ns = self.load_progress(prog)
        watch = nsp.ShaderWatch(prog)
        seen = []
        orig = ns['progress']
        def record(*a, **kw):
            orig(*a, **kw)
            w = watch()
            if w is not None: seen.append(w)
        ns['progress'] = record
        fn: ast.stmt = next(n for n in self.tree.body if isinstance(n, ast.FunctionDef) and n.name == 'finished')
        ns.update(DONE=collections.Counter(), keys=['a', 'b'], cache_hits={'a', 'b'}, NMISS=0)
        exec(compile(ast.Module(body=[fn], type_ignores=[]), str(TOOLS / 'dmsh_build.py'), 'exec'), ns)
        ns['finished'](); ns['finished']()
        self.assertEqual(seen[-1], {'step': 'compiling', 'done': 2, 'total': 2, 'unit': 'shaders', 'note': ''})
        seen.clear()
        start = next(i for i, n in enumerate(self.tree.body) if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == '_mesh' for t in n.targets))
        end = next(i for i, n in enumerate(self.tree.body) if i > start and isinstance(n, ast.If)) + 1
        ns.update(cf=cf, NJ=2, GAME=None, dm_dir='', mesh_finish=lambda pair: None,
                  dmsh_chain=types.SimpleNamespace(mesh_pairs=lambda g, d: {('v1', 'g1'), ('v2', 'g2')}, asked_mesh_pairs=lambda g: set()))
        exec(compile(ast.Module(body=self.tree.body[start:end], type_ignores=[]), str(TOOLS / 'dmsh_build.py'), 'exec'), ns)
        self.assertEqual(seen[0], {'step': 'compiling mesh libraries', 'done': 0, 'total': 2, 'unit': 'pairs'})
        self.assertEqual(seen[-1], {'step': 'compiling mesh libraries', 'done': 2, 'total': 2, 'unit': 'pairs'})

    def run_tail(self, *, ios=False, want=()):
        prog = self.root / f'progress-{"ios" if ios else "mac"}-{len(want)}.json'
        ns = self.load_progress(prog)
        watch = nsp.ShaderWatch(prog)
        seen = []
        orig = ns['progress']
        def record(*a, **kw):
            orig(*a, **kw)
            w = watch()
            if w is not None: seen.append(w)
        ns['progress'] = record
        mac_dir = self.root / f'mac-{"ios" if ios else "mac"}-{len(want)}'; mac_dir.mkdir()
        (mac_dir / '0000000000000001_b.metal').write_bytes(b'msl' * 100)
        ios_dir = self.root / f'ios-{len(want)}'
        if ios:
            ios_dir.mkdir()
            (ios_dir / '0000000000000001_b.metallib').write_bytes(b'lib' * 100)
        names = {'label_dir', 'stage_dir', 'publish_library', 'owned_output'}
        funcs: list[ast.stmt] = [n for n in self.tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
        store = shader_cache.Store(self.root / f'cas-{"ios" if ios else "mac"}-{len(want)}.db')
        self.addCleanup(store.close)
        ns.update(
            os=os, sys=sys, errno=errno, re=re, shutil=shutil, shader_lib=shader_lib, dmsh_chain=dmsh_chain,
            STORE=store, STAGE='stage/test', STAGE_DIR={}, OLD_IMAGE={}, OUT_KEY=re.compile(r'([0-9a-f]{16})_b'),
            out=str(mac_dir), IOSOUT=str(ios_dir) if ios else None, want=set(want),
            GAME=types.SimpleNamespace(id='0100000000000000', table=lambda n: self.root / n),
            INPUTS='aaaaaaaaaaaa', STAMP_BEFORE=dict.fromkeys(('mac', 'ios') if ios else ('mac',), 'aaaaaaaaaaaa'),
            __file__=str(TOOLS / 'dmsh_build.py'),
            subprocess=types.SimpleNamespace(run=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, 'ok\n', '')),
        )
        exec(compile(ast.Module(body=funcs, type_ignores=[]), str(TOOLS / 'dmsh_build.py'), 'exec'), ns)
        start = next(i for i, n in enumerate(self.tree.body) if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == '_img_labels' for t in n.targets))
        with contextlib.redirect_stdout(io.StringIO()):
            exec(compile(ast.Module(body=self.tree.body[start:], type_ignores=[]), str(TOOLS / 'dmsh_build.py'), 'exec'), ns)
        return seen, prog.exists()

    def test_tail_progress_single_dual_and_partial_builds(self):
        mac_seen, mac_left = self.run_tail(ios=False, want=())
        self.assertFalse(mac_left)
        mac_steps = list(dict.fromkeys(e['step'] for e in mac_seen))
        self.assertEqual(mac_steps, ['writing the library image', 'c1 guard', 'uniform read extents'])
        mac_img = [e for e in mac_seen if e['step'] == 'writing the library image']
        self.assertEqual((mac_img[0]['done'], mac_img[-1]['done'], mac_img[-1]['total'], mac_img[-1]['unit']), (0, 2, 2, 'files'))
        self.assertIn('note', mac_img[-1])

        ios_seen, ios_left = self.run_tail(ios=True, want=())
        self.assertFalse(ios_left)
        ios_steps = list(dict.fromkeys(e['step'] for e in ios_seen))
        self.assertEqual(ios_steps, ['writing the Mac library image', 'writing the iOS library image', 'c1 guard', 'uniform read extents'])

        partial_seen, partial_left = self.run_tail(ios=False, want=('0000000000000001',))
        self.assertFalse(partial_left)
        self.assertEqual(list(dict.fromkeys(e['step'] for e in partial_seen)), ['writing the library image'])


if __name__ == '__main__':
    unittest.main()
