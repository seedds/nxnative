"""Repository Python files and shared cache-key/output validators for build and regression tools."""
import ast, hashlib, json, os, re, sys
from pathlib import Path
from typing import Any, NamedTuple

_TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)
import romfs as rfs

PROFILE_LOADER = 'dm/games/game.py'
DECODER = 'dm/host/hle_oodle.c'
GLSLC_SERVE = 'dm/host/hle_glslc.c'
PROGRAMS_DIR = 'romfs_programs'
SPLIT_KEY_VERSION = 'split-v4'
SPLIT_META_VERSION = 1
SPLIT_MANUAL_TABLES = ('shader_facts_manual.tsv',)
SPLIT_CORE_TABLES = ('shader_map.tsv', 'shader_facts.tsv', 'shader_pairs.tsv')
SPLIT_SIDE_TABLES = ('pso_pairs.tsv', 'geo_pairs.tsv')
SPLIT_GENERATED_TABLES = SPLIT_CORE_TABLES + SPLIT_SIDE_TABLES
SPLIT_TABLES = SPLIT_MANUAL_TABLES + SPLIT_GENERATED_TABLES


def _module_candidates(base, parts):
    for i in range(1, len(parts) + 1):
        rel = base.joinpath(*parts[:i])
        yield rel.with_suffix('.py')
        yield rel / '__init__.py'


def python_tool_files(repo, entry, roots):   # transitive repository imports (modules and packages), including imports inside reader functions; unrelated tools are not inputs
    repo = Path(repo)
    dirs, todo, seen = [repo / d for d in roots], [repo / entry], set()
    while todo:
        p = todo.pop()
        if p in seen or not p.is_file(): continue
        seen.add(p)
        for n in ast.walk(ast.parse(p.read_bytes())):
            if isinstance(n, ast.Import):
                for a in n.names:
                    parts = a.name.split('.')
                    for d in dirs:
                        todo.extend(_module_candidates(d, parts))
            elif isinstance(n, ast.ImportFrom):
                mod_parts = n.module.split('.') if n.module else []
                names = [a.name for a in n.names if a.name != '*']
                if n.level:
                    base = p.parent
                    for _ in range(n.level - 1):
                        if base == repo or base.parent == base: break
                        base = base.parent
                    if mod_parts:
                        todo.extend(_module_candidates(base, mod_parts))
                    target = base.joinpath(*mod_parts)
                    for name in names:
                        todo.extend((target / f'{name}.py', target / name / '__init__.py'))
                elif mod_parts:
                    for d in dirs:
                        todo.extend(_module_candidates(d, mod_parts))
                        target = d.joinpath(*mod_parts)
                        for name in names:
                            todo.extend((target / f'{name}.py', target / name / '__init__.py'))
    return sorted(seen)


def layer_tool_files(repo, api):   # transitive repo imports of dm/gfx/tools/<api>_shaders.py plus Mac min-OS flags read by dmsh_chain
    repo = Path(repo)
    files = python_tool_files(repo, f'dm/gfx/tools/{api}_shaders.py', ('dm/gfx/tools', 'dm/ios/tools', 'dm/tools')) + [repo / 'dm/mac/min_os.mk']
    if api == 'vk': files.extend(sorted(p for p in (repo / 'dm/gfx/tools/smolv').glob('*') if p.is_file()))
    return files


def rewriter_tool_files(repo, extra_entries=()):   # transitive repo imports of patch_nso.py, shared patch modules, and caller-selected patch files
    repo = Path(repo)
    entries = ['dm/tools/patch_nso.py', 'dm/tools/sdk_patches.py', 'dm/tools/engine_patches.py', *extra_entries]
    entries.extend(p.relative_to(repo) for p in sorted((repo / 'dm/tools/patches').glob('*.py')))
    seen = set()
    for entry in entries:
        seen.update(python_tool_files(repo, entry, ('dm/tools',)))
    return sorted(seen)


def shader_split_files(repo):
    repo = Path(repo)
    files = python_tool_files(repo, 'dm/gfx/tools/shader_split.py', ('dm/gfx/tools', 'dm/tools', 'dm/games'))
    # Yaz0 and LZHAM compile C/C++ sources on demand.
    native_src = [
        repo / 'dm/gfx/tools/yaz0.c',
        repo / 'dm/gfx/tools/lzham_api.cpp',
        *sorted((repo / 'dm/third_party/lzham/include').glob('*.h')),
        *sorted((repo / 'dm/third_party/lzham/lzhamdecomp').glob('*.h')),
        *sorted((repo / 'dm/third_party/lzham/lzhamdecomp').glob('*.cpp')),
    ]
    return files + [p for p in native_src if p.is_file()]


def without_loader(repo, files):
    loader = Path(repo) / PROFILE_LOADER
    return [p for p in files if p != loader]


def files_under(d):   # (relative path, stat) of every file under d, sorted; [] when it does not exist
    out, todo = [], [str(d)]
    while todo:
        try: it = rfs.os.scandir(todo.pop())
        except OSError: continue
        with it:
            for e in it:
                if e.is_dir(follow_symlinks=False): todo.append(e.path)
                else: out.append((os.path.relpath(e.path, d), e.stat(follow_symlinks=False)))
    return sorted(out, key=lambda x: x[0])


def files_with_suffix(folder, *suffixes):
    try: entries = sorted(Path(folder).iterdir())
    except OSError: return []
    return [p for p in entries if p.is_file() and not p.name.startswith('._') and p.name.lower().endswith(suffixes)]


def image_stat(path):   # size and modification time of a packed .img: not st_ino or st_ctime_ns, which a copy that kept its times has afresh
    st = os.stat(path)
    return [st.st_size, st.st_mtime_ns]


def hash_item(h, kind, v):
    h.update(f'\0{kind}\0'.encode())
    if kind == 'files':
        for p in map(rfs.Path, v):
            h.update(p.name.encode() + b'\0')
            try:
                fh = hashlib.sha256()
                with rfs.open(p, 'rb') as f:
                    while chunk := f.read(1 << 20): fh.update(chunk)
            except OSError: h.update(b'missing')
            else: h.update(fh.digest())
    elif kind in ('tree', 'stat'):
        for rel, st in files_under(v):
            h.update(f'{rel}\0{st.st_size}\0{st.st_mtime_ns if kind == "stat" else ""}\n'.encode())
    else:
        h.update(repr(v).encode())


def fingerprint(*items):
    h = hashlib.sha256()
    for it in items:
        kind, v = it if isinstance(it, tuple) and len(it) == 2 and it[0] in ('files', 'tree', 'stat') else ('repr', it)
        hash_item(h, kind, v)
    return h.hexdigest()


def reused_key(keyfile, key):   # note beside keyfile's key when first line matches key, else None
    try: k, _, note = Path(keyfile).read_text().partition('\n')
    except OSError: return None
    return note.strip() if k == key else None


def last_key_note(keyfile):
    try: return Path(keyfile).read_text().partition('\n')[2].strip()
    except OSError: return ''


def package_key(pkg, *, fingerprint_fn=None):
    pkg = Path(pkg)
    fs = [rel for rel, _ in files_under(pkg)]
    return (fingerprint_fn or fingerprint)(fs, ('files', [pkg / f for f in fs]))


def dlc_inputs(dlc_roms):
    """Fingerprint inputs for optional DLC roots: DLC has no registered module build to pin its contents,
    so include each root's name, entry stats, and (for packed .img files) its size and modification time."""
    out = []
    for r in dlc_roms:
        out.extend((('dlc', Path(r).name), ('stat', r)))
        if os.path.isfile(r):
            out.append(('dlc-image', image_stat(r)))
    return out


def split_profile_settings(g):
    return [g.id, [g.words('modules', 'main'), g.pairs('shader_groups') if g.values('shader_groups') else None,
                   g.get('shader_note', ''), g.get('shader_key_skip', '')]]


def split_profile_inputs(g, *, write_tables=True):
    """Profile inputs read by shader_split.py (plus committed tables when write_tables is False to validate against them)."""
    tables = SPLIT_MANUAL_TABLES if write_tables else SPLIT_TABLES
    return [*split_profile_settings(g), ('files', [g.table(n) for n in tables])]


def split_side_table(g, pkg, name, *, tables_dir=None):
    if tables_dir is not None:
        p = Path(tables_dir) / name
        if p.is_file(): return p
    if g is not None and g.table(name).is_file():
        return g.table(name)
    return Path(pkg).with_name(name)


def split_revision_key(repo, g, *, oodle=False, write_tables=True, fingerprint_fn=None):
    """Fingerprint of revision-owned extraction inputs (tools, profile settings/manual facts, decoder source).
    Independent of extracted RomFS/ExeFS presence so callers can detect extraction changes even when extraction cannot be reproduced."""
    repo = Path(repo)
    items = [('files', without_loader(repo, shader_split_files(repo))), *split_profile_inputs(g, write_tables=write_tables)]
    if oodle:
        items.append(('files', [repo / DECODER]))
    return (fingerprint_fn or fingerprint)(*items)


def split_base_inputs(repo, roms, mains, g, *, env=None, provisional=False, write_tables=True, allow_damaged=False,
                      dlc_roms=(), glslc_play=(), oodle=False, modules=None, package_key_fn=None):
    """Collect shared shader extraction inputs and sibling/play file lists for both packer and regression harness."""
    repo = Path(repo)
    env = env or {}
    inputs = [('files', without_loader(repo, shader_split_files(repo))), bool(provisional), bool(write_tables), SPLIT_KEY_VERSION]
    sib_roms = []
    for r, m in zip(roms, mains):
        r, m = Path(r), Path(m)
        inputs += [('files', [m] + [m.parent / n for n in g.modules_in(m.parent) if n != 'main']),
                   ('stat' if provisional or allow_damaged else 'tree', r)]
        if allow_damaged:
            inputs += [('files', [rfs.Path(r).with_name('RomFS.img.formats')])]
        progs = r.parent / PROGRAMS_DIR
        if progs.is_dir():
            for sib in files_with_suffix(progs, '.img'):
                if not sib.with_name(sib.name + '.staged').is_file() and sib not in sib_roms:
                    sib_roms.append(sib)
                    inputs += [('stat' if provisional or allow_damaged else 'tree', sib)]
        for setting, folder, pattern in (('DM_GLSLC_CAPTURE', 'glslc_capture', '*.glslc'),
                                         ('DM_UE_SHADERS', 'ue_shaders', '*.ushaderbytecode')):
            capture = Path(env.get(setting) or r.parent / folder)
            inputs += [('stat', capture) if provisional else ('files', sorted(capture.glob(pattern)))]
    if env.get('DM_NRO_DIR'):
        inputs += [('files', sorted(p for p in Path(env['DM_NRO_DIR']).glob('*.nro') if not p.name.startswith('._')))]
    play_files = []
    for folder in dict.fromkeys(Path(d).expanduser().resolve() for d in glslc_play):
        if not folder.is_dir():
            raise FileNotFoundError(f'no such GLSLC capture folder (--glslc-play): {folder}')
        play_files.extend(p for p in sorted(folder.glob('*.glslc')) if p.is_file() and re.fullmatch(r'[0-9a-f]{16}\.glslc', p.name))
    if play_files:
        inputs += ['glslc_play', ('files', play_files)]
    inputs += dlc_inputs(dlc_roms)
    if dlc_roms and env.get('DM_AOC_UE_SHADERS'):
        aoc_ue = Path(env['DM_AOC_UE_SHADERS'])
        if aoc_ue.is_dir():
            aoc_files = sorted(p for p in aoc_ue.glob('*/*.ushaderbytecode') if not p.name.startswith('._'))
            inputs += [('stat', aoc_ue)] if provisional else ['aoc_ue', [(p.parent.name, p.name) for p in aoc_files], ('files', aoc_files)]
    if oodle:
        if modules is None:
            raise ValueError('split_shaders requires modules when oodle is set')
        helper_files = [repo / DECODER]
        if (repo / GLSLC_SERVE).is_file():
            helper_files.append(repo / GLSLC_SERVE)
        inputs += [('files', helper_files), ('modules', (package_key_fn or package_key)(modules))]
    return inputs, sib_roms, play_files


def split_input_key(inputs, g, *, write_tables=True, extra=(), fingerprint_fn=None):
    return (fingerprint_fn or fingerprint)(*inputs, *split_profile_inputs(g, write_tables=write_tables), *extra)


def split_output_tables(pkg, g, *, write_tables=True, tables_dir=None):
    """Generated or side table paths validated by split_output_key."""
    pkg = Path(pkg)
    if write_tables:
        tdir = Path(tables_dir) if tables_dir is not None else g.dir
        return [tdir / n for n in SPLIT_GENERATED_TABLES]
    return [pkg.with_name(n) for n in SPLIT_SIDE_TABLES if not g.table(n).is_file()]


def split_has_shaders(path):
    """Whether a generated shader_map.tsv holds at least one shader row beyond comments and the column header."""
    try:
        with open(path, 'rb') as f:
            return any(row and not row.startswith((b'#', b'package\tindex\tstage\t')) for row in map(bytes.strip, f))
    except OSError:
        return False


def split_outputs_complete(pkg, g, *, write_tables=True, tables_dir=None, require_all_tables=True):
    pkg = Path(pkg)
    if not pkg.is_dir():
        return False
    if write_tables:
        tdir = Path(tables_dir) if tables_dir is not None else g.dir
        required = SPLIT_GENERATED_TABLES if require_all_tables else ('shader_map.tsv',)
        return all((tdir / n).is_file() for n in required) and split_has_shaders(tdir / 'shader_map.tsv')
    return all(split_side_table(g, pkg, n, tables_dir=tables_dir).is_file() for n in SPLIT_SIDE_TABLES)


def split_output_key(pkg, g, pkg_key=None, *, write_tables=True, tables_dir=None, fingerprint_fn=None, package_key_fn=None):
    """Hash of shader package bytes plus generated tables (write_tables=True) or side tables (write_tables=False)."""
    if pkg_key is None:
        pkg_key = (package_key_fn or package_key)(pkg)
    tables = split_output_tables(pkg, g, write_tables=write_tables, tables_dir=tables_dir)
    return (fingerprint_fn or fingerprint)(pkg_key, ('files', tables))


def split_cache_valid(pkg, g, key, *, write_tables=True, tables_dir=None, key_file=None, output_key_file=None,
                      require_all_tables=True, fingerprint_fn=None, package_key_fn=None):
    """Return (note, pkg_key) if pkg and its generated/side tables match key and outputs.key, else (None, None)."""
    pkg = Path(pkg)
    if not key or not split_outputs_complete(pkg, g, write_tables=write_tables, tables_dir=tables_dir, require_all_tables=require_all_tables):
        return None, None
    kf = Path(key_file) if key_file is not None else pkg.with_name(pkg.name + '.key')
    outputkf = Path(output_key_file) if output_key_file is not None else pkg.with_name(pkg.name + '.outputs.key')
    note = reused_key(kf, key)
    if note is None:
        return None, None
    pkg_key = (package_key_fn or package_key)(pkg)
    out_key = split_output_key(pkg, g, pkg_key, write_tables=write_tables, tables_dir=tables_dir,
                               fingerprint_fn=fingerprint_fn, package_key_fn=package_key_fn)
    if reused_key(outputkf, out_key) is None:
        return None, None
    return note, pkg_key


def split_meta_path(pkg):
    pkg = Path(pkg)
    return pkg.with_name(pkg.name + '.split.json')


def write_split_meta(pkg, *, repo=None, build_root=None, roms=(), mains=(), provisional=False, write_tables=True,
                     allow_damaged=False, oodle=False, unreadable=False, has_mods=False, has_glslc_play=False, env=None):
    """Write machine-independent build layout metadata beside pkg.key so the regression harness can reproduce or validate extraction."""
    pkg = Path(pkg)
    env = env or {}
    root = Path(build_root).resolve() if build_root is not None else pkg.parent.parent.resolve()
    rel_roms, rel_mains, external_sources = [], [], False
    for r, m in zip(roms, mains):
        rp, mp = Path(r).resolve(), Path(m).resolve()
        try:
            rel_roms.append(rp.relative_to(root).as_posix())
            rel_mains.append(mp.relative_to(root).as_posix())
        except ValueError:
            external_sources = True
            rel_roms.append(str(rp))
            rel_mains.append(str(mp))
    external_capture = False
    for setting, folder in (('DM_GLSLC_CAPTURE', 'glslc_capture'), ('DM_UE_SHADERS', 'ue_shaders')):
        if env.get(setting):
            defaults = {(Path(r).resolve().parent / folder).resolve() for r in roms}
            try:
                if Path(env[setting]).resolve() not in defaults or len(defaults) != 1:
                    external_capture = True
            except OSError:
                external_capture = True
    if env.get('DM_AOC_UE_SHADERS'):
        try:
            if Path(env['DM_AOC_UE_SHADERS']).resolve() != (root / 'aoc_ue_shaders').resolve():
                external_capture = True
        except OSError:
            external_capture = True
    decoder_sha = None
    if oodle and repo is not None:
        dec = Path(repo) / DECODER
        if dec.is_file():
            decoder_sha = hashlib.sha256(dec.read_bytes()).hexdigest()[:16]
    meta = {
        'version': SPLIT_META_VERSION,
        'provisional': bool(provisional),
        'write_tables': bool(write_tables),
        'allow_damaged': bool(allow_damaged),
        'oodle': bool(oodle),
        'decoder_sha': decoder_sha,
        'unreadable': bool(unreadable),
        'has_mods': bool(has_mods),
        'has_glslc_play': bool(has_glslc_play),
        'external_capture': external_capture,
        'external_sources': external_sources,
        'roms': rel_roms,
        'mains': rel_mains,
    }
    p = split_meta_path(pkg)
    tmp = p.with_name(p.name + '.part')
    tmp.write_text(json.dumps(meta, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    os.replace(tmp, p)
    return meta


def read_split_meta(pkg):
    try:
        data = json.loads(split_meta_path(pkg).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get('version') == SPLIT_META_VERSION else None


def captured_nros_dir(patched):
    if not patched:
        return None
    p = Path(patched)
    d = p.with_name('nro_' + p.name.removeprefix('patched_'))
    try:
        return d if any(l.endswith('\tcapture') for l in (d / 'nro.tsv').read_text().splitlines()) else None
    except OSError:
        return None


class SplitPlan(NamedTuple):
    meta: dict[str, Any] | None
    provisional: bool
    write_tables: bool
    allow_damaged: bool
    oodle: bool
    modules: Path | None
    roms: list[Path]
    mains: list[Path]
    dlc_roms: list[Path]
    env: dict[str, str]
    unreproducible: str | None


def discover_build_split(build, g, *, ver=None, patched=None, derived=False) -> SplitPlan:
    """Resolve a build folder's shader-split inputs and check whether extraction can be reproduced."""
    build = Path(build)
    pkg = build / 'shader/pkg'
    meta = read_split_meta(pkg)
    provisional = bool(meta['provisional']) if meta is not None else bool(derived)
    write_tables = bool(meta['write_tables']) if meta is not None else True
    allow_damaged = bool(meta['allow_damaged']) if meta is not None else False
    oodle = bool(meta['oodle']) if meta is not None else False

    aoc = build / 'aoc'
    dlc_roms = sorted(p for p in aoc.iterdir() if not p.name.startswith('._') and (p.is_dir() or p.suffix.lower() == '.img')) if aoc.is_dir() else []
    env: dict[str, str] = {}
    if nd := captured_nros_dir(patched):
        env['DM_NRO_DIR'] = str(nd)
    if dlc_roms and (build / 'aoc_ue_shaders').is_dir():
        env['DM_AOC_UE_SHADERS'] = str(build / 'aoc_ue_shaders')

    roms: list[Path] = []
    mains: list[Path] = []
    if meta is not None and not meta.get('external_sources'):
        roms = [build / r for r in meta.get('roms', ())]
        mains = [build / m for m in meta.get('mains', ())]
    else:
        vers = [ver] if ver else []
        want = g.words('shader_versions', '')
        if want and all((build / 'extract' / v / 'ExeFS/main').is_file() for v in want):
            vers = want
        for v in vers:
            vdir = build / 'extract' / v
            stub = vdir / 'RomFS.upgrade_stub.img'
            # Upgrade stubs for Switch 2 Editions (e.g. .nrr-only) sit beside RomFS.img; meta records exact choice on new builds.
            if stub.is_file() and (not (vdir / 'RomFS.img').is_file() or (rfs.Path(stub) / '.nrr').is_dir()):
                roms.append(stub)
            else:
                roms.append(Path(rfs.source(vdir)))
            mains.append(vdir / 'ExeFS/main')

    reason: str | None = None
    if meta is not None:
        if meta.get('has_mods'):
            reason = 'build included external --mods shaders not stored in the build folder'
        elif meta.get('has_glslc_play'):
            reason = 'build included external --glslc-play captures not stored in the build folder'
        elif meta.get('external_capture'):
            reason = 'build used external capture folders outside the build folder'
        elif meta.get('external_sources'):
            reason = 'build used RomFS/ExeFS sources outside the build folder'
        elif meta.get('unreadable'):
            reason = 'build had unreadable files whose extraction depended on the original build host binary'
        elif not meta.get('write_tables', True):
            reason = 'build used committed-table verification mode'
    if reason is None:
        if ver and not roms:
            reason = f'missing extracted game files for {ver}'
        else:
            for r, m in zip(roms, mains):
                if not m.is_file():
                    rel = m.relative_to(build).as_posix() if m.is_relative_to(build) else str(m)
                    reason = f'missing extracted ExeFS/main ({rel})'
                    break
                if not (r.is_file() or r.is_dir()):
                    rel = r.relative_to(build).as_posix() if r.is_relative_to(build) else str(r)
                    reason = f'missing extracted RomFS ({rel})'
                    break
    if reason is None and oodle:
        if not patched or not Path(patched).is_dir():
            reason = 'build requires Oodle decoding but patched modules are missing'

    return SplitPlan(
        meta=meta,
        provisional=provisional,
        write_tables=write_tables,
        allow_damaged=allow_damaged,
        oodle=oodle,
        modules=Path(patched) if patched else None,
        roms=roms,
        mains=mains,
        dlc_roms=dlc_roms,
        env=env,
        unreproducible=reason,
    )


REWRITE_OUTPUT_EXTS = ('patched.bin', 'fixups.tsv', 'gates.tsv')
ARM32_OUTPUT_EXTS = ('bin', 'tr.bin', 'tr.idx', 'fixups.tsv')


def missing_rewrite_outputs(dst, names, has_nro, *, arm32=False):
    """Return expected rewrite output names missing (or unexpectedly present for nro.tsv) in dst."""
    exts = ARM32_OUTPUT_EXTS if arm32 else REWRITE_OUTPUT_EXTS
    missing = [f'{m}.{ext}' for m in names for ext in exts if not (dst / f'{m}.{ext}').is_file()]
    nro_present = (dst / 'nro.tsv').is_file()
    if has_nro and not nro_present:
        missing.append('nro.tsv')
    elif not has_nro and nro_present:
        missing.append('unexpected nro.tsv')
    return missing


def rewrite_outputs_complete(dst, names, has_nro, *, arm32=False):
    return not missing_rewrite_outputs(dst, names, has_nro, arm32=arm32)
