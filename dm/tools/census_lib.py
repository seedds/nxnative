#!/usr/bin/env python3
"""Source census of a translated Metal shader library (no runtime weights).

Usage:
  census_lib.py <library dir b-<chain> or .img> <shader_map.tsv> <out.tsv>
                [--patterns <file>] [--only-patterns]
                [-j N | --jobs N] [--chunksize N]
                [--game NAME] [--engine NAME] [--api NAME] [--chain NAME]
                [--meta-header]

Columns (default full mode):
  key, stage, family, variants:
    Shader key, pipeline stage (copied verbatim from `shader_map.tsv` column 3),
    source program family (Unity `#varN.M` stripped; FromSoftware
    `.fpo/.vpo/.gpo/.cpo` option suffix after `___` stripped; Unreal archive
    name), and variant count sharing the family.
  lines, loops, h2pack, h2unpack, h2unpack_dup, precise, isnan, select,
  atomics, simd, sample, read, write, gather, dmw, idiv, cb, ssbo, border,
  deriv, fconst, half, discard:
    Source metrics counted in the translated body (`dm_body_main0` /
    `dm_stage_body`, else `main0`), excluding chain helper functions (`fconst`
    and `alpha_fc` scan the full file; `discard` excludes `dm_at` lines).
    `h2unpack_dup` counts SSA registers unpacked more than once via
    `as_type<half2>(as_type<uint>(_N))` (paired `.x`/`.y` double-unpacks).
  ftz_cb, ftz_lit, ftz_var, ftz_dup:
    FTZ denormal flushes of a constant-buffer word, compared with a literal,
    other variable, and duplicate flushes of the same source expression/SSA
    variable within a shader body.
  flags, flags_loop:
    Function-scope `bool _N = false;` goto flags and those assigned inside a
    `do { ... } while (...)` loop.
  tarr, tarr_b, alpha_fc:
    `spvUnsafeArray` count, total thread-array bytes, and `dm_at` function
    constant presence.
  as_device, as_constant, as_threadgroup, as_thread:
    MSL address-space qualifier counts in the translated body and entry
    signature (`FL[b0:b1 + 1]`).
  ifs, switches, returns, max_depth:
    Control-flow counts (`if (`, `switch (`, `return`) and max `{`/`}` nesting
    depth (>= 0) inside the translated body (`max_depth` includes the function's
    outer `{ ... }`: `0` = missing `.metal` or no braces, `1` = flat body,
    `2+` = nested blocks).
  compile_st:
    Per-shader status from `<lib>/_b_build.json` (`ok`, failure status, or `?`
    when `_b_build.json` is absent or the key is missing). Failed entries
    (`st != 'ok'`) are included even when `<key>_b.metal` does not exist (with
    `0` for MSL metrics).
  p_<name> ...:
    Optional extra regexes from `--patterns <file>` (`name<TAB>regex`, multiline,
    `#` comments). `--only-patterns` writes only metadata columns plus `p_*`.

Metadata & `#`-headers:
  `--game` auto-detects `title_id` / `name` from a sibling `game.tsv` next to
  `shader_map.tsv` (falling back to `game` in `<lib>/inputs.tsv`) when omitted.
  `--chain` auto-detects `b-<hash>` from the library path (stripping `.img`),
  and `inputs` is read from `<lib>/inputs.tsv` when present. All available
  metadata is reported in the summary line; by default `#`-prefixed metadata
  header lines are omitted for compatibility with `csv.DictReader` consumers
  (pass `--meta-header` to emit them).
"""
from __future__ import annotations

import argparse
import collections
import concurrent.futures
import json
import os
from pathlib import Path
import re
import sys
from typing import NoReturn

_TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
_GFX_TOOLS_DIR = os.path.normpath(os.path.join(_TOOLS_DIR, '..', 'gfx', 'tools'))
for _d in (_TOOLS_DIR, _GFX_TOOLS_DIR):
    if _d not in sys.path:
        sys.path.insert(0, _d)
import dmsh_chain
import shader_lib

P_BODY = {
    'loops': r'^\s*do\s*$|^\s*for \(|^\s*while \(',
    'h2pack': r'as_type<uint>\(half2\(',
    'h2unpack': r'as_type<half2>\(',
    'precise': r'precise::',
    'isnan': r'\bisnan\(',
    'select': r'\bselect\(',
    'atomics': r'\batomic_\w+_explicit\(',
    'simd': r'\b(?:simd|quad)_\w+\(',
    'sample': r'\.sample(?:_compare)?\(',
    'read': r'\.read\(',
    'write': r'\.write\(',
    'gather': r'\.gather(?:_compare)?\(',
    'dmw': r'\b_dmw\d+\b',
    'cb': r'\b[fvc]p_c\d+\)',
    'ssbo': r'\b[fvc]p_s\d+\b',
    'border': r'dm_border',
    'deriv': r'\bdf(?:dx|dy)\(|\bfwidth\(',
    'half': r'\bhalf\d?\b',
}
CP_BODY = {k: re.compile(v, re.M) for k, v in P_BODY.items()}
SZ = {'float': 4, 'int': 4, 'uint': 4, 'half': 2, 'short': 2, 'ushort': 2, 'bool': 1}

RE_FAM_FPO = re.compile(r'/([^/#]+)\.(fpo|vpo|gpo|cpo)#')
RE_FAM_SPLIT = re.compile(r'_{3,}')
RE_FAM_UE = re.compile(r'#UE\d+$')
RE_BODY_MAIN = re.compile(r'\b(?:dm_body_main0|dm_stage_body)\(')
RE_MAIN0 = re.compile(r'\bmain0\(')
RE_FCONST = re.compile(r'\[\[function_constant\(')
RE_FTZ_FLOAT = re.compile(r'\s*float (_\d+) = _\d+ \? 0\.0 : (.+);$')
RE_CMPR = re.compile(
    r"(_\d+)\s*(==|!=|<=|>=|<|>)\s*(?<![\w.])(-?\d[\d.e+-]*)(?![\w.])|"
    r"(?<![\w.])(-?\d[\d.e+-]*)\s*(==|!=|<=|>=|<|>)\s*(_\d+)\b"
)
RE_IDIV = re.compile(r'^\s+u?int\d? _\d+ = [^;]*[^/*]\s[/%]\s', re.M)
RE_DO = re.compile(r'^\s*do\s*$')
RE_WHILE = re.compile(r'^\s*\} while \(')
RE_ASG = re.compile(r'^\s+(_\d+) = ')
RE_FLAG = re.compile(r'^    bool (_\d+) = false;')
RE_TARR = re.compile(r'^\s+spvUnsafeArray<(\w+), (\d+)> _\d+;', re.M)
RE_TARR_TYPE = re.compile(r'(float|int|uint|half|short|ushort|bool)(\d)?')

RE_AS_DEVICE = re.compile(r'\bdevice\b')
RE_AS_CONSTANT = re.compile(r'\bconstant\b')
RE_AS_THREADGROUP = re.compile(r'\bthreadgroup\b')
RE_AS_THREAD = re.compile(r'\bthread\b')

RE_IF = re.compile(r'\bif\s*\(')
RE_SWITCH = re.compile(r'\bswitch\s*\(')
RE_RETURN = re.compile(r'\breturn\b')
RE_H2UNPACK_REG = re.compile(r'as_type<half2>\((?:as_type<uint>\()?(_\d+)\)?\)')

BUILTIN_NUM_COLS = [
    'lines',
    'loops', 'h2pack', 'h2unpack', 'h2unpack_dup', 'precise', 'isnan', 'select',
    'atomics', 'simd', 'sample', 'read', 'write', 'gather', 'dmw',
    'idiv', 'cb', 'ssbo', 'border', 'deriv', 'fconst', 'half', 'discard',
    'ftz_cb', 'ftz_lit', 'ftz_var', 'ftz_dup',
    'flags', 'flags_loop',
    'tarr', 'tarr_b', 'alpha_fc',
    'as_device', 'as_constant', 'as_threadgroup', 'as_thread',
    'ifs', 'switches', 'returns', 'max_depth',
]

_V = None
_PAT: dict[str, re.Pattern[str]] = {}
_ONLY = False
_WCOLS: list[str] = []


def _die(msg: str) -> NoReturn:
    print(f'[RED] census_lib: {msg}', file=sys.stderr)
    sys.exit(1)


def _open_view(lib: str):
    return shader_lib.view(lib)


def _load_build_json(view) -> tuple[bool, dict[str, str]]:
    try:
        raw = (view / '_b_build.json').read_bytes()
    except (OSError, KeyError):
        return False, {}
    try:
        data = json.loads(raw.decode(errors='replace'))
    except ValueError:
        return False, {}
    if not isinstance(data, list):
        return False, {}
    st_map: dict[str, str] = {}
    for entry in data:
        if isinstance(entry, dict) and isinstance(entry.get('key'), str):
            st_map[entry['key']] = str(entry.get('st', '?'))
    return True, st_map


def _detect_game(smap: str) -> str | None:
    gpath = Path(smap).parent / 'game.tsv'
    if not gpath.is_file():
        return None
    title_id = None
    name = None
    try:
        with open(gpath, encoding='utf-8', errors='replace') as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith('#'):
                    continue
                parts = line.rstrip('\n').split('\t', 1)
                if len(parts) < 2:
                    continue
                k, v = parts[0].strip(), parts[1].strip()
                if k == 'title_id' and v:
                    title_id = v
                elif k == 'name' and v:
                    name = v
    except OSError:
        return None
    if title_id and name:
        return f'{title_id} ({name})'
    return title_id or name


def _read_inputs_tsv(view) -> dict[str, str]:
    try:
        raw = (view / 'inputs.tsv').read_bytes().decode(errors='replace')
    except (OSError, KeyError):
        return {}
    stamp: dict[str, str] = {}
    for line in raw.splitlines():
        s = line.strip()
        if not s or s.startswith('#'):
            continue
        parts = line.split('\t', 1)
        if len(parts) == 2:
            k, v = parts[0].strip(), parts[1].strip()
            if k and v:
                stamp[k] = v
    return stamp


def _init_worker(lib: str, pat_specs: list[tuple[str, str]], only: bool, wcols: list[str], view=None) -> None:
    global _V, _PAT, _ONLY, _WCOLS
    _V = view if view is not None else _open_view(lib)
    _PAT = {n: re.compile(rx, re.M) for n, rx in pat_specs}
    _ONLY = only
    _WCOLS = wcols


def _process_key(k: str) -> tuple[str, list[str]]:
    assert _V is not None
    r = {c: 0 for c in _WCOLS}
    try:
        full = (_V / f'{k}_b.metal').read_bytes().decode(errors='replace')
    except (OSError, KeyError):
        return k, [str(r[c]) for c in _WCOLS]

    FL = full.split('\n')
    # the translated body only (dm_body_main0 / dm_stage_body, else main0): chain helper functions are excluded
    b0 = next((i for i, l in enumerate(FL) if RE_BODY_MAIN.search(l) and not l.startswith(' ')), None)
    if b0 is None:
        b0 = next((i for i, l in enumerate(FL) if RE_MAIN0.search(l) and not l.startswith(' ')), 0)
    b1 = next((i for i in range(b0 + 1, len(FL)) if FL[i] == '}'), len(FL))
    L = FL[b0:b1 + 1]
    s = '\n'.join(L)
    r['lines'] = len(L)
    for n, c in _PAT.items():
        r[n] = len(c.findall(s))
    if _ONLY:
        return k, [str(r[c]) for c in _WCOLS]

    for n, c in CP_BODY.items():
        r[n] = len(c.findall(s))
    r['discard'] = sum(l.count('discard_fragment()') for l in L if 'dm_at' not in l)
    r['alpha_fc'] = int(' dm_at [[function_constant(' in full)
    r['fconst'] = len(RE_FCONST.findall(full))
    r['idiv'] = len(RE_IDIV.findall(s))

    # FTZ flushes: `bool c = <abs> < 1.17549435e-38; float f = c ? 0.0 : x;`
    fl: dict[str, tuple[int, bool]] = {}
    ftz_srcs: collections.Counter[str] = collections.Counter()
    for i, l in enumerate(L):
        m = RE_FTZ_FLOAT.match(l)
        if m and i and '1.1754943508' in L[i - 1]:
            src_expr = m[2].strip()
            fl[m[1]] = (i, '_c' in src_expr and '_m0[' in src_expr)
            ftz_srcs[src_expr] += 1
    litv: set[str] = set()
    for i, l in enumerate(L):
        for m in RE_CMPR.finditer(l):
            v = m[1] or m[6]
            if v in fl and i > fl[v][0]:
                litv.add(v)
    r['ftz_cb'] = sum(1 for _, (_, cb) in fl.items() if cb)
    r['ftz_lit'] = sum(1 for v in fl if v in litv and not fl[v][1])
    r['ftz_var'] = len(fl) - r['ftz_cb'] - r['ftz_lit']
    r['ftz_dup'] = sum(n - 1 for n in ftz_srcs.values() if n > 1)

    h2_regs = collections.Counter(RE_H2UNPACK_REG.findall(s))
    r['h2unpack_dup'] = sum(1 for n in h2_regs.values() if n > 1)

    loops: list[tuple[int, int]] = []
    st: list[int] = []
    for i, l in enumerate(L):
        if RE_DO.match(l):
            st.append(i)
        elif RE_WHILE.match(l) and st:
            loops.append((st.pop(), i))
    # goto flags: collect assignment lines in one pass to avoid O(N^2) scans on long shaders
    asg: dict[str, list[int]] = collections.defaultdict(list)
    for j, x in enumerate(L):
        m = RE_ASG.match(x)
        if m:
            asg[m[1]].append(j)
    for l in L:
        m = RE_FLAG.match(l)
        if not m:
            continue
        r['flags'] += 1
        if any(a < j < b for j in asg.get(m[1], ()) for a, b in loops):
            r['flags_loop'] += 1
    for m in RE_TARR.finditer(s):
        t = RE_TARR_TYPE.match(m[1])
        r['tarr'] += 1
        r['tarr_b'] += (SZ[t[1]] * int(t[2] or 1) if t else 4) * int(m[2])

    # Address-space breakdown over translated body + entry signature (FL[b0:b1 + 1])
    r['as_device'] = len(RE_AS_DEVICE.findall(s))
    r['as_constant'] = len(RE_AS_CONSTANT.findall(s))
    r['as_threadgroup'] = len(RE_AS_THREADGROUP.findall(s))
    r['as_thread'] = len(RE_AS_THREAD.findall(s))

    # Control-flow structure inside translated body
    r['ifs'] = len(RE_IF.findall(s))
    r['switches'] = len(RE_SWITCH.findall(s))
    r['returns'] = len(RE_RETURN.findall(s))
    depth = 0
    max_depth = 0
    for l in L:
        if '{' in l or '}' in l:
            for ch in l:
                if ch == '{':
                    depth += 1
                    if depth > max_depth:
                        max_depth = depth
                elif ch == '}':
                    if depth > 0:
                        depth -= 1
    r['max_depth'] = max_depth

    return k, [str(r[c]) for c in _WCOLS]


def family(s: str) -> str:
    if '#var' in s:
        return s.split('#var')[0]                      # Unity: file#Shader Name#varN.M
    m = RE_FAM_FPO.search(s)                           # FromSoftware: drop option suffix after first ___ run
    if m:
        return RE_FAM_SPLIT.split(m[1])[0]
    return RE_FAM_UE.sub('', s).split('#')[0]          # Unreal: the archive (no names)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description='Source census of a translated shader library.')
    ap.add_argument('lib', help='Library dir b-<chain> or .img')
    ap.add_argument('smap', help='shader_map.tsv')
    ap.add_argument('out', help='Output TSV path')
    ap.add_argument('--patterns', dest='patterns', default=None, help='Extra patterns file (name<TAB>regex)')
    ap.add_argument('--only-patterns', dest='only_patterns', action='store_true', help='Write only metadata and --patterns columns')
    ap.add_argument('-j', '--jobs', dest='jobs', type=int, default=os.cpu_count() or 1, help='Worker processes (default: CPU count; 1 = sequential)')
    ap.add_argument('--chunksize', dest='chunksize', type=int, default=None, help='Keys per IPC chunk when jobs > 1')
    ap.add_argument('--game', dest='game', default=None, help='Game label (auto-detected from sibling game.tsv or inputs.tsv when omitted)')
    ap.add_argument('--engine', dest='engine', default=None, help='Engine label (optional metadata)')
    ap.add_argument('--api', dest='api', default=None, help='Graphics API label (optional metadata)')
    ap.add_argument('--chain', dest='chain', default=None, help='Shader chain label (auto-detected from b-<hash> lib path when omitted)')
    ap.add_argument('--meta-header', dest='meta_header', action='store_true',
                    help='Emit #-prefixed metadata header lines (omitted by default for csv.DictReader compatibility)')
    ns = ap.parse_args(argv)

    lib, smap, out = ns.lib, ns.smap, ns.out
    only = ns.only_patterns
    jobs = max(1, ns.jobs)
    engine = ns.engine
    api = ns.api

    pat_dict: dict[str, str] = {}
    if ns.patterns:
        try:
            with open(ns.patterns, encoding='utf-8', errors='replace') as f:
                for lineno, l in enumerate(f, 1):
                    if not l.strip() or l.startswith('#'):
                        continue
                    if '\t' not in l:
                        _die(f'{ns.patterns}:{lineno}: expected name<TAB>regex')
                    n, rx = l.rstrip('\r\n').split('\t', 1)
                    name = n.strip()
                    if not name:
                        _die(f'{ns.patterns}:{lineno}: empty pattern name')
                    try:
                        re.compile(rx, re.M)
                    except re.error as e:
                        _die(f'{ns.patterns}:{lineno}: invalid regex for {name!r}: {e}')
                    pat_dict['p_' + name] = rx
        except OSError as e:
            _die(f'cannot read patterns file {ns.patterns}: {e}')
    pat_specs = list(pat_dict.items())
    pat_names = [n for n, _ in pat_specs]

    if not shader_lib.exists(lib):
        _die(f'shader library not found: {lib} (pass a b-<chain> directory or .img)')
    try:
        V = _open_view(lib)
        entries = list(V.iterdir())
    except (OSError, ValueError) as e:
        _die(f'cannot open shader library {lib}: {e}')

    has_build_json, compile_st_map = _load_build_json(V)
    stamp = _read_inputs_tsv(V)
    metal_keys = {p.name[:-8] for p in entries if p.name.endswith('_b.metal')}
    if not metal_keys and not has_build_json and not stamp:
        _die(f'{lib} has no *_b.metal, _b_build.json, or inputs.tsv (pass a b-<chain> directory or .img)')

    base = os.path.basename(os.path.normpath(lib))
    if base.endswith('.img'):
        base = base[:-4]
    det_chain = base if base.startswith('b-') else None
    inputs_digest = stamp.get('inputs') or None
    chain = ns.chain if ns.chain is not None else det_chain
    game = ns.game if ns.game is not None else _detect_game(smap)
    if game is None:
        game = stamp.get('game') or None
    meta_items = (('game', game), ('engine', engine), ('api', api), ('chain', chain), ('inputs', inputs_digest))

    src: dict[str, str] = {}
    stage: dict[str, str] = {}
    try:
        with open(smap, encoding='utf-8', errors='replace') as f:
            for l in f:
                if l.startswith(('#', 'package\t')):
                    continue
                p = l.rstrip('\n').split('\t')
                if len(p) >= 5:
                    src[p[3]] = p[4]
                    stage[p[3]] = p[2]
    except OSError as e:
        _die(f'cannot read shader_map {smap}: {e}')
    fam = {k: family(s) for k, s in src.items()}
    famn = collections.Counter(fam.values())

    fail_keys = {k for k, st in compile_st_map.items() if st != 'ok'}
    keys = sorted(metal_keys | fail_keys)

    if only:
        cols = pat_names
        wcols = pat_names
    else:
        cols = [*BUILTIN_NUM_COLS, 'compile_st', *pat_names]
        wcols = [*BUILTIN_NUM_COLS, *pat_names]
    n_bi = len(BUILTIN_NUM_COLS)

    def _fmt_row(k: str, vals: list[str]) -> str:
        row_vals = vals if only else [*vals[:n_bi], compile_st_map.get(k, '?'), *vals[n_bi:]]
        fk = fam.get(k)
        fvar = famn.get(fk, 0) if fk is not None else 0
        return '\t'.join([k, stage.get(k, '?'), fk if fk is not None else '?', str(fvar), *row_vals]) + '\n'

    try:
        with open(out, 'w', encoding='utf-8') as o:
            if ns.meta_header:
                for mk, mv in meta_items:
                    if mv:
                        o.write(f'# {mk}\t{mv}\n')
            o.write('\t'.join(['key', 'stage', 'family', 'variants', *cols]) + '\n')
            if jobs == 1 or len(keys) == 0:
                _init_worker(lib, pat_specs, only, wcols, view=V)
                for k in keys:
                    _, vals = _process_key(k)
                    o.write(_fmt_row(k, vals))
            else:
                chunksize = max(1, ns.chunksize) if ns.chunksize is not None else max(1, min(128, len(keys) // (jobs * 8)))
                workers = min(jobs, len(keys))
                with concurrent.futures.ProcessPoolExecutor(
                    max_workers=workers,
                    initializer=_init_worker,
                    initargs=(lib, pat_specs, only, wcols),
                ) as ex:
                    for k, vals in ex.map(_process_key, keys, chunksize=chunksize):
                        o.write(_fmt_row(k, vals))
    except OSError as e:
        _die(f'cannot write output {out}: {e}')

    summary = f'{out}: {len(keys)} shaders, {len(famn)} families'
    if has_build_json:
        ok_n = sum(1 for k in keys if compile_st_map.get(k) == 'ok')
        fail_n = sum(1 for k in keys if k in compile_st_map and compile_st_map[k] != 'ok')
        summary += f', compile {ok_n} ok / {fail_n} fail'
    tree_chain = dmsh_chain.version() if chain and chain.startswith('b-') else None
    meta_parts: list[str] = []
    for mk, mv in meta_items:
        if not mv:
            continue
        if mk == 'chain' and tree_chain and mv[2:] != tree_chain:
            meta_parts.append(f'{mk}={mv} (this tree wants {tree_chain})')
        else:
            meta_parts.append(f'{mk}={mv}')
    if meta_parts:
        summary += f' [{", ".join(meta_parts)}]'
    print(summary)


if __name__ == '__main__':
    main()
