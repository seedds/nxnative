"""Production RT catalog/program validation with generated inputs and Metal."""
import hashlib
import json
from pathlib import Path
import platform
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
NVN = HERE.parent / 'nvn'
sys.path.insert(0, str(HERE.parents[1] / 'tools'))
sys.path.insert(0, str(HERE.parent / 'tools'))
sys.path.insert(0, str(HERE))
import romfs
import shader_cache
import shader_lib
from dmsh_rt_build import make_job
from dmsh_rt_compile import INDEX, index_document, library_key, reflection
from test_dmsh_rt_build import record
from test_dmsh_rt_compile import run_rt_catalog_build



def _parameter_extent(plan):
    # Membership words from 24, one per 32 logical IDs, then two words of code address per module (dmsh_rt_compile.reflection)
    address_base = 24 + max(e['id'] for e in plan.rt['entries']) // 32 + 1
    return dict(parameter_words=(address_base + 2 * len(plan.modules) + 3) & ~3, address_base=address_base,
                native_stack_bytes=plan.native_stack_bytes)

def _build_fixture_group(specs, *, fingerprint, code_salt, key_name=None):
    records = []
    for i, (kind, regions, frame) in enumerate(specs):
        item, _ = record(entries=((regions, kind, frame),), fingerprint=fingerprint)
        code = bytearray(item['code'])
        struct.pack_into('<I', code, 4, code_salt + i + 1)  # Distinct content keys; code is not executed by this catalog fixture.
        control = item['control']
        key = hashlib.sha256(control[:0x30] + bytes(4) + control[0x34:0x48] + code).hexdigest()[:16]
        records.append(dict(key=key, control=control, code=bytes(code)))
    plan = make_job(records)
    runtime = dict(version=1, scene_binding=1, parameters_binding=2, errors_binding=3, instance_sbt_binding=4,
                   **_parameter_extent(plan), local_bytes=plan.local_memory_bytes, local_bias=65536, image_class_base=16,
                   membership_base=24, core_offset=0, descriptor_offset=320, entries=plan.rt['entries'],
                   as_slots_by_module={str(module.address): [] if module.entries[0].kind == 8 else [3]
                                       for module in plan.modules})
    res = dict(rt=runtime, notes=[], cbufs=[], sbufs=[], textures=[], images=[])
    rt = reflection(plan, 'kernel void main0() {}', res, 'synthetic-catalog',
                    **(dict(key=key_name) if key_name else {}))['rt']
    primary = [dict(id=plan.module_entries[int(item['key'], 16)][0].id, kind=kind)
               for item, (kind, _, _) in zip(records, specs)]
    return records, plan, rt, primary


class RayTracingProgram(unittest.TestCase):
    def _run_program(self, root: Path, fixture: dict, records: list[dict], records_b: list[dict]) -> None:
        clang = shutil.which('clang')
        if not clang or platform.system() != 'Darwin':
            self.skipTest('requires Apple clang and Metal')
        source = (NVN / 'hle_nvn.c').read_text()
        key_code = source[source.index('#define NVN2_KEY_CTL'):source.index('int prog_key(')]
        template = (HERE / 'rt_api/program.m').read_text().replace('/* PRODUCTION_SHADER_KEY */', key_code)
        (root / 'fixture.json').write_text(json.dumps(fixture))
        for i, item in enumerate(records):
            for suffix, field in (('.ctl', 'control'), ('.code', 'code')):
                (root / f'module{i}{suffix}').write_bytes(item[field])
        for i, item in enumerate(records_b):
            for suffix, field in (('.ctl', 'control'), ('.code', 'code')):
                (root / f'multi_b{i}{suffix}').write_bytes(item[field])
        test, binary = root / 'program.m', root / 'program'
        if not binary.exists():
            test.write_text(template)
            result = subprocess.run([clang, '-O1', '-g', '-Wall', '-Wextra', '-Werror', '-Wno-deprecated-declarations',
                                     '-fobjc-arc', '-I', str(NVN), '-I', str(NVN / 'include'), str(test),
                                     '-framework', 'Metal', '-framework', 'Foundation', '-o', str(binary)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = subprocess.run([str(binary), str(root)], capture_output=True, text=True)
        if result.returncode == 77:
            self.skipTest('no Metal device')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('0 failures', result.stdout)
        print(result.stdout.strip())

    def test_catalog_membership_serial_handles_and_borrowed_input_lifetime(self):
        specs = ((0, ('begin', 'resume'), 96), (7, ('closest',), 32), (8, ('miss',), 16))
        fp_a, fp_b = bytes(range(16)), bytes(16)
        records, plan_a, rt, primary = _build_fixture_group(specs, fingerprint=fp_a, code_salt=0)
        key_a, key_b = library_key(fp_a), library_key(fp_b)
        _, _, rt_a, _ = _build_fixture_group(specs, fingerprint=fp_a, code_salt=0, key_name=key_a)
        records_b, plan_b, rt_b, primary_b = _build_fixture_group(((0, ('ray_b',), 64), (8, ('miss_b',), 16)),
                                                                  fingerprint=fp_b, code_salt=100, key_name=key_b)
        index = index_document([(key_a, plan_a), (key_b, plan_b)], 'synthetic-catalog')
        fixture = dict(rt=rt, module_keys=[item['key'] for item in records], primary=primary,
                       multi=dict(index_name=INDEX, index=index, lib_a=key_a + '_b', lib_b=key_b + '_b',
                                  rt_a=rt_a, rt_b=rt_b, primary_b=primary_b))
        with tempfile.TemporaryDirectory(prefix='dm-rt-program-') as tmp:
            self._run_program(Path(tmp), fixture, records, records_b)

    def test_partial_rt_rebuild_preserves_runtime_lookup_on_mac_and_ios(self):
        specs_a = ((0, ('begin', 'resume'), 96), (7, ('closest',), 32), (8, ('miss',), 16))
        specs_b = ((0, ('ray_b',), 64), (8, ('miss_b',), 16))
        fp_a, fp_b = bytes(range(16)), bytes(16)
        records_a, _, rt_single, primary_a = _build_fixture_group(specs_a, fingerprint=fp_a, code_salt=0)
        key_a, key_b = library_key(fp_a), library_key(fp_b)
        records_b, _, _, primary_b = _build_fixture_group(specs_b, fingerprint=fp_b, code_salt=100, key_name=key_b)
        by_key = {item['key']: item for item in (*records_a, *records_b)}

        def build_refl(plan, key, chain):
            runtime = dict(version=1, scene_binding=1, parameters_binding=2, errors_binding=3, instance_sbt_binding=4,
                           **_parameter_extent(plan), local_bytes=plan.local_memory_bytes, local_bias=65536, image_class_base=16,
                           membership_base=24, core_offset=0, descriptor_offset=320, entries=plan.rt['entries'],
                           as_slots_by_module={str(m.address): [] if m.entries[0].kind == 8 else [3] for m in plan.modules})
            res = dict(rt=runtime, notes=[], cbufs=[], sbufs=[], textures=[], images=[])
            return reflection(plan, 'kernel void main0() {}', res, chain, key=key)

        with tempfile.TemporaryDirectory(prefix='dm-rt-partial-runtime-') as tmp:
            root = Path(tmp)
            mac_dir, ios_dir = root / 'mac/b-synthetic-catalog', root / 'ios/b-synthetic-catalog'
            cas = root / 'cas.db'
            _, skips, built, digests = run_rt_catalog_build(
                by_key, mac_dir=mac_dir, ios_dir=ios_dir, cas_path=cas, chain='synthetic-catalog',
                build_reflection=build_refl)
            self.assertEqual(skips, [])
            self.assertEqual(built, [key_b, key_a])
            # Evict only group A from CAS, then run a partial rebuild requesting only one module of A.
            store = shader_cache.Store(str(cas))
            try:
                store.delete_prefix(f'shader/{digests[key_a]}/')
            finally:
                store.close()
            _, skips2, built2, _ = run_rt_catalog_build(
                by_key, mac_dir=mac_dir, ios_dir=ios_dir, cas_path=cas, chain='synthetic-catalog',
                want={records_a[0]['key']}, build_reflection=build_refl)
            self.assertEqual(skips2, [])
            self.assertEqual(built2, [key_a])
            run_dir = root / 'runtime'
            run_dir.mkdir()
            for label, d in (('mac', mac_dir), ('ios', ios_dir)):
                with self.subTest(target=label):
                    published = {p.name: p.read_bytes() for p in romfs.Path(shader_lib.image_of(str(d))).iterdir()}
                    self.assertEqual(shader_lib.read_stamp(str(d)).get('inputs'), 'same-inputs')
                    for key in (key_a, key_b):
                        for ext in ('.metal', '.metallib', '.json'):
                            self.assertIn(key + '_b' + ext, published)
                    index = json.loads(published[INDEX])
                    rt_a = json.loads(published[key_a + '_b.json'])['rt']
                    rt_b = json.loads(published[key_b + '_b.json'])['rt']
                    fixture = dict(rt=rt_single, module_keys=[item['key'] for item in records_a], primary=primary_a,
                                   multi=dict(index_name=INDEX, index=index, lib_a=key_a + '_b', lib_b=key_b + '_b',
                                              rt_a=rt_a, rt_b=rt_b, primary_b=primary_b))
                    self._run_program(run_dir, fixture, records_a, records_b)


if __name__ == '__main__':
    unittest.main()
