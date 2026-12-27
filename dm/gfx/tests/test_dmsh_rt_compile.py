"""Universal RT build plumbing; synthetic inputs, no shader or native builds."""
import ast
from collections import Counter
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent / 'tools'
sys.path.insert(0, str(HERE.parents[1] / 'tools'))
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(HERE))
import dmsh_abi as abi
import dmsh_ampere
import dmsh_chain
import dmsh_rt_compile as rt
import romfs
import shader_cache
import shader_lib
from dmsh_rt import InvalidModule
from dmsh_rt_build import group_records, make_job
from test_dmsh_rt_build import record


def keyed_record():
    item, _ = record()
    control, code = item['control'], item['code']
    key = hashlib.sha256(control[:0x30] + bytes(4) + control[0x34:0x48] + code).hexdigest()[:16]
    raw = bytearray(b'BTCDBTCD' + bytes.fromhex(key) + bytes(0x28))
    struct.pack_into('<II', raw, 0x28, len(control), len(code))
    return key, bytes(raw) + code + control


def source(*extra):
    members = [('constant Support*', 'support_buffer'), ('instance_acceleration_structure', 'rt_scene'),
               ('constant Params*', 'rt_dispatch'), ('device Errors*', 'rt_errors'),
               ('const device uint*', 'rt_instance_sbt'), ('constant Bank0*', 'cp_c0'),
               ('constant Bank3*', 'cp_c3'), *extra]
    return ('struct spvDescriptorSetBuffer0\n{\n' + ''.join(
        f'    {ty} {name} [[id({index})]];\n' for index, (ty, name) in enumerate(members)) +
        '};\nkernel void main0()\n{\n}\n')


def resources() -> dict:
    return dict(cbufs=[dict(slot=0, fixed=0), dict(slot=3, fixed=0)], sbufs=[], textures=[], images=[], notes=[])


def runtime(plan) -> dict:
    # Independent public writer extent and reserved ABI constants. Entry records
    # are passed through by the compiler and must match the validated plan.
    # Membership words from 24, one per 32 logical IDs, then two words of code address per module
    address_base = 24 + max(e['id'] for e in plan.rt['entries']) // 32 + 1
    return dict(version=1, scene_binding=1, parameters_binding=2, errors_binding=3, instance_sbt_binding=4,
                parameter_words=(address_base + 2 * len(plan.modules) + 3) & ~3, address_base=address_base,
                native_stack_bytes=plan.native_stack_bytes, local_bytes=96, local_bias=65536, image_class_base=16,
                membership_base=24, core_offset=0, descriptor_offset=320, entries=plan.rt['entries'],
                as_slots_by_module={str(module.address): [3] for module in plan.modules})


def lift(*names, **environment):
    """Actual build functions without importing its command-line side effects."""
    tree = ast.parse((TOOLS / 'dmsh_build.py').read_text())
    tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    exec(compile(tree, 'dmsh_build.py', 'exec'), environment)
    return environment


def run_rt_catalog_build(records_by_key, *, mac_dir, ios_dir, cas_path, chain, want=(),
                         inputs='same-inputs', game_id='0400965017338001',
                         ordinary_files=None, build_reflection=None):
    """Run real dmsh_build.py RT planning, caching, indexing and image publication for Mac and iOS."""
    want_set = set(want)
    rt_keys = set(records_by_key)
    build_rt = bool(rt_keys) and (not want_set or not rt_keys.isdisjoint(want_set))
    built_keys = []

    def fake_build_library(plan, *, work, outputs, targets, xlate, cross, chain, debug, reduced,
                           compile_metal, with_compiler, key=rt.KEY):
        built_keys.append(key)
        if build_reflection is not None:
            refl = build_reflection(plan, key, chain)
        else:
            res = dict(resources(), rt=dict(runtime(plan), local_bytes=plan.local_memory_bytes,
                                            as_slots_by_module={str(m.address): [3] for m in plan.modules}))
            refl = rt.reflection(plan, source(), res, chain, key=key)
        for target, directory in outputs.items():
            Path(directory).mkdir(parents=True, exist_ok=True)
            (Path(directory) / (key + '_b.metal')).write_text(f'// {target} {key}\n')
            if target in targets:
                (Path(directory) / (key + '_b.metallib')).write_bytes(f'metallib:{target}:{key}'.encode())
            (Path(directory) / (key + '_b.json')).write_text(json.dumps(with_compiler(target, refl), indent=1))
        return refl

    helper = SimpleNamespace(KEY=rt.KEY, INDEX=rt.INDEX, library_key=rt.library_key, is_rt_key=rt.is_rt_key,
                             index_document=rt.index_document, cache_digest=rt.cache_digest,
                             package_record=lambda k, _: records_by_key[k], build_library=fake_build_library)
    store = shader_cache.Store(str(cas_path))
    work = tempfile.mkdtemp(prefix='dm-rt-work-')
    try:
        stage_dirs = {}
        for label in ('mac', 'ios'):
            sd = Path(work) / f'out-{label}'
            sd.mkdir(parents=True, exist_ok=True)
            stage_dirs[label] = str(sd)
        stamp_before = {label: shader_lib.read_stamp(str(d)).get('inputs')
                        for label, d in (('mac', mac_dir), ('ios', ios_dir))}
        old_image = {}
        for label, d in (('mac', mac_dir), ('ios', ios_dir)):
            if not want_set:
                shutil.rmtree(d, ignore_errors=True)
                shader_lib.remove_image(str(d))
            elif os.path.isfile(shader_lib.image_of(str(d))):
                old_image[label] = romfs.Path(shader_lib.image_of(str(d)))
            Path(d).parent.mkdir(parents=True, exist_ok=True)
        env = lift('atomic_json', 'cache_meta_path', 'cache_path', 'label_dir', 'stage_dir', 'output',
                   'output_of', 'commit', 'publish_library', 'cache_outputs', 'restore_cache',
                   'cache_lookup', 'publish_cache', 'owned_output', 'plan_rt', 'rt_finish', 'finish_rt_step',
                   out=str(mac_dir), IOSOUT=str(ios_dir), STAGE_DIR=stage_dirs,
                   STAGE='stage/' + hashlib.sha256(os.path.realpath(mac_dir).encode()).hexdigest()[:16],
                   STORE=store, STAGE_RESETS=getattr(store, 'resets', 0),
                   TARGETS={'mac', 'ios'}, CHAIN=chain, INPUTS=inputs, STAMP_BEFORE=stamp_before,
                   OLD_IMAGE=old_image,
                   OUT_KEY=re.compile(r'([0-9a-f]{16}|rt_library(?:_[0-9a-f]{10})?)_b'),
                   BUILD_RT=build_rt, RT_KEYS=rt_keys, want=want_set, PAIRS={},
                   TOOL_FP=b'tools', CODE_FP='code', PROFILE_ROWS=b'profile',
                   digests={}, rule_fps={}, res=[], PRE_STATS=Counter(),
                   CAS_LOCKS={}, CAS_LOCKS_GUARD=threading.Lock(),
                   XLATE='xlate', SPIRV_CROSS='cross', w=work, PROGRESS=None,
                   MTL=SimpleNamespace(compile=Mock(), with_compiler=lambda t, r: dict(r, target=t)),
                   rec_of=lambda k: ('rt.bin', k.encode()),
                   progress=Mock(),
                   dmsh_rt_compile=helper,
                   dmsh_rt_build=SimpleNamespace(group_records=group_records, make_job=make_job),
                   dmsh_chain=dmsh_chain, shader_lib=shader_lib, romfs=romfs,
                   os=os, re=re, json=json, shutil=shutil, sys=sys, errno=errno,
                   threading=threading, subprocess=subprocess)
        env['RT_PLANS'], env['RT_SKIPS'] = env['plan_rt']()
        if ordinary_files:
            for label, items in ordinary_files.items():
                for name, data in items.items():
                    (Path(stage_dirs[label]) / name).write_bytes(data)
                env['commit'](names=list(items))
        env['finish_rt_step']()
        for label in ('mac', 'ios'):
            if not want_set:
                dmsh_chain.write_stamp(stage_dirs[label], game_id, inputs)
            env['publish_library'](label)
        return env['RT_PLANS'], env['RT_SKIPS'], built_keys, dict(env['digests'])
    finally:
        store.close()
        shutil.rmtree(work, ignore_errors=True)


class RtCompile(unittest.TestCase):
    def setUp(self):
        self.plan = make_job([record()[0]])

    def test_ordinary_nvn2_graphics_job_accepts_short_control_sections(self):
        code = bytes(0x100) + b'constant data'
        env = lift('job_for', dmsh_ampere=dmsh_ampere, abi=abi, struct=struct, os=os,
                   FACTS={})
        with tempfile.TemporaryDirectory() as work:
            for size in (0x48, 0x50, 0x56, 0x57, 0xe0):
                with self.subTest(control_size=size):
                    control = bytearray(size)
                    struct.pack_into('<II', control, 0, 0x98761234, 0xc9)
                    struct.pack_into('<I', control, 0x38, 0x80)
                    struct.pack_into('<II', control, 0x40, 0x100, len(code))
                    raw = bytes(0x38) + code + control
                    job, c1 = env['job_for']('short-control', 'vs_other.bin', raw, work)
                    self.assertEqual((job['stage'], job['arch']), ('vs', 'sm86'))
                    self.assertEqual(Path(job['code']).read_bytes(), code[:0x80])
                    self.assertEqual(c1, b'constant data')

    def test_ordinary_job_still_rejects_nvn2_rt_stage_when_present(self):
        env = lift('job_for', dmsh_ampere=dmsh_ampere)
        for size in (0x57, 0xe0):
            with self.subTest(control_size=size):
                control = bytearray(size)
                struct.pack_into('<II', control, 0, 0x98761234, 0xc9)
                control[0x56] = 8
                raw = bytes(0x38) + bytes(0x80) + control
                with self.assertRaisesRegex(ValueError, 'stage8 RT record reached the ordinary shader path'):
                    env['job_for']('rt-control', 'vs_other.bin', raw, 'unused')

    def test_rewrites_keep_native_msl4_fences_and_execution_barriers(self):
        fence = ('atomic_thread_fence(mem_flags::mem_device, memory_order_seq_cst, '
                 'thread_scope_device);')
        barrier = 'threadgroup_barrier(mem_flags::mem_threadgroup);'
        translated = source().replace('kernel void main0()\n{\n}',
                                      'kernel void main0()\n{\n    ' + fence + '\n    ' + barrier + '\n}')
        rewritten = rt.rewrite(translated)
        self.assertEqual(rewritten.count(fence), 1)
        self.assertEqual(rewritten.count(barrier), 1)
        self.assertLess(rewritten.index(fence), rewritten.index(barrier))

    def test_native_functions_are_not_inlined(self):
        # spirv-cross's `void _N(...)` native functions only; helpers and the kernel keep their attributes
        translated = source().replace('kernel void main0()', 'void _12(thread uint& a)\n{\n}\n\n'
                                      'static inline void helper()\n{\n}\n\nkernel void main0()')
        rewritten = rt.rewrite(translated)
        self.assertIn('__attribute__((noinline)) void _12(thread uint& a)', rewritten)
        self.assertIn('static inline void helper()', rewritten)
        self.assertNotIn('noinline)) kernel', rewritten)

    def test_explicit_record_lengths_full_code_and_content_key(self):
        key, raw = keyed_record()
        parsed = rt.package_record(key, raw)
        self.assertEqual(parsed['code'], record()[0]['code'])
        self.assertEqual(parsed['control'], record()[0]['control'])
        self.assertEqual(parsed['key'], key)
        for bad in (raw[:-1], raw + b'\0', b'X' + raw[1:], raw[:0x38],
                    raw[:0x38] + bytes([raw[0x38] ^ 1]) + raw[0x39:]):
            with self.subTest(size=len(bad)), self.assertRaises(InvalidModule):
                rt.package_record(key, bad)
        with self.assertRaises(InvalidModule):
            rt.package_record('0' * 16, raw)

    def test_job_uses_complete_plan_and_cache_covers_all_modules(self):
        job = rt.translator_job(self.plan, '/external/linked.code', debug=False, reduced=True)
        self.assertEqual(job['stage'], 'cs')
        self.assertEqual(job['arch'], 'sm86')
        self.assertEqual(job['local'], [8, 4, 1])
        self.assertEqual(job['rt'], self.plan.rt)
        self.assertEqual(job['img'], {})
        self.assertNotIn('nvn2_cs', job)
        before = self.plan.code
        digest = rt.cache_digest(self.plan, b'tools', 'source', b'profile')
        for args in ((self.plan, b'tools2', 'source', b'profile'),
                     (self.plan, b'tools', 'source2', b'profile'),
                     (self.plan, b'tools', 'source', b'profile2'),
                     (make_job([record()[0], record(2)[0]]), b'tools', 'source', b'profile')):
            self.assertNotEqual(digest, rt.cache_digest(*args))
        self.assertEqual(self.plan.code, before)

    def test_rt_banks_manual_bindings_and_all_image_component_classes(self):
        # Offset0x140 + descriptor handle block0x430 + image table0x120 + slot7*8.
        image_word = (0x140 + 0x430 + 0x120 + 7 * 8) // 4
        names = [f'cp_i2d_cb3_{image_word:X}_{suffix}' for suffix in ('R32Float', 'R32Sint', 'R32Uint')]
        text = source(*[(f'texture2d<{ty}, access::write>', name)
                        for ty, name in zip(('float', 'int', 'uint'), names)])
        binds = rt.bindings(text, resources(), 0x140)
        self.assertEqual([b['kind'] for b in binds[:7]], ['support', 'rt_scene', 'rt_parameters',
                         'rt_errors', 'rt_instance_sbt', 'rt_bank0', 'rt_bank3'])
        for b in binds[5:7]:
            self.assertNotIn('reg', b)
            self.assertNotIn('bank', b)
            self.assertNotIn('fixed', b)
        for index, (b, name, ty) in enumerate(zip(binds[7:], names, ('float', 'int', 'uint')), 7):
            self.assertEqual((b['arg_id'], b['reg'], b['kind'], b['msl_name']), (index, 7, 'img', name))
            self.assertEqual(b['msl_type'], f'texture2d<{ty}, access::write>')
            self.assertNotIn('off', b)
        for name in ('cp_i2d_cb3_1A0_R32Uint', 'cp_i2d_cb3_19D_R32Uint',
                     'cp_i2d_cb4_19C_R32Uint', 'cp_i2d_tcb_19C_R32Uint',
                     'cp_i2d_cb3_400001A4_R32Uint', 'unrecognized'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                rt.bindings(source(('texture2d<uint, access::write>', name)), resources(), 0x140)

    def test_normal_raw_memory_and_pool_classification_is_retained(self):
        res = resources()
        res['sbufs'] = [dict(binding=9, slot=0, cb_slot=abi.GMEM_MAP_CB_SLOT, cb_offset=0, flags=0),
                        dict(binding=10, slot=1, cb_slot=abi.GMEM_MAP_CB_SLOT,
                             cb_offset=abi.GMEM_LOG_CB_OFFSET, flags=1)]
        res['notes'] = ['operation "Store" traced to no storage buffer']
        text = ('struct spvPool_cp_t_cb0_40000000 { uint n; ulong seen; array<texture2d<float>, 1> e; };\n' +
                source(('device RawMap*', 'cp_s0'), ('device RawLog*', 'cp_s1'),
                       ('constant spvPool_cp_t_cb0_40000000*', 'cp_t_cb0_40000000')))
        binds = rt.bindings(text, res, 0x140)
        self.assertEqual([b['kind'] for b in binds[-3:]], ['gmem_map', 'gmem_log', 'tex_pool'])
        self.assertTrue(all(b['rw'] for b in binds[-3:-1]))
        for name in ('cp_c4', 'cp_t2d_cb3_15C', 'cp_s2'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                rt.bindings(source(('device Unknown*', name)), res, 0x140)

    def test_manifest_records_all_modules_and_rejects_compiler_layout_mismatch(self):
        res = dict(resources(), rt=runtime(self.plan))
        result = rt.reflection(self.plan, source(), res, 'test-chain')
        self.assertEqual(result['stage'], 'rt')
        self.assertEqual(result['threadgroup_size'], [8, 4, 1])
        self.assertEqual(result['rt']['catalog'], self.plan.manifest)
        self.assertEqual(result['rt']['module_as_slots'], {'0000000000000001': [3]})
        self.assertEqual(result['rt']['catalog']['resources'][0]['data'], '')
        self.assertEqual(result['rt']['module_entries']['0000000000000001'], [
            dict(address=0, id=1, owner=1, kind=0, frame=96, entry_index=0, region_index=0),
            dict(address=32, id=2, owner=1, kind=0, frame=96, entry_index=0, region_index=1)])
        self.assertEqual(json.loads(json.dumps(result)), result)
        self.assertEqual(result['rt']['module_index'], {'0000000000000001': 0})
        for field in ('version', 'core_offset', 'descriptor_offset', 'local_bytes', 'parameter_words', 'scene_binding',
                      'address_base', 'native_stack_bytes'):
            broken = dict(res, rt=dict(res['rt'], **{field: -1}))
            with self.subTest(field=field), self.assertRaises(ValueError):
                rt.reflection(self.plan, source(), broken, 'test-chain')
        with self.assertRaises(ValueError):
            rt.reflection(self.plan, source(), resources(), 'test-chain')
        for dependencies in (None, {}, {'0': [32]}, {'0': [3, 3]}, {'0': [True]}, {'0': [], '256': []}):
            with self.subTest(dependencies=dependencies), self.assertRaises(ValueError):
                rt.reflection(self.plan, source(), dict(res, rt=dict(res['rt'], as_slots_by_module=dependencies)), 'test-chain')

    def test_failed_target_never_publishes_partial_library_or_reflection(self):
        # These are orchestration/failure spies, not fake successful shader tests.
        with tempfile.TemporaryDirectory(prefix='dm-rt-compile-test-') as tmp:
            work = Path(tmp)
            outputs = {t: str(work / t) for t in ('mac', 'ios')}
            root = work / rt.KEY
            def tool_failure(command):
                raise ValueError('translator deliberately rejected input')
            with patch.object(rt, '_run', tool_failure), self.assertRaisesRegex(ValueError, 'rejected'):
                rt.build_library(self.plan, work=tmp, outputs=outputs, targets={'mac', 'ios'},
                                 xlate='xlate', cross='cross', chain='chain', debug=True, reduced=True,
                                 compile_metal=Mock(), with_compiler=Mock())
            calls = []
            def metal_failure(target, src, lib):
                calls.append(target)
                Path(lib).write_bytes(b'partial target output for cleanup test')
                if target == 'ios':
                    raise subprocess.CalledProcessError(1, ['metal'])
            def tool_artifacts(command):
                if command[0] == 'xlate':
                    (root / 'rt_library.spv').write_bytes(b'not used by this failure spy')
                    (root / 'rt_library.res.json').write_text(json.dumps(dict(resources(), rt=runtime(self.plan))))
                else:
                    self.assertEqual(command[command.index('--msl-version') + 1], '40000')
                    (root / 'rt_library.metal').write_text(source())
            with (patch.object(rt, '_run', tool_artifacts),
                  patch.object(rt, 'rewrite', side_effect=lambda x: x)):
                with self.assertRaises(subprocess.CalledProcessError):
                    rt.build_library(self.plan, work=tmp, outputs=outputs, targets={'mac', 'ios'},
                                     xlate='xlate', cross='cross', chain='chain', debug=True, reduced=True,
                                     compile_metal=metal_failure, with_compiler=Mock())
            self.assertEqual(calls, ['mac', 'ios'])
            self.assertEqual(list((work / 'mac').glob('rt_library_b.*')), [])
            self.assertEqual(list((work / 'ios').glob('rt_library_b.*')), [])
            with (patch.object(rt, '_run', tool_artifacts),
                  patch.object(rt, 'rewrite', side_effect=lambda x: x)):
                with self.assertRaisesRegex(ValueError, 'produced no library'):
                    rt.build_library(self.plan, work=tmp, outputs=outputs, targets={'mac', 'ios'},
                                     xlate='xlate', cross='cross', chain='chain', debug=True, reduced=True,
                                     compile_metal=Mock(), with_compiler=Mock())
            self.assertEqual(list((work / 'mac').glob('rt_library_b.*')), [])
            self.assertEqual(list((work / 'ios').glob('rt_library_b.*')), [])

    def test_build_hook_replaces_universal_product_and_keeps_ordinary_cache(self):
        fp_key = rt.library_key(bytes(range(16)))
        self.assertTrue(rt.is_rt_key(rt.KEY))
        self.assertTrue(rt.is_rt_key(fp_key))
        self.assertFalse(rt.is_rt_key('a' * 16))
        self.assertFalse(rt.is_rt_key('rt_library_short'))
        self.assertNotEqual(rt.cache_digest(self.plan, b't', 'c', b'p'),
                            rt.cache_digest(self.plan, b't', 'c', b'p', key=fp_key))
        env = lift('owned_output', want={'1' * 16}, dmsh_rt_compile=rt,
                   BUILD_RT=True, RT_KEYS={'3' * 16}, STAMP_BEFORE={'mac': 'same', 'ios': 'outdated'}, INPUTS='same')
        self.assertTrue(env['owned_output']('mac', '1' * 16))
        self.assertTrue(env['owned_output']('mac', 'rt_library'))
        self.assertTrue(env['owned_output']('mac', fp_key))
        self.assertFalse(env['owned_output']('mac', '2' * 16))
        env['BUILD_RT'] = False
        self.assertFalse(env['owned_output']('mac', 'rt_library'))
        self.assertFalse(env['owned_output']('mac', fp_key))
        self.assertTrue(env['owned_output']('ios', 'rt_library'))
        self.assertTrue(env['owned_output']('ios', fp_key))
        helper = SimpleNamespace(KEY=rt.KEY, cache_digest=Mock(return_value='digest'),
                                 build_library=Mock(side_effect=ValueError('bad RT module')))
        env = lift('label_dir', 'stage_dir', 'rt_finish', dmsh_rt_compile=helper, TOOL_FP=b'', CODE_FP='', PROFILE_ROWS=b'',
                   digests={}, rule_fps={}, cache_lookup=Mock(return_value=(False, 'miss')),
                   restore_cache=Mock(), output_of=Mock(), publish_cache=Mock(), commit=Mock(),
                   w='/tmp', out='/tmp/out', IOSOUT=None, STAGE_DIR={}, TARGETS={'mac'}, XLATE='xlate', SPIRV_CROSS='cross',
                   CHAIN='chain', MTL=SimpleNamespace(compile=Mock(), with_compiler=Mock()),
                   PRE_STATS=Counter(), os=__import__('os'), json=json, subprocess=subprocess)
        self.assertEqual(env['rt_finish'](self.plan), ('rt_library', 'RT failed', 'bad RT module', None))
        self.assertNotIn('rt_library', env['digests'])
        env['publish_cache'].assert_not_called()
        env['commit'].assert_not_called()
        env['cache_lookup'].return_value = True, 'hit'
        env['restore_cache'].return_value = True
        env['output_of'].return_value = b'{"stage":"rt"}'
        self.assertEqual(env['rt_finish'](self.plan)[1], 'ok')
        self.assertIn('rt_library', env['digests'])
        env['commit'].assert_called_once_with('rt_library')

    def test_partial_selection_builds_all_rt_modules_only_when_requested(self):
        tree = ast.parse((TOOLS / 'dmsh_build.py').read_text())
        start = next(i for i, n in enumerate(tree.body) if isinstance(n, ast.Assign) and
                     any(isinstance(t, ast.Name) and t.id == 'keys' for t in n.targets) and
                     isinstance(n.value, ast.Call) and getattr(n.value.func, 'id', '') == 'build_keys')
        selection = ast.Module(body=tree.body[start:start + 4], type_ignores=[])
        ka, kb = '0' * 15 + 'a', '0' * 15 + 'b'
        seen = []
        env = lift('plan_rt', build_keys=lambda want, loc, pairs: sorted(want), want={kb}, loc={}, PAIRS={}, RT_KEYS={ka, kb},
                   dmsh_rt_build=SimpleNamespace(
                       group_records=lambda recs: ({bytes(16): [dict(key=int(k, 16)) for k, _ in recs]}, []),
                       make_job=list),
                   dmsh_rt_compile=SimpleNamespace(KEY=rt.KEY, library_key=rt.library_key,
                                                   package_record=lambda key, rec: (seen.append((key, rec)), (key, rec))[1]),
                   rec_of=lambda key: ('unclassified.bin', key.encode()), sys=sys)
        exec(compile(selection, 'dmsh_build.py', 'exec'), env)
        self.assertEqual(env['keys'], [])
        self.assertEqual(env['want'], {kb})  # nonempty: output cleanup must preserve ordinary libraries
        plans, skips = env['plan_rt']()
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0][0], 'rt_library')
        self.assertEqual(skips, [])
        self.assertEqual(seen, [(ka, ka.encode()), (kb, kb.encode())])
        seen.clear()
        env['want'] = {'raster'}
        exec(compile(selection, 'dmsh_build.py', 'exec'), env)
        self.assertEqual(env['keys'], ['raster'])
        self.assertEqual(env['plan_rt'](), ([], []))
        self.assertEqual(seen, [])

    def test_one_library_per_pipeline_of_one_rtcore_build(self):
        # A program's modules come from one library and the game makes each pipeline one program: one library per pipeline source
        keys = ['0' * 15 + c for c in 'abc']
        sources = {keys[0]: '/x.res#p@0x10#GLSLC@0x4#RT0', keys[1]: '/x.res#p@0x10#GLSLC@0x4#RT1', keys[2]: '/x.res#p@0x90#GLSLC@0x4#RT0'}
        env = lift('plan_rt', BUILD_RT=True, RT_KEYS=set(keys), want=set(), pc_of=sources,
                   rec_of=lambda key: ('rt_base.bin', key.encode()),
                   dmsh_rt_compile=SimpleNamespace(KEY=rt.KEY, library_key=rt.library_key, package_record=lambda key, rec: dict(key=key)),
                   dmsh_rt_build=SimpleNamespace(group_records=lambda recs: ({bytes(16): [dict(key=int(r['key'], 16)) for r in recs]}, []),
                                                 make_job=lambda group: sorted(r['key'] for r in group)), sys=sys)
        plans, skips = env['plan_rt']()
        self.assertEqual(skips, [])
        self.assertEqual(sorted(job for _, job in plans), [[0xa, 0xb], [0xc]])
        self.assertEqual({key for key, _ in plans}, {rt.library_key(bytes(16) + b'\0/x.res#p@0x10'), rt.library_key(bytes(16) + b'\0/x.res#p@0x90')})
        # One pipeline: the single library keeps its name
        env['pc_of'] = {k: '/x.res#p@0x10#GLSLC@0x4#RT0' for k in keys}
        self.assertEqual([key for key, _ in env['plan_rt']()[0]], [rt.KEY])

    def test_unsupported_rt_skips_only_rt_in_full_build_and_fails_when_requested(self):
        ka = '0' * 15 + 'a'
        def make_plan_env(*, want, make_job, package_record=lambda key, rec: dict(key=key, control=b'', code=b'')):
            return lift('plan_rt', BUILD_RT=True, RT_KEYS={ka}, want=want,
                        rec_of=lambda key: ('rt_other.bin', key.encode()),
                        dmsh_rt_compile=SimpleNamespace(KEY=rt.KEY, library_key=rt.library_key, package_record=package_record),
                        dmsh_rt_build=SimpleNamespace(group_records=lambda recs: ({bytes(16): [dict(key=int(ka, 16))]}, []),
                                                      make_job=make_job), sys=sys)
        env = make_plan_env(want=set(), make_job=Mock(side_effect=InvalidModule('unsupported executable entry kind')))
        self.assertEqual(env['plan_rt'](), ([], [('rt_library', 'unsupported executable entry kind')]))
        env = make_plan_env(want={ka}, make_job=Mock(side_effect=InvalidModule('unsupported executable entry kind')))
        with self.assertRaises(SystemExit):
            env['plan_rt']()
        env = make_plan_env(want=set(), make_job=list,
                            package_record=Mock(side_effect=InvalidModule('corrupt RT package record')))
        with self.assertRaises(SystemExit):
            env['plan_rt']()
        res = []
        fenv = lift('finish_rt_step', RT_SKIPS=[('rt_library', 'unsupported executable entry kind')], RT_PLANS=[], res=res,
                    dmsh_rt_compile=rt, progress=Mock(), rt_finish=Mock(), want=set())
        fenv['finish_rt_step']()
        self.assertEqual(res, [('rt_library', 'RT failed', 'unsupported executable entry kind', None)])
        fenv['rt_finish'].assert_not_called()
        res = []
        fenv = lift('finish_rt_step', RT_SKIPS=[], RT_PLANS=[('rt_library', self.plan)], res=res, dmsh_rt_compile=rt,
                    progress=Mock(), rt_finish=Mock(return_value=('rt_library', 'RT failed', 'compile failed', None)),
                    want=set())
        fenv['finish_rt_step']()
        self.assertEqual(res, [('rt_library', 'RT failed', 'compile failed', None)])
        with tempfile.TemporaryDirectory(prefix='dm-rt-fail-test-') as tmp:
            out, work = Path(tmp) / 'out', Path(tmp) / 'work'
            out.mkdir(); work.mkdir()
            res = []
            fenv = lift('finish_rt_step', RT_SKIPS=[], RT_PLANS=[('rt_library', self.plan)], res=res, dmsh_rt_compile=rt,
                        progress=Mock(), rt_finish=Mock(return_value=('rt_library', 'RT failed', 'compile failed', None)),
                        want={ka}, atomic_json=lambda p, obj: Path(p).write_text(json.dumps(obj)),
                        out=str(out), w=str(work), PROGRESS=None, os=os, shutil=shutil, sys=sys)
            with self.assertRaises(SystemExit):
                fenv['finish_rt_step']()
            self.assertFalse(work.exists())
            self.assertEqual(json.loads((out / '_b_build.json').read_text()),
                             [{'key': 'rt_library', 'st': 'RT failed', 'err': 'compile failed'}])

    def test_multiple_rtcore_builds_plan_compile_and_write_index(self):
        fp_a, fp_b = bytes(range(16)), bytes(16)
        key_a, key_b = rt.library_key(fp_a), rt.library_key(fp_b)
        rec_a1, _ = record(1, fingerprint=fp_a)
        rec_a2, _ = record(2, fingerprint=fp_a, entries=((('miss',), 8, 16),))
        rec_b1, _ = record(3, fingerprint=fp_b)
        by_key = {f"{r['key']:016x}": r for r in (rec_a1, rec_a2, rec_b1)}
        def make_env(want):
            return lift('plan_rt', BUILD_RT=True, RT_KEYS=set(by_key), want=want,
                        rec_of=lambda k: ('rt.bin', k.encode()),
                        dmsh_rt_compile=SimpleNamespace(KEY=rt.KEY, library_key=rt.library_key,
                                                        package_record=lambda k, _: by_key[k]),
                        dmsh_rt_build=SimpleNamespace(group_records=group_records, make_job=make_job), sys=sys)
        plans, skips = make_env(set())['plan_rt']()
        self.assertEqual(skips, [])
        self.assertEqual([k for k, _ in plans], [key_b, key_a])
        # Partial build requesting only group A still plans the complete current RT catalog.
        partial_plans, partial_skips = make_env({f'{1:016x}'})['plan_rt']()
        self.assertEqual(partial_skips, [])
        self.assertEqual([k for k, _ in partial_plans], [key_b, key_a])
        with tempfile.TemporaryDirectory(prefix='dm-rt-index-test-') as tmp:
            mac, ios = Path(tmp) / 'mac', Path(tmp) / 'ios'
            mac.mkdir(); ios.mkdir()
            res = []
            commit = Mock()
            fenv = lift('finish_rt_step', RT_SKIPS=[], RT_PLANS=plans, res=res, dmsh_rt_compile=rt,
                        progress=Mock(),
                        rt_finish=lambda plan, key=None: (key, 'ok', '', {'stage': 'rt'}),
                        want=set(), CHAIN='test-chain',
                        stage_dir=lambda label: str(mac if label == 'mac' else ios),
                        atomic_json=lambda p, obj: Path(p).write_text(json.dumps(obj)),
                        commit=commit, os=os)
            fenv['finish_rt_step']()
            self.assertEqual([(r[0], r[1]) for r in res], [(key_b, 'ok'), (key_a, 'ok')])
            expected = {
                'version': 1,
                'chain': 'test-chain',
                'libraries': {
                    f'{1:016x}': key_a + '_b',
                    f'{2:016x}': key_a + '_b',
                    f'{3:016x}': key_b + '_b',
                },
            }
            self.assertEqual(json.loads((mac / rt.INDEX).read_text()), expected)
            self.assertEqual(json.loads((ios / rt.INDEX).read_text()), expected)
            commit.assert_called_once_with(names=[rt.INDEX])

    def test_multiple_rtcore_builds_skip_only_unsupported_or_failing_group_in_full_build(self):
        fp_a, fp_b = bytes(range(16)), bytes(16)
        key_a, key_b = rt.library_key(fp_a), rt.library_key(fp_b)
        rec_a, _ = record(1, fingerprint=fp_a)
        rec_b_noraygen, _ = record(2, fingerprint=fp_b, entries=((('miss',), 8, 16),))
        by_key = {f'{1:016x}': rec_a, f'{2:016x}': rec_b_noraygen}
        def make_env(want):
            return lift('plan_rt', BUILD_RT=True, RT_KEYS=set(by_key), want=want,
                        rec_of=lambda k: ('rt.bin', k.encode()),
                        dmsh_rt_compile=SimpleNamespace(KEY=rt.KEY, library_key=rt.library_key,
                                                        package_record=lambda k, _: by_key[k]),
                        dmsh_rt_build=SimpleNamespace(group_records=group_records, make_job=make_job), sys=sys)
        plans, skips = make_env(set())['plan_rt']()
        self.assertEqual([k for k, _ in plans], [key_a])
        self.assertEqual(len(skips), 1)
        self.assertEqual(skips[0][0], key_b)
        self.assertIn('no ray-generation entry', skips[0][1])
        # Partial build requesting only valid group A succeeds and skips unsupported B.
        partial_plans, partial_skips = make_env({f'{1:016x}'})['plan_rt']()
        self.assertEqual([k for k, _ in partial_plans], [key_a])
        self.assertEqual([k for k, _ in partial_skips], [key_b])
        # Partial build requesting broken group B stops.
        with self.assertRaises(SystemExit):
            make_env({f'{2:016x}'})['plan_rt']()
        # Full build where group B fails during compilation still publishes group A and its index.
        plan_a, plan_b = make_job([rec_a]), make_job([record(3, fingerprint=fp_b)[0]])
        for want_keys in (set(), {f'{1:016x}'}):
            with self.subTest(want=want_keys), tempfile.TemporaryDirectory(prefix='dm-rt-partial-ok-') as tmp:
                mac = Path(tmp) / 'mac'; mac.mkdir()
                res, commit = [], Mock()
                def rt_finish(plan, key=None):
                    if key == key_b: return key, 'RT failed', 'translator failed', None
                    return key, 'ok', '', {'stage': 'rt'}
                fenv = lift('finish_rt_step', RT_SKIPS=[], RT_PLANS=[(key_b, plan_b), (key_a, plan_a)],
                            res=res, dmsh_rt_compile=rt, progress=Mock(), rt_finish=rt_finish, want=want_keys,
                            CHAIN='test-chain', stage_dir=lambda label, mac=mac: str(mac) if label == 'mac' else None,
                            atomic_json=lambda p, obj: Path(p).write_text(json.dumps(obj)),
                            commit=commit, os=os)
                fenv['finish_rt_step']()
                self.assertEqual([(r[0], r[1]) for r in res], [(key_b, 'RT failed'), (key_a, 'ok')])
                self.assertEqual(json.loads((mac / rt.INDEX).read_text()),
                                 {'version': 1, 'chain': 'test-chain', 'libraries': {f'{1:016x}': key_a + '_b'}})
                commit.assert_called_once_with(names=[rt.INDEX])
        # Partial build stops when the explicitly requested group B fails during compilation.
        with tempfile.TemporaryDirectory(prefix='dm-rt-partial-fail-') as tmp:
            out, work = Path(tmp) / 'out', Path(tmp) / 'work'
            out.mkdir(); work.mkdir()
            res = []
            def rt_finish_fail_b(plan, key=None):
                if key == key_b: return key, 'RT failed', 'translator failed', None
                return key, 'ok', '', {'stage': 'rt'}
            fenv = lift('finish_rt_step', RT_SKIPS=[], RT_PLANS=[(key_b, plan_b), (key_a, plan_a)],
                        res=res, dmsh_rt_compile=rt, progress=Mock(), rt_finish=rt_finish_fail_b,
                        want={f'{3:016x}'}, atomic_json=lambda p, obj: Path(p).write_text(json.dumps(obj)),
                        out=str(out), w=str(work), PROGRESS=None, os=os, shutil=shutil, sys=sys)
            with self.assertRaises(SystemExit):
                fenv['finish_rt_step']()
            self.assertFalse(work.exists())
            self.assertEqual(json.loads((out / '_b_build.json').read_text()),
                             [{'key': key_b, 'st': 'RT failed', 'err': 'translator failed'}])

    def test_cache_requires_ios_rt_source_without_changing_ordinary_outputs(self):
        fp_key = rt.library_key(bytes(range(16)))
        with tempfile.TemporaryDirectory(prefix='dm-rt-cache-test-') as tmp:
            out, ios = (Path(tmp) / label for label in ('mac', 'ios'))
            out.mkdir(); ios.mkdir()
            for directory in (out, ios):
                for key in ('rt_library', fp_key, 'a' * 16):
                    for ext in ('.json', '.metallib'):
                        (directory / (key + '_b' + ext)).write_text('test cache artifact')
                    if directory == out:
                        (directory / (key + '_b.metal')).write_text('test source artifact')
            env = lift('label_dir', 'stage_dir', 'cache_outputs', out=str(out), IOSOUT=str(ios), STAGE_DIR={}, TARGETS={'mac', 'ios'},
                       cache_path=lambda digest: digest, dmsh_rt_compile=rt, os=os)
            self.assertIsNotNone(env['cache_outputs']('a' * 16, 'digest'))
            self.assertIsNone(env['cache_outputs']('rt_library', 'digest'))
            self.assertIsNone(env['cache_outputs'](fp_key, 'digest'))
            (ios / 'rt_library_b.metal').write_text('test source artifact')
            (ios / (fp_key + '_b.metal')).write_text('test source artifact')
            self.assertIsNotNone(env['cache_outputs']('rt_library', 'digest'))
            self.assertIsNotNone(env['cache_outputs'](fp_key, 'digest'))

    def test_partial_image_drops_old_rt_and_preserves_unselected_ordinary_library(self):
        fp_key = rt.library_key(bytes(range(16)))
        with tempfile.TemporaryDirectory(prefix='dm-rt-publish-test-') as tmp:
            out = Path(tmp) / 'library'
            out.mkdir()
            image = shader_lib.image_of(out)
            keep = 'b' * 16 + '_b.metallib'
            shader_lib.write({'rt_library_b.metallib': b'old RT library',
                              fp_key + '_b.metallib': b'old multi RT library',
                              rt.INDEX: b'old index',
                              'a' * 16 + '_b.metallib': b'old selected library',
                              keep: b'old unselected library', 'inputs.tsv': b'stamp'}, image)
            (out / 'rt_library_b.json').write_bytes(b'new catalog')
            store = SimpleNamespace(blob_ids=lambda prefix: {}, delete_prefix=Mock())
            env = lift('owned_output', 'stage_dir', 'publish_library', want={'a' * 16}, dmsh_rt_compile=rt,
                       BUILD_RT=True,
                       label_dir=lambda label: str(out), STAGE='stage/test', STAGE_DIR={},
                       shader_lib=shader_lib, romfs=romfs, OLD_IMAGE={'mac': romfs.Path(image)},
                       OUT_KEY=re.compile(r'([0-9a-f]{16}|rt_library(?:_[0-9a-f]{10})?)_b'),
                       dmsh_chain=SimpleNamespace(STAMP='inputs.tsv'), STAMP_BEFORE={'mac': 'same'}, INPUTS='same',
                       STORE=store, os=os, shutil=shutil)
            env['publish_library']('mac')
            published = {p.name: p.read_bytes() for p in romfs.Path(image).iterdir()}
            self.assertEqual(published, {keep: b'old unselected library', 'inputs.tsv': b'stamp', 'rt_library_b.json': b'new catalog'})

    def test_partial_rt_rebuild_preserves_unrelated_fingerprint_on_mac_and_ios(self):
        fp_a, fp_b = bytes(range(16)), bytes(16)
        key_a, key_b = rt.library_key(fp_a), rt.library_key(fp_b)
        rec_a1, _ = record(1, fingerprint=fp_a)
        rec_a2, _ = record(2, fingerprint=fp_a, entries=((('miss_a',), 8, 16),))
        rec_b1, _ = record(3, fingerprint=fp_b)
        rec_b2, _ = record(4, fingerprint=fp_b, entries=((('miss_b',), 8, 16),))
        by_key = {f"{r['key']:016x}": r for r in (rec_a1, rec_a2, rec_b1, rec_b2)}
        keep = 'b' * 16 + '_b.metallib'
        with tempfile.TemporaryDirectory(prefix='dm-rt-full-partial-') as tmp:
            root = Path(tmp)
            mac_dir, ios_dir, cas = root / 'mac/b-test-chain', root / 'ios/b-test-chain', root / 'cas.db'
            plans, skips, built, digests = run_rt_catalog_build(
                by_key, mac_dir=mac_dir, ios_dir=ios_dir, cas_path=cas, chain='test-chain',
                ordinary_files={'mac': {keep: b'mac ordinary'}, 'ios': {keep: b'ios ordinary'}})
            self.assertEqual(skips, [])
            self.assertEqual([k for k, _ in plans], [key_b, key_a])
            self.assertEqual(built, [key_b, key_a])
            # Drop only group A from CAS so partial rebuild of A must recompile A while reusing cached B.
            store = shader_cache.Store(str(cas))
            try:
                store.delete_prefix(f'shader/{digests[key_a]}/')
            finally:
                store.close()
            plans2, skips2, built2, _ = run_rt_catalog_build(
                by_key, mac_dir=mac_dir, ios_dir=ios_dir, cas_path=cas, chain='test-chain',
                want={f'{1:016x}'})
            self.assertEqual(skips2, [])
            self.assertEqual([k for k, _ in plans2], [key_b, key_a])
            self.assertEqual(built2, [key_a])  # B was restored from CAS without rebuilding
            expected_index = {
                'version': 1,
                'chain': 'test-chain',
                'libraries': {
                    f'{1:016x}': key_a + '_b',
                    f'{2:016x}': key_a + '_b',
                    f'{3:016x}': key_b + '_b',
                    f'{4:016x}': key_b + '_b',
                },
            }
            for label, d, expected_keep in (('mac', mac_dir, b'mac ordinary'), ('ios', ios_dir, b'ios ordinary')):
                with self.subTest(target=label):
                    published = {p.name: p.read_bytes() for p in romfs.Path(shader_lib.image_of(str(d))).iterdir()}
                    self.assertEqual(published[keep], expected_keep)
                    self.assertEqual(shader_lib.read_stamp(str(d)).get('inputs'), 'same-inputs')
                    self.assertEqual(json.loads(published[rt.INDEX]), expected_index)
                    for key in (key_a, key_b):
                        for ext in ('.metal', '.metallib', '.json'):
                            self.assertIn(key + '_b' + ext, published)
                        meta = json.loads(published[key + '_b.json'])
                        self.assertEqual(meta['target'], label)
                        self.assertEqual(meta['chain'], 'test-chain')


if __name__ == '__main__':
    unittest.main()
