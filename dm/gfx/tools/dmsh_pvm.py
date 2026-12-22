"""Pre-Apple10 LDTRAM fallback: a vertex shader as a Metal mesh shader (<key>_bm) passing per-vertex attributes in per-primitive outputs.

Apple's Metal Feature Set Tables gate MSL 4.0's vertex_value<T> ("Access to pre-raster per-vertex values") on MTLGPUFamilyApple10 (M5 / A19+):
Apple7-9 GPUs (M1-M4, A14-A18) compile vertex_value<T> silently without error but return garbage at runtime (GitHub issues #3102, #4199).

On Apple7-9, the host pairs each LDTRAM pixel shader's pre-per_vertex MSL 3.2 library (<key>_bpv, whose inputs remain the translator's
`float4 dm_pv<L>_<v> [[user(locn<64 + 3L + v>), flat]]`) with this mesh wrapper (<key>_bm): a single-pass Metal 3 mesh shader (`dm_pvm` / `dm_pvm_z`)
that runs the vertex shader's pulling body once per triangle corner (3 * P threads for P triangles per mesh threadgroup), stages the requested
attribute locations `pv_locs` through threadgroup uint4 memory (preserving subnormals and NaNs bit-for-bit), and writes all three vertices'
values into per-primitive `dm_pv_prim` outputs at `user(locn<64 + 3L + 0/1/2>)`.

No capture pass, no scratch buffer, no render-pass break, works for direct and GPU-indirect draws, instancing, triangle lists / strips / fans / quads,
and compiles as MSL 3.2 on both macOS and iOS.
"""
import re
import dmsh_abi as abi, dmsh_pull, dmsh_rewrite

PRIMS = 32
MESH_BYTES = 32768     # Metal's limit on a mesh threadgroup's output (vertices + primitives)
MESH_SCALARS = 124     # Metal's limit on unique scalars across vertex + primitive outputs
TG_BUDGET = 16384      # keep threadgroup staging <= 16 KB for occupancy
DRAW_SLOT = abi.PVM_DRAW_SLOT

_SCALAR = {'float': 4, 'int': 4, 'uint': 4, 'half': 2, 'short': 2, 'ushort': 2}
_BUILTIN_V = {'vertex_id': 'dm_vid', 'instance_id': 'dm_iid', 'base_instance': 'dm_bi', 'base_vertex': 'dm_bv'}

# A member line of struct main0_out: type, name, optional array bound (either before or after attributes: SPIRV-Cross puts [[clip_distance]] before [N]).
_OUT_MEM = re.compile(r'^\s*(\w+?)([234]?)\s+(\w+)(?:\s*\[(\d+)\])?\s*((?:\[\[[^\]]+\]\]\s*)+)(?:\[(\d+)\]\s*)?;\s*$')


def _params(s):
    out, depth, cur = [], 0, ''
    for ch in s:
        depth += ch in '<(['
        depth -= ch in '>)]'
        if ch == ',' and not depth:
            out.append(cur.strip()); cur = ''
        else:
            cur += ch
    return out + ([cur.strip()] if cur.strip() else [])


def _entry(src, name):
    m = re.search(r'\nvertex main0_out %s\(([^\n]*)\)\n\{\n' % name, src)
    return m


def _parse_main0_out(msl):
    """Parse struct main0_out into (match, list of member dicts)."""
    st = re.search(r'\nstruct main0_out\n\{\n(.*?)\n\};', msl, re.S)
    if not st:
        raise ValueError('pvm: no main0_out')
    members = []
    for raw in st[1].split('\n'):
        if not raw.strip():
            continue
        m = _OUT_MEM.match(raw)
        if not m or m[1] not in _SCALAR:
            raise ValueError('pvm: output member not understood: ' + raw.strip())
        base, width_s, name, arr1, attrs, arr2 = m.groups()
        width = int(width_s or 1)
        arr = int(arr1 or arr2) if (arr1 or arr2) else 0
        count = arr if arr else 1
        loc_m = re.search(r'\[\[user\(locn(\d+)\)', attrs)
        loc = int(loc_m[1]) if loc_m else None
        is_psize = '[[point_size]]' in attrs
        is_layer = '[[render_target_array_index]]' in attrs
        is_vp = '[[viewport_array_index]]' in attrs
        members.append({
            'raw': raw,
            'base': base,
            'width': width,
            'type': base + width_s,
            'name': name,
            'arr': arr,
            'count': count,
            'scalars': width * count,
            'bytes': _SCALAR[base] * width * count,
            'attrs': attrs.strip(),
            'loc': loc,
            'is_psize': is_psize,
            'is_layer': is_layer,
            'is_vp': is_vp,
        })
    return st, members


def _pack_u4(expr, base, width):
    """Bit-preservingly pack a vertex output value into uint4 (unused lanes: 0, 0, 1.0f)."""
    if base in ('float', 'int', 'uint'):
        if width == 4:
            return f'as_type<uint4>({expr})'
        if width == 3:
            return f'uint4(as_type<uint3>({expr}), 0x3f800000u)'
        if width == 2:
            return f'uint4(as_type<uint2>({expr}), 0u, 0x3f800000u)'
        return f'uint4(as_type<uint>({expr}), 0u, 0u, 0x3f800000u)'
    # half / short / ushort: promote to float/uint lanes
    if base == 'half':
        if width == 4:
            return f'as_type<uint4>(float4({expr}))'
        if width == 3:
            return f'uint4(as_type<uint3>(float3({expr})), 0x3f800000u)'
        if width == 2:
            return f'uint4(as_type<uint2>(float2({expr})), 0u, 0x3f800000u)'
        return f'uint4(as_type<uint>(float({expr})), 0u, 0u, 0x3f800000u)'
    if width == 4:
        return f'uint4({expr})'
    if width == 3:
        return f'uint4(uint3({expr}), 0x3f800000u)'
    if width == 2:
        return f'uint4(uint2({expr}), 0u, 0x3f800000u)'
    return f'uint4(uint({expr}), 0u, 0u, 0x3f800000u)'


def _prims_for(vbytes, pbytes, nlocs, p_extra=0):
    """Largest P in (32, 16, 8, 4, 2, 1) fitting Metal's mesh output and threadgroup staging budgets."""
    tg_per_v = 16 * nlocs + 10 + 4 * p_extra   # dm_s{l} + dm_cut/dm_vids/dm_uvid/dm_map + optional layer/vp
    for p in (32, 16, 8, 4, 2, 1):
        if 3 * p * vbytes + p * pbytes <= MESH_BYTES and 3 * p * tg_per_v + 4 <= TG_BUDGET:
            return p
    raise ValueError(f'pvm: one triangle ({vbytes}B vert, {pbytes}B prim) exceeds Metal mesh limits')


def select_locs(msl, game_locs, pair_locs=None):
    """Pick the widest sorted list of LDTRAM attribute locations for this vertex shader that fits Metal's 124-scalar limit.
    Tries game_locs first (universal across every LDTRAM pixel shader in the game), then pair_locs (if provided),
    then written locations in game_locs."""
    game_locs = sorted(set(game_locs))
    if not game_locs:
        return []
    _, members = _parse_main0_out(msl)
    v_scalars = sum(m['scalars'] for m in members if not m['is_psize'] and not m['is_layer'] and not m['is_vp'])
    p_extra = sum(1 for m in members if m['is_layer'] or m['is_vp'])
    budget = (MESH_SCALARS - v_scalars - p_extra) // 12
    if budget <= 0:
        return []
    if len(game_locs) <= budget:
        return game_locs
    if pair_locs:
        pl = sorted(set(pair_locs))
        if len(pl) <= budget:
            return pl
    written = sorted({m['loc'] for m in members if m['loc'] is not None and not m['arr']} & set(game_locs))
    if written and len(written) <= budget:
        return written
    return written[:budget] if written else game_locs[:budget]


def variant(vs_src, pv_locs) -> 'tuple[str, dict] | tuple[None, str]':
    """Wrap a vertex shader's MSL into a single-pass Metal 3 mesh shader carrying per-vertex attributes for `pv_locs`.
    Returns (msl, {'entry': 'dm_pvm', 'entry_z': 'dm_pvm_z' | None, 'prims': P, 'locs': locs, 'pull': bool})
    or (None, reason)."""
    locs = sorted(set(pv_locs))
    if not locs:
        return None, 'no per-vertex locations'
    if any(l < 0 or l >= 32 for l in locs):
        return None, 'per-vertex location out of 0..31 range'

    pulled, pinfo = dmsh_pull.variant(vs_src)
    if pulled is not None and isinstance(pinfo, dict):
        src = pulled
        has_pull = True
        want_entries = [pinfo['entry']] + ([pinfo['entry_z']] if pinfo.get('entry_z') else [])
    elif pinfo == 'no stage input':
        src = dmsh_pull._drop_entries(vs_src, ('main0', 'main0_z'))
        has_pull = False
        want_entries = [e for e in ('main0', 'main0_z') if _entry(src, e)]
        if not want_entries:
            return None, 'no main0 entry'
    else:
        return None, f'no pulling entry: {pinfo}'

    if f'[[buffer({DRAW_SLOT})]]' in src:
        return None, f'buffer {DRAW_SLOT} is taken'

    try:
        st, members = _parse_main0_out(src)
    except ValueError as e:
        return None, str(e)

    v_members = [m for m in members if not m['is_psize'] and not m['is_layer'] and not m['is_vp']]
    layer_m = next((m for m in members if m['is_layer']), None)
    vp_m = next((m for m in members if m['is_vp']), None)
    v_scalars = sum(m['scalars'] for m in v_members)
    p_extra = (1 if layer_m else 0) + (1 if vp_m else 0)
    if v_scalars + 12 * len(locs) + p_extra > MESH_SCALARS:
        return None, f'mesh scalar count {v_scalars + 12 * len(locs) + p_extra} exceeds Metal limit {MESH_SCALARS}'

    v_bytes = sum(m['bytes'] for m in v_members)
    p_bytes = 4 + 4 * p_extra + 48 * len(locs)
    try:
        P = _prims_for(v_bytes, p_bytes, len(locs), p_extra)
    except ValueError as e:
        return None, str(e)

    # Convert vertex entry points (main0 / main0_z) into static inline helper functions returning main0_out.
    # Strip any wide-line helper/entry code if dmsh_pull emitted it (not needed in the mesh library).
    wl_cut = src.find('\nstatic inline main0_in dm_wl_in(')
    if wl_cut >= 0:
        src = src[:wl_cut] + '\n'
    # Strip attributes from main0_out so main0_out is a plain C++ struct returned by dm_vs_<entry>;
    # dm_pv_vout carries the Metal mesh vertex attributes.
    plain_fields = []
    for m in members:
        arr_s = f'[{m["arr"]}]' if m['arr'] else ''
        plain_fields.append(f'    {m["type"]} {m["name"]}{arr_s};')
    vout_fields = []
    for m in v_members:
        if m['arr']:
            vout_fields.append(f'    {m["type"]} {m["name"]} {m["attrs"]} [{m["arr"]}];')
        else:
            vout_fields.append(f'    {m["type"]} {m["name"]} {m["attrs"]};')
    prim_fields = ['    bool dm_culled [[primitive_culled]];']
    if layer_m:
        prim_fields.append('    uint dm_layer [[render_target_array_index]];')
    if vp_m:
        prim_fields.append('    uint dm_vp [[viewport_array_index]];')
    for l in locs:
        base_loc = dmsh_rewrite.PER_VERTEX_BASE + 3 * l
        for v in range(3):
            prim_fields.append(f'    float4 dm_pv{l}_{v} [[user(locn{base_loc + v})]];')

    structs = (
        '\nstruct main0_out\n{\n' + '\n'.join(plain_fields) + '\n};\n'
        'struct dm_pv_vout\n{\n' + '\n'.join(vout_fields) + '\n};\n'
        'struct dm_pv_prim\n{\n' + '\n'.join(prim_fields) + '\n};\n'
        'struct dm_pv_draw\n{\n'
        '    device const uchar* ib;\n'
        '    device const uint* ind;\n'
        '    uint itype;\n'
        '    uint prim;\n'
        '    uint first;\n'
        '    uint count;\n'
        '    int base_vertex;\n'
        '    uint base_instance;\n'
        '    uint restart;\n'
        '    uint ri;\n'
        '};'
    )
    src = src[:st.start()] + structs + src[st.end():]

    entries, res = {}, None
    for name in want_entries:
        m = _entry(src, name)
        if not m:
            if name == 'main0':
                return None, 'main0 signature not recognized'
            continue
        args, fparams, rparams = [], [], []
        for p in _params(m[1]):
            a = re.fullmatch(r'(.+?) (\w+) \[\[(\w+)(?:\((\d+)\))?\]\]', p)
            if not a:
                return None, 'vertex parameter not recognized: ' + p
            fparams.append(f'{a[1]} {a[2]}')
            if a[3] in _BUILTIN_V:
                args.append(_BUILTIN_V[a[3]])
            elif a[3] in ('buffer', 'texture', 'sampler'):
                if a[3] == 'buffer' and int(a[4]) == DRAW_SLOT:
                    return None, f'buffer {DRAW_SLOT} is taken'
                args.append(a[2]); rparams.append(p)
            else:
                return None, 'unsupported vertex parameter: ' + p
        if res is not None and res != rparams:
            return None, 'main0 and main0_z differ in resource parameters'
        res = rparams
        src = src[:m.start()] + f'\nstatic inline main0_out dm_vs_{name}(' + ', '.join(fparams) + ')\n{\n' + src[m.end():]
        entries[name] = args

    if not entries:
        return None, 'no vertex entries'

    # Copy helper lines from main0_out dm_o -> dm_pv_vout dm_vo
    copy_lines = []
    for m in v_members:
        if m['arr']:
            copy_lines.append(f'        for (uint dm_k = 0u; dm_k < {m["arr"]}u; dm_k++) dm_vo.{m["name"]}[dm_k] = dm_o.{m["name"]}[dm_k];')
        else:
            copy_lines.append(f'        dm_vo.{m["name"]} = dm_o.{m["name"]};')
    copy_block = '\n'.join(copy_lines)

    # Locate each requested L in main0_out (by locnL; unwritten -> (0,0,0,1))
    by_loc = {}
    for m in members:
        if m['loc'] is None:
            continue
        if m['arr']:
            for k in range(m['arr']):
                by_loc[m['loc'] + k] = (m, k)
        else:
            by_loc[m['loc']] = (m, None)
    tg_decls = '\n'.join(f'    threadgroup uint4 dm_s{l}[{3 * P}];' for l in locs)
    if layer_m:
        tg_decls += f'\n    threadgroup uint dm_slayer[{3 * P}];'
    if vp_m:
        tg_decls += f'\n    threadgroup uint dm_svp[{3 * P}];'

    stage_stores = []
    for l in locs:
        hit = by_loc.get(l)
        if hit:
            m, arr_i = hit
            expr = f'dm_o.{m["name"]}[{arr_i}]' if arr_i is not None else f'dm_o.{m["name"]}'
            stage_stores.append(f'        dm_s{l}[dm_t] = {_pack_u4(expr, m["base"], m["width"])};')
        else:
            stage_stores.append(f'        dm_s{l}[dm_t] = uint4(0u, 0u, 0u, 0x3f800000u);')
    if layer_m:
        stage_stores.append(f'        dm_slayer[dm_t] = uint(dm_o.{layer_m["name"]});')
    if vp_m:
        stage_stores.append(f'        dm_svp[dm_t] = uint(dm_o.{vp_m["name"]});')
    store_block = '\n'.join(stage_stores)

    prim_inits = ['dm_c0']
    if layer_m:
        prim_inits.append('dm_slayer[dm_i0]')
    if vp_m:
        prim_inits.append('dm_svp[dm_i0]')
    for l in locs:
        prim_inits.append(f'as_type<float4>(dm_s{l}[dm_i0])')
        prim_inits.append(f'as_type<float4>(dm_s{l}[dm_i1])')
        prim_inits.append(f'as_type<float4>(dm_s{l}[dm_i2])')
    prim_ctor = ', '.join(prim_inits)

    mesh_param = f'metal::mesh<dm_pv_vout, dm_pv_prim, {3 * P}, {P}, metal::topology::triangle> dm_m'
    res_decl = (', ' + ', '.join(res)) if res else ''
    mesh_fns = []
    for name, args in entries.items():
        mname = 'dm_pvm' if name == 'main0' else 'dm_pvm_z'
        mesh_fns.append(f'''
[[mesh]] void {mname}({mesh_param}{res_decl},
    constant dm_pv_draw& dm_d [[buffer({DRAW_SLOT})]],
    uint dm_t [[thread_index_in_threadgroup]], uint3 dm_tg [[threadgroup_position_in_grid]])
{{
{tg_decls}
    threadgroup uchar dm_cut[{3 * P}];
    threadgroup uint dm_vids[{3 * P}];
    threadgroup uint dm_uvid[{3 * P}];
    threadgroup uchar dm_map[{3 * P}];
    threadgroup atomic_uint dm_nu_a;
    uint dm_cnt = dm_d.ind ? dm_d.ind[0] : dm_d.count;
    uint dm_first = dm_d.ind ? dm_d.ind[2] : dm_d.first;
    int dm_bv_i = dm_d.ind ? (dm_d.itype != 0u ? int(dm_d.ind[3]) : 0) : dm_d.base_vertex;
    uint dm_bi = dm_d.ind ? (dm_d.itype != 0u ? dm_d.ind[4] : dm_d.ind[3]) : dm_d.base_instance;
    uint dm_nprims = dm_d.prim == 4u ? dm_cnt / 3u
                   : (dm_d.prim == 5u || dm_d.prim == 6u) ? (dm_cnt >= 2u ? dm_cnt - 2u : 0u)
                   : (dm_cnt / 4u) * 2u;
    uint dm_p0 = dm_tg.x * {P}u;
    uint dm_np = dm_p0 < dm_nprims ? min({P}u, dm_nprims - dm_p0) : 0u;
    uint dm_nv = dm_np * 3u;
    uint dm_nu = dm_nv;
    uint dm_svid = 0u;
    bool dm_dedup = dm_d.itype != 0u || dm_d.prim != 4u;
    if (dm_dedup)
    {{
        if (dm_t == 0u) atomic_store_explicit(&dm_nu_a, 0u, memory_order_relaxed);
        uint dm_c_vid = 0u;
        bool dm_r = false;
        if (dm_t < dm_nv)
        {{
            uint dm_tri = dm_p0 + dm_t / 3u;
            uint dm_c = dm_t - (dm_t / 3u) * 3u;
            uint dm_pos = dm_d.prim == 4u ? (dm_tri * 3u + dm_c)
                        : dm_d.prim == 5u ? ((dm_tri & 1u) != 0u ? (dm_tri + (dm_c == 0u ? 1u : dm_c == 1u ? 0u : 2u)) : (dm_tri + dm_c))
                        : dm_d.prim == 6u ? (dm_c == 0u ? 0u : dm_tri + dm_c)
                        : ((dm_tri >> 1u) * 4u + (dm_c == 0u ? 0u : (dm_tri & 1u) + dm_c));
            uint dm_i = dm_first + dm_pos;
            uint dm_raw = dm_d.itype == 0u ? dm_i
                        : dm_d.itype == 1u ? uint(dm_d.ib[dm_i])
                        : dm_d.itype == 2u ? uint(((device const ushort*)dm_d.ib)[dm_i])
                        : ((device const uint*)dm_d.ib)[dm_i];
            dm_r = dm_d.itype != 0u && dm_d.restart != 0u && dm_raw == dm_d.ri;
            dm_c_vid = dm_r ? 0u : (dm_raw + uint(dm_bv_i));
            dm_cut[dm_t] = uchar(dm_r);
            dm_vids[dm_t] = dm_c_vid;
        }}
        threadgroup_barrier(mem_flags::mem_threadgroup);
        uint dm_owner = dm_t;
        bool dm_is_new = false;
        if (dm_t < dm_nv && !dm_r)
        {{
            for (uint dm_j = 0u; dm_j < dm_t; dm_j++)
            {{
                if (dm_vids[dm_j] == dm_c_vid && !dm_cut[dm_j]) {{ dm_owner = dm_j; break; }}
            }}
            dm_is_new = (dm_owner == dm_t);
        }}
        uint dm_w_off = simd_prefix_exclusive_sum(uint(dm_is_new));
        uint dm_w_cnt = simd_sum(uint(dm_is_new));
        uint dm_w_base = 0u;
        if (simd_is_first() && dm_w_cnt != 0u)
            dm_w_base = atomic_fetch_add_explicit(&dm_nu_a, dm_w_cnt, memory_order_relaxed);
        dm_w_base = simd_broadcast_first(dm_w_base);
        uint dm_u = dm_w_base + dm_w_off;
        if (dm_is_new)
        {{
            dm_map[dm_t] = uchar(dm_u);
            dm_uvid[dm_u] = dm_c_vid;
        }}
        threadgroup_barrier(mem_flags::mem_threadgroup);
        if (dm_t < dm_nv && !dm_r && !dm_is_new)
            dm_map[dm_t] = dm_map[dm_owner];
        dm_nu = atomic_load_explicit(&dm_nu_a, memory_order_relaxed);
        if (dm_t < dm_nu) dm_svid = dm_uvid[dm_t];
    }}
    else if (dm_t < dm_nv)
    {{
        dm_svid = dm_first + dm_p0 * 3u + dm_t + uint(dm_bv_i);
    }}
    if (dm_t < dm_nu)
    {{
        uint dm_vid = dm_svid;
        uint dm_bv = dm_d.itype != 0u ? uint(dm_bv_i) : dm_first;
        uint dm_iid = dm_bi + dm_tg.y;
        (void)dm_vid; (void)dm_bv; (void)dm_iid;
        main0_out dm_o = dm_vs_{name}({', '.join(args)});
        dm_pv_vout dm_vo{{}};
{copy_block}
        dm_m.set_vertex(dm_t, dm_vo);
{store_block}
    }}
    uint dm_out_np = dm_nu != 0u ? dm_np : 0u;
    if (dm_t == 0u) dm_m.set_primitive_count(dm_out_np);
    threadgroup_barrier(mem_flags::mem_threadgroup);
    if (dm_t < dm_out_np)
    {{
        uint dm_b = dm_t * 3u;
        bool dm_c0 = dm_dedup && ((dm_cut[dm_b] | dm_cut[dm_b + 1u] | dm_cut[dm_b + 2u]) != 0u);
        uint dm_i0 = dm_c0 ? 0u : (dm_dedup ? uint(dm_map[dm_b]) : dm_b);
        uint dm_i1 = dm_c0 ? 0u : (dm_dedup ? uint(dm_map[dm_b + 1u]) : dm_b + 1u);
        uint dm_i2 = dm_c0 ? 0u : (dm_dedup ? uint(dm_map[dm_b + 2u]) : dm_b + 2u);
        dm_m.set_index(dm_b, dm_i0);
        dm_m.set_index(dm_b + 1u, dm_i1);
        dm_m.set_index(dm_b + 2u, dm_i2);
        dm_m.set_primitive(dm_t, dm_pv_prim{{{prim_ctor}}});
    }}
}}''')

    out_src = src + '\n' + '\n'.join(mesh_fns) + '\n'
    out_src = dmsh_rewrite.sparse_storage_inline(dmsh_rewrite.raw_cache_by_value(dmsh_rewrite.raw_noinline(out_src, 'ms')), 'ms')
    return out_src, {
        'entry': 'dm_pvm',
        'entry_z': 'dm_pvm_z' if 'main0_z' in entries else None,
        'prims': P,
        'locs': locs,
        'pull': has_pull,
        'slot': DRAW_SLOT,
    }
