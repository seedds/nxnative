#!/usr/bin/env python3
"""What we know about one built shader, in one command: stage, control size, thread group, bindings with kinds and registers,
image atomics, the driver segments it reads, and the path to its MSL and metallib in the library.

It reads a shader_map.tsv (stage, package row, source: the profile's own, or --map's), the chain's built library through
shader_lib.view (an image or a folder), and the shader's own `<key>_b.json` reflection (its `c1`, the control section, gives
the control size). Nothing is rebuilt: the answer is the built library's state, so the chain version and the library's stamp
are printed with it - a stale library gives a stale answer.

Usage:
  python3 dm/tools/shader_info.py <game> <key> [--lib <dir or .img>] [--map <shader_map.tsv>] [--msl [N]] [--grep <pat>] [--ops]

  --lib      the library (default: DM_MSL_DIR or $DM_ROOT/dm-work, then build/cache/metal_shader_cache/b-<chain>; the chain
             comes from dm/gfx/nvn/dmsh_chain.h, the one every game shares)
  --map      the shader map to read (default: the profile's own shader_map.tsv, which a build writes into the profile it was
             built in, so a clean checkout has none). A packed Mac app carries the map at
             Contents/Resources/dm/shader_map.tsv and its library at
             Contents/PlugIns/ShaderLibraries.bundle/Contents/Resources/msl/b-<chain>.img - without MSL sources: --msl, --grep
             and --ops need the build's library (--lib)
  --msl [N]  print the first N lines of the MSL (40 without N)
  --grep P   print the MSL lines that contain P, with their line numbers

The JSON's kinds are dmsh_build.py's (dmsh_abi.h): `tex` a sampled texture slot, `img` a writable image, `samp_tex` the sampler
of a combined slot, `sbuf` a storage buffer, `ubo_ptr` the compute stage's uniform pointer, `support` / `drvcb` the translator's
auxiliary blocks, `border` a border-colour twin. `atomic` on an image is the shader's own image atomics (dmsh_build.py
`atomic`), the ones that need Metal's texture atomics.
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / 'dm/games'))
sys.path.insert(0, str(REPO / 'dm/tools'))
import game          # noqa: E402
import shader_lib    # noqa: E402


def chain_version():
    """DMSH_CHAIN from dm/gfx/nvn/dmsh_chain.h (dmsh_chain.py --header writes it; one version for every game)."""
    h = (REPO / 'dm/gfx/nvn/dmsh_chain.h').read_text()
    m = re.search(r'#define\s+DMSH_CHAIN\s+"([0-9a-f]+)"', h)
    if not m: sys.exit('[RED] dm/gfx/nvn/dmsh_chain.h holds no DMSH_CHAIN: run dm/gfx/tools/dmsh_chain.py --header')
    return m.group(1)


def default_lib():
    chain = chain_version()
    root = os.environ.get('DM_MSL_DIR')
    if root: return Path(root) / f'b-{chain}'
    work = os.environ.get('DM_ROOT') or os.path.expanduser('~/dm-work')
    return Path(work) / 'build/cache/metal_shader_cache' / f'b-{chain}'


def map_row(g, key, map_path=None):
    """(package, index, stage, source) of the key from the shader map (--map's, else the profile's shader_map.tsv); the first row
    wins, as the other tools take it."""
    p = Path(map_path) if map_path else g.table('shader_map.tsv')
    if not p.exists():
        sys.exit(f'[RED] {p} is missing: ' + ('the shader map --map names' if map_path else 'a profile without a shader map cannot name its shaders'))
    for line in p.read_text(encoding='utf-8', errors='replace').splitlines():
        if not line or line.startswith('#'): continue
        c = line.split('\t')
        if len(c) >= 5 and c[3] == key: return c[0], c[1], c[2], c[4]
    return None


def files_line(view, key):
    """The report's last line: the shader's files the library holds, then those it lacks. An app's image keeps .metallib, .json and .tsv only (shader_lib.APP_SUFFIXES), so no
    source is in one; a geometry slice the host draws through the vertex shader's layer entry points has a reflection and no library"""
    exts = ('metallib', 'metal', 'json')
    gone = [e for e in exts if not (view / f'{key}_b.{e}').exists()]
    return ('  files ' + ', '.join(f'{key}_b.{e}' for e in exts if e not in gone) + ' in the library'
            + ('; no ' + ', '.join(f'{key}_b.{e}' for e in gone) + (" (an app's image leaves the sources out)" if gone == ['metal'] else '') if gone else ''))


def describe(g, key, lib, map_path=None):
    """The report's lines for one key. Raises SystemExit (clean) when the key is not in the map or the library has no
    reflection for it."""
    row = map_row(g, key, map_path)
    if not row: sys.exit(f'[RED] {key}: not in {g.id}\'s shader_map.tsv (no source, so no state to report)' if not map_path
                        else f'[RED] {key}: not in {map_path} (no source, so no state to report)')
    package, index, stage, source = row
    view = shader_lib.view(lib)
    jpath = view / f'{key}_b.json'
    try:
        j = json.loads(jpath.read_text())
    except FileNotFoundError:
        sys.exit(f'[RED] {key}: {lib} holds no {key}_b.json: the library was not built with this shader (chain {chain_version()})')
    except (OSError, ValueError) as e:
        sys.exit(f'[RED] {key}: {jpath} does not read as reflection: {e}')
    stage_code = j.get('stage', '?')
    tg = j.get('threadgroup_size') or []
    c1 = j.get('c1')   # the control section as the build wrote it (dmsh_build.py: c1.hex()), '' where the shader has none
    control = len(c1) // 2 if isinstance(c1, str) and c1 else '-'
    binds = j.get('bindings') or []
    tex = [b for b in binds if b.get('kind') == 'tex']
    img = [b for b in binds if b.get('kind') == 'img']
    atom = [b for b in img if b.get('atomic')]
    drv = j.get('drv_reads') or {}
    L = [f'key {key}  stage {stage} ({stage_code})  {source}',
         f'  map {package}[{index}]; control {control} bytes',
         f'  entry {j.get("entry", "?")} ({j.get("msl_entry_kind", "?")}); thread group {tg[0]}x{tg[1]}x{tg[2]}' if len(tg) == 3 else '  entry ' + str(j.get('entry')),
         f'  textures {len(tex)}, images {len(img)}, image atomics {"yes" if atom else "no"}'
         + (f' (reg {", ".join(str(b.get("reg")) for b in atom)})' if atom else '')]
    if j.get('notes'): L.append('  notes ' + '; '.join(map(str, j['notes'])))
    L.append(f'  bindings ({len(binds)}):')
    for b in binds:
        bits = [b.get('kind', '?')]
        if 'reg' in b: bits.append(f'reg {b["reg"]}')
        if 'index' in b: bits.append(f'index {b["index"]}')
        if 'bank' in b: bits.append(f'bank {b["bank"]}')
        flags = []
        if b.get('rw'): flags.append('written')
        if b.get('atomic'): flags.append('atomics')
        if b.get('border_bit') is not None: flags.append('border twin')
        L.append(f'    {b.get("arg_id", "?"):>2}: ' + '  '.join(bits) + f'  {b.get("msl_type", "")}'
                 + (('  (' + ', '.join(flags) + ')') if flags else ''))
    L.append('  driver reads: ' + ('none' if not drv else ', '.join(f'{k} {len(v["vec4_offsets"])} offset(s)' + (', dynamic' if v['dynamic'] else '')
                                                                           for k, v in sorted(drv.items()))))   # dmsh_reflect.drv_reads: each bank's constant offsets, and whether an index is computed
    if j.get('drv_unfillable'): L.append('  driver reads the host cannot fill: ' + ', '.join(map(str, j['drv_unfillable'])))
    if j.get('raster'):
        r = j['raster']
        L.append('  raster: ' + ', '.join(f'{k} {v}' for k, v in sorted(r.items())))
    stamp = shader_lib.read_stamp(lib)
    L.append(f'  library {lib} (chain {j.get("chain", "?")}; stamp game {stamp.get("game", "?")} inputs {stamp.get("inputs", "none")})')
    L.append(files_line(view, key))
    return L


def msl_source(lib, key):
    """The shader's MSL from the library (an image or a folder), bytes that are not UTF-8 replaced. Raises SystemExit (clean)
    when the library has none: an app's packed image keeps .metallib, .json and .tsv only (shader_lib.APP_SUFFIXES), so --msl,
    --grep and --ops need the build's library"""
    v = shader_lib.view(lib)
    try: return (v / f'{key}_b.metal').read_text(errors='replace')
    except FileNotFoundError:
        others = next(v.glob('*.metal'), None) is not None   # a build's folder with other sources but not this key's is not an app's image
        sys.exit(f'[RED] {key}: ' + (f'the library carries MSL sources, but no {key}_b.metal' if others
                                     else 'this library carries no MSL sources (an app\'s image leaves them out): pass the build\'s library with --lib'))
    except OSError as e:
        sys.exit(f'[RED] {key}: {e}')


def colour_ops(text):
    """For each image write, the operations between the sampled/read textures and the written value: a backward walk over the
    MSL's assignments (spirv-cross writes one statement a line) from the write's arguments to the texture calls. Reports the
    arithmetic applied, the colour constants seen, and a classification (sRGB decode / encode, sqrt, direct, arithmetic); the
    walk is conservative - it follows every assignment of a variable, so a name set in two branches adds both."""
    import re
    from collections import Counter
    defs = {}
    def ids(s):
        return re.findall(r'[A-Za-z_]\w*', s)
    for n, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s or s.startswith(('//', '#', '/*', '*')): continue
        if re.match(r'^(if|for|while|switch|return|else|do)\b', s): continue
        m = re.match(r'^(.+?)\s*=\s*(.+);\s*$', line)
        if not m: continue
        lhs, expr = m.group(1).strip(), m.group(2).strip()
        if expr.startswith('='): continue                        # ==, !=, <=, >=: a test, not an assignment
        names = re.findall(r'[A-Za-z_]\w*', lhs)
        if not names: continue
        var = names[-1]
        defs.setdefault(var, []).append((n, expr))
    SAMPLE = re.compile(r'([A-Za-z_][\w.]*)\.(sample|read)\s*\(')
    WRITE = re.compile(r'([A-Za-z_][\w.]*)\.write\s*\((.*)\)\s*;')
    def strip_nums(s): return re.sub(r'\b\d+(?:\.\d*)?(?:[eE][+-]?\d+)?\b', 'N', s)
    def ops_of(expr):
        c = Counter()
        for f in ('sqrt', 'rsqrt', 'pow', 'exp2', 'log2', 'mix', 'fma', 'clamp', 'max', 'min'):
            k = len(re.findall(r'\b' + f + r'\s*\(', expr))
            if k: c[f] += k
        bare = strip_nums(expr)
        for ch, name in (('*', 'mul'), ('/', 'div'), ('+', 'add'), ('-', 'sub')):
            k = bare.count(ch)
            if k: c[name] += k
        return c
    writes, on_path = [], Counter()
    for n, line in enumerate(text.splitlines(), 1):
        m = WRITE.search(line)
        if not m: continue
        img, args = m.group(1), m.group(2)
        stack, seen, samples, ops, consts = ids(args), set(), set(), Counter(), set()
        while stack:
            v = stack.pop()
            if v in seen or len(seen) > 50000: continue
            seen.add(v)
            for _ln, expr in defs.get(v, ()):
                sm = SAMPLE.search(expr)
                if sm: samples.add((sm.group(1), sm.group(2)))
                ops += ops_of(expr)
                for cst in ('0.0031308', '0.04045', '12.92', '1.055', '1.0 / 2.4'):
                    if cst in expr: consts.add(cst)
                stack += ids(expr)
        if '0.04045' in consts or '12.92' in consts: curve = 'sRGB decode'
        elif '0.0031308' in consts or '1.055' in consts: curve = 'sRGB encode'
        elif ops.get('sqrt') or ops.get('rsqrt'): curve = 'sqrt'
        elif not samples: curve = 'no texture in the path'
        elif not any(ops.get(k) for k in ('mul', 'div', 'add', 'sub', 'pow', 'mix', 'fma', 'clamp')): curve = 'direct (the sample is the value)'
        else: curve = 'arithmetic (no colour curve)'
        writes.append((n, img, samples, ops, consts, curve, len(seen)))
        on_path[curve] += 1
    total_sqrt = len(re.findall(r'\brsqrt\s*\(|\bsqrt\s*\(', text))
    path_sqrt = sum(w[3].get('sqrt', 0) + w[3].get('rsqrt', 0) for w in writes)
    L = [f'  colour path: {len(writes)} image write(s); sqrt/rsqrt in the MSL {total_sqrt}, on a write path {path_sqrt}'
         + (f', off it {total_sqrt - path_sqrt}' if total_sqrt > path_sqrt else '')]
    for n, img, samples, ops, consts, curve, nv in writes:
        src = ', '.join(sorted({f'{t}.{k}()' for t, k in samples})) or '-'
        op = ', '.join(f'{k} {v}' for k, v in sorted(ops.items())) or 'none'
        L.append(f'    line {n}: {img}.write <- {src}; ops {op}; colour constants {", ".join(sorted(consts)) or "none"}; {curve}; {nv} assignment(s) walked')
    if writes:
        L.append('  summary: ' + ', '.join(f'{v} {k}' for k, v in sorted(on_path.items())))
    return L


def main():
    ap = argparse.ArgumentParser(description='Report one built shader: stage, control size, bindings, atomics, driver reads, MSL')
    ap.add_argument('game')
    ap.add_argument('key')
    ap.add_argument('--lib', help='the shader library (a folder or its .img)')
    ap.add_argument('--map', metavar='PATH', help='the shader map to read (default: the profile\'s own shader_map.tsv, which a build writes into the '
                    'profile it was built in, so a clean checkout has none); a packed Mac app carries it at Contents/Resources/dm/shader_map.tsv, beside '
                    'its library (no MSL sources) inside Contents/PlugIns/ShaderLibraries.bundle at Contents/Resources/msl/b-<chain>.img')
    ap.add_argument('--msl', nargs='?', const=40, type=int, metavar='N', help='print the first N MSL lines (40 without N)')
    ap.add_argument('--grep', metavar='PAT', help='print the MSL lines that contain PAT, with line numbers')
    ap.add_argument('--ops', action='store_true', help='the operations from each image write back to its texture samples, with the colour path')
    a = ap.parse_args()
    key = a.key.lower().removeprefix('0x')
    if not re.fullmatch(r'[0-9a-f]{16}', key): sys.exit(f'[RED] {a.key!r} is not a 16-digit shader key')
    g = game.load(a.game)
    lib = Path(a.lib) if a.lib else default_lib()
    if not shader_lib.exists(lib): sys.exit(f'[RED] no shader library at {lib} (a folder or its .img); build it with dmsh_build.py or pass --lib')
    print('\n'.join(describe(g, key, lib, a.map)))
    if a.msl is not None or a.grep or a.ops:
        text = msl_source(lib, key)
        lines = text.splitlines()
        if a.ops: print('\n'.join(colour_ops(text)))
        if a.grep:
            hit = [(n, l) for n, l in enumerate(lines, 1) if a.grep in l]
            print(f'  MSL: {len(hit)} line(s) with {a.grep!r}')
            for n, l in hit: print(f'    {n}: {l}')
        elif a.msl is not None:
            print(f'  MSL, first {min(a.msl, len(lines))} of {len(lines)} lines:')
            for n, l in enumerate(lines[:a.msl], 1): print(f'    {n}: {l}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
