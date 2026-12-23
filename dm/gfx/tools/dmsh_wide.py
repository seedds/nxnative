"""Storage-buffer reads the translator split into words, read whole again (wide_loads, a step of dmsh_build.py).

Ampere reads a storage buffer 64 or 128 bits at a time (LDG.E.64 / .128); the translator splits each into 32-bit LoadGlobal operations, and spirv-cross writes
every word with an address of its own:

    int _3487 = _3483 + 32;  uint _3499 = uint(int(uint(_3487) >> uint(2)));  float _3501 = as_type<float>((*spvDescriptorSet0.fp_s3)._m0[int(_3499)]);
    int _3503 = _3487 + 4;   uint _3505 = uint(int(uint(_3503) >> uint(2)));  float _3507 = as_type<float>((*spvDescriptorSet0.fp_s3)._m0[int(_3505)]);

Metal's front end cannot tell that such words are neighbours (each index is the shift of its own sum, then widened), so they stay separate loads, each with its
own address arithmetic. Splatoon Raiders' material shader (Hoian_UBER) reads its lights this way, 80 bytes a light in a loop over the lights, about 240 words in
all: on an M1 the scene's lit pass took 70 ms, 16 ms with the words read as below (median GPU time of the pass, the opening dialogue scene).

Here the words of one read-only buffer (const device) at byte offsets k, k+4, ... from one value, with no brace between them (one block of straight-line code),
become one read of a packed_uint2/3/4 at the first of them, and each word reads its lane. A packed vector needs only 4-byte alignment, so it may sit wherever
the words could; the shader does not write the buffer through its own binding, and a run ends at any line that may write memory or change a value (a store
through a subscript or a pointer, an atomic, a barrier, an image write, an assignment to an existing variable), so a write through another binding to the
same memory, or a common value that changes, cannot fall between its words: reading the later words earlier gives the same values. A run starts on a 16-byte
step of the common value and holds at most four words, as the original wide reads did; a run whose lowest word is not read first is left alone.

A buffer whose address came from a game uniform slot or the push constants is bounded (the translator's TranslationFlags.MetalStorageBounds, GitHub issue #2618): each
word is read only inside the memory the host bound, from its length table (c[DMSH_SBLEN_BANK], dmsh_abi.h), and gives 0 outside it:

    int _96 = int(_49);  bool _100 = (uint(_96) + (*spvDescriptorSet0.cp_c27)._m0[0].x) < (*spvDescriptorSet0.cp_c27)._m0[0].y;
    float _51 = as_type<float>(select(0u, (*spvDescriptorSet0.cp_s0)._m0[_100 ? _96 : 0], _100));   (as dmsh_rewrite.select_guards writes it)

A run of such words is read whole when its first and its last word are both inside (the bound is one interval of word indices), and word by word, each bounded as
before, when it is not (a run that crosses the end of the memory bound): the same words, the same zeros, and one read in the usual case.
"""
from collections import Counter, defaultdict
import re

import dmsh_abi as abi

_IDENT = r'_[0-9A-Za-z_]+'
_BUF = r'[a-z]p_s\d+'   # storage buffer bindings: vp_ / fp_ / cp_ / gp_ ... s<n>
_ADD = re.compile(r'^\s*(?:int|uint)\s+(' + _IDENT + r')\s*=\s*(?:int\((' + _IDENT + r')\)|uint\((' + _IDENT + r')\)|as_type<(?:int|uint)>\((' + _IDENT + r')\)|(' + _IDENT + r'))\s*\+\s*(-?\d+)u?;\s*$')
_IDX = re.compile(r'^\s*uint\s+(' + _IDENT + r')\s*=\s*uint\(int\(uint\((?:int\((' + _IDENT + r')\)|(' + _IDENT + r'))\)\s*>>\s*uint\(2\)\)\);\s*$')
_LOAD = re.compile(r'\(\*spvDescriptorSet0\.(' + _BUF + r')\)\._m0\[(?:int\((' + _IDENT + r')\)|(\d+))\]')
_SBUF_DECL = re.compile(r'^\s*(const device|device)\s+(' + _IDENT + r')\* (' + _BUF + r') \[\[id\(\d+\)\]\];', re.M)
_RO = re.compile(r'^\s*const device ' + _IDENT + r'\* (' + _BUF + r') \[\[id\(\d+\)\]\];', re.M)
_OP = r'(?:[-+*/%|&^]|<<|>>)?=(?!=)'
_WRITE = re.compile(r'atomic_|_barrier\(|\.write\(|dmsh_sparse_storage_store\(|\]\s*' + _OP + r'|^\s*\*|^\s*' + _IDENT + r'\s*' + _OP)   # lines a run does not reach across
_HELPER_CALL = re.compile(r'(?<!\w)_\d+\(')   # internal helper call (may read/write memory or alias)
_VEC = {2: 'packed_uint2', 3: 'packed_uint3', 4: 'packed_uint4'}
_SIGNED = re.compile(r'^\s*int\s+(' + _IDENT + r')\s*=\s*int\((' + _IDENT + r')\);\s*$')   # a bounded read's signed copy of its word index
_TABLE = r'\(\*spvDescriptorSet0\.[a-z]+_c%d\)\._m0\[\d+\]\.[xyzw]' % abi.SBLEN_BANK   # a word of the length table
_INSIDE = re.compile(r'^\s*bool\s+(' + _IDENT + r')\s*=\s*\(uint\((' + _IDENT + r'|\d+)\)\s*\+\s*(' + _TABLE + r')\)\s*<\s*(' + _TABLE + r');\s*$')
_BLOAD = re.compile(
    r'select\(0u, \(\*spvDescriptorSet0\.(' + _BUF + r')\)\._m0\[(' + _IDENT + r') \? (' + _IDENT + r'|\d+) : 0\], \2\)'
    r'|(' + _IDENT + r') \? \(\*spvDescriptorSet0\.(' + _BUF + r')\)\._m0\[\4 \? (' + _IDENT + r'|\d+) : 0\] : 0u'
)   # select_guards form (dynamic) or ternary form (constant word index)
_PLAIN_STORE = re.compile(r'^([ \t]*)\(\*spvDescriptorSet0\.(' + _BUF + r')\)\._m0\[(?:int\((' + _IDENT + r')\)|(\d+))\]\s*=\s*([^;\n]+);\s*$')
_IF_COND = re.compile(r'^([ \t]*)if \((' + _IDENT + r')\)\s*$')
_BOUNDED_STORE_BODY = re.compile(
    r'^[ \t]*\(\*spvDescriptorSet0\.(' + _BUF + r')\)\._m0\[(?:(' + _IDENT + r') \? (' + _IDENT + r'|\d+) : 0|int\((' + _IDENT + r')\))\]\s*=\s*([^;\n]+);\s*$'
)
_SPARSE_STORE_BODY = re.compile(r'^[ \t]*dmsh_sparse_storage_store\(uint\((' + _IDENT + r'|\d+)\),\s*([^,\n]+),\s*([^)\n]+)\);\s*$')


def _root(v, adds):   # (value, byte offset) the sums lead back to
    off = 0
    for _ in range(64):
        if v not in adds: break
        v, k = adds[v]; off += k
    return v, off


def _index_maps(lines):
    adds, idx, signed, inside = {}, {}, {}, {}
    for ln in lines:
        m = _ADD.match(ln)
        if m:
            base = m.group(2) or m.group(3) or m.group(4) or m.group(5)
            adds[m.group(1)] = (base, int(m.group(6))); continue
        m = _IDX.match(ln)
        if m: idx[m.group(1)] = m.group(2) or m.group(3); continue
        m = _SIGNED.match(ln)
        if m: signed[m.group(1)] = m.group(2); continue
        m = _INSIDE.match(ln)
        if m: inside[m.group(1)] = m.group(2, 3, 4)   # (signed index or const, words before, words in all)
    return adds, idx, signed, inside


def wide_loads(msl):
    if '._m0[' not in msl: return msl
    spaces = {m.group(3): m.group(1) for m in _SBUF_DECL.finditer(msl)}
    if not spaces: return msl
    lines = msl.split('\n')
    adds, idx, signed, inside = _index_maps(lines)
    words, block = {}, 0   # (block, buffer, value, bound) → {byte offset: (line, match, bound_tuple, first_idx_expr, is_const)}
    for i, ln in enumerate(lines):
        if '{' in ln or '}' in ln or _WRITE.search(ln) or _HELPER_CALL.search(ln): block += 1; continue
        if '._m0[' not in ln or 'packed_uint' in ln: continue
        bs = list(_BLOAD.finditer(ln))
        ms = [] if bs else list(_LOAD.finditer(ln))
        if len(ms) + len(bs) != 1: continue
        if ms:
            m = ms[0]; buf = m.group(1)
            if buf not in spaces: continue
            if m.group(3) is not None:
                c = int(m.group(3))
                v, off, bound, idx_expr, is_const = '__CONST__', c * 4, None, m.group(3), True
            elif m.group(2) in idx:
                v, off = _root(idx[m.group(2)], adds)
                bound, idx_expr, is_const = None, f'int({m.group(2)})', False
            else: continue
        else:
            m = bs[0]
            if m.group(1) is not None:
                buf, cond, raw_idx = m.group(1), m.group(2), m.group(3)
            else:
                cond, buf, raw_idx = m.group(4), m.group(5), m.group(6)
            bound = inside.get(cond)
            if buf not in spaces or not bound or bound[0] != raw_idx: continue
            if raw_idx.isdigit():
                c = int(raw_idx)
                v, off, idx_expr, is_const = '__CONST__', c * 4, raw_idx, True
            elif signed.get(raw_idx) in idx:
                v, off = _root(idx[signed[raw_idx]], adds)
                idx_expr, is_const = raw_idx, False
            else: continue
        if off % 4 == 0:
            words.setdefault((block, buf, v, bound[1:] if bound else None), {}).setdefault(off, (i, m, bound, idx_expr, is_const))
    edits, n = {}, max((int(x) for x in re.findall(r'\b_dmw(\d+)\b', msl)), default=-1) + 1
    for (_, buf, _, _), by_off in words.items():
        space = spaces[buf]
        offs = sorted(by_off)
        k = 0
        while k < len(offs):
            base = offs[k]
            run = [by_off[base]]
            while len(run) < 4 and base + 4 * len(run) in by_off:
                nxt = by_off[base + 4 * len(run)]
                if nxt[0] < run[0][0]: break
                run.append(nxt)
            if len(run) < 2:
                k += 1; continue
            name, vec = f'_dmw{n}', _VEC[len(run)]; n += 1
            src = f'(*spvDescriptorSet0.{buf})._m0'
            first_expr, is_const = run[0][3], run[0][4]
            if run[0][2] is None:
                decl = f'{vec} {name} = *({space} {vec}*)&{src}[{first_expr}];'
            else:   # bounded: whole when its first and last words are inside, else each word as the translator bounds it
                first, before, total = run[0][2]
                if is_const:
                    c0 = int(first)
                    ins = [f'(uint({c0 + j}) + {before}) < {total}' for j in range(len(run))]
                    lanes = ', '.join(f'select(0u, {src}[{ins[j]} ? {c0 + j} : 0], {ins[j]})' for j in range(len(run)))
                else:
                    ins = [f'(uint({first} + {j}) + {before}) < {total}' for j in range(len(run))]
                    lanes = ', '.join(f'select(0u, {src}[{ins[j]} ? {first} + {j} : 0], {ins[j]})' for j in range(len(run)))
                decl = (f'bool {name}_in = {ins[0]} && {ins[-1]};\n'
                        f'{vec} {name} = {name}_in ? *({space} {vec}*)&{src}[{first}] : {vec}({lanes});')
            for w, (i, m, _, _, _) in enumerate(run):
                edits.setdefault(i, []).append((m.start(), m.end(), f'{name}.{"xyzw"[w]}', decl if w == 0 else None))
            k += len(run)
    if not edits: return msl
    for i, es in edits.items():
        ln, pre = lines[i], []
        for s, e, rep, decl in sorted(es, reverse=True):
            ln = ln[:s] + rep + ln[e:]
            if decl: pre.append(decl)
        indent = lines[i][:len(lines[i]) - len(lines[i].lstrip())]
        lines[i] = ''.join(indent + d.replace('\n', '\n' + indent) + '\n' for d in pre) + ln
    return '\n'.join(lines)


# Consecutive scalar storage-buffer stores (plain or bounded with optional dmsh_sparse_storage_store fallback) coalesced into one packed_uint2/3/4 store.
# Only reorders stores across pure local SSA definitions (no device loads, no other stores, no atomics/barriers/calls/control flow) so no potentially-aliasing
# memory operation can observe an intermediate state. Runs before sb_fits so the fast-path guard becomes (dm_sb_fits_on || ...) and folds away when bindings fit.
_PURE_LOCAL = re.compile(r'^[ \t]*(?:int|uint|float|bool)\s+' + _IDENT + r'\s*=\s*[^;\n]+;\s*$')


_SBUF_ACCESS = re.compile(r'\(\*spvDescriptorSet0\.' + _BUF + r'\)\._m0\[')


def _is_pure_between(ln):
    s = ln.strip()
    if not s or s.startswith('//'): return True
    if '{' in ln or '}' in ln or _SBUF_ACCESS.search(ln) or 'atomic_' in ln or '_barrier(' in ln or '.write(' in ln or '.sample(' in ln or '.read(' in ln: return False
    if _HELPER_CALL.search(ln) or 'dmsh_' in ln: return False
    return bool(_PURE_LOCAL.match(ln))


def wide_stores(msl):
    if '._m0[' not in msl or '_dmws' in msl: return msl
    rw = {m.group(3) for m in _SBUF_DECL.finditer(msl) if m.group(1) == 'device'}
    if not rw: return msl
    lines = msl.split('\n')
    adds, idx, signed, inside = _index_maps(lines)

    # Parse every store site: (start_line, end_line_excl, indent, buf, root_v, byte_off, idx_expr, is_const, val_expr, bound_tuple_or_None, raw_lines)
    sites = []
    i = 0
    n_lines = len(lines)
    while i < n_lines:
        ln = lines[i]
        mp = _PLAIN_STORE.match(ln)
        if mp and mp.group(2) in rw:
            indent, buf, dyn_i, const_i, val = mp.groups()
            if const_i is not None:
                sites.append((i, i + 1, indent, buf, '__CONST__', int(const_i) * 4, const_i, True, val.strip(), None, [ln]))
            elif dyn_i in idx:
                v, off = _root(idx[dyn_i], adds)
                if off % 4 == 0:
                    sites.append((i, i + 1, indent, buf, v, off, f'int({dyn_i})', False, val.strip(), None, [ln]))
            i += 1; continue
        mi = _IF_COND.match(ln)
        if mi and mi.group(2) in inside and i + 3 < n_lines and lines[i + 1].strip() == '{' and lines[i + 3].strip() == '}':
            indent, cond = mi.groups()
            mb = _BOUNDED_STORE_BODY.match(lines[i + 2])
            if mb and mb.group(1) in rw:
                buf = mb.group(1)
                if mb.group(2) is not None:
                    bcond, raw_idx = mb.group(2), mb.group(3)
                else:
                    bcond, raw_idx = mb.group(4), '1'
                val = mb.group(5).strip()
                bound = inside[cond]
                if bcond == cond and bound[0] == raw_idx:
                    end = i + 4
                    ok = True
                    if end + 3 < n_lines and lines[end].strip() == 'else' and lines[end + 1].strip() == '{' and lines[end + 3].strip() == '}':
                        ms = _SPARSE_STORE_BODY.match(lines[end + 2])
                        if ms and ms.group(1) == raw_idx and ms.group(3).strip() == val:
                            end += 4
                        else:
                            ok = False
                    if ok:
                        if raw_idx.isdigit():
                            v, off, is_const = '__CONST__', int(raw_idx) * 4, True
                        elif signed.get(raw_idx) in idx:
                            v, off = _root(idx[signed[raw_idx]], adds)
                            is_const = False
                        else:
                            ok = False
                        if ok and off % 4 == 0:
                            sites.append((i, end, indent, buf, v, off, raw_idx, is_const, val, bound, lines[i:end]))
                            i = end; continue
        i += 1

    if len(sites) < 2: return msl
    # Group contiguous runs of 2..4 sites with same (indent, buf, root_v, bound_key) and +4 byte stride separated only by pure local lines.
    runs = []
    s = 0
    while s < len(sites):
        cur = [sites[s]]
        while len(cur) < 4 and s + len(cur) < len(sites):
            prev = cur[-1]; nxt = sites[s + len(cur)]
            if (nxt[2] != prev[2] or nxt[3] != prev[3] or nxt[4] != prev[4] or
                    nxt[5] != prev[5] + 4 or (nxt[9][1:] if nxt[9] else None) != (prev[9][1:] if prev[9] else None)):
                break
            if any(not _is_pure_between(lines[k]) for k in range(prev[1], nxt[0])):
                break
            cur.append(nxt)
        if len(cur) >= 2:
            runs.append(cur)
            s += len(cur)
        else:
            s += 1

    if not runs: return msl
    # Emit each coalesced store at the last site of its run, keeping intervening pure lines in place and removing earlier store blocks.
    repl = {}   # start_line -> (end_line, replacement_lines)
    ws_base = max((int(x) for x in re.findall(r'\b_dmws(\d+)\b', msl)), default=-1) + 1
    for ridx, run in enumerate(runs, start=ws_base):
        indent, buf = run[0][2], run[0][3]
        vec = _VEC[len(run)]
        src = f'(*spvDescriptorSet0.{buf})._m0'
        vals = ', '.join(site[8] for site in run)
        first_idx, is_const, bound = run[0][6], run[0][7], run[0][9]
        for site in run[:-1]:
            repl[site[0]] = (site[1], [])
        if bound is None:
            emitted = [f'{indent}*(device {vec}*)&{src}[{first_idx}] = {vec}({vals});']
        else:
            first, before, total = bound
            if is_const:
                c0 = int(first)
                g0, g1 = f'(uint({c0}) + {before}) < {total}', f'(uint({c0 + len(run) - 1}) + {before}) < {total}'
            else:
                g0, g1 = f'(uint({first} + 0) + {before}) < {total}', f'(uint({first} + {len(run) - 1}) + {before}) < {total}'
            flag = f'_dmws{ridx}_in'
            fallback = []
            for site in run:
                for rl in site[10]:
                    fallback.append('    ' + rl)
            emitted = [
                f'{indent}bool {flag} = {g0} && {g1};',
                f'{indent}if ({flag})',
                f'{indent}{{',
                f'{indent}    *(device {vec}*)&{src}[{first}] = {vec}({vals});',
                f'{indent}}}',
                f'{indent}else',
                f'{indent}{{',
                *fallback,
                f'{indent}}}',
            ]
        repl[run[-1][0]] = (run[-1][1], emitted)

    out = []
    i = 0
    while i < n_lines:
        if i in repl:
            end, new_lines = repl[i]
            out.extend(new_lines)
            i = end
        else:
            out.append(lines[i])
            i += 1
    return '\n'.join(out)


# Metal can keep reads at uniform addresses in constant registers (PR #2889). The argument ID and the host's binding stay the same.
# Count every mention of each buffer. Direct word reads, packed loads emitted by wide_loads, and read-only internal helper functions
# taking `const device _NN& pname` whose bodies only perform direct/packed `pname._m0[...]` reads can follow a promotion.
_RO_DECL = re.compile(r'^\s*(const device) (' + _IDENT + r')\* (' + _BUF + r') \[\[id\(\d+\)\]\];', re.M)
_STORAGE_NAME = re.compile(r'\b' + _BUF + r'\b')
_WORD_READ = re.compile(r'(?:\*\((?P<cast>const device) packed_uint[234]\*\)(?=&\(\*))?'
                        r'(?P<address>&\s*(?:\(\s*)*)?\(\*spvDescriptorSet0\.(?P<buf>' + _BUF + r')\)\._m0\[')
_DEVICE_REFERENCE = re.compile(r'\bdevice\s+([^;{}()&]*)&')
_HELPER_DEF = re.compile(
    r'(?m)^(?:static(?: inline __attribute__\(\(always_inline\)\)| __attribute__\(\(noinline\)\))?\n)?'
    r'(?:int|uint|float|bool|void|[a-z]+\d+)\s+(' + _IDENT + r')\(([^)\n]*\bconst device\s+' + _IDENT + r'&\s+\w+[^)\n]*)\)\n\{\n'
)
_HELPER_PARAM_RO = re.compile(r'(const device)\s+(' + _IDENT + r')&\s+(\w+)')


def _has_elem_device_ref(msl):
    """True if msl declares a device reference parameter that could bind an array element (_m0[i]) without '&'."""
    for m in _DEVICE_REFERENCE.finditer(msl):
        # Ignore loop watchdog (dm_loop_state&), BufferBlock struct refs (_NN&), and spvUnsafeArray::operator[] (device T& operator []).
        body = m.group(1).strip()
        if body == 'dm_loop_state' or re.fullmatch(r'_\d+', body): continue
        if body == 'T' and re.match(r'\s*operator\s*\[', msl[m.end():m.end() + 16]): continue
        return True
    return False


def _split_call_args(msl, open_paren):
    """Return (args_list, end_index) for a call starting at '(' or (None, -1) if unbalanced."""
    depth, i, start, args = 1, open_paren + 1, open_paren + 1, []
    n = len(msl)
    while i < n and depth:
        ch = msl[i]
        if ch == '(': depth += 1
        elif ch == ')':
            depth -= 1
            if depth == 0:
                args.append(msl[start:i].strip())
                return args, i + 1
        elif ch == ',' and depth == 1:
            args.append(msl[start:i].strip())
            start = i + 1
        i += 1
    return None, -1


def _find_ro_helpers(msl):
    """Find internal helper functions with `const device _NN& pname` parameters whose bodies only do direct/packed `pname._m0[...]` reads."""
    helpers = {}   # fname -> {'body_span': (s, e), 'params': {pidx: (pname, type_span, cast_spans, body_mentions)}}
    for m in _HELPER_DEF.finditer(msl):
        fname = m.group(1)
        if fname.startswith('dmsh_'): continue
        end = msl.find('\n}\n', m.end())
        if end < 0: continue
        body_start, body_end = m.end(), end + 1
        body = msl[body_start:body_end]
        params_str = m.group(2)
        pbase = m.start(2)
        # Split top-level parameters and record spans
        parts, pos = [], 0
        for p in params_str.split(','):
            parts.append((p, pbase + pos))
            pos += len(p) + 1
        safe_params = {}
        for pidx, (ptext, poff) in enumerate(parts):
            pm = _HELPER_PARAM_RO.search(ptext)
            if not pm: continue
            pname = pm.group(3)
            type_span = (poff + pm.start(1), poff + pm.end(1))
            # Verify every mention of pname in body is a direct `pname._m0[` or packed read, never written or address-taken.
            p_mentions = len(re.findall(rf'\b{re.escape(pname)}\b', body))
            p_pat = re.compile(
                r'(?:\*\((?P<cast>const device) packed_uint[234]\*\)(?=&))?'
                r'(?P<address>&\s*(?:\(\s*)*)?\b' + re.escape(pname) + r'\._m0\[(?P<idx>[^\]\n]+)\](?P<assign>\s*(?:[-+*/%|&^]|<<|>>)?=(?!=))?'
            )
            reads = list(p_pat.finditer(body))
            if not reads or len(reads) != p_mentions: continue
            if any(r['assign'] or (r['address'] and not r['cast']) for r in reads): continue
            cast_spans = [(body_start + r.start('cast'), body_start + r.end('cast')) for r in reads if r['cast']]
            safe_params[pidx] = (pname, type_span, cast_spans, p_mentions)
        if safe_params:
            helpers[fname] = {'def_span': (m.start(), body_end), 'params': safe_params}
    return helpers


def constant_reads(msl, read_only, mode='fp'):
    """Promote translator-confirmed read-only slots with no escaping pointer or reference."""
    if mode in ('0', 'off', '') or not read_only or not _RO.search(msl): return msl
    # A helper taking a device element reference can borrow an array element without an address-of operator.
    if _has_elem_device_ref(msl): return msl
    stages = {stage.strip() for stage in mode.split(',')}
    mentions = Counter(_STORAGE_NAME.findall(msl))
    reads = defaultdict(list)
    for access in _WORD_READ.finditer(msl):
        reads[access['buf']].append(access)

    # Track internal read-only helper calls passing `(*spvDescriptorSet0.<buf>)` to a verified `const device _NN&` parameter.
    helpers = _find_ro_helpers(msl)
    helper_calls_by_buf = defaultdict(list)   # buf -> [(fname, pidx)]
    param_callers = defaultdict(set)          # (fname, pidx) -> set of passed arg strings (or None if not a plain (*spvDescriptorSet0.buf))
    helper_self_mentions = Counter()          # mentions of buf name as a helper param name + its body reads
    for fname, hinfo in helpers.items():
        d0, d1 = hinfo['def_span']
        for pidx, (pname, _, _, bcnt) in hinfo['params'].items():
            if re.fullmatch(_BUF, pname):
                helper_self_mentions[pname] += 1 + bcnt
        call_re = re.compile(rf'(?<!\w){re.escape(fname)}\(')
        for cm in call_re.finditer(msl):
            if d0 <= cm.start() < d1: continue   # skip definition header
            args, _ = _split_call_args(msl, cm.end() - 1)
            if args is None:
                for pidx in hinfo['params']: param_callers[(fname, pidx)].add(None)
                continue
            for pidx in hinfo['params']:
                if pidx >= len(args):
                    param_callers[(fname, pidx)].add(None); continue
                arg = args[pidx]
                bm = re.fullmatch(r'\(\*spvDescriptorSet0\.(' + _BUF + r')\)', arg)
                if bm:
                    bname = bm.group(1)
                    param_callers[(fname, pidx)].add(bname)
                    helper_calls_by_buf[bname].append((fname, pidx))
                else:
                    param_callers[(fname, pidx)].add(None)

    # First pass: candidate buffers whose every mention is a direct/packed read or a call to a verified RO helper param.
    decls = {}
    cand = set()
    for decl in _RO_DECL.finditer(msl):
        buf = decl[3]
        decls[buf] = decl
        if int(buf[4:]) not in read_only or (mode != 'all' and buf[:2] not in stages): continue
        accesses = reads[buf]
        hcalls = helper_calls_by_buf[buf]
        if not accesses and not hcalls: continue
        if len(accesses) + len(hcalls) + helper_self_mentions[buf] + 1 != mentions[buf]: continue
        if any(access['address'] and not access['cast'] for access in accesses): continue
        cand.add(buf)

    # Fixed-point filter: a helper param (fname, pidx) can be promoted only if EVERY call site passes a promoted buffer.
    changed = True
    while changed:
        changed = False
        for buf in list(cand):
            for hp in helper_calls_by_buf[buf]:
                callers = param_callers[hp]
                if None in callers or not callers.issubset(cand):
                    cand.remove(buf)
                    changed = True
                    break

    if not cand: return msl
    edits = []
    promoted_params = set()
    for buf in cand:
        edits.append(decls[buf].span(1))
        edits.extend(access.span('cast') for access in reads[buf] if access['cast'])
        for fname, pidx in helper_calls_by_buf[buf]:
            if (fname, pidx) not in promoted_params:
                promoted_params.add((fname, pidx))
                _, type_span, cast_spans, _ = helpers[fname]['params'][pidx]
                edits.append(type_span)
                edits.extend(cast_spans)
    for start, end in sorted(set(edits), reverse=True):
        msl = msl[:start] + 'constant' + msl[end:]
    return msl
