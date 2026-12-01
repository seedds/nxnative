"""Repository Python files used to fingerprint a build tool and its imports."""
import ast


def python_tool_files(repo, entry, roots):   # transitive repository imports, including imports inside reader functions; unrelated tools are not inputs
    dirs, todo, seen = [repo / d for d in roots], [repo / entry], set()
    while todo:
        p = todo.pop()
        if p in seen or not p.is_file(): continue
        seen.add(p)
        for n in ast.walk(ast.parse(p.read_bytes())):
            mods = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module] if isinstance(n, ast.ImportFrom) and n.module else []
            todo += [d / f'{m.split(".")[0]}.py' for m in mods for d in dirs]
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


def missing_rewrite_outputs(dst, names, has_nro):
    """Return expected rewrite output names missing (or unexpectedly present for nro.tsv) in dst."""
    missing = [f'{m}.{ext}' for m in names for ext in REWRITE_OUTPUT_EXTS if not (dst / f'{m}.{ext}').is_file()]
    nro_present = (dst / 'nro.tsv').is_file()
    if has_nro and not nro_present:
        missing.append('nro.tsv')
    elif not has_nro and nro_present:
        missing.append('unexpected nro.tsv')
    return missing


def rewrite_outputs_complete(dst, names, has_nro):
    return not missing_rewrite_outputs(dst, names, has_nro)
