"""Offline compilation of one universal NVN2 ray-tracing library.

Package records and metadata define the inputs. No engine filenames, shader
variations, image-format answer table or native private shader-group flags are
used. Metal compilation and publication use the caller's normal target cache.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Set
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import re
import struct
import subprocess
from typing import Any

import dmsh_abi as abi
import dmsh_atomic
import dmsh_chain
import dmsh_reflect
import dmsh_rewrite
import dmsh_wide
from dmsh_rt import InvalidModule
from dmsh_rt_build import BuiltJob


KEY = 'rt_library'
INDEX = 'rt_library_b_index.json'
_RT_KEY = re.compile(r'rt_library(?:_[0-9a-f]{10})?$')
LOCAL = (8, 4, 1)
CROSS_ARGS = ('--msl', '--msl-version', '40000', '--msl-argument-buffers',
              '--msl-texture-buffer-native', '--msl-pad-fragment-output')
_MANUAL = {'rt_scene': abi.KIND_RT_SCENE, 'rt_dispatch': abi.KIND_RT_PARAMETERS,
           'rt_errors': abi.KIND_RT_ERRORS, 'rt_instance_sbt': abi.KIND_RT_INSTANCE_SBT,
           'cp_c0': abi.KIND_RT_BANK0, 'cp_c3': abi.KIND_RT_BANK3,
           'rt_vft': abi.KIND_RT_VFT}
_IMAGE = re.compile(r'cp_i\w*?_cb(\d+)_([0-9A-F]+)(?:_|$)')


def package_record(key: str, record: bytes) -> dict:
    """Read the explicit BTCDBTCD lengths, preserving the complete code area."""
    if (not re.fullmatch(r'[0-9a-f]{16}', key) or len(record) < 0x38 or
            record[:8] != b'BTCDBTCD' or record[8:16].hex() != key):
        raise InvalidModule(f'{key}: invalid RT package record header/key')
    control_size, code_size = struct.unpack_from('<II', record, 0x28)
    if len(record) != 0x38 + code_size + control_size:
        raise InvalidModule(f'{key}: RT package record lengths disagree with its extent')
    control = record[0x38 + code_size:]
    code = record[0x38:0x38 + code_size]
    identity = control[:0x30] + bytes(4) + control[0x34:0x48] + code
    if hashlib.sha256(identity).hexdigest()[:16] != key:
        raise InvalidModule(f'{key}: RT package record content key disagrees')
    return dict(key=key, control=control, code=code)


def library_key(fingerprint: bytes) -> str:
    """Stable short library key for one RTCore build when a game ships multiple builds."""
    return f'{KEY}_{hashlib.sha256(fingerprint).hexdigest()[:10]}'


def is_rt_key(key: str) -> bool:
    return bool(_RT_KEY.fullmatch(key))


def index_document(plans: Iterable[tuple[str, BuiltJob]], chain: str) -> dict:
    """Map each built RT module key to the library name holding its RTCore build."""
    libraries: dict[str, str] = {}
    for key, plan in sorted(plans, key=lambda item: item[0]):
        for module in plan.modules:
            libraries[f'{module.key:016x}'] = key + '_b'
    return dict(version=1, chain=chain, libraries=dict(sorted(libraries.items())))


def cache_digest(plan: BuiltJob, tools: bytes, code: str, profile: bytes, *, key: str = KEY) -> str:
    """The universal product changes when any module or compilation input does."""
    prefix = b'' if key == KEY else b'rt-library-key\0' + key.encode() + b'\0'
    payload = (prefix + b'rt-library-v1\0' + json.dumps(plan.manifest, sort_keys=True, separators=(',', ':')).encode() +
               b'\0tools\0' + tools + b'\0code\0' + code.encode() + b'\0profile\0' + profile)
    return hashlib.sha256(payload).hexdigest()


def translator_job(plan: BuiltJob, code_path: str, *, debug: bool, reduced: bool, key: str = KEY) -> dict:
    return dict(key=key, stage='cs', arch='sm86', code=code_path, local=list(LOCAL),
                tex={}, img={}, attr={}, fout={}, c1='', debug=debug, reduced=reduced, rt=plan.rt)


def _image_slot(name: str, descriptor_offset: int, key: str = KEY) -> int:
    m = _IMAGE.match(name)
    if not m or int(m[1]) != 3:
        raise ValueError(f'{key}: unsupported RT image handle resource {name}')
    handle = int(m[2], 16)
    if handle > 0xffffffff or handle >> 28 > 3:
        raise ValueError(f'{key}: unsupported RT image handle encoding {name}')
    # Same TextureHandle packed offsets used by the translator accessor. Native
    # bank3 image handles follow the metadata-defined descriptor arena layout.
    words = [handle & 0x3fff]
    if handle >> 28 not in (0, 3):
        words.append((handle >> 14) & 0x3fff)
    base = descriptor_offset + abi.RT_DESCRIPTOR_HANDLES + abi.C2_IMG
    slots = {(word * 4 - base) // abi.C2_ROW for word in words
             if 0 <= word * 4 - base < abi.RT_IMAGE_SLOTS * abi.C2_ROW and
             (word * 4 - base) % abi.C2_ROW == 0}
    if len(slots) != 1:
        raise ValueError(f'{key}: RT image handle {name} does not name one image slot')
    return slots.pop()


def bindings(msl: str, resources: dict, descriptor_offset: int, *, key: str = KEY) -> list[dict]:
    """Reuse normal pools/raw-map reflection, with explicit RT bank/image kinds."""
    result = dmsh_reflect.reflect(key, 'cs', msl, resources)
    for binding in result:
        name = binding['msl_name']
        if name in _MANUAL:
            ty, argument = binding['msl_type'], binding['arg_id']
            binding.clear()
            binding.update(msl_name=name, msl_type=ty, arg_id=argument, kind=_MANUAL[name])
        elif name.startswith('cp_i') and binding['kind'] != abi.KIND_IMG_POOL:
            binding.update(kind=abi.KIND_IMG, reg=_image_slot(name, descriptor_offset, key))
            binding.pop('off', None)
            binding.pop('tbx', None)
        if binding['kind'] == abi.KIND_UNKNOWN:
            raise ValueError(f'{key}: unrecognized RT resource {name}')
        if binding['kind'] in (abi.KIND_CBUF, abi.KIND_IMG_UBO, abi.KIND_IMG_PUSH, abi.KIND_DRVCB,
                                abi.KIND_TEX_UBO, abi.KIND_SAMP_UBO, abi.KIND_TBUF_UBO,
                                abi.KIND_SBUF_UBO, abi.KIND_SBUF_PUSH, abi.KIND_UBO_PTR):
            raise ValueError(f'{key}: unsupported ordinary bank resource in RT library: {name}')
        if 'reg' in binding and binding['reg'] is None:
            raise ValueError(f'{key}: RT resource has no decoded slot: {name}')
    return result


def reflection(plan: BuiltJob, source: str, resources: dict, chain: str, *, key: str = KEY,
               visible_functions: list[str] | None = None) -> dict:
    """Join verified compiler runtime layout with the immutable input catalog."""
    runtime = resources.get('rt')
    if not isinstance(runtime, dict):
        raise ValueError(f'{key}: translator did not emit RT runtime metadata')
    expected = dict(version=1, scene_binding=1, parameters_binding=2, errors_binding=3,
                    instance_sbt_binding=4, core_offset=plan.rt['core_offset'],
                    descriptor_offset=plan.rt['descriptor_offset'], image_class_base=abi.RT_IMAGE_CLASSES,
                    membership_base=abi.RT_MEMBERSHIP, local_bytes=plan.local_memory_bytes,
                    local_bias=abi.RT_LOCAL_BIAS, entries=plan.rt['entries'])
    for name, value in expected.items():
        if runtime.get(name) != value:
            raise ValueError(f'{key}: translator RT {name} disagrees with the link plan/ABI')
    max_id = max(entry.id for module in plan.modules for entry in module.entries)
    rodata_base = abi.RT_MEMBERSHIP + max_id // 32 + 1
    rodata_targets = len(plan.rodata_targets)
    words = (rodata_base + rodata_targets * 2 + 3) & ~3
    if runtime.get('parameter_words') != words:
        raise ValueError(f'{key}: translator RT parameter extent disagrees with entry IDs')
    if (rodata_targets or 'rodata_base' in runtime) and runtime.get('rodata_base') != rodata_base:
        raise ValueError(f'{key}: translator RT rodata_base disagrees with the link plan/ABI')
    if (rodata_targets or 'rodata_targets' in runtime) and runtime.get('rodata_targets') != rodata_targets:
        raise ValueError(f'{key}: translator RT rodata_targets disagrees with the link plan/ABI')
    if (plan.native_stack_bytes or 'native_stack_bytes' in runtime) and runtime.get('native_stack_bytes') != plan.native_stack_bytes:
        raise ValueError(f'{key}: translator RT native_stack_bytes disagrees with the link plan/ABI')
    dependencies = runtime.get('as_slots_by_module')
    if not isinstance(dependencies, dict) or set(dependencies) != {str(module.address) for module in plan.modules}:
        raise ValueError(f'{key}: translator RT module AS dependencies are missing/inconsistent')
    module_as_slots = {}
    for module in plan.modules:
        slots = dependencies[str(module.address)]
        if (not isinstance(slots, list) or any(type(slot) is not int or not 0 <= slot < 32 for slot in slots) or
                slots != sorted(set(slots))):
            raise ValueError(f'{key}: translator RT module AS slot list is invalid')
        module_as_slots[f'{module.key:016x}'] = list(slots)
    entry = re.search(r'\bkernel\s+\S+\s+(\w+)\s*\(', source)
    if not entry:
        raise ValueError(f'{key}: translated MSL has no kernel entry')
    notes = list(resources.get('notes', ()))
    if any(n.startswith('translator: Failed to find handle source') for n in notes):
        raise ValueError(f'{key}: translator removed a native resource access')
    rt: dict[str, Any] = dict(runtime, catalog=plan.manifest, module_as_slots=module_as_slots,
              module_entries={f'{module.key:016x}':
                              [dict(entry.job_record(), entry_index=entry.entry_index,
                                    region_index=entry.region_index) for entry in module.entries]
                              for module in plan.modules})
    if visible_functions:
        rt['visible_functions'] = list(visible_functions)
    return dict(key=key + '_b', route='B', chain=chain, dm_ctl=key, source='all stage8 modules',
                stage='rt', entry=entry[1], msl_entry_kind='kernel', threadgroup_size=list(LOCAL),
                bindings=bindings(source, resources, plan.rt['descriptor_offset'], key=key), rt=rt,
                notes=notes, drv_reads={}, drv_unfillable=[], c1='', vertex_inputs=[], raster={})


def rewrite(source: str) -> str:
    """The shared memory/resource rewrites applicable to native RT functions."""
    source = dmsh_atomic.check_msl(source)
    for transform in (dmsh_rewrite.precise, dmsh_rewrite.bit0_mask,
                      dmsh_rewrite.select_guards, dmsh_rewrite.mul_extended, dmsh_rewrite.float_add_msl,
                      dmsh_rewrite.gather_offsets, dmsh_rewrite.ldsm_barriers, dmsh_rewrite.hmma_msl, dmsh_rewrite.shared_store_msl,
                      dmsh_reflect.pool_arrays, dmsh_wide.wide_loads, dmsh_rewrite.tg_fence,
                      dmsh_rewrite.border_emu, dmsh_rewrite.uniform_tests):
        source = transform(source)
    if 'dmsh_raw_find' in source:
        source = dmsh_rewrite.raw_noinline(source)
    if 'dmsh_sparse_storage_' in source:
        source = dmsh_rewrite.sparse_storage_inline(source)
    if 'dm_pool_read_1d(' in source:
        source = dmsh_reflect.hoist_pool_read_1d(source, 'cs')
    return dmsh_rewrite.max_threads(source, list(LOCAL))


def _run(command: list[str], *, key: str = KEY) -> None:
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()[-2000:]
        raise ValueError(f'{key}: {Path(command[0]).name} failed ({result.returncode}): {detail}')


_FN_PREFIX = r'(?:(?:static|inline|__attribute__\(\([^)]*\)\))\s+)*'


def _rewrite_file(path_str: str) -> str:
    return rewrite(Path(path_str).read_text())


def _metal_tools(target: str) -> tuple[list[str], list[str]]:
    if target == 'mac':
        sdk = subprocess.check_output(['xcrun', '-sdk', 'macosx', '--show-sdk-path'], text=True).strip()
        metal = subprocess.check_output(['xcrun', '-sdk', 'macosx', '-f', 'metal'], text=True).strip()
        metallib = subprocess.check_output(['xcrun', '-sdk', 'macosx', '-f', 'metallib'], text=True).strip()
        return [metal, '-isysroot', sdk, *dmsh_chain.MAC_METAL[4:], '-fbracket-depth=1024'], [metallib]
    if target == 'ios':
        ios_dir = str(Path(__file__).resolve().parents[2] / 'ios' / 'tools')
        import sys
        if ios_dir not in sys.path:
            sys.path.insert(0, ios_dir)
        import ios_metal
        m_cmd, l_cmd = ios_metal.tools()
        return [*m_cmd, *ios_metal.DEPTH], list(l_cmd)
    raise ValueError(f'unsupported RT Metal target {target}')


def _build_sharded_vft(root: Path, shards: list[dict], *, cross: str, targets: Set[str],
                       outputs: Mapping[str, str], key: str = KEY, vft_dispatch: bool = False) -> tuple[str, list[str]]:
    """Convert sharded RT SPIR-V into [[visible]] VFT Metal units, compile in parallel, and pack."""
    workers = max(1, min(len(shards), os.cpu_count() or 4))
    run_kw = {} if key == KEY else {'key': key}

    def run_cross(s: dict) -> Path:
        spv = root / s['file']
        mtl = root / (s['name'] + '.raw.metal')
        _run([cross, *CROSS_ARGS, str(spv), '--output', str(mtl)], **run_kw)
        return mtl

    with ThreadPoolExecutor(max_workers=workers) as ex:
        raw_paths = list(ex.map(run_cross, shards))

    try:
        ctx = multiprocessing.get_context('fork')
        with ProcessPoolExecutor(max_workers=workers, mp_context=ctx) as ex:
            rewritten_srcs = list(ex.map(_rewrite_file, [str(p) for p in raw_paths]))
    except (OSError, ValueError):
        with ThreadPoolExecutor(max_workers=workers) as ex:
            rewritten_srcs = list(ex.map(_rewrite_file, [str(p) for p in raw_paths]))

    driver_src = rewritten_srcs[0]
    entry_shards = [(s['name'], s['funcs'], src) for s, src in zip(shards[1:], rewritten_srcs[1:])]

    pool_structs: dict[str, str] = {}
    desc_structs: dict[str, str] = {}
    spv_unsafe_array_def: str = ''
    desc_fields: dict[str, str] = {}
    entry_calls: dict[str, str] = {}
    extra_kernel_params: dict[str, str] = {}
    extra_locals: dict[str, str] = {}

    def extract_desc(src: str) -> None:
        nonlocal spv_unsafe_array_def
        if not spv_unsafe_array_def:
            ua_m = re.search(r'template<typename T, size_t Num>\s*struct spvUnsafeArray\s*\{.*?\n\};', src, re.S)
            if ua_m:
                spv_unsafe_array_def = ua_m.group(0)
        m = re.search(r'struct spvDescriptorSetBuffer0\s*\{([^}]*)\};', src, re.S)
        if m:
            for fm in re.finditer(r'^\s*(.+?)\s+(\w+)\s*\[\[id\(\d+\)\]\];', m.group(1), re.M):
                ty = fm.group(1).strip()
                desc_fields.setdefault(fm.group(2), ty)
                for sm in re.finditer(r'\b(_\d+)\b', ty):
                    sname = sm.group(1)
                    if sname not in desc_structs:
                        dm_s = re.search(rf'struct {sname}\s*\{{[^}}]*\}};', src, re.S)
                        if dm_s:
                            desc_structs[sname] = dm_s.group(0)
        for pm in re.finditer(r'struct (spvPool_\w+)\s*\{[^}]*\};', src, re.S):
            pool_structs.setdefault(pm.group(1), pm.group(0))

    extract_desc(driver_src)
    for name, funcs, src in entry_shards:
        extract_desc(src)
        mm = re.search(r'\n(?:\[\[max_total_threads_per_threadgroup\([^\n]*\)\]\]\s*)?kernel\s+void\s+main0\(([^\n]*)\)\s*\{(.*)\}\s*$', src, re.S)
        if not mm:
            raise ValueError(f'{key}: RT shard {name} has no synthetic main0')
        for param in mm.group(1).split(','):
            param = param.strip()
            if not param or 'spvDescriptorSet0' in param:
                continue
            vm = re.search(r'(\w+)\s*\[\[', param)
            if vm:
                extra_kernel_params.setdefault(vm.group(1), param)
        for line in mm.group(2).splitlines():
            ls = line.strip()
            if not ls:
                continue
            cm = re.match(r'(dmsh_rt_entry_\d+)\((.*)\);$', ls)
            if cm:
                entry_calls[cm.group(1)] = ls
            else:
                lm = re.search(r'\b(_\d+|gl_\w+)\s*(?:=|;)', ls)
                if lm:
                    extra_locals.setdefault(lm.group(1), ls)

    tg_var: tuple[str, str] | None = None
    state_fields: list[tuple[str, str]] = []
    for vname, ldecl in extra_locals.items():
        if ldecl.startswith('threadgroup '):
            rest = ldecl[len('threadgroup '):].rstrip(';').strip()
            tg_ty = rest[:rest.rfind(vname)].strip()
            tg_var = (vname, tg_ty)
        else:
            ty = ldecl.split(vname)[0].strip()
            state_fields.append((ty, vname))
    for vname, pdecl in extra_kernel_params.items():
        ty = pdecl.split(vname)[0].strip()
        state_fields.append((ty, vname))

    tg_param = f', threadgroup {tg_var[1]}& smem' if tg_var else ''
    tg_sig = f', threadgroup {tg_var[1]}&' if tg_var else ''
    tg_arg = f', {tg_var[0]}' if tg_var else ''
    desc_fields['rt_vft'] = f'visible_function_table<void(thread RtState&{tg_sig}, constant spvDescriptorSetBuffer0&)>'

    state_struct = 'struct RtState\n{\n' + ''.join(f'    {ty} {nm};\n' for ty, nm in state_fields) + '};\n'
    unified_desc = ('struct spvDescriptorSetBuffer0;\n' + state_struct + '\nstruct spvDescriptorSetBuffer0\n{\n' +
                    ''.join(f'    {ty} {nm} [[id({idx})]];\n' for idx, (nm, ty) in enumerate(desc_fields.items())) + '};\n')
    st_names = {nm for _, nm in state_fields}

    def wrapper_call(call_str: str) -> str:
        cm = re.match(r'(dmsh_rt_entry_\d+)\((.*)\);$', call_str)
        assert cm
        args = [a.strip() for a in cm.group(2).split(',')] if cm.group(2).strip() else []
        mapped = [('st.' + a) if a in st_names else ('smem' if tg_var and a == tg_var[0] else a) for a in args]
        return f'{cm.group(1)}_impl(' + ', '.join(mapped) + ');'

    vft_dir = root / 'vft'
    vft_dir.mkdir(exist_ok=True)
    visible_functions: list[str] = []
    unit_names: list[str] = ['driver']

    def inject_unified(text: str) -> str:
        parts = []
        if spv_unsafe_array_def and not re.search(r'struct\s+spvUnsafeArray\s*\{', text) and ('spvUnsafeArray<' in tg_param or 'spvUnsafeArray<' in unified_desc):
            parts.append(spv_unsafe_array_def)
        for sname, sdef in sorted(desc_structs.items()):
            if not re.search(rf'struct\s+{sname}\s*\{{', text):
                parts.append(sdef)
        for k, v in sorted(pool_structs.items()):
            if not re.search(rf'struct\s+{k}\s*\{{', text):
                parts.append(v)
        if '#include <metal_raytracing>' not in text and 'raytracing::' in unified_desc:
            text = text.replace('#include <metal_stdlib>', '#include <metal_stdlib>\n#include <metal_raytracing>', 1)
        inject = ('\n'.join(parts) + '\n' if parts else '') + unified_desc
        text, replaced = re.subn(r'struct spvDescriptorSetBuffer0\s*\{[^}]*\};', inject, text, count=1, flags=re.S)
        if not replaced:
            # Shard never referenced spvDescriptorSet0 (e.g. a trivial RET miss shader); append after all shard declarations, right before [[visible]] wrappers.
            text = text + '\n' + inject + '\n'
        return text

    for name, funcs, src in entry_shards:
        mm = re.search(r'\n(?:\[\[max_total_threads_per_threadgroup\([^\n]*\)\]\]\s*)?kernel\s+void\s+main0\(([^\n]*)\)\s*\{(.*)\}\s*$', src, re.S)
        assert mm
        body = inject_unified(src[:mm.start()] + '\n')
        wrappers = []
        for fn in funcs:
            dm = re.search(rf'^{_FN_PREFIX}(void\s+){fn}(\([^\n]*\))\s*\{{', body, re.M)
            if not dm:
                raise ValueError(f'{key}: missing {fn} in RT shard {name}')
            # Keep always_inline on _impl so Metal inlines it into its sole [[visible]] wrapper; a large non-inlined callee with thread/device refs trips AGXMetal ICE in MTLFunctionOptionCompileToBinary.
            body = body[:dm.start()] + f'static inline __attribute__((always_inline))\n{dm.group(1)}{fn}_impl{dm.group(2)}\n{{' + body[dm.end():]
            wrappers.append(f'[[visible]] void {fn}(thread RtState& st{tg_param}, constant spvDescriptorSetBuffer0& spvDescriptorSet0)\n'
                            f'{{\n    {wrapper_call(entry_calls[fn])}\n}}\n')
            visible_functions.append(fn)
        body = re.sub(rf'\n{_FN_PREFIX}void\s+dmsh_rt_entry_\d+\(\)\s*\{{\s*\}}\s*', '\n', body)
        body = re.sub(r'^(?!(?:__attribute__|\[\[visible\]\]|template|struct|using|#|static|inline))([A-Za-z_][\w:<>,\s\*&]*?\s+\w+\s*\([^\n;]*\)\s*\n\{)',
                      r'static \1', body, flags=re.M)
        body += '\n' + '\n'.join(wrappers)
        (vft_dir / f'{name}.metal').write_text(body)
        unit_names.append(name)

    # Sort visible_functions by entry index (dmsh_rt_entry_1 -> index 0, ..., dmsh_rt_entry_N -> index N-1)
    visible_functions.sort(key=lambda fn: int(fn.rsplit('_', 1)[1]))

    d = inject_unified(driver_src)
    d = re.sub(rf'^{_FN_PREFIX}void\s+dmsh_rt_entry_\d+\(\)\s*\{{\s*\}}\s*', '', d, flags=re.M)
    mm = re.search(r'(kernel\s+void\s+main0\()([^\n]*)(\)\s*\{\n)', d, re.S)
    if not mm:
        raise ValueError(f'{key}: RT driver shard has no main0')
    kparams = mm.group(2)
    for vname, pdecl in extra_kernel_params.items():
        if vname not in kparams:
            kparams += ', ' + pdecl
    main_body = d[mm.end():]
    for nm in st_names:
        main_body = re.sub(rf'^[ \t]+(?:spvUnsafeArray<[^>]+>|uint\d*|int\d*)\s+{nm}\s*(?:=[^;]*)?;\n', '', main_body, flags=re.M)
    for nm in st_names:
        if not nm.startswith('gl_'):
            main_body = re.sub(rf'(?<![.\w]){nm}(?!\w)', f'st.{nm}', main_body)
    init_st = '    RtState st;\n'
    if tg_var and not re.search(rf'\b{tg_var[0]}\b', main_body[:2000]):
        init_st = f'    threadgroup {tg_var[1]} {tg_var[0]};\n' + init_st
    if 'gl_SubgroupInvocationID' in st_names:
        init_st += '    st.gl_SubgroupInvocationID = gl_SubgroupInvocationID;\n'
    if 'gl_LocalInvocationID' in st_names:
        init_st += '    st.gl_LocalInvocationID = gl_LocalInvocationID;\n'
    if 'gl_SubgroupLtMask' in st_names:
        init_st += ('    st.gl_SubgroupLtMask = uint4(extract_bits(0xFFFFFFFF, 0, min(gl_SubgroupInvocationID, 32u)), '
                    'extract_bits(0xFFFFFFFF, 0, (uint)max((int)gl_SubgroupInvocationID - 32, 0)), uint2(0));\n')
    if vft_dispatch:
        fault_var = next((nm for ty, nm in state_fields if ty == 'spvUnsafeArray<uint, 1>'), None)
        if not fault_var:
            raise ValueError(f'{key}: vft_dispatch enabled but RtState has no 1-word fault array')
        main_body = re.sub(
            r'\bdmsh_rt_entry_1\(\);',
            f'{{ uint _dmsh_tid = st.{fault_var}[0]; st.{fault_var}[0] = 0u; spvDescriptorSet0.rt_vft[_dmsh_tid - 1u](st{tg_arg}, spvDescriptorSet0); }}',
            main_body)
    else:
        main_body = re.sub(r'\bdmsh_rt_entry_(\d+)\(\);',
                           lambda m: f'spvDescriptorSet0.rt_vft[{int(m.group(1)) - 1}](st{tg_arg}, spvDescriptorSet0);', main_body)
    d = d[:mm.start()] + mm.group(1) + kparams + mm.group(3) + init_st + main_body
    (vft_dir / 'driver.metal').write_text(d)

    for target, directory in outputs.items():
        Path(directory).mkdir(parents=True, exist_ok=True)
        if target in targets:
            m_cmd, l_cmd = _metal_tools(target)
            air_dir = vft_dir / f'air-{target}'
            air_dir.mkdir(exist_ok=True)

            def compile_one(uname: str, _air_dir: Path = air_dir, _m_cmd: list[str] = m_cmd) -> Path:
                air_p = _air_dir / f'{uname}.air'
                _run([*_m_cmd, str(vft_dir / f'{uname}.metal'), '-o', str(air_p)], **run_kw)
                return air_p

            with ThreadPoolExecutor(max_workers=workers) as ex:
                airs = list(ex.map(compile_one, unit_names))
            library = Path(directory) / (key + '_b.metallib')
            _run([*l_cmd, *[str(a) for a in airs], '-o', str(library)], **run_kw)
            if not library.is_file() or not library.stat().st_size:
                raise ValueError(f'{key}: {target} Metal compiler produced no library')

    return d, visible_functions


def build_library(plan: BuiltJob, *, work: str, outputs: Mapping[str, str], targets: Set[str],
                  xlate: str, cross: str, chain: str, debug: bool, reduced: bool,
                  compile_metal: Callable[[str, str, str], object],
                  with_compiler: Callable[[str, dict], dict], key: str = KEY) -> dict:
    """Build both targets transactionally; failed work publishes no RT outputs.

    The caller supplies its existing MSL-keyed Metal cache. All required target
    libraries must compile before reflection is written. A failed target removes
    the complete RT product, including a library another target already made.
    """
    root = Path(work) / key
    root.mkdir(parents=True, exist_ok=True)
    paths = [Path(directory) / (key + '_b' + ext) for directory in outputs.values()
             for ext in ('.metal', '.metallib', '.json')]
    run_kw = {} if key == KEY else {'key': key}
    try:
        code = root / 'linked.code'
        code.write_bytes(plan.code)
        job = root / 'jobs.json'
        job.write_text(json.dumps([translator_job(plan, str(code), debug=debug, reduced=reduced, key=key)]))
        _run([xlate, str(job), str(root)], **run_kw)
        res = json.loads((root / (key + '.res.json')).read_text())
        shards = res.get('rt_shards')
        if shards:
            source, vis_funcs = _build_sharded_vft(root, shards, cross=cross, targets=targets,
                                                   outputs=outputs, key=key,
                                                   vft_dispatch=bool(res.get('rt', {}).get('vft_dispatch')))
            refl = reflection(plan, source, res, chain, key=key, visible_functions=vis_funcs)
        else:
            spirv, metal = root / (key + '.spv'), root / (key + '.metal')
            # MSL 4 already includes the image-atomic versions; the ordinary atomic
            # helper replaces the version with 3.1 and would lower this requirement.
            _run([cross, *CROSS_ARGS, str(spirv), '--output', str(metal)], **run_kw)
            source = rewrite(metal.read_text())
            metal.write_text(source)
            refl = reflection(plan, source, res, chain, key=key)
            for target, directory in outputs.items():
                Path(directory).mkdir(parents=True, exist_ok=True)
                if target in targets:
                    library = Path(directory) / (key + '_b.metallib')
                    compile_metal(target, str(metal), str(library))
                    if not library.is_file() or not library.stat().st_size:
                        raise ValueError(f'{key}: {target} Metal compiler produced no library')
        for target, directory in outputs.items():
            (Path(directory) / (key + '_b.metal')).write_text(source)
            path = Path(directory) / (key + '_b.json')
            temporary = path.with_suffix('.json.tmp')
            temporary.write_text(json.dumps(with_compiler(target, refl), ensure_ascii=False, indent=1))
            temporary.replace(path)
        return refl
    except BaseException:
        for path in paths:
            path.unlink(missing_ok=True)
            path.with_suffix(path.suffix + '.tmp').unlink(missing_ok=True)
        raise
