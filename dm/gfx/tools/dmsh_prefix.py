"""Prefix varyings: each pipeline stores only the vertex output components its pixel shader reads.

Maxwell's attributes are four 32-bit words and the translator declares each one a float4, both as a vertex output and as a pixel input. Apple's GPU compiler, linking a
pipeline, drops a vertex output its fragment never reads, but keeps every component of one it reads at all: a fragment reading .xy of a float4 still has the vertex store
z and w (the (0,0,0,1) fill of vs_init included) and the tiler carry them. Metal links a fragment input only to a vertex output of exactly its type (a float2 input from a
float4 output fails: "mismatching vertex shader output type(s)", checked on the M2), so the width cannot change on one side alone, and one width per location agreed
across every vertex and pixel shader that pair would need the whole pair graph.

Instead each output location is written four times: the float4 at user(locnN) as before, and its x, xy and xyz at user(locnN_x), user(locnN_xy), user(locnN_xyz)
(producer). Each pixel shader declares, at each location, the narrowest prefix that covers the components it reads (consumer): the float4 when it reads w, or when a use
is not a plain swizzle of the input. The kept components are the same values with the same interpolation, and the linker drops the variants no fragment of the pipeline
declares, per pipeline, with no pair table. On the M2, Ocarina of Time's hot pairs store 39.4 % fewer output components a vertex (T-189, notes/.specs/t189-varying-prefix.md).

Producers are made through the Metal compile (dmsh_mtlcache.Cache rewrite), so that every vertex function compiled, the side libraries made from a vertex shader too
(pulling, shadow input, geometry reader, domain), gets the variants: a variant left unwritten would read 0, not fail. Mesh functions are left out (Metal counts a mesh's
declared outputs against its 32 KB): pixel shaders a mesh stage feeds keep their float4 inputs (dmsh_build.py mesh_fed), and a geometry mesh (dmsh_mesh.py) keeps only the
variants its vertex shader's pixel shaders declare (restrict).

DMSH_PREFIX=0 (PREFIX, in dmsh_build.CODE_FP) turns it off: producer and consumer return their source as it is, so no variant is written or read (restrict then finds none)."""
import os, re

PREFIX = os.environ.get('DMSH_PREFIX', '1') != '0'

SUFFIX = {1: 'x', 2: 'xy', 3: 'xyz'}
WIDTH = {s: w for w, s in SUFFIX.items()}
_TYPE = {1: 'float', 2: 'float2', 3: 'float3'}
MARK = '/*dm_pfx*/'
# a float4 output or input at user(locnN), with any qualifiers after it (flat, centroid_perspective, ...)
_MEMBER = re.compile(r'^([ \t]*)float4 (\w+) \[\[user\(locn(\d+)\)((?:, \w+)*)\]\];[ \t]*$', re.M)
_STRUCT = re.compile(r'\bstruct (\w+)\s*\n?\{\n(.*?)\n\};', re.S)


def _close(src, i):
    """The index just past the brace matching the one at src[i]."""
    depth = 0
    for k in range(i, len(src)):
        c = src[k]
        if c == '{': depth += 1
        elif c == '}':
            depth -= 1
            if not depth: return k + 1
    raise ValueError('prefix varyings: unbalanced braces')


def _bodies(src, kind, ret):
    """(start, end) of the bodies ({ ... }) of the `kind` functions (vertex) returning `ret`."""
    out = []
    for m in re.finditer(r'\b%s\s+%s\s+\w+\s*\(' % (kind, re.escape(ret)), src):
        depth, k = 0, m.end() - 1
        while True:   # the parameter list, attributes like [[buffer(0)]] included
            if src[k] == '(': depth += 1
            elif src[k] == ')':
                depth -= 1
                if not depth: break
            k += 1
        b = src.index('{', k)
        out.append((b, _close(src, b)))
    return out


def producer(src):
    """Every vertex function's output struct with the x, xy and xyz variants of each float4 user(locnN) output, written from it before each return. Idempotent; a source
    without vertex functions, or with mesh functions (dmsh_mesh.py's geometry mesh holds its vertex shader as a namespace of it), is returned as it is."""
    if not PREFIX or 'vertex ' not in src or '[[mesh]]' in src or 'metal::mesh<' in src: return src
    rets = set(re.findall(r'\bvertex\s+(\w+)\s+\w+\s*\(', src)) - {'void'}
    for ret in sorted(rets):
        st = next((m for m in _STRUCT.finditer(src) if m.group(1) == ret), None)
        if not st or '[[position' not in st.group(2): continue
        members = [m for m in _MEMBER.finditer(st.group(2))]
        if not members: continue
        body = st.group(2)
        names = []
        for m in reversed(members):   # add after each member, from the end so the offsets hold
            ind, nm, n, tail = m.group(1), m.group(2), m.group(3), m.group(4)
            names.insert(0, nm)
            if f'user(locn{n}_x)' in body: continue
            add = ''.join(f'\n{ind}{_TYPE[w]} {nm}_{s} [[user(locn{n}_{s}){tail}]];' for w, s in SUFFIX.items())
            body = body[:m.end()] + add + body[m.end():]
        src = src[:st.start(2)] + body + src[st.end(2):]
        copies = lambda v: ' '.join(f'{v}.{nm}_{s} = {v}.{nm}.{s};' for nm in names for s in SUFFIX.values())
        for b, e in reversed(_bodies(src, 'vertex', ret)):
            text = src[b:e]
            def ret_sub(m):
                expr = m.group(1).strip()
                if re.fullmatch(r'\w+', expr): return f'{{ {copies(expr)} {MARK}return {expr}; }}'
                return f'{{ {ret} dm_pfx = {expr}; {copies("dm_pfx")} {MARK}return dm_pfx; }}'
            text = re.sub(r'(?<!%s)\breturn\s+([^;]+?)\s*;' % re.escape(MARK), ret_sub, text)
            src = src[:b] + text + src[e:]
    return src


def reads(src, name):
    """The width (0..4) of the prefix covering a pixel input's reads: the highest component a swizzle of it names, plus one; 4 for any other use (whole, indexed, passed on)."""
    w = 0
    for m in re.finditer(r'\.%s\b(\.[xyzwrgba]+\b)?' % re.escape(name), src):
        sw = m.group(1)
        if not sw: return 4
        w = max([w] + ['xyzw'.index('xyzw'['rgba'.index(c)] if c in 'rgba' else c) + 1 for c in sw[1:]])
    return w


def consumer(src):
    """A pixel shader's float4 user(locnN) inputs (main0_in) declared as the prefix covering its reads: floatW at user(locnN_<x|xy|xyz>). Inputs read at w, or used other than
    through a swizzle, stay float4; so do inputs it never reads (the linker drops their outputs already). → (source, {location: width} of the narrowed inputs)"""
    st = re.search(r'\bstruct main0_in\s*\n?\{\n(.*?)\n\};', src, re.S) if PREFIX else None
    if not st: return src, {}
    body, done = st.group(1), {}
    head, rest = src[:st.start()], src[st.end():]
    for m in reversed(list(_MEMBER.finditer(body))):
        ind, nm, n, tail = m.group(1), m.group(2), m.group(3), m.group(4)
        w = reads(head + rest, nm)
        if not 0 < w < 4: continue
        body = body[:m.start()] + f'{ind}{_TYPE[w]} {nm} [[user(locn{n}_{SUFFIX[w]}){tail}]];' + body[m.end():]
        done[int(n)] = w
        if w == 1:   # a scalar has no swizzle in Metal: in.m.x is in.m, and a repeated x (in.m.xx) the vector made of it
            def scalar(u, nm=nm):
                k = len(u.group(2))
                return f'{u.group(1)}.{nm}' if k == 1 else f'float{k}({u.group(1)}.{nm})'
            head, rest = (re.sub(r'(\w+)\.%s\.([xr]+)\b' % re.escape(nm), scalar, t) for t in (head, rest))
    return head + src[st.start():st.start(1)] + body + src[st.end(1):st.end()] + rest, dict(sorted(done.items()))


def declared(src):
    """{(location, suffix or '')} of the user(locnN...) inputs a pixel shader's source declares."""
    return {(int(n), s or '') for n, s in re.findall(r'\[\[user\(locn(\d+)(?:_(x|xy|xyz))?\)', src)}


def restrict(src, keep):
    """A producer's source (with producer's variants) without the variants not in keep {(location, suffix)}: their members and the copies that write them. For a function whose
    outputs Metal counts by declaration (a mesh), so that it declares only what its pixel shaders read."""
    locs = {}
    def member(m):
        nm, n, s = m.group(1), int(m.group(2)), m.group(3)
        locs[nm] = n
        return m.group(0) if (n, s) in keep else ''
    src = re.sub(r'\n[ \t]*float[23]? (\w+?)_(?:x|xy|xyz) \[\[user\(locn(\d+)_(x|xy|xyz)\)(?:, \w+)*\]\];', member, src)
    def copy(m):
        return m.group(0) if (locs.get(m.group(2)), m.group(3)) in keep else ''
    return re.sub(r' ?(\w+)\.(\w+?)_(x|xy|xyz) = \1\.\2\.\3;', copy, src)
