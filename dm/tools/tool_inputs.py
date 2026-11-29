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
    # The import walker follows flat modules. EASF is a package; LZHAM compiles C++ sources on demand.
    lzham_c = [
        repo / 'dm/gfx/tools/lzham_api.cpp',
        *sorted((repo / 'dm/third_party/lzham/include').glob('*.h')),
        *sorted((repo / 'dm/third_party/lzham/lzhamdecomp').glob('*.h')),
        *sorted((repo / 'dm/third_party/lzham/lzhamdecomp').glob('*.cpp')),
    ]
    return files + sorted((repo / 'dm/gfx/tools/easf').glob('*.py')) + [p for p in lzham_c if p.is_file()]
