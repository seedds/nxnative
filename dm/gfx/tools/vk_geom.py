"""Lower Vulkan SPIR-V Geometry shaders to SPV_EXT_mesh_shader (MeshEXT) for Metal.

The lowered mesh shader runs with LocalSize (1, 1, 1), one workgroup per input
primitive (x invocations).  Captured vertex outputs from the paired vertex
shader's --msl-vertex-for-tessellation compute kernel live in a read-only
StorageBuffer at binding 28, described by a compact parameter block at binding
29 (stride in 32-bit words, primitive topology, and per-location (word_off<<4)|words
descriptors).  Original Input and Output variables become Private staging
variables so the geometry shader body runs unchanged; OpEmitVertex appends to
Private output arrays and builds triangle/line/point index records; OpReturn
calls OpSetMeshOutputsEXT and flushes the emitted vertices and primitives to
the real MeshEXT Output arrays.
"""

from dataclasses import dataclass
import struct

# SPIR-V opcodes
OP_EXTENSION = 10
OP_EXT_INST_IMPORT = 11
OP_MEMORY_MODEL = 14
OP_ENTRY_POINT = 15
OP_EXECUTION_MODE = 16
OP_CAPABILITY = 17
OP_TYPE_VOID = 19
OP_TYPE_BOOL = 20
OP_TYPE_INT = 21
OP_TYPE_FLOAT = 22
OP_TYPE_VECTOR = 23
OP_TYPE_ARRAY = 28
OP_TYPE_RUNTIME_ARRAY = 29
OP_TYPE_STRUCT = 30
OP_TYPE_POINTER = 32
OP_TYPE_FUNCTION = 33
OP_CONSTANT = 43
OP_CONSTANT_NULL = 46
OP_FUNCTION = 54
OP_FUNCTION_PARAMETER = 55
OP_FUNCTION_END = 56
OP_VARIABLE = 59
OP_LOAD = 61
OP_STORE = 62
OP_ACCESS_CHAIN = 65
OP_IN_BOUNDS_ACCESS_CHAIN = 66
OP_DECORATE = 71
OP_MEMBER_DECORATE = 72
OP_COMPOSITE_CONSTRUCT = 80
OP_COPY_OBJECT = 83
OP_BITCAST = 124
OP_IADD = 128
OP_ISUB = 130
OP_IMUL = 132
OP_UDIV = 134
OP_UMOD = 137
OP_SELECT = 169
OP_IEQUAL = 170
OP_INOTEQUAL = 171
OP_ULESS_THAN = 176
OP_UGREATER_THAN_EQUAL = 178
OP_SHIFT_RIGHT_LOGICAL = 194
OP_BITWISE_AND = 199
OP_EMIT_VERTEX = 218
OP_END_PRIMITIVE = 219
OP_EMIT_STREAM_VERTEX = 220
OP_END_STREAM_PRIMITIVE = 221
OP_PHI = 245
OP_LOOP_MERGE = 246
OP_SELECTION_MERGE = 247
OP_LABEL = 248
OP_BRANCH = 249
OP_BRANCH_CONDITIONAL = 250
OP_RETURN = 253
OP_SET_MESH_OUTPUTS_EXT = 5295

# Capabilities / execution models / modes / storage classes / decorations / builtins
CAP_GEOMETRY = 2
CAP_MESH_SHADING_EXT = 5283

EXEC_GEOMETRY = 3
EXEC_MESH_EXT = 5365

EM_INVOCATIONS = 0
EM_LOCAL_SIZE = 17
EM_INPUT_POINTS = 19
EM_INPUT_LINES = 20
EM_TRIANGLES = 22
EM_OUTPUT_VERTICES = 26
EM_OUTPUT_POINTS = 27
EM_OUTPUT_LINE_STRIP = 28
EM_OUTPUT_TRIANGLE_STRIP = 29
EM_OUTPUT_PRIMITIVES_EXT = 5270
EM_OUTPUT_LINES_EXT = 5297
EM_OUTPUT_TRIANGLES_EXT = 5298

SC_INPUT = 1
SC_OUTPUT = 3
SC_PRIVATE = 6
SC_FUNCTION = 7
SC_STORAGE_BUFFER = 12

DEC_BLOCK = 2
DEC_ARRAY_STRIDE = 6
DEC_BUILTIN = 11
DEC_NO_PERSPECTIVE = 13
DEC_FLAT = 14
DEC_CENTROID = 16
DEC_NON_WRITABLE = 24
DEC_LOCATION = 30
DEC_BINDING = 33
DEC_DESCRIPTOR_SET = 34
DEC_OFFSET = 35
DEC_INTERP_COPY = (DEC_FLAT, DEC_NO_PERSPECTIVE, DEC_CENTROID)

BUILTIN_POSITION = 0
BUILTIN_POINT_SIZE = 1
BUILTIN_CLIP_DISTANCE = 3
BUILTIN_CULL_DISTANCE = 4
BUILTIN_PRIMITIVE_ID = 7
BUILTIN_INVOCATION_ID = 8
BUILTIN_WORKGROUP_ID = 26
BUILTIN_PRIM_POINT_INDICES_EXT = 5294
BUILTIN_PRIM_LINE_INDICES_EXT = 5295
BUILTIN_PRIM_TRIANGLE_INDICES_EXT = 5296

IN_MODES = {EM_INPUT_POINTS: 1, EM_INPUT_LINES: 2, EM_TRIANGLES: 3}
OUT_MODES = {
    EM_OUTPUT_POINTS: ('points', 1, EM_OUTPUT_POINTS, BUILTIN_PRIM_POINT_INDICES_EXT),
    EM_OUTPUT_LINE_STRIP: ('lines', 2, EM_OUTPUT_LINES_EXT, BUILTIN_PRIM_LINE_INDICES_EXT),
    EM_OUTPUT_TRIANGLE_STRIP: ('triangles', 3, EM_OUTPUT_TRIANGLES_EXT, BUILTIN_PRIM_TRIANGLE_INDICES_EXT),
}
MAX_MESH_VERTS = 256
MAX_MESH_PRIMS = 256
MAX_LOCS = 32


@dataclass
class GeomInfo:
    in_verts: int       # 1=points, 2=lines, 3=triangles
    out_kind: str       # 'points', 'lines', 'triangles'
    max_verts: int
    max_prims: int
    invocations: int


def _inst(op, *args):
    return [((len(args) + 1) << 16) | op, *args]


def _str_words(text):
    raw = text.encode('utf-8') + b'\x00'
    raw += b'\x00' * (-len(raw) % 4)
    return list(struct.unpack(f'<{len(raw) // 4}I', raw))


def _parse_ops(words):
    ops, i = [], 5
    while i < len(words):
        wc = words[i] >> 16
        if not wc or i + wc > len(words):
            return None
        ops.append((words[i] & 0xFFFF, list(words[i + 1:i + wc])))
        i += wc
    return ops


def _find_section_splits(ops):
    """Find insertion points in a SPIR-V module's logical layout."""
    cap_end = ext_end = mode_end = dec_end = type_end = 0
    first_fn = len(ops)
    for idx, (op, _) in enumerate(ops):
        if op == OP_CAPABILITY:
            cap_end = idx + 1
        elif op in (OP_EXTENSION, OP_EXT_INST_IMPORT):
            ext_end = idx + 1
        elif op in (OP_MEMORY_MODEL, OP_ENTRY_POINT, OP_EXECUTION_MODE):
            mode_end = idx + 1
        elif op in (OP_DECORATE, OP_MEMBER_DECORATE):
            dec_end = idx + 1
        elif op == OP_FUNCTION:
            first_fn = idx
            type_end = idx
            break
    ext_end = max(ext_end, cap_end)
    mode_end = max(mode_end, ext_end)
    dec_end = max(dec_end, mode_end)
    return cap_end, ext_end, mode_end, dec_end, type_end, first_fn


def lower_geometry_to_mesh(words, *, geom_set=7):
    """Rewrite a Geometry SPIR-V word list into a MeshEXT SPIR-V word list.

    Returns (new_words, GeomInfo) on success, or (None, reason) if the shader
    uses features this pass does not support.
    """
    ops = _parse_ops(words)
    if ops is None:
        return None, 'malformed SPIR-V'

    # 1. Inspect entry point, execution modes, types, constants, decorations, globals.
    entry_idx = entry_id = None
    entry_name_words = []
    exec_modes = {}
    types = {}        # tid -> (op, args)
    consts = {}       # cid -> (tid, val)
    decs = {}         # target -> [(dec, *extra)]
    mdecs = {}        # (struct_tid, member) -> [(dec, *extra)]
    globals_ = {}     # vid -> (ptr_tid, sc)

    in_fn = False
    for idx, (op, a) in enumerate(ops):
        if op == OP_FUNCTION:
            in_fn = True
        elif op == OP_FUNCTION_END:
            in_fn = False
        elif op == OP_ENTRY_POINT and a[0] == EXEC_GEOMETRY:
            if entry_id is not None:
                return None, 'multiple geometry entry points'
            entry_idx = idx
            entry_id = a[1]
            # Name is null-terminated literal string starting at a[2]
            k = 2
            while k < len(a):
                w = a[k]
                k += 1
                if not (w & 0xFF) or not (w & 0xFF00) or not (w & 0xFF0000) or not (w & 0xFF000000):
                    break
            entry_name_words = a[2:k]
        elif op == OP_EXECUTION_MODE:
            exec_modes.setdefault(a[0], {})[a[1]] = a[2:]
        elif op == OP_DECORATE:
            decs.setdefault(a[0], []).append(tuple(a[1:]))
        elif op == OP_MEMBER_DECORATE:
            mdecs.setdefault((a[0], a[1]), []).append(tuple(a[2:]))
        elif not in_fn:
            if op in (OP_TYPE_VOID, OP_TYPE_BOOL, OP_TYPE_INT, OP_TYPE_FLOAT, OP_TYPE_VECTOR,
                      OP_TYPE_ARRAY, OP_TYPE_RUNTIME_ARRAY, OP_TYPE_STRUCT, OP_TYPE_POINTER, OP_TYPE_FUNCTION):
                types[a[0]] = (op, a[1:])
            elif op == OP_CONSTANT and len(a) == 3:
                consts[a[1]] = (a[0], a[2])
            elif op == OP_VARIABLE:
                globals_[a[1]] = (a[0], a[2])

    if entry_id is None:
        return None, 'no geometry entry point'
    modes = exec_modes.get(entry_id, {})
    in_mode = next((m for m in IN_MODES if m in modes), None)
    out_mode = next((m for m in OUT_MODES if m in modes), None)
    if in_mode is None:
        return None, 'unsupported geometry input primitive'
    if out_mode is None:
        return None, 'unsupported geometry output primitive'
    if EM_OUTPUT_VERTICES not in modes or not modes[EM_OUTPUT_VERTICES]:
        return None, 'missing OutputVertices'

    in_verts = IN_MODES[in_mode]
    out_kind, out_min_verts, mesh_out_mode, prim_idx_builtin = OUT_MODES[out_mode]
    max_verts = modes[EM_OUTPUT_VERTICES][0]
    invocations = modes.get(EM_INVOCATIONS, [1])[0]
    if not (1 <= max_verts <= MAX_MESH_VERTS) or invocations < 1:
        return None, f'unsupported OutputVertices={max_verts} / Invocations={invocations}'
    max_prims = max(1, max_verts - (out_min_verts - 1)) if max_verts >= out_min_verts else 1
    if max_prims > MAX_MESH_PRIMS:
        return None, f'unsupported OutputPrimitivesEXT={max_prims}'

    # Reject multi-stream emit or emits outside the entry function.
    cur_fn = None
    for op, a in ops:
        if op == OP_FUNCTION:
            cur_fn = a[1]
        elif op == OP_FUNCTION_END:
            cur_fn = None
        elif op in (OP_EMIT_STREAM_VERTEX, OP_END_STREAM_PRIMITIVE):
            return None, 'multi-stream geometry emit not supported'
        elif op in (OP_EMIT_VERTEX, OP_END_PRIMITIVE) and cur_fn != entry_id:
            return None, 'OpEmitVertex/OpEndPrimitive inside helper function not supported'

    def dec_map(tid):
        return {d[0]: d[1:] for d in decs.get(tid, [])}

    def mdec_map(stid, mem):
        return {d[0]: d[1:] for d in mdecs.get((stid, mem), [])}

    def scalar_or_vec_info(tid):
        """Return (scalar_tid, scalar_kind 'f'|'i'|'u', width 1..4) or None."""
        t = types.get(tid)
        if not t:
            return None
        op, a = t
        if op == OP_TYPE_VECTOR:
            st = types.get(a[0])
            if not st or a[1] not in (2, 3, 4):
                return None
            if st[0] == OP_TYPE_FLOAT and st[1] == [32]:
                return a[0], 'f', a[1]
            if st[0] == OP_TYPE_INT and st[1][0] == 32:
                return a[0], ('i' if st[1][1] else 'u'), a[1]
            return None
        if op == OP_TYPE_FLOAT and a == [32]:
            return tid, 'f', 1
        if op == OP_TYPE_INT and a[0] == 32:
            return tid, ('i' if a[1] else 'u'), 1
        return None

    # 2. Classify Input and Output interface variables.
    # Inputs: gl_in (array of Block struct with BuiltIn Position), per-vertex Location arrays,
    #         or scalar BuiltIn PrimitiveId / InvocationId.
    in_gl_in = None          # (vid, arr_tid, struct_tid, pos_member)
    in_locs = []             # [(vid, loc, elem_tid, scalar_tid, kind, width)]
    in_prim_id = None        # (vid, elem_tid, kind)
    in_inv_id = None         # (vid, elem_tid, kind)

    # Outputs: gl_PerVertex Block (with BuiltIn Position / PointSize) or Location variables.
    out_per_vtx = None       # (vid, struct_tid, {builtin: (member_idx, member_tid)})
    out_locs = []            # [(vid, loc, elem_tid, interp_decs)]
    out_builtins = []        # [(vid, builtin, elem_tid)]

    # Track which Input/Output global variables will become Private.
    reclass_vars = set()

    for vid, (ptr_tid, sc) in globals_.items():
        if sc not in (SC_INPUT, SC_OUTPUT):
            continue
        pt = types.get(ptr_tid)
        if not pt or pt[0] != OP_TYPE_POINTER:
            return None, 'invalid interface pointer type'
        val_tid = pt[1][1]
        dm = dec_map(vid)

        if sc == SC_INPUT:
            if DEC_BUILTIN in dm:
                bi = dm[DEC_BUILTIN][0]
                sv = scalar_or_vec_info(val_tid)
                if bi == BUILTIN_PRIMITIVE_ID and sv and sv[2] == 1 and sv[1] in ('i', 'u'):
                    in_prim_id = (vid, val_tid, sv[1])
                    reclass_vars.add(vid)
                    continue
                if bi == BUILTIN_INVOCATION_ID and sv and sv[2] == 1 and sv[1] in ('i', 'u'):
                    in_inv_id = (vid, val_tid, sv[1])
                    reclass_vars.add(vid)
                    continue
                return None, f'unsupported geometry input BuiltIn {bi}'

            vt = types.get(val_tid)
            if not vt or vt[0] != OP_TYPE_ARRAY:
                return None, 'non-array geometry input variable'
            elem_tid, len_cid = vt[1]
            if len_cid not in consts or consts[len_cid][1] != in_verts:
                return None, 'geometry input array length mismatch'
            et = types.get(elem_tid)
            if et and et[0] == OP_TYPE_STRUCT and DEC_BLOCK in dec_map(elem_tid):
                pos_m = None
                for m_idx in range(len(et[1])):
                    md = mdec_map(elem_tid, m_idx)
                    if DEC_BUILTIN in md and md[DEC_BUILTIN][0] == BUILTIN_POSITION:
                        pos_m = m_idx
                if pos_m is None:
                    return None, 'input Block without Position'
                in_gl_in = (vid, val_tid, elem_tid, pos_m)
                reclass_vars.add(vid)
            elif DEC_LOCATION in dm:
                loc = dm[DEC_LOCATION][0]
                sv = scalar_or_vec_info(elem_tid)
                if loc >= MAX_LOCS or sv is None:
                    return None, f'unsupported geometry input Location {loc}'
                in_locs.append((vid, loc, elem_tid, sv[0], sv[1], sv[2]))
                reclass_vars.add(vid)
            else:
                return None, 'undecorated geometry input variable'

        else:  # SC_OUTPUT
            if DEC_BUILTIN in dm:
                bi = dm[DEC_BUILTIN][0]
                if bi in (BUILTIN_POSITION, BUILTIN_POINT_SIZE):
                    out_builtins.append((vid, bi, val_tid))
                    reclass_vars.add(vid)
                    continue
                return None, f'unsupported geometry output BuiltIn {bi}'

            vt = types.get(val_tid)
            if vt and vt[0] == OP_TYPE_STRUCT and DEC_BLOCK in dec_map(val_tid):
                bmap = {}
                for m_idx, m_tid in enumerate(vt[1]):
                    md = mdec_map(val_tid, m_idx)
                    if DEC_BUILTIN in md:
                        bi = md[DEC_BUILTIN][0]
                        if bi in (BUILTIN_POSITION, BUILTIN_POINT_SIZE):
                            bmap[bi] = (m_idx, m_tid)
                if BUILTIN_POSITION not in bmap:
                    return None, 'output Block without Position'
                out_per_vtx = (vid, val_tid, bmap)
                reclass_vars.add(vid)
            elif DEC_LOCATION in dm:
                loc = dm[DEC_LOCATION][0]
                sv = scalar_or_vec_info(val_tid)
                if loc >= MAX_LOCS or sv is None:
                    return None, f'unsupported geometry output Location {loc}'
                interp = [d for d in decs.get(vid, []) if d[0] in DEC_INTERP_COPY]
                out_locs.append((vid, loc, val_tid, interp))
                reclass_vars.add(vid)
            else:
                return None, 'undecorated geometry output variable'

    # Check which output block members are actually written (avoid exporting unused PointSize).
    used_out_members = set()
    if out_per_vtx:
        ov_vid = out_per_vtx[0]
        for op, a in ops:
            if op in (OP_ACCESS_CHAIN, OP_IN_BOUNDS_ACCESS_CHAIN) and a[2] == ov_vid and len(a) >= 4:
                if a[3] in consts:
                    used_out_members.add(consts[a[3]][1])
            elif op == OP_STORE and a[0] == ov_vid:
                used_out_members.add(0)
        if not used_out_members:
            used_out_members.add(out_per_vtx[2][BUILTIN_POSITION][0])

    # 3. ID allocator & helper builders.
    next_id = words[3]

    def alloc():
        nonlocal next_id
        rid = next_id
        next_id += 1
        return rid

    new_decs = []
    new_types_and_vars = []

    # Cache / find basic types and constants we need.
    t_bool = next((tid for tid, (op, _) in types.items() if op == OP_TYPE_BOOL), None)
    t_u32 = next((tid for tid, (op, a) in types.items() if op == OP_TYPE_INT and a == [32, 0]), None)
    t_f32 = next((tid for tid, (op, a) in types.items() if op == OP_TYPE_FLOAT and a == [32]), None)
    if t_bool is None:
        t_bool = alloc()
        new_types_and_vars.append(_inst(OP_TYPE_BOOL, t_bool))
    if t_u32 is None:
        t_u32 = alloc()
        new_types_and_vars.append(_inst(OP_TYPE_INT, t_u32, 32, 0))
    if t_f32 is None:
        t_f32 = alloc()
        new_types_and_vars.append(_inst(OP_TYPE_FLOAT, t_f32, 32))

    t_uvec3 = next((tid for tid, (op, a) in types.items() if op == OP_TYPE_VECTOR and a == [t_u32, 3]), None)
    if t_uvec3 is None:
        t_uvec3 = alloc()
        new_types_and_vars.append(_inst(OP_TYPE_VECTOR, t_uvec3, t_u32, 3))

    t_uvec2 = None
    if out_min_verts == 2:
        t_uvec2 = next((tid for tid, (op, a) in types.items() if op == OP_TYPE_VECTOR and a == [t_u32, 2]), None)
        if t_uvec2 is None:
            t_uvec2 = alloc()
            new_types_and_vars.append(_inst(OP_TYPE_VECTOR, t_uvec2, t_u32, 2))

    t_v4f = next((tid for tid, (op, a) in types.items() if op == OP_TYPE_VECTOR and a == [t_f32, 4]), None)
    if t_v4f is None:
        t_v4f = alloc()
        new_types_and_vars.append(_inst(OP_TYPE_VECTOR, t_v4f, t_f32, 4))

    u32_consts = {val: cid for cid, (tid, val) in consts.items() if tid == t_u32}

    def uconst(val):
        val &= 0xFFFFFFFF
        if val not in u32_consts:
            cid = alloc()
            new_types_and_vars.append(_inst(OP_CONSTANT, t_u32, cid, val))
            u32_consts[val] = cid
        return u32_consts[val]

    ptr_cache = {(a[0], a[1]): tid for tid, (op, a) in types.items() if op == OP_TYPE_POINTER}

    def ptr_type(sc, pointee):
        k = (sc, pointee)
        if k not in ptr_cache:
            tid = alloc()
            new_types_and_vars.append(_inst(OP_TYPE_POINTER, tid, sc, pointee))
            ptr_cache[k] = tid
        return ptr_cache[k]

    arr_cache = {}
    for tid, (op, a) in types.items():
        if op == OP_TYPE_ARRAY and a[1] in consts and consts[a[1]][0] == t_u32:
            arr_cache[(a[0], consts[a[1]][1])] = tid

    def arr_type(elem_tid, count):
        k = (elem_tid, count)
        if k not in arr_cache:
            tid = alloc()
            new_types_and_vars.append(_inst(OP_TYPE_ARRAY, tid, elem_tid, uconst(count)))
            arr_cache[k] = tid
        return arr_cache[k]

    # 4. Internal buffers (binding 28 = captured VS words, binding 29 = geom_params_t) and WorkgroupId.
    # StorageBuffer dm_geom_in { uint words[]; };
    t_rt_u32 = alloc()
    new_types_and_vars.append(_inst(OP_TYPE_RUNTIME_ARRAY, t_rt_u32, t_u32))
    new_decs.append(_inst(OP_DECORATE, t_rt_u32, DEC_ARRAY_STRIDE, 4))
    t_in_buf = alloc()
    new_types_and_vars.append(_inst(OP_TYPE_STRUCT, t_in_buf, t_rt_u32))
    new_decs.append(_inst(OP_DECORATE, t_in_buf, DEC_BLOCK))
    new_decs.append(_inst(OP_MEMBER_DECORATE, t_in_buf, 0, DEC_OFFSET, 0))
    new_decs.append(_inst(OP_MEMBER_DECORATE, t_in_buf, 0, DEC_NON_WRITABLE))
    v_geom_in = alloc()
    new_types_and_vars.append(_inst(OP_VARIABLE, ptr_type(SC_STORAGE_BUFFER, t_in_buf), v_geom_in, SC_STORAGE_BUFFER))
    new_decs.append(_inst(OP_DECORATE, v_geom_in, DEC_DESCRIPTOR_SET, geom_set))
    new_decs.append(_inst(OP_DECORATE, v_geom_in, DEC_BINDING, 28))
    new_decs.append(_inst(OP_DECORATE, v_geom_in, DEC_NON_WRITABLE))

    # StorageBuffer dm_geom_params {
    #   0: prim_count, 1: verts_per_inst, 2: prims_per_inst,
    #   3: topology, 4: vtx_stride, 5: pos_desc, 6: uint loc_desc[32]
    # };
    t_loc_arr = alloc()
    new_types_and_vars.append(_inst(OP_TYPE_ARRAY, t_loc_arr, t_u32, uconst(MAX_LOCS)))
    new_decs.append(_inst(OP_DECORATE, t_loc_arr, DEC_ARRAY_STRIDE, 4))
    t_params_buf = alloc()
    new_types_and_vars.append(_inst(OP_TYPE_STRUCT, t_params_buf, t_u32, t_u32, t_u32, t_u32, t_u32, t_u32, t_loc_arr))
    new_decs.append(_inst(OP_DECORATE, t_params_buf, DEC_BLOCK))
    for m_idx in range(7):
        new_decs.append(_inst(OP_MEMBER_DECORATE, t_params_buf, m_idx, DEC_OFFSET, m_idx * 4))
        new_decs.append(_inst(OP_MEMBER_DECORATE, t_params_buf, m_idx, DEC_NON_WRITABLE))
    v_geom_params = alloc()
    new_types_and_vars.append(_inst(OP_VARIABLE, ptr_type(SC_STORAGE_BUFFER, t_params_buf), v_geom_params, SC_STORAGE_BUFFER))
    new_decs.append(_inst(OP_DECORATE, v_geom_params, DEC_DESCRIPTOR_SET, geom_set))
    new_decs.append(_inst(OP_DECORATE, v_geom_params, DEC_BINDING, 29))
    new_decs.append(_inst(OP_DECORATE, v_geom_params, DEC_NON_WRITABLE))

    # WorkgroupId input builtin
    v_wgid = alloc()
    new_types_and_vars.append(_inst(OP_VARIABLE, ptr_type(SC_INPUT, t_uvec3), v_wgid, SC_INPUT))
    new_decs.append(_inst(OP_DECORATE, v_wgid, DEC_BUILTIN, BUILTIN_WORKGROUP_ID))

    # Counters (Private uint)
    p_priv_u32 = ptr_type(SC_PRIVATE, t_u32)
    v_vtx_cnt = alloc()
    v_prim_cnt = alloc()
    v_strip_len = alloc()
    new_types_and_vars.append(_inst(OP_VARIABLE, p_priv_u32, v_vtx_cnt, SC_PRIVATE))
    new_types_and_vars.append(_inst(OP_VARIABLE, p_priv_u32, v_prim_cnt, SC_PRIVATE))
    new_types_and_vars.append(_inst(OP_VARIABLE, p_priv_u32, v_strip_len, SC_PRIVATE))

    # 5. Declare Private staging arrays and real MeshEXT Output arrays.
    # Each entry: (src_kind, src_ref, elem_tid, stg_var, out_var)
    #   src_kind == 'member': src_ref = (out_per_vtx_vid, member_idx)
    #   src_kind == 'var':    src_ref = orig_out_vid
    emitted_channels = []
    mesh_out_vars = []

    if out_per_vtx:
        ov_vid, _, bmap = out_per_vtx
        for bi, (m_idx, m_tid) in sorted(bmap.items()):
            if m_idx not in used_out_members:
                continue
            a_tid = arr_type(m_tid, max_verts)
            stg = alloc()
            out_v = alloc()
            new_types_and_vars.append(_inst(OP_VARIABLE, ptr_type(SC_PRIVATE, a_tid), stg, SC_PRIVATE))
            new_types_and_vars.append(_inst(OP_VARIABLE, ptr_type(SC_OUTPUT, a_tid), out_v, SC_OUTPUT))
            new_decs.append(_inst(OP_DECORATE, out_v, DEC_BUILTIN, bi))
            emitted_channels.append(('member', (ov_vid, m_idx), m_tid, stg, out_v))
            mesh_out_vars.append(out_v)

    for vid, bi, elem_tid in out_builtins:
        a_tid = arr_type(elem_tid, max_verts)
        stg = alloc()
        out_v = alloc()
        new_types_and_vars.append(_inst(OP_VARIABLE, ptr_type(SC_PRIVATE, a_tid), stg, SC_PRIVATE))
        new_types_and_vars.append(_inst(OP_VARIABLE, ptr_type(SC_OUTPUT, a_tid), out_v, SC_OUTPUT))
        new_decs.append(_inst(OP_DECORATE, out_v, DEC_BUILTIN, bi))
        emitted_channels.append(('var', vid, elem_tid, stg, out_v))
        mesh_out_vars.append(out_v)

    for vid, loc, elem_tid, interp in out_locs:
        a_tid = arr_type(elem_tid, max_verts)
        stg = alloc()
        out_v = alloc()
        new_types_and_vars.append(_inst(OP_VARIABLE, ptr_type(SC_PRIVATE, a_tid), stg, SC_PRIVATE))
        new_types_and_vars.append(_inst(OP_VARIABLE, ptr_type(SC_OUTPUT, a_tid), out_v, SC_OUTPUT))
        new_decs.append(_inst(OP_DECORATE, out_v, DEC_LOCATION, loc))
        for d in interp:
            new_decs.append(_inst(OP_DECORATE, out_v, *d))
        emitted_channels.append(('var', vid, elem_tid, stg, out_v))
        mesh_out_vars.append(out_v)

    # Primitive index array (Private staging + MeshEXT Output)
    prim_elem_tid = t_uvec3 if out_min_verts == 3 else t_uvec2 if out_min_verts == 2 else t_u32
    t_prim_arr = arr_type(prim_elem_tid, max_prims)
    v_stg_prims = alloc()
    v_out_prims = alloc()
    new_types_and_vars.append(_inst(OP_VARIABLE, ptr_type(SC_PRIVATE, t_prim_arr), v_stg_prims, SC_PRIVATE))
    new_types_and_vars.append(_inst(OP_VARIABLE, ptr_type(SC_OUTPUT, t_prim_arr), v_out_prims, SC_OUTPUT))
    new_decs.append(_inst(OP_DECORATE, v_out_prims, DEC_BUILTIN, prim_idx_builtin))
    mesh_out_vars.append(v_out_prims)

    # Pre-create pointer types we need inside emitted code.
    p_sb_u32 = ptr_type(SC_STORAGE_BUFFER, t_u32)
    p_in_u32 = ptr_type(SC_INPUT, t_u32)
    p_priv_prim = ptr_type(SC_PRIVATE, prim_elem_tid)
    p_out_prim = ptr_type(SC_OUTPUT, prim_elem_tid)

    # Map existing Input/Output pointer types to Private equivalents (for reclassifying original variables & access chains).
    io_ptr_to_priv = {}
    for tid, (op, a) in types.items():
        if op == OP_TYPE_POINTER and a[0] in (SC_INPUT, SC_OUTPUT):
            io_ptr_to_priv[tid] = ptr_type(SC_PRIVATE, a[1])

    # Pre-create Private pointer types for all emitted channels and inputs.
    for _, _, elem_tid, _, _ in emitted_channels:
        ptr_type(SC_PRIVATE, elem_tid)
        ptr_type(SC_OUTPUT, elem_tid)
    if in_gl_in:
        ptr_type(SC_PRIVATE, t_v4f)
    for _, _, elem_tid, _, _, _ in in_locs:
        ptr_type(SC_PRIVATE, elem_tid)

    # 6. Helper code generators for prologue, EmitVertex, EndPrimitive, Return.
    def load_param(out_ops, member_idx):
        p = alloc()
        v = alloc()
        out_ops.append(_inst(OP_ACCESS_CHAIN, p_sb_u32, p, v_geom_params, uconst(member_idx)))
        out_ops.append(_inst(OP_LOAD, t_u32, v, p))
        return v

    def load_loc_desc(out_ops, loc):
        p = alloc()
        v = alloc()
        out_ops.append(_inst(OP_ACCESS_CHAIN, p_sb_u32, p, v_geom_params, uconst(6), uconst(loc)))
        out_ops.append(_inst(OP_LOAD, t_u32, v, p))
        return v

    def load_word_guarded(out_ops, base_id, off_id, nwords_id, comp_idx):
        """Load dm_geom_in.words[base_id + off_id + comp_idx] if comp_idx < nwords_id, else 0u."""
        c_idx = uconst(comp_idx)
        cond = alloc()
        out_ops.append(_inst(OP_ULESS_THAN, t_bool, cond, c_idx, nwords_id))
        lbl_then = alloc()
        lbl_else = alloc()
        lbl_merge = alloc()
        res_var = alloc()  # Wait: OpPhi is cleaner than temp var! Actually OpSelectionMerge + OpPhi!
        # Let's emit a tiny OpSelectionMerge + OpPhi (works without adding Function variables).
        out_ops.append(_inst(OP_SELECTION_MERGE, lbl_merge, 0))
        out_ops.append(_inst(OP_BRANCH_CONDITIONAL, cond, lbl_then, lbl_else))
        out_ops.append(_inst(OP_LABEL, lbl_then))
        t1 = alloc()
        t2 = alloc()
        ptr = alloc()
        loaded = alloc()
        out_ops.append(_inst(OP_IADD, t_u32, t1, base_id, off_id))
        out_ops.append(_inst(OP_IADD, t_u32, t2, t1, c_idx))
        out_ops.append(_inst(OP_ACCESS_CHAIN, p_sb_u32, ptr, v_geom_in, uconst(0), t2))
        out_ops.append(_inst(OP_LOAD, t_u32, loaded, ptr))
        out_ops.append(_inst(OP_BRANCH, lbl_merge))
        out_ops.append(_inst(OP_LABEL, lbl_else))
        out_ops.append(_inst(OP_BRANCH, lbl_merge))
        out_ops.append(_inst(OP_LABEL, lbl_merge))
        out_ops.append(_inst(245, t_u32, res_var, loaded, lbl_then, uconst(0), lbl_else))  # OpPhi = 245
        return res_var

    def build_typed_from_words(out_ops, base_id, desc_id, elem_tid, scalar_tid, kind, width):
        off_id = alloc()
        nwords_id = alloc()
        out_ops.append(_inst(OP_SHIFT_RIGHT_LOGICAL, t_u32, off_id, desc_id, uconst(4)))
        out_ops.append(_inst(OP_BITWISE_AND, t_u32, nwords_id, desc_id, uconst(15)))
        comps = []
        for c in range(width):
            w_id = load_word_guarded(out_ops, base_id, off_id, nwords_id, c)
            if kind == 'u':
                comps.append(w_id)
            else:
                cast = alloc()
                out_ops.append(_inst(OP_BITCAST, scalar_tid, cast, w_id))
                comps.append(cast)
        if width == 1:
            return comps[0]
        vec = alloc()
        out_ops.append(_inst(OP_COMPOSITE_CONSTRUCT, elem_tid, vec, *comps))
        return vec

    def build_prologue():
        code = []
        # Initialize counters to 0.
        code.append(_inst(OP_STORE, v_vtx_cnt, uconst(0)))
        code.append(_inst(OP_STORE, v_prim_cnt, uconst(0)))
        code.append(_inst(OP_STORE, v_strip_len, uconst(0)))

        # wg_x = WorkgroupId.x
        p_wgx = alloc()
        wg_x = alloc()
        code.append(_inst(OP_ACCESS_CHAIN, p_in_u32, p_wgx, v_wgid, uconst(0)))
        code.append(_inst(OP_LOAD, t_u32, wg_x, p_wgx))

        # Split wg_x into (global_prim, inv_id)
        if invocations == 1:
            gprim = wg_x
            inv_id = uconst(0)
        else:
            gprim = alloc()
            inv_id = alloc()
            code.append(_inst(OP_UDIV, t_u32, gprim, wg_x, uconst(invocations)))
            code.append(_inst(OP_UMOD, t_u32, inv_id, wg_x, uconst(invocations)))

        prim_count = load_param(code, 0)
        verts_per_inst = load_param(code, 1)
        prims_per_inst = load_param(code, 2)
        topology = load_param(code, 3)
        vtx_stride = load_param(code, 4)
        pos_desc = load_param(code, 5)

        # Bounds guard: if gprim >= prim_count, emit 0 outputs and return immediately.
        in_bounds = alloc()
        lbl_ok = alloc()
        lbl_oob = alloc()
        code.append(_inst(OP_ULESS_THAN, t_bool, in_bounds, gprim, prim_count))
        code.append(_inst(OP_SELECTION_MERGE, lbl_ok, 0))
        code.append(_inst(OP_BRANCH_CONDITIONAL, in_bounds, lbl_ok, lbl_oob))
        code.append(_inst(OP_LABEL, lbl_oob))
        code.append(_inst(OP_SET_MESH_OUTPUTS_EXT, uconst(0), uconst(0)))
        code.append(_inst(OP_RETURN))
        code.append(_inst(OP_LABEL, lbl_ok))

        inst = alloc()
        p_idx = alloc()
        code.append(_inst(OP_UDIV, t_u32, inst, gprim, prims_per_inst))
        code.append(_inst(OP_UMOD, t_u32, p_idx, gprim, prims_per_inst))

        if in_prim_id:
            vid, etid, kind = in_prim_id
            val = p_idx
            if kind == 'i':
                val = alloc()
                code.append(_inst(OP_BITCAST, etid, val, p_idx))
            code.append(_inst(OP_STORE, vid, val))
        if in_inv_id:
            vid, etid, kind = in_inv_id
            val = inv_id
            if kind == 'i':
                val = alloc()
                code.append(_inst(OP_BITCAST, etid, val, inv_id))
            code.append(_inst(OP_STORE, vid, val))

        inst_vtx_base = alloc()
        code.append(_inst(OP_IMUL, t_u32, inst_vtx_base, inst, verts_per_inst))

        # Preload per-location descriptors once.
        loc_descs = {loc: load_loc_desc(code, loc) for _, loc, _, _, _, _ in in_locs}

        # Populate each corner i in 0..in_verts-1.
        for i in range(in_verts):
            if in_verts == 1:
                vi = p_idx
            elif in_verts == 2:
                # topology 1 = line_list (p*2 + i), topology 2 = line_strip (p + i)
                is_strip = alloc()
                p2 = alloc()
                base_vi = alloc()
                vi = alloc()
                code.append(_inst(OP_IEQUAL, t_bool, is_strip, topology, uconst(2)))
                code.append(_inst(OP_IMUL, t_u32, p2, p_idx, uconst(2)))
                code.append(_inst(OP_SELECT, t_u32, base_vi, is_strip, p_idx, p2))
                code.append(_inst(OP_IADD, t_u32, vi, base_vi, uconst(i)))
            else:
                # topology 3 = tri_list (p*3 + i), topology 4 = tri_strip (even: p+i; odd: p+1, p, p+2)
                is_strip = alloc()
                p3 = alloc()
                list_vi = alloc()
                code.append(_inst(OP_IEQUAL, t_bool, is_strip, topology, uconst(4)))
                code.append(_inst(OP_IMUL, t_u32, p3, p_idx, uconst(3)))
                code.append(_inst(OP_IADD, t_u32, list_vi, p3, uconst(i)))
                if i == 2:
                    strip_vi = alloc()
                    code.append(_inst(OP_IADD, t_u32, strip_vi, p_idx, uconst(2)))
                else:
                    parity = alloc()
                    code.append(_inst(OP_BITWISE_AND, t_u32, parity, p_idx, uconst(1)))
                    if i == 0:
                        strip_vi = alloc()
                        code.append(_inst(OP_IADD, t_u32, strip_vi, p_idx, parity))
                    else:
                        p1 = alloc()
                        strip_vi = alloc()
                        code.append(_inst(OP_IADD, t_u32, p1, p_idx, uconst(1)))
                        code.append(_inst(OP_ISUB, t_u32, strip_vi, p1, parity))
                vi = alloc()
                code.append(_inst(OP_SELECT, t_u32, vi, is_strip, strip_vi, list_vi))

            vtx_idx = alloc()
            vtx_base = alloc()
            code.append(_inst(OP_IADD, t_u32, vtx_idx, inst_vtx_base, vi))
            code.append(_inst(OP_IMUL, t_u32, vtx_base, vtx_idx, vtx_stride))

            if in_gl_in:
                gl_vid, _, _, pos_m = in_gl_in
                pos_val = build_typed_from_words(code, vtx_base, pos_desc, t_v4f, t_f32, 'f', 4)
                dst = alloc()
                code.append(_inst(OP_ACCESS_CHAIN, ptr_type(SC_PRIVATE, t_v4f), dst, gl_vid, uconst(i), uconst(pos_m)))
                code.append(_inst(OP_STORE, dst, pos_val))

            for vid, loc, elem_tid, scalar_tid, kind, width in in_locs:
                val = build_typed_from_words(code, vtx_base, loc_descs[loc], elem_tid, scalar_tid, kind, width)
                dst = alloc()
                code.append(_inst(OP_ACCESS_CHAIN, ptr_type(SC_PRIVATE, elem_tid), dst, vid, uconst(i)))
                code.append(_inst(OP_STORE, dst, val))

        return code

    def build_emit_vertex():
        code = []
        vc = alloc()
        can_emit = alloc()
        lbl_body = alloc()
        lbl_done = alloc()
        code.append(_inst(OP_LOAD, t_u32, vc, v_vtx_cnt))
        code.append(_inst(OP_ULESS_THAN, t_bool, can_emit, vc, uconst(max_verts)))
        code.append(_inst(OP_SELECTION_MERGE, lbl_done, 0))
        code.append(_inst(OP_BRANCH_CONDITIONAL, can_emit, lbl_body, lbl_done))
        code.append(_inst(OP_LABEL, lbl_body))

        # Copy all staging outputs to Private arrays[vc].
        for src_kind, src_ref, elem_tid, stg_var, _ in emitted_channels:
            if src_kind == 'member':
                ov_vid, m_idx = src_ref
                sp = alloc()
                code.append(_inst(OP_ACCESS_CHAIN, ptr_type(SC_PRIVATE, elem_tid), sp, ov_vid, uconst(m_idx)))
                val = alloc()
                code.append(_inst(OP_LOAD, elem_tid, val, sp))
            else:
                val = alloc()
                code.append(_inst(OP_LOAD, elem_tid, val, src_ref))
            dp = alloc()
            code.append(_inst(OP_ACCESS_CHAIN, ptr_type(SC_PRIVATE, elem_tid), dp, stg_var, vc))
            code.append(_inst(OP_STORE, dp, val))

        # Emit primitive index if strip has enough vertices.
        sl = alloc()
        pc = alloc()
        code.append(_inst(OP_LOAD, t_u32, sl, v_strip_len))
        code.append(_inst(OP_LOAD, t_u32, pc, v_prim_cnt))
        need_prim = alloc()
        has_room = alloc()
        do_prim = alloc()
        lbl_prim = alloc()
        lbl_after_prim = alloc()
        code.append(_inst(OP_UGREATER_THAN_EQUAL, t_bool, need_prim, sl, uconst(out_min_verts - 1)))
        code.append(_inst(OP_ULESS_THAN, t_bool, has_room, pc, uconst(max_prims)))
        code.append(_inst(OP_SELECT, t_bool, do_prim, need_prim, has_room, need_prim))  # LogicalAnd = 167; Select(a, b, a) == a && b when a==false -> false!
        code.append(_inst(OP_SELECTION_MERGE, lbl_after_prim, 0))
        code.append(_inst(OP_BRANCH_CONDITIONAL, do_prim, lbl_prim, lbl_after_prim))
        code.append(_inst(OP_LABEL, lbl_prim))

        if out_min_verts == 3:
            v0 = alloc()
            v1 = alloc()
            sl2 = alloc()
            odd_bit = alloc()
            is_odd = alloc()
            i0 = alloc()
            i1 = alloc()
            tri = alloc()
            code.append(_inst(OP_ISUB, t_u32, v0, vc, uconst(2)))
            code.append(_inst(OP_ISUB, t_u32, v1, vc, uconst(1)))
            code.append(_inst(OP_ISUB, t_u32, sl2, sl, uconst(2)))
            code.append(_inst(OP_BITWISE_AND, t_u32, odd_bit, sl2, uconst(1)))
            code.append(_inst(OP_INOTEQUAL, t_bool, is_odd, odd_bit, uconst(0)))
            code.append(_inst(OP_SELECT, t_u32, i0, is_odd, v1, v0))
            code.append(_inst(OP_SELECT, t_u32, i1, is_odd, v0, v1))
            code.append(_inst(OP_COMPOSITE_CONSTRUCT, t_uvec3, tri, i0, i1, vc))
            prim_val = tri
        elif out_min_verts == 2:
            v0 = alloc()
            line = alloc()
            code.append(_inst(OP_ISUB, t_u32, v0, vc, uconst(1)))
            code.append(_inst(OP_COMPOSITE_CONSTRUCT, t_uvec2, line, v0, vc))
            prim_val = line
        else:
            prim_val = vc

        pp = alloc()
        pc_next = alloc()
        code.append(_inst(OP_ACCESS_CHAIN, p_priv_prim, pp, v_stg_prims, pc))
        code.append(_inst(OP_STORE, pp, prim_val))
        code.append(_inst(OP_IADD, t_u32, pc_next, pc, uconst(1)))
        code.append(_inst(OP_STORE, v_prim_cnt, pc_next))
        code.append(_inst(OP_BRANCH, lbl_after_prim))
        code.append(_inst(OP_LABEL, lbl_after_prim))

        vc_next = alloc()
        sl_next = alloc()
        code.append(_inst(OP_IADD, t_u32, vc_next, vc, uconst(1)))
        code.append(_inst(OP_IADD, t_u32, sl_next, sl, uconst(1)))
        code.append(_inst(OP_STORE, v_vtx_cnt, vc_next))
        code.append(_inst(OP_STORE, v_strip_len, sl_next))
        code.append(_inst(OP_BRANCH, lbl_done))
        code.append(_inst(OP_LABEL, lbl_done))
        return code

    def build_flush_and_return():
        code = []
        vc = alloc()
        pc = alloc()
        code.append(_inst(OP_LOAD, t_u32, vc, v_vtx_cnt))
        code.append(_inst(OP_LOAD, t_u32, pc, v_prim_cnt))
        code.append(_inst(OP_SET_MESH_OUTPUTS_EXT, vc, pc))

        # Copy vertices 0..vc-1 from Private staging arrays to Output mesh arrays.
        lbl_vhdr = alloc()
        lbl_vbody = alloc()
        lbl_vcont = alloc()
        lbl_vdone = alloc()
        # Use a Private loop index? No, OpPhi in loop header is cleaner and needs no extra variable.
        lbl_vpre = alloc()
        code.append(_inst(OP_BRANCH, lbl_vpre))
        code.append(_inst(OP_LABEL, lbl_vpre))
        code.append(_inst(OP_BRANCH, lbl_vhdr))
        code.append(_inst(OP_LABEL, lbl_vhdr))
        vi = alloc()
        vi_next = alloc()
        vcond = alloc()
        code.append(_inst(245, t_u32, vi, uconst(0), lbl_vpre, vi_next, lbl_vcont))
        code.append(_inst(OP_ULESS_THAN, t_bool, vcond, vi, vc))
        code.append(_inst(OP_LOOP_MERGE, lbl_vdone, lbl_vcont, 0))
        code.append(_inst(OP_BRANCH_CONDITIONAL, vcond, lbl_vbody, lbl_vdone))
        code.append(_inst(OP_LABEL, lbl_vbody))
        for _, _, elem_tid, stg_var, out_var in emitted_channels:
            sp = alloc()
            val = alloc()
            dp = alloc()
            code.append(_inst(OP_ACCESS_CHAIN, ptr_type(SC_PRIVATE, elem_tid), sp, stg_var, vi))
            code.append(_inst(OP_LOAD, elem_tid, val, sp))
            code.append(_inst(OP_ACCESS_CHAIN, ptr_type(SC_OUTPUT, elem_tid), dp, out_var, vi))
            code.append(_inst(OP_STORE, dp, val))
        code.append(_inst(OP_BRANCH, lbl_vcont))
        code.append(_inst(OP_LABEL, lbl_vcont))
        code.append(_inst(OP_IADD, t_u32, vi_next, vi, uconst(1)))
        code.append(_inst(OP_BRANCH, lbl_vhdr))
        code.append(_inst(OP_LABEL, lbl_vdone))

        # Copy primitives 0..pc-1 from Private staging array to Output primitive index array.
        lbl_phdr = alloc()
        lbl_pbody = alloc()
        lbl_pcont = alloc()
        lbl_pdone = alloc()
        code.append(_inst(OP_BRANCH, lbl_phdr))
        code.append(_inst(OP_LABEL, lbl_phdr))
        pi = alloc()
        pi_next = alloc()
        pcond = alloc()
        code.append(_inst(245, t_u32, pi, uconst(0), lbl_vdone, pi_next, lbl_pcont))
        code.append(_inst(OP_ULESS_THAN, t_bool, pcond, pi, pc))
        code.append(_inst(OP_LOOP_MERGE, lbl_pdone, lbl_pcont, 0))
        code.append(_inst(OP_BRANCH_CONDITIONAL, pcond, lbl_pbody, lbl_pdone))
        code.append(_inst(OP_LABEL, lbl_pbody))
        sp = alloc()
        val = alloc()
        dp = alloc()
        code.append(_inst(OP_ACCESS_CHAIN, p_priv_prim, sp, v_stg_prims, pi))
        code.append(_inst(OP_LOAD, prim_elem_tid, val, sp))
        code.append(_inst(OP_ACCESS_CHAIN, p_out_prim, dp, v_out_prims, pi))
        code.append(_inst(OP_STORE, dp, val))
        code.append(_inst(OP_BRANCH, lbl_pcont))
        code.append(_inst(OP_LABEL, lbl_pcont))
        code.append(_inst(OP_IADD, t_u32, pi_next, pi, uconst(1)))
        code.append(_inst(OP_BRANCH, lbl_phdr))
        code.append(_inst(OP_LABEL, lbl_pdone))
        code.append(_inst(OP_RETURN))
        return code

    cap_end, _, mode_end, dec_end, _, first_fn = _find_section_splits(ops)

    # 7. First rewrite function bodies so every uconst()/ptr_type() created by
    #    prologue / EmitVertex / Return is in new_types_and_vars before emitting sections.
    fn_words = []
    cur_fn = None
    entry_first_label_done = False

    for idx in range(first_fn, len(ops)):
        op, a = ops[idx]
        if op == OP_FUNCTION:
            cur_fn = a[1]
            fn_words.extend(_inst(op, *a))
            continue
        if op == OP_FUNCTION_END:
            cur_fn = None
            fn_words.extend(_inst(op, *a))
            continue

        if cur_fn == entry_id and op == OP_LABEL and not entry_first_label_done:
            fn_words.extend(_inst(op, *a))
            entry_first_label_done = True
            # Defer prologue until after all Function-scope OpVariable instructions in the entry block.
            continue

        if cur_fn == entry_id and entry_first_label_done is True and op != OP_VARIABLE:
            entry_first_label_done = 'emitted'
            for p_inst in build_prologue():
                fn_words.extend(p_inst)

        if op in (OP_ACCESS_CHAIN, OP_IN_BOUNDS_ACCESS_CHAIN, OP_COPY_OBJECT, OP_SELECT, OP_PHI) and a[0] in io_ptr_to_priv:
            fn_words.extend(_inst(op, io_ptr_to_priv[a[0]], *a[1:]))
            continue
        if op == OP_FUNCTION_PARAMETER and a[0] in io_ptr_to_priv:
            return None, 'helper function parameter with Input/Output pointer not supported'

        if cur_fn == entry_id:
            if op == OP_EMIT_VERTEX:
                for e_inst in build_emit_vertex():
                    fn_words.extend(e_inst)
                continue
            if op == OP_END_PRIMITIVE:
                fn_words.extend(_inst(OP_STORE, v_strip_len, uconst(0)))
                continue
            if op == OP_RETURN:
                for r_inst in build_flush_and_return():
                    fn_words.extend(r_inst)
                continue

        fn_words.extend(_inst(op, *a))

    # 8. Assemble header + preamble sections in strict SPIR-V logical layout order.
    all_globals = list(globals_.keys()) + [
        v_geom_in, v_geom_params, v_wgid, v_vtx_cnt, v_prim_cnt, v_strip_len,
        *(stg for _, _, _, stg, _ in emitted_channels),
        *mesh_out_vars,
        v_stg_prims,
    ]
    seen_g, iface_list = set(), []
    for g in all_globals:
        if g not in seen_g:
            seen_g.add(g)
            iface_list.append(g)

    strip_dec_targets = reclass_vars
    strip_decs = {DEC_LOCATION, DEC_BUILTIN, *DEC_INTERP_COPY}
    reclass_structs = set()
    if in_gl_in:
        reclass_structs.add(in_gl_in[2])
    if out_per_vtx:
        reclass_structs.add(out_per_vtx[1])

    has_mesh_ext = any(op == OP_EXTENSION and a == _str_words('SPV_EXT_mesh_shader') for op, a in ops[:first_fn])

    out_words = [words[0], max(words[1], 0x00010500), words[2], next_id, words[4]]
    ext_emitted = has_mesh_ext
    modes_emitted = False
    decs_emitted = False
    orig_global_vars = []

    for idx in range(first_fn):
        if idx == cap_end and not ext_emitted:
            out_words.extend(_inst(OP_EXTENSION, *_str_words('SPV_EXT_mesh_shader')))
            ext_emitted = True
        if idx == mode_end and not modes_emitted:
            out_words.extend(_inst(OP_EXECUTION_MODE, entry_id, EM_LOCAL_SIZE, 1, 1, 1))
            out_words.extend(_inst(OP_EXECUTION_MODE, entry_id, EM_OUTPUT_PRIMITIVES_EXT, max_prims))
            out_words.extend(_inst(OP_EXECUTION_MODE, entry_id, mesh_out_mode))
            modes_emitted = True
        if idx == dec_end and not decs_emitted:
            for d in new_decs:
                out_words.extend(d)
            decs_emitted = True

        op, a = ops[idx]
        if op == OP_CAPABILITY and a == [CAP_GEOMETRY]:
            out_words.extend(_inst(OP_CAPABILITY, CAP_MESH_SHADING_EXT))
            continue
        if idx == entry_idx:
            out_words.extend(_inst(OP_ENTRY_POINT, EXEC_MESH_EXT, entry_id, *entry_name_words, *iface_list))
            continue
        if op == OP_EXECUTION_MODE and a[0] == entry_id and a[1] in (
            EM_INPUT_POINTS, EM_INPUT_LINES, EM_TRIANGLES, EM_INVOCATIONS,
            EM_OUTPUT_POINTS, EM_OUTPUT_LINE_STRIP, EM_OUTPUT_TRIANGLE_STRIP,
        ):
            continue
        if op == OP_DECORATE and a[0] in strip_dec_targets and a[1] in strip_decs:
            continue
        if op == OP_DECORATE and a[0] in reclass_structs and a[1] == DEC_BLOCK:
            continue
        if op == OP_MEMBER_DECORATE and a[0] in reclass_structs and a[2] == DEC_BUILTIN:
            continue
        if op == OP_VARIABLE:
            if a[1] in reclass_vars:
                orig_global_vars.append(_inst(OP_VARIABLE, io_ptr_to_priv[a[0]], a[1], SC_PRIVATE, *a[3:]))
            else:
                orig_global_vars.append(_inst(op, *a))
            continue
        out_words.extend(_inst(op, *a))

    if not ext_emitted:
        out_words.extend(_inst(OP_EXTENSION, *_str_words('SPV_EXT_mesh_shader')))
    if not modes_emitted:
        out_words.extend(_inst(OP_EXECUTION_MODE, entry_id, EM_LOCAL_SIZE, 1, 1, 1))
        out_words.extend(_inst(OP_EXECUTION_MODE, entry_id, EM_OUTPUT_PRIMITIVES_EXT, max_prims))
        out_words.extend(_inst(OP_EXECUTION_MODE, entry_id, mesh_out_mode))
    if not decs_emitted:
        for d in new_decs:
            out_words.extend(d)
    for tv in new_types_and_vars:
        out_words.extend(tv)
    for gv in orig_global_vars:
        out_words.extend(gv)
    out_words.extend(fn_words)

    out_words[3] = next_id
    return out_words, GeomInfo(in_verts, out_kind, max_verts, max_prims, invocations)
