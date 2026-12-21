# Pulling vertex inputs (<key>_bp): the vertex shader with no [[stage_in]], reading its inputs itself from the game's vertex streams through a per-draw layout block
# (dmsh_pull.metal, at [[buffer(16)]]). A pipeline made with it has no vertex descriptor, so it serves every vertex layout the game binds with that pair of shaders: the host draws
# with it while the pipeline for the draw's own layout is being built (nvn_mtl.m, hybrid pipelines), and so never waits for the Metal compiler on a draw. dm_fetch decodes the
# NVN attribute format at run time into the 32-bit register words Maxwell's fetch gives the shader, bit-identical to Metal's vertex-descriptor fetch (t_pull.m), and the input
# takes them with as_type, so the body runs unchanged. Entry points main0 / main0_z (the depth modes); the others (transform feedback, geometry capture, layer) are left out, and
# their pipelines keep the vertex descriptor. Built offline into a library of its own beside <key>_b, with the same argument buffer and the same compile flags (-fpreserve-invariance:
# the position is [[invariant]] there, so both pipelines of a draw compute it alike). Usage: variant(msl) → (new MSL, {'entry', 'entry_z', 'slot', 'inputs'[, 'entry_wl', 'entry_z_wl', 'entry_cr', 'entry_z_cr']}) or (None, reason)
import os, re

SLOT = 16   # the layout block's buffer index: the vertex buffers' first slot (nvn_mtl.m VB_SLOT), which a pipeline with no vertex descriptor does not use
WL_LINE = 15   # the wide-line entry's line block (nvn_wline.inc), beside the vertex stage's 1-13 and 16-30
# Wide lines (<entry>_wl): Metal draws 1-pixel lines only. A line wider than that is drawn as a quad per segment, two triangles (a-, b-, b+), (a-, b+, a+), in one draw of 6 vertices
# a segment in the game's own render pass (nvn_wline.inc). Vertex v finds its segment and corner from v, and the segment's two endpoints from the line block: their places in the
# draw (lines 2s and 2s+1, a strip s and s+1, a loop s and s+1 or 0), and their vertex IDs (the first vertex plus the place, or the index read from the index buffer plus the base
# vertex; a restart index drops the segment). It runs the shader's body (dm_wlb_<entry>, the entry's body as a function) for its own endpoint, whose outputs it keeps, and for the
# other one, whose position gives the segment's direction, and moves its position by half the width along the segment's minor axis in window space: OpenGL's non-antialiased wide
# line, a parallelogram whose ends lie on the major axis, so consecutive segments meet; Maxwell draws lines this way. With multisampling on (rect: the host's flag, set when the
# pass has more than one sample and the multisample state enables it), OpenGL's rule is a rectangle instead: w pixels wide across the segment, as long as it. The offset is scaled
# by the corner's w, so it stays the same number of pixels
# wherever the clipper cuts the quad, as long as every corner is in front of the eye: inside a triangle with a corner behind it (w < 0) the corners' offsets do not
# combine convexly, and the quad spills past the line (t_wline.m). So the segment is clipped first, as the clipper would clip a 1-pixel line (dm_wl_cut): to w >= 1e-6 of its larger
# |w| (positive whatever the rounding, and far closer to the eye than any near plane), and to z >= 0 when depth clipping is on; an endpoint outside moves along the segment, its
# outputs interpolated in clip space with it (dm_wl_mix, as the clipper interpolates them), and a segment wholly outside draws nothing. The body runs twice a corner, 12 times
# a segment: a vertex shader's stores or atomics would run that often (a 1-pixel line runs it once a vertex); no line-drawing shader seen has any
WL_MSL = '''struct dm_wline { device const uchar* ib; float2 vp; float width; uint prim; uint count; int base; uint isz; uint restart; uint ri; uint zclip; uint rect; };   // nvn_wline.inc wl_block
static inline uint dm_wl_vid(constant dm_wline& L, uint i, thread bool& cut)
{
    if (L.isz == 0u) return uint(L.base) + i;
    uint v = L.isz == 1u ? uint(L.ib[i]) : L.isz == 2u ? uint(((device const ushort*)L.ib)[i]) : ((device const uint*)L.ib)[i];
    cut = cut || (L.restart != 0u && v == L.ri);
    return v + uint(L.base);
}
static inline uint3 dm_wl_ends(constant dm_wline& L, uint c, thread bool& cut)   // corner c: (its endpoint's vertex ID, the other endpoint's, its side | 2 at the second endpoint)
{
    uint s = c / 6u, k = c - 6u * s;
    uint i0 = L.prim == 1u ? 2u * s : s, i1 = L.prim == 2u && s + 1u == L.count ? 0u : i0 + 1u;
    uint a = dm_wl_vid(L, i0, cut), b = dm_wl_vid(L, i1, cut);
    bool at_b = k == 1u || k == 2u || k == 4u;
    return uint3(at_b ? b : a, at_b ? a : b, (k == 2u || k == 4u || k == 5u ? 1u : 0u) | (at_b ? 2u : 0u));
}
static inline float2 dm_wl_cut(float4 p, float4 q, constant dm_wline& L)   // how far each endpoint moves towards the other to enter w >= e (and z >= 0); 2: none of it is in
{
    float e = 1e-6f * max(abs(p.w), abs(q.w));
    float2 t = float2(0.0f);
    for (uint k = 0u; k < (L.zclip != 0u ? 2u : 1u); k++)
    {
        float dp = k != 0u ? p.z : p.w - e, dq = k != 0u ? q.z : q.w - e;
        if (dp < 0.0f && dq < 0.0f) return float2(2.0f);
        if (dp < 0.0f) t.x = max(t.x, dp / (dp - dq));
        if (dq < 0.0f) t.y = max(t.y, dq / (dq - dp));
    }
    return t.x + t.y >= 1.0f ? float2(2.0f) : t;
}
static inline float4 dm_wl_offset(float4 p, float4 q, constant dm_wline& L, uint side)
{
    float2 d = (q.xy / q.w - p.xy / p.w) * L.vp * ((side & 2u) != 0u ? -1.0f : 1.0f);   // from the first endpoint to the second at both ends
    float s = (side & 1u) != 0u ? 0.5f : -0.5f;
    float2 o = abs(d.x) >= abs(d.y) ? float2(0.0f, s * L.width) : float2(s * L.width, 0.0f);
    if (L.rect != 0u) o = all(d == 0.0f) ? float2(0.0f) : normalize(float2(-d.y, d.x)) * (s * L.width);   // multisampled: across the segment (a point draws nothing)
    p.xy += o / L.vp * p.w;
    return p;
}
struct dm_cr_draw { device const uchar* ib; float2 vp; float dilate; uint prim; uint count; int base; uint isz; uint restart; uint ri; uint pad0; };   // nvn_cons_rast.inc cr_block
static inline uint dm_cr_vid(constant dm_cr_draw& L, uint i, thread bool& cut)
{
    if (L.isz == 0u) return uint(L.base) + i;
    uint v = L.isz == 1u ? uint(L.ib[i]) : L.isz == 2u ? uint(((device const ushort*)L.ib)[i]) : ((device const uint*)L.ib)[i];
    cut = cut || (L.restart != 0u && v == L.ri);
    return v + uint(L.base);
}
static inline uint3 dm_cr_tri(constant dm_cr_draw& L, uint t, thread bool& cut)   // triangle t: (v0, v1, v2) with strip/quad winding preserved
{
    uint i0, i1, i2;
    if (L.prim == 4u) { i0 = 3u * t; i1 = i0 + 1u; i2 = i0 + 2u; }
    else if (L.prim == 5u) { bool odd = (t & 1u) != 0u; i0 = t; i1 = odd ? t + 2u : t + 1u; i2 = odd ? t + 1u : t + 2u; }
    else if (L.prim == 6u) { i0 = 0u; i1 = t + 1u; i2 = t + 2u; }
    else if (L.prim == 7u) { uint q = t >> 1u; bool s = (t & 1u) != 0u; i0 = 4u * q; i1 = i0 + (s ? 2u : 1u); i2 = i0 + (s ? 3u : 2u); }
    else { uint q = t >> 1u; bool s = (t & 1u) != 0u; i0 = 2u * q; i1 = i0 + (s ? 3u : 1u); i2 = i0 + (s ? 2u : 3u); }
    return uint3(dm_cr_vid(L, i0, cut), dm_cr_vid(L, i1, cut), dm_cr_vid(L, i2, cut));
}
static inline float2 dm_cr_corner(float2 q, float2 np, float hp, float2 nc, float hc, float r)
{
    float det = np.x * nc.y - np.y * nc.x;
    float2 d;
    if (abs(det) > 1e-5f) d = float2(hp * nc.y - hc * np.y, -hp * nc.x + hc * np.x) / det;
    else { float2 b = np + nc; float bl = length(b); d = (bl > 1e-5f ? b / bl : nc) * (r * 1.41421356f); }
    float lim = r * 8.0f, dl = length(d);
    if (dl > lim) d *= lim / dl;
    return q + d;
}
'''
WL_ATTRS = ('buffer', 'texture', 'sampler', 'vertex_id', 'instance_id', 'base_instance', 'base_vertex')   # the parameters a wide-line entry can pass on to the body

def _params(rest):
    """An entry's parameter list split at its top-level commas (a template argument list has commas of its own)"""
    out, depth, cur = [], 0, ''
    for ch in rest:
        if ch in '<(': depth += 1
        elif ch in '>)': depth -= 1
        if ch == ',' and depth == 0: out.append(cur.strip()); cur = ''
        else: cur += ch
    if cur.strip(): out.append(cur.strip())
    return out

def _wl_mix(msl):
    """dm_wl_mix: interpolate floating-point members of main0_out (flat and integer ones keep the first vertex's), or None"""
    m = re.search(r'\nstruct main0_out\n\{\n(.*?)\n\};', msl, re.S)
    if not m: return None
    body = ''
    for ln in m.group(1).split('\n'):
        mm = re.fullmatch(r'    (\w+) (\w+)(?: \[\[([^\]]*)\]\])?(?: \[(\d+)\])?;', ln)
        if not mm: return None
        t, n, attrs, count = mm.groups()
        if not t.startswith(('float', 'half')) or 'flat' in (attrs or ''): continue
        body += (f'    for (int i = 0; i < {count}; i++) r.{n}[i] = mix(a.{n}[i], b.{n}[i], t);\n' if count else f'    r.{n} = mix(a.{n}, b.{n}, t);\n')
    return '\nstatic inline main0_out dm_wl_mix(main0_out a, main0_out b, float t)\n{\n    main0_out r = a;\n' + body + '    return r;\n}\n'

def _wide_line(entry, params, fbody, pos, inn, bn):
    """The wide-line and conservative-raster entries of entry and their shared body function, or None when a parameter is not one they can pass on"""
    decl, args = [], []
    for p in params:
        m = re.fullmatch(r'(.*?)(\w+) \[\[(\w+)(?:\(\d+\))?\]\]', p)
        if not m or m.group(3) not in WL_ATTRS: return None
        decl.append(m.group(1) + m.group(2))
        args.append({'vertex_id': '{v}', 'base_vertex': 'uint(dm_wl.base)'}.get(m.group(3), m.group(2)))
    base_params = [p for p in params if not p.endswith(('[[vertex_id]]', '[[base_vertex]]'))]
    wparams = base_params + ['uint dm_wcorner [[vertex_id]]', f'constant dm_wline& dm_wl [[buffer({WL_LINE})]]']
    cparams = base_params + ['uint dm_ccorner [[vertex_id]]', f'constant dm_cr_draw& dm_cr [[buffer({WL_LINE})]]']
    cargs = [a.replace('dm_wl.base', 'dm_cr.base') for a in args]
    call = lambda v: f'dm_wlb_{entry}(dm_wl_in(dm_lay, {v}, {inn}, {bn}), ' + ', '.join(a.replace('{v}', v) for a in args) + ')'
    ccall = lambda v: f'dm_wlb_{entry}(dm_wl_in(dm_lay, {v}, {inn}, {bn}), ' + ', '.join(a.replace('{v}', v) for a in cargs) + ')'
    return (f'\nstatic inline main0_out dm_wlb_{entry}(main0_in in, ' + ', '.join(decl) + ')\n{\n' + fbody +
            f'\nvertex main0_out {entry}_wl(' + ', '.join(wparams) + ')\n{\n'
            '    bool dm_cut = false; uint3 dm_e = dm_wl_ends(dm_wl, dm_wcorner, dm_cut);\n'
            '    if (dm_cut) return main0_out{};   // a segment with a restart index: nothing drawn\n'
            f'    main0_out out = {call("dm_e.x")}, dm_o = {call("dm_e.y")};\n'
            f'    float4 dm_p = out.{pos}, dm_q = dm_o.{pos};\n'
            '    float2 dm_t = dm_wl_cut(dm_p, dm_q, dm_wl);\n'
            '    if (dm_t.x > 1.0f) return main0_out{};   // the segment is wholly behind the eye (or the near plane)\n'
            '    if (dm_t.x > 0.0f) out = dm_wl_mix(out, dm_o, dm_t.x);\n'
            f'    out.{pos} = dm_wl_offset(out.{pos}, mix(dm_q, dm_p, dm_t.y), dm_wl, dm_e.z);\n'
            '    return out;\n}\n'
            f'\nvertex main0_out {entry}_cr(' + ', '.join(cparams) + ')\n{\n'
            '    uint dm_t = dm_ccorner / 3u, dm_k = dm_ccorner - 3u * dm_t;\n'
            '    bool dm_cut = false; uint3 dm_v = dm_cr_tri(dm_cr, dm_t, dm_cut);\n'
            '    if (dm_cut) return main0_out{};\n'
            f'    main0_out dm_o0 = {ccall("dm_v.x")}, dm_o1 = {ccall("dm_v.y")}, dm_o2 = {ccall("dm_v.z")};\n'
            f'    float4 dm_p0 = dm_o0.{pos}, dm_p1 = dm_o1.{pos}, dm_p2 = dm_o2.{pos};\n'
            '    if (min(dm_p0.w, min(dm_p1.w, dm_p2.w)) <= 1e-6f) return dm_k == 0u ? dm_o0 : dm_k == 1u ? dm_o1 : dm_o2;\n'
            '    float2 dm_q0 = (dm_p0.xy / dm_p0.w) * dm_cr.vp, dm_q1 = (dm_p1.xy / dm_p1.w) * dm_cr.vp, dm_q2 = (dm_p2.xy / dm_p2.w) * dm_cr.vp;\n'
            '    float2 dm_e0 = dm_q1 - dm_q0, dm_e1 = dm_q2 - dm_q1, dm_e2 = dm_q0 - dm_q2;\n'
            '    float dm_l0 = length(dm_e0), dm_l1 = length(dm_e1), dm_l2 = length(dm_e2);\n'
            '    float dm_a2 = dm_e0.x * (dm_q2.y - dm_q0.y) - dm_e0.y * (dm_q2.x - dm_q0.x);\n'
            '    if (abs(dm_a2) <= 1e-6f || min(dm_l0, min(dm_l1, dm_l2)) <= 1e-6f) return main0_out{};\n'
            '    float dm_s = dm_a2 > 0.0f ? 1.0f : -1.0f, dm_r = 0.5f + dm_cr.dilate;\n'
            '    float2 dm_n0 = dm_s * float2(dm_e0.y, -dm_e0.x) / dm_l0, dm_n1 = dm_s * float2(dm_e1.y, -dm_e1.x) / dm_l1, dm_n2 = dm_s * float2(dm_e2.y, -dm_e2.x) / dm_l2;\n'
            '    float dm_h0 = dm_r * (abs(dm_n0.x) + abs(dm_n0.y)), dm_h1 = dm_r * (abs(dm_n1.x) + abs(dm_n1.y)), dm_h2 = dm_r * (abs(dm_n2.x) + abs(dm_n2.y));\n'
            '    float2 dm_ck = dm_k == 0u ? dm_cr_corner(dm_q0, dm_n2, dm_h2, dm_n0, dm_h0, dm_r)\n'
            '                 : dm_k == 1u ? dm_cr_corner(dm_q1, dm_n0, dm_h0, dm_n1, dm_h1, dm_r)\n'
            '                 :              dm_cr_corner(dm_q2, dm_n1, dm_h1, dm_n2, dm_h2, dm_r);\n'
            '    float dm_ia = 1.0f / dm_a2;\n'
            '    float dm_b0 = ((dm_q1.x - dm_ck.x) * (dm_q2.y - dm_ck.y) - (dm_q1.y - dm_ck.y) * (dm_q2.x - dm_ck.x)) * dm_ia;\n'
            '    float dm_b1 = ((dm_q2.x - dm_ck.x) * (dm_q0.y - dm_ck.y) - (dm_q2.y - dm_ck.y) * (dm_q0.x - dm_ck.x)) * dm_ia;\n'
            '    float dm_z0 = dm_p0.z / dm_p0.w, dm_z1 = dm_p1.z / dm_p1.w, dm_z2 = dm_p2.z / dm_p2.w;\n'
            '    float dm_zc = clamp(dm_b0 * dm_z0 + dm_b1 * dm_z1 + (1.0f - dm_b0 - dm_b1) * dm_z2, min(0.0f, min(dm_z0, min(dm_z1, dm_z2))), max(1.0f, max(dm_z0, max(dm_z1, dm_z2))));\n'
            '    main0_out out = dm_k == 0u ? dm_o0 : dm_k == 1u ? dm_o1 : dm_o2;\n'
            '    float dm_wk = dm_k == 0u ? dm_p0.w : dm_k == 1u ? dm_p1.w : dm_p2.w;\n'
            f'    out.{pos} = float4((dm_ck / dm_cr.vp) * dm_wk, dm_zc * dm_wk, dm_wk);\n'
            '    return out;\n}\n')

FETCH = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'dmsh_pull.metal')).read()

def _drop_entries(msl, keep):
    """msl without its top-level vertex functions other than those named in keep (a function runs from a line 'vertex ...' to the next line '}')"""
    out, lines, i = [], msl.split('\n'), 0
    while i < len(lines):
        m = re.match(r'vertex \S+ (\w+)\(', lines[i])
        if m and m.group(1) not in keep:
            j = i
            while j < len(lines) and lines[j] != '}': j += 1
            i = j + 1; continue
        out.append(lines[i]); i += 1
    return '\n'.join(out)

def variant(msl) -> 'tuple[str, dict] | tuple[None, str]':
    m = re.search(r'\nstruct main0_in\n\{\n(.*?)\n\};', msl, re.S)
    if not m: return None, 'no stage input'   # reads no vertex attribute: its pipelines have no vertex descriptor to vary
    if f'[[buffer({SLOT})]]' in msl: return None, f'buffer {SLOT} is taken'
    members = []
    for ln in m.group(1).split('\n'):
        mm = re.fullmatch(r'    (float4|uint4|int4) (m_\d+(?:_\d+)*) \[\[attribute\((\d+)\)\]\];', ln)   # m_28_0: an input array split per element
        if not mm: return None, 'an input declaration not understood: ' + ln.strip()[:60]
        members.append((mm.group(1), mm.group(2), int(mm.group(3))))
    if any(l >= 32 for _, _, l in members): return None, 'an input at attribute 32 or above'   # NVN2 has 32 attributes; the layout block holds them all
    head = msl[:m.start()] + '\nstruct main0_in\n{\n' + '\n'.join(f'    {t} {n};' for t, n, _ in members) + '\n};'
    body = _drop_entries(msl[m.end():], ('main0', 'main0_z'))
    entries = {}; wl = []; wle = set()
    posm = re.search(r'struct main0_out\n\{[^}]*?float4 (\w+) \[\[position', msl)
    pos = posm.group(1) if posm else None
    for entry in ('main0', 'main0_z'):
        hdr = re.search(r'\nvertex main0_out %s\(main0_in in \[\[stage_in\]\]((?:, [^\n]*)?)\)\n\{\n' % entry, body)
        if not hdr:
            if entry == 'main0': return None, 'main0 signature not recognized'
            continue
        rest = hdr.group(1)
        vid = re.search(r'uint (\w+) \[\[vertex_id\]\]', rest); iid = re.search(r'uint (\w+) \[\[instance_id\]\]', rest); bi = re.search(r'uint (\w+) \[\[base_instance\]\]', rest)
        params = _params(rest[2:]) if rest else []
        params.append(f'constant dm_vlayout& dm_lay [[buffer({SLOT})]]')
        if not vid: params.append('uint dm_vid [[vertex_id]]')
        if not iid: params.append('uint dm_iid [[instance_id]]')
        if not bi: params.append('uint dm_bi [[base_instance]]')
        vn, inn, bn = vid.group(1) if vid else 'dm_vid', iid.group(1) if iid else 'dm_iid', bi.group(1) if bi else 'dm_bi'
        pro = '    main0_in in;\n' + ''.join(f'    in.{n} = as_type<{t}>(dm_fetch(dm_lay, {l}u, {vn}, {inn}, {bn}));\n' for t, n, l in members)
        fn_end = body.find('\n}\n', hdr.end())
        if fn_end < 0: return None, 'end of ' + entry + ' not found'
        fbody = body[hdr.end():fn_end + 3]   # through the closing brace
        body = body[:hdr.start()] + f'\nvertex main0_out {entry}(' + ', '.join(params) + ')\n{\n' + pro + body[hdr.end():]
        entries[entry] = 1
        w = _wide_line(entry, params, fbody, pos, inn, bn) if pos else None
        if w: wl.append(w); wle.add(entry)
    ui = head.find('using namespace metal;')
    if ui < 0: return None, 'no "using namespace metal;"'
    ui += len('using namespace metal;')
    mix = _wl_mix(msl) if wl else None
    if not mix: wl, wle = [], set()   # an output it cannot interpolate: no wide-line entries
    head = head[:ui] + '\n\n' + FETCH + (WL_MSL if wl else '') + head[ui:]
    if wl and mix:   # an endpoint's inputs, as the pulling entry's prologue reads them
        wl.insert(0, '\nstatic inline main0_in dm_wl_in(constant dm_vlayout& dm_lay, uint dm_v, uint dm_i, uint dm_b)\n{\n    main0_in in;\n'
                  + ''.join(f'    in.{n} = as_type<{t}>(dm_fetch(dm_lay, {l}u, dm_v, dm_i, dm_b));\n' for t, n, l in members) + '    return in;\n}\n' + mix)
    return head + body + ''.join(wl), {'entry': 'main0', 'entry_z': 'main0_z' if 'main0_z' in entries else None, 'slot': SLOT, 'inputs': [l for _, _, l in members],
                                       **({'entry_wl': 'main0_wl', 'entry_z_wl': 'main0_z_wl' if 'main0_z' in wle else None,
                                           'entry_cr': 'main0_cr', 'entry_z_cr': 'main0_z_cr' if 'main0_z' in wle else None} if 'main0' in wle else {})}
