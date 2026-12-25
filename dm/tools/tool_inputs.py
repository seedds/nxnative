"""Repository Python files used to fingerprint a build tool and its imports."""
import ast
import functools


@functools.lru_cache(maxsize=None)
def _imported(p, mtime_ns, size):   # the top-level names of the modules a file imports, read again only when the file changed
    out = []
    for n in ast.walk(ast.parse(p.read_bytes())):
        out += [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module] if isinstance(n, ast.ImportFrom) and n.module else []
    return tuple(m.split('.')[0] for m in out)


def python_tool_files(repo, entry, roots):   # transitive repository imports, including imports inside reader functions; unrelated tools are not inputs
    dirs, todo, seen = [repo / d for d in roots], [repo / entry], set()
    while todo:
        p = todo.pop()
        if p in seen or not p.is_file(): continue
        seen.add(p)
        st = p.stat()
        todo += [d / f'{m}.py' for m in _imported(p, st.st_mtime_ns, st.st_size) for d in dirs]
    return sorted(seen)


def layer_tool_files(repo, api):   # transitive repo imports of dm/gfx/tools/<api>_shaders.py plus Mac min-OS flags read by dmsh_chain
    files = python_tool_files(repo, f'dm/gfx/tools/{api}_shaders.py', ('dm/gfx/tools', 'dm/ios/tools', 'dm/tools')) + [repo / 'dm/mac/min_os.mk']
    if api == 'vk': files.extend(sorted(p for p in (repo / 'dm/gfx/tools/smolv').glob('*') if p.is_file()))
    return files


def rewriter_tool_files(repo, extra_entries=()):   # transitive repo imports of patch_nso.py, shared patch modules, and caller-selected patch files
    entries = ['dm/tools/patch_nso.py', 'dm/tools/sdk_patches.py', 'dm/tools/engine_patches.py', *extra_entries]
    seen = set()
    for entry in entries:
        seen.update(python_tool_files(repo, entry, ('dm/tools',)))
    return sorted(seen)


def shader_split_files(repo):
    files = python_tool_files(repo, 'dm/gfx/tools/shader_split.py', ('dm/gfx/tools', 'dm/tools', 'dm/games'))
    # The import walker follows flat modules. EASF is a package; Yaz0 and LZHAM compile C/C++ sources on demand.
    native_src = [
        repo / 'dm/gfx/tools/yaz0.c',
        repo / 'dm/gfx/tools/lzham_api.cpp',
        *sorted((repo / 'dm/third_party/lzham/include').glob('*.h')),
        *sorted((repo / 'dm/third_party/lzham/lzhamdecomp').glob('*.h')),
        *sorted((repo / 'dm/third_party/lzham/lzhamdecomp').glob('*.cpp')),
    ]
    return files + sorted((repo / 'dm/gfx/tools/easf').glob('*.py')) + [p for p in native_src if p.is_file()]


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
