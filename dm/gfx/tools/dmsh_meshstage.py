"""NVN2 task and mesh shaders as Metal object and mesh functions.

The Switch 2's Ampere has them; a shader says so in its control section (+0x56: 6 task, 7 mesh), while its SPH is of the vertex or domain kind. The translator reads one as a compute
shader with its SPH taken off and its stage memory in shared memory (job stage_memory, InstEmitAmpereMem.cs AIsberd, AStageOut). This wraps that kernel into the Metal stage function:
the wrapper fills the stage inputs, calls the kernel's body and hands the stage outputs to Metal.

Stage memory, in shared memory (memory()), all of it zero when the body starts:
  word 0        the workgroup's number (ISBERD mode 0x78): a task's is the draw's first task + its threadgroup, a mesh shader's with no task its block's first + its threadgroup

A mesh shader with no task also gets an object function, main0_o: Metal launches at most METAL_MAX_GRID threadgroups in a mesh grid, a limit the object grid does not have, and a draw's
workgroups went past it (Ocarina of Time's foliage: up to 1,056 a draw, PRAGMATA's 6,623; past the limit the GPU read out of bounds). Each of its one-thread threadgroups launches a
block of up to METAL_MAX_GRID mesh threadgroups and hands them the block's first workgroup in its payload, so a draw is one Metal draw of ceil(count / METAL_MAX_GRID) object
threadgroups (nvn_geometry.inc mtk_encode). The task and object functions read the draw's {count, first} at buffer MESH_DRAW_SLOT, NVN's DrawMeshTasksIndirect record
  INPUT         the payload a mesh shader's task wrote (ISBERD mode 0x38). Its word 0 is the mesh workgroup's number among its task's launches, which the hardware puts there
  outputs       a task's payload (0xb8): its word 1 is the number of mesh workgroups to launch, its records start at +0x10
                or a mesh shader's attributes (0xf8): all blocks of 32 vertices (the components the SPH's OMAP enables, 0x80 bytes each, a word per vertex), followed by all blocks of 32
                primitives (the per-primitive SPH's system values (OMAP 0x34 and 0x35 bits 0..3: primitive id, layer, viewport, ...) before its generic attributes, 0x80 bytes
                each, a word per primitive), followed by the mesh shader's non-skew (0xb8) ISBE shared/scratch memory of control +0x5c bytes (when non-zero: RE Engine mesh shaders
                keep an AoS vertex copy and groupshared scratch there while writing hardware outputs via 0xf8). The primitive id is handed to Metal as the primitive's [[primitive_id]]
                (PRIMITIVE_BUILTINS), which the fragment stage reads as NVN's gl_PrimitiveID. PRAGMATA's mesh shaders (5aab38bb5ba67ef7) write a primitive id (0x35 bit 0): without its
                room it lay over the primitive count byte, and every workgroup drew nothing
  primitives    a mesh shader's primitive bytes: the count at +3 (0x88, big-endian 32-bit word 0), index bytes from +4 (0x80 byte or 0x88 big-endian 32-bit word, control +0x5f per primitive: 1 point, 2 line, 3 triangle)

A payload past Metal's (abi.MESH_PAYLOAD_MAX, 16 KB) goes through a device buffer the host binds at abi.MESH_SPILL_SLOT in both stages (payload_spill): word 0 its slice count,
then a slice of the payload's words (rounded to 4) for each of the draw's task workgroups. The task stores its payload in its threadgroup's slice behind a device-scope fence and
hands its mesh threadgroups the slice's word offset in Metal's payload; the mesh shader's input is then a shared memory of its own (job stage_input_words, the translator's
dm_stage_in), read from the slice behind a device-scope fence instead of sitting in the mesh shader's stage memory. Nintendo Switch Sports Resort's sea task shaders hand 21-28 KB
to their mesh shaders. A task's stage memory has no input area either (a task reads no ISBERD 0x30..0x38): its outputs follow word 0
"""
import re
import struct
import dmsh_abi as abi

WORKGROUP, INPUT = 0, 0x10
BLOCK = 32   # vertices and primitives of an attribute block
TOPOLOGY = {1: 'point', 2: 'line', 3: 'triangle'}
METAL_MAX_VERTICES, METAL_MAX_PRIMITIVES = 256, 512   # a Metal mesh's limits
METAL_MAX_GRID = abi.MESH_GRID   # mesh threadgroups an object threadgroup may launch
METAL_MAX_SHARED = 0x8000   # threadgroup memory of a Metal function
SPILL_MIN = 6000   # bytes of stage memory from which a mesh shader's array is a device slice (to_stage): measured gain 20-46 % from 6.5 KB, none at 5.3 KB


def payload_spill(i):
    """Whether a task or mesh shader's payload exceeds Metal's object payload limit and goes through a device buffer."""
    return i['payload'] > abi.MESH_PAYLOAD_MAX


def payload_words(i):
    """Words of one task workgroup's slice in the payload spill buffer (16-byte aligned)."""
    return (i['payload'] + 15 & ~15) >> 2


def is_stage(ctl):
    """'ts', 'ms' or None, by the control section's stage byte."""
    return {6: 'ts', 7: 'ms'}.get(ctl[0x56]) if len(ctl) > 0x56 else None


def sph_words(sph):
    """The attribute byte offsets (0x000..0x3bc, four bytes per bit) an SPH's 240-bit OMAP enables (bytes 0x32..0x4f), in SoA block order."""
    return [bit * 4 for bit in range(240) if sph[0x32 + (bit >> 3)] >> (bit & 7) & 1]


def sph_outputs(sph):
    """The components an SPH's 240-bit OMAP enables (bytes 0x32..0x4f), in the order of the attribute area: ('psiz', 0) for point size (0x06c), (None, c) for position
    (0x070..0x07c), (n, c) for generic attribute n (0x080..0x27c), and ('sys', attr) for any other enabled OMAP bit (primitive id 0x060, clip distances 0x2c0..0x2dc,
    viewport mask 0x3a0, ...)."""
    out = []
    for a in sph_words(sph):
        if a == 0x6c: out.append(('psiz', 0))
        elif 0x70 <= a <= 0x7c: out.append((None, (a - 0x70) >> 2))
        elif 0x80 <= a <= 0x27c: out.append(((a - 0x80) >> 4, (a >> 2) & 3))
        else: out.append(('sys', a))
    return out


def sph_system(sph):
    """The leading system-value components an SPH's OMAP enables besides the position (byte 0x34, byte 0x35 bits 0..3), lowest bit first."""
    bits = sph[0x34] | (sph[0x35] & 0xf) << 8
    return [b for b in range(12) if bits >> b & 1]


def info(ctl, area):
    """A task or mesh shader's facts from its control section and its whole code area (the SPH, the instructions, a mesh shader's second SPH): +0x58 its workgroup's threads, +0x5a its
    payload's bytes, +0x5c a mesh shader's non-skew (0xb8) ISBE shared memory bytes, +0x5e whether a mesh shader has a task, +0x5f a primitive's vertices, +0x60 / +0x62 a mesh shader's
    most vertices and primitives, +0x64 the offset of its per-primitive SPH where +0x68 bit 7 is set."""
    kind = is_stage(ctl)
    threads, payload, shared = struct.unpack_from('<3H', ctl, 0x58)
    out = {'kind': kind, 'threads': threads, 'payload': payload}
    if kind == 'ms':
        max_v, max_p = struct.unpack_from('<2H', ctl, 0x60)
        at = struct.unpack_from('<I', ctl, 0x64)[0] if ctl[0x68] & 0x80 else 0
        prim_all = sph_outputs(area[at:at + 0x80]) if at else []
        out.update(shared=shared, task=bool(ctl[0x5e]), verts=ctl[0x5f] or 3, max_v=max_v, max_p=max_p, vertex=sph_outputs(area[:0x80]),
                   primitive=[c for c in prim_all if isinstance(c[0], int)],
                   primitive_all=prim_all,
                   primitive_system=sum(1 for c in prim_all if not isinstance(c[0], int)),
                   primitive_builtins=sph_system(area[at:at + 0x80]) if at else [])
    return out


def memory(i):
    """(the stage memory's offsets for the translator: the workgroup's number, the input, the outputs, the primitive bytes; the shared memory's bytes)."""
    if i['kind'] == 'ts':
        out = INPUT   # a task shader reads no ISBERD 0x30..0x38 input: its outputs follow word 0's block
        return [WORKGROUP, INPUT, out, out + i['payload']], out + (i['payload'] + 3 & ~3)
    out = INPUT if (i['task'] and payload_spill(i)) else INPUT + (i['payload'] + 15 & ~15)
    # The guest's attribute stores: all vertex blocks of 32 vertices first, then all primitive blocks of 32 primitives, each block its own SPH's components (Ocarina of Time's
    # ee4ef51a4fddc28e, 128 vertices of 6 components and 64 primitives of 4, writes vertex v at (v / 32) * 768 + (v % 32) * 4 and primitive p at 3072 + (p / 32) * 512 + (p % 32) * 4)
    # A primitive block holds the per-primitive SPH's system values first, then its generic attributes (per_primitive).
    # Control +0x5c is the mesh shader's non-skew (0xb8) ISBE shared/scratch memory that follows the SoA area; reserving it before prim keeps 0xb8 stores and reads separate from
    # both the 0xf8 SoA outputs (avoiding clobbering vertex.x when an AoS struct has alignment padding: Kunitsu-Gami 3fe91d60f146f73e) and the primitive count/index bytes (PRAGMATA
    # 6adf14e9a4100082; Kunitsu-Gami 53c9b74aa94e1ca8 / 278567d9138f02e8 read and write groupshared data there via ISBERD/ISBEWR 0xb8)
    v_blocks, p_blocks = blocks_of(i['max_v']), blocks_of(i['max_p'])
    soa = max(v_blocks * len(i['vertex']) + p_blocks * per_primitive(i), 1) * BLOCK * 4
    prim = out + soa + (i.get('shared', 0) + 3 & ~3)
    # The guest writes the index bytes of primitive min(count - 1, lane + 32k) in each of its primitive blocks, and a meshlet count of 0 wraps count - 1, so every lane of every primitive
    # block writes: the bytes are reserved for whole blocks of 32 primitives, a primitive's vertices each (a mesh with max_p 126 wrote past 4 + 3 * 126, into the next workgroup's memory)
    return [WORKGROUP, INPUT, out, prim], prim + (4 + i.get('verts', 3) * p_blocks * BLOCK + 3 & ~3)


# The per-primitive system values a Metal mesh hands on, by their OMAP bit (attribute 0x40 + 4 * bit, NAK_ATTR_*): the primitive id (0x60). The fragment stage's [[primitive_id]] then
# reads the value the mesh shader wrote, as NVN's gl_PrimitiveID does, and a vertex pipeline's fragment function (the same function) still reads Metal's own. The layer (0x64) and the
# viewport (0x68) keep their room but are not handed on: no game's mesh shader is known to write them, and a layered mesh pass would need the host's layered-pass handling
PRIMITIVE_BUILTINS = {8: ('dm_pid', 'primitive_id')}


def primitive_builtins(i):
    """[(the member's name, its Metal attribute, its component in a primitive block)] of the per-primitive system values the mesh function hands on."""
    if 'primitive_all' in i:
        return [PRIMITIVE_BUILTINS[b] + (k,) for k, c in enumerate(i['primitive_all']) if c[0] == 'sys' and 0x40 <= c[1] < 0x70 and (b := (c[1] - 0x40) >> 2) in PRIMITIVE_BUILTINS]
    return [PRIMITIVE_BUILTINS[b] + (k,) for k, b in enumerate(i.get('primitive_builtins', [])) if b in PRIMITIVE_BUILTINS]


def blocks_of(n):
    """Blocks of 32 for n vertices or primitives (at least one)."""
    return (max(n, 1) + BLOCK - 1) // BLOCK


def per_primitive(i):
    """A mesh shader's per-primitive components: all components enabled in its per-primitive SPH's OMAP."""
    return len(i['primitive_all']) if 'primitive_all' in i else i.get('primitive_system', 0) + len(i['primitive'])


def own_shared(code):
    """Whether the instructions use shared memory of their own (LDS, STS, ATOMS: Ampere opcodes as DecoderAmpere.cs marks them). It would lie over the stage memory, and the control
    section does not give its size."""
    return any(struct.unpack_from('<H', code, o)[0] & 0xfff in (0x984, 0x388, 0x988, 0x38c, 0x98c, 0xf8c) for o in range(0, len(code) - 15, 16))


# The kernel's head, through its stage memory array: SPIRV-Cross can declare a private variable's initializer ahead of the array
# (GlobalToStorage.TryGenerateRawStorageOp's last entry, uint _N = 0u;), so plain declarations before the array are taken along (group 2) and stay at the top of the body.
# PRAGMATA's 539 mesh shaders all failed here when the array had to follow the brace
_KERNEL = re.compile(r'kernel\s+void\s+main0\s*\(((?:[^()]|\([^()]*\))*)\)\s*\{[ \t]*\n((?:(?![ \t]*threadgroup\b)[ \t]+[^\n{}]*;[ \t]*\n)*?)'
                     r'[ \t]*threadgroup\s+spvUnsafeArray<uint,\s*(\d+)>\s+(\w+);\n')
# A payload-spilled mesh shader's input (the translator's dm_stage_in), the threadgroup array that follows the stage memory
_STAGE_IN = re.compile(r'[ \t]*threadgroup\s+spvUnsafeArray<uint,\s*(\d+)>\s+(\w+);\n')
_NAME = re.compile(r'(\w+)\s*(?:\[\[.*\]\])?$')
_THREAD = re.compile(r'(uint3?)\s+(\w+)\s*\[\[(thread_position_in_threadgroup|threadgroup_position_in_grid)\]\]$')


def _params(text):
    """Split a parameter list at its top-level commas."""
    out, depth, cur = [], 0, ''
    for ch in text:
        if ch == ',' and not depth: out.append(cur.strip()); cur = ''; continue
        depth += ch in '([<'; depth -= ch in ')]>'; cur += ch
    return out + [cur.strip()] if cur.strip() else out


def _name(param):
    """A kernel parameter's name."""
    m = _NAME.search(param)
    if not m: raise ValueError(f'no name in the kernel parameter {param}')
    return m[1]


def _members(comps):
    """{n: [the component's index in comps, or None, for x, y, z, w]} per attribute (None for the position)."""
    return {n: [comps.index((n, c)) if (n, c) in comps else None for c in range(4)] for n in dict.fromkeys(n for n, _ in comps)}


def pixel_reads(sph):
    """{generic attribute n: the mask of its components (bit c) a pixel shader reads} from its SPH's input map: byte 0x18 + n, two bits a component (0 unused, 1 constant,
    2 perspective, 3 linear; Ryujinx ShaderHeader ImapTypes), the same place in a Maxwell and an Ampere pixel SPH."""
    return {n: sum(1 << c for c in range(4) if sph[0x18 + n] >> (2 * c) & 3) for n in range(32) if sph[0x18 + n]}


def _width(written, read):
    """The components an output needs: those the shader writes, and a w its pixel shaders read (read: component mask, None = not known, every component) that it does not write,
    which must hold the hardware's 1. A Metal fragment input wider than the output it links to reads 0 in the components the output lacks, the hardware's default for x, y and z."""
    hi = max((c + 1 for c in range(4) if written[c] is not None), default=0)
    return max(hi, 4 if (0xf if read is None else read) & 8 and written[3] is None else 0, 1)


def _value(width, base):
    """The output's value of width components: base[c] is the word's expression, or None for a component the shader does not write (0, 0, 0, 1 as a vertex output starts)."""
    parts = [f'as_type<float>({base[k]})' if base[k] else ('1.0' if k == 3 else '0.0') for k in range(width)]
    return parts[0] if width == 1 else f'float{width}(' + ', '.join(parts) + ')'


def _type(width):
    return 'float' if width == 1 else f'float{width}'


def _device(msl):   # twin of the rewrite at the end of dmsh_build.py tg_spill: keep the two in sync
    """The text with its threadgroup address space turned to device, as dmsh_build.py tg_spill does a kernel's: the stage array's parameters, the byte store helpers' casts and the barriers (which then
    order device memory too). The array template's own threadgroup overloads stay."""
    out = []
    for ln in msl.split('\n'):
        if 'operator [] (size_t pos)' not in ln:
            ln = re.sub(r'\bthreadgroup\b(?=\s)', 'device', ln)
            ln = re.sub(r'(?<!mem_device \| )mem_flags::mem_threadgroup\b', 'mem_flags::mem_device | mem_flags::mem_threadgroup', ln)
        out.append(ln)
    return '\n'.join(out)


def to_stage(msl, i, reads=None):
    """The translated kernel as the object function main0 (kind 'ts'), or the mesh functions main0 and main0_z (kind 'ms': the two depth conventions, as dmsh_entry.py vs_depth gives a
    vertex shader, near = -w and near = 0). reads: {user(locnN) location: component mask} of what a mesh shader's paired pixel shaders read (pixel_reads), None when not known.
    A location its SPHs do not enable becomes a vertex output of (0,0,0,1), what the hardware gives a pixel shader input no stage wrote (dmsh_build.py vs_pad does the same for a
    vertex shader), since Metal links no pixel input the mesh stage does not write; each output is declared as wide as those readers can see (_width)."""
    kind = i['kind']
    m = _KERNEL.search(msl)
    if not m: raise ValueError(f'{kind}: no kernel main0 starting with its stage memory')
    params, local, words, mem = _params(m[1]), m[2].strip(), int(m[3]), m[4]
    names = [_name(p) for p in params]
    plain = [re.sub(r'\s*\[\[.*\]\]$', '', p) for p in params]
    pspill, slice_w, rest = (kind == 'ts' or i.get('task')) and payload_spill(i), payload_words(i), msl[m.end():]
    # A payload-spilled mesh shader's input: its dm_stage_in array leaves the body, which reads the task's device slice through dm_in_t instead (word 0 its workgroup's number)
    sin = None
    if pspill and kind == 'ms':
        n = _STAGE_IN.match(rest)
        if n:
            if int(n[1]) != slice_w: raise ValueError(f'ms: dm_stage_in has {n[1]} words, expected {slice_w}')
            sin, rest = n[2], rest[n.end():]
            if re.search(rf'(?<![.\w]){re.escape(sin)}(?!\s*\[)(?=\s*[,)])', rest):
                raise ValueError('ms: dm_stage_in is passed to a helper function')
    body_params = plain + [f'threadgroup spvUnsafeArray<uint, {words}>& {mem}'] + ([f'dm_in_t {sin}'] if sin else [])
    # The kernel's body, called with the stage memory the wrapper owns: its early returns (a thread with nothing to write) come back to the wrapper's copy of the outputs. Its thread variables
    # stay in it: one call a thread, as the kernel ran
    in_t = ('struct dm_in_t { const device uint* p; uint w0; uint operator[](int k) const { return k ? p[k] : w0; } uint operator[](uint k) const { return k ? p[k] : w0; } };\n'
            if sin else '')
    src = (msl[:m.start()] + in_t + f'static inline __attribute__((always_inline)) void dm_stage_body({", ".join(body_params)})\n{{\n' +
           (f'    {local}\n' if local else '') + rest)
    # A mesh shader's stage array of SPILL_MIN bytes or more leaves threadgroup memory: 5-16 KB a 32-thread group limited how many groups an Apple GPU held at once (about 0.09 ms a KB per
    # 16k groups on an M3 Pro), and the body ran 20-46 % faster with the array in a per-group device slice (Ocarina of Time's foliage meshes)
    spill = kind == 'ms' and i['threads'] == 32 and SPILL_MIN <= words * 4 <= abi.MESH_SCRATCH_STRIDE
    if spill:
        i['spill'] = 1   # the build writes the reflection's mesh_spill from it: the host binds the scratch buffer at abi.MESH_SCRATCH_SLOT
        src = _device(src)
    call = f'dm_stage_body({", ".join(names + [mem] + (["dm_in"] if sin else []))});'
    # The thread's and the threadgroup's numbers: the kernel's parameters where it has them (an attribute may appear once in a function), else parameters of the wrapper's own
    own = {t[3]: t[2] + ('.x' if t[1] == 'uint3' else '') for t in map(_THREAD.match, params) if t}
    lid, tg = own.get('thread_position_in_threadgroup', 'dm_lid'), own.get('threadgroup_position_in_grid', 'dm_tg')
    extra = [f'uint {v} [[{a}]]' for a, v in (('thread_position_in_threadgroup', 'dm_lid'), ('threadgroup_position_in_grid', 'dm_tg')) if a not in own]
    lay, _ = memory(i)
    thr, pay = i['threads'], i['payload'] + 3 >> 2
    wg, inp, out, prim = lay[0] >> 2, lay[1] >> 2, lay[2] >> 2, lay[3]
    bar = 'mem_flags::mem_device | mem_flags::mem_threadgroup' if spill else 'mem_flags::mem_threadgroup'   # the device slice is ordered by the same barriers
    fence = '    atomic_thread_fence(mem_flags::mem_device, memory_order_seq_cst, thread_scope_device);\n'
    w4 = words // 4
    pay_copy = kind == 'ms' and i['task'] and not pspill
    z_start4 = out // 4 if pay_copy else 0
    z_space = 'device' if spill else 'threadgroup'
    # Vectorized uint4 zeroing (4 words per store); for task-fed meshes without payload spill, skip [0..out-1] since fill writes [0..3] and copies dm_payload.w into [inp..inp+pay-1]
    zero = (f'    for (uint i = {f"{z_start4}u + " if z_start4 else ""}{lid}; i < {w4}u; i += {thr}u) (({z_space} uint4*)&{mem}[0])[i] = uint4(0u);\n' +
            (f'    for (uint i = {w4 * 4}u + {lid}; i < {words}u; i += {thr}u) {mem}[i] = 0u;\n' if words % 4 else ''))
    if spill:
        # The slice (dmsh_abi.h DMSH_MESH_SCRATCH_*): lane 0 takes a ticket and claims the slice at ticket & mask when its flag is free or names a submission that is over, compare-and-swap to
        # this group's tag (a 32-thread group is one SIMD-group on Apple GPUs: lane 0's atomics, broadcast); a slice another group owns costs a new ticket. The entry clears the flag after its
        # last read, so a slice is handed out again only once its group finished (GitHub pull request #2308). A group that claims none in MESH_SCRATCH_TRIES tickets counts itself in the
        # overflow word and draws nothing: it never uses a slice it does not own. The device-scope fences order the previous owner's accesses before this group's and this group's before the
        # next owner's. The slice starts zero as the threadgroup array did: uint4 stores, then the words the vectors do not cover
        h = '(device atomic_uint*)dm_scr'
        flag = f'{h} + {abi.MESH_SCRATCH_FLAGS // 4}u + dm_t'
        start = ('    uint dm_t = ~0u;\n'
                 f'    if ({lid} == 0u)\n    {{\n'
                 f'        uint dm_m = atomic_load_explicit({h} + {abi.MESH_SCRATCH_MASK}, memory_order_relaxed), dm_tag = atomic_load_explicit({h} + {abi.MESH_SCRATCH_TAG}, memory_order_relaxed);\n'
                 f'        uint dm_done = atomic_load_explicit({h} + {abi.MESH_SCRATCH_DONE}, memory_order_relaxed);\n'
                 f'        for (uint dm_k = 0u; dm_k < {abi.MESH_SCRATCH_TRIES}u; dm_k++)\n        {{\n'
                 f'            uint dm_s = atomic_fetch_add_explicit({h} + {abi.MESH_SCRATCH_TICKET}, 1u, memory_order_relaxed) & dm_m;\n'
                 f'            device atomic_uint* dm_f = {h} + {abi.MESH_SCRATCH_FLAGS // 4}u + dm_s;\n'
                 '            uint dm_v = atomic_load_explicit(dm_f, memory_order_relaxed);\n'
                 '            if ((dm_v == 0u || int(dm_done - dm_v) >= 0) && atomic_compare_exchange_weak_explicit(dm_f, &dm_v, dm_tag, memory_order_relaxed, memory_order_relaxed)) { dm_t = dm_s; break; }\n'
                 '        }\n'
                 f'        if (dm_t == ~0u) atomic_fetch_add_explicit({h} + {abi.MESH_SCRATCH_OVER}, 1u, memory_order_relaxed);\n    }}\n'
                 '    dm_t = simd_broadcast_first(dm_t);\n'
                 f'    if (dm_t == ~0u)\n    {{\n        if ({lid} == 0u) dm_out.set_primitive_count(0u);\n        return;\n    }}\n' + fence +
                 f'    device spvUnsafeArray<uint, {words}>& {mem} = *(device spvUnsafeArray<uint, {words}>*)(dm_scr + {abi.MESH_SCRATCH_HEAD}ul + ulong(dm_t) * {abi.MESH_SCRATCH_STRIDE}ul);\n' +
                 zero)
        release = (f'    threadgroup_barrier({bar});\n' + fence +   # every lane has read its outputs
                   f'    if ({lid} == 0u) atomic_store_explicit({flag}, 0u, memory_order_relaxed);\n')
    else:
        start = f'    alignas(16) threadgroup spvUnsafeArray<uint, {words}> {mem};\n' + zero
        release = ''
    head = 'struct dm_payload_t { ulong off; };\n' if pspill else f'struct dm_payload_t {{ uint w[{max(pay, 1)}]; }};\n'
    sig = ', '.join(params + extra + ([f'{"device" if kind == "ts" else "const device"} uint* dm_spill [[buffer({abi.MESH_SPILL_SLOT})]]'] if pspill and (kind == 'ts' or sin) else []))
    draw = f'constant uint* dm_draw [[buffer({abi.MESH_DRAW_SLOT})]]'   # the draw's {count, first}, which the host binds (nvn_geometry.inc mtk_encode)
    scr = f', device uchar* dm_scr [[buffer({abi.MESH_SCRATCH_SLOT})]]' if spill else ''   # the scratch buffer the host binds when the reflection says mesh_spill
    if kind == 'ts':
        store = (f'    if ({tg} >= dm_spill[0]) {{ if ({lid} == 0u) dm_grid.set_threadgroups_per_grid(uint3(0u, 1u, 1u)); return; }}\n'
                 f'    ulong dm_off = 4ul + ulong({tg}) * {slice_w}ul;\n'
                 '    device uint* dm_slice = dm_spill + dm_off;\n'
                 f'    for (uint i = {lid}; i < {pay}u; i += {thr}u) dm_slice[i] = {mem}[{out}u + i];\n'
                 '    threadgroup_barrier(mem_flags::mem_device);\n' + fence +
                 f'    if ({lid} == 0u) dm_payload.off = dm_off;\n') if pspill else f'    for (uint i = {lid}; i < {pay}u; i += {thr}u) dm_payload.w[i] = {mem}[{out}u + i];\n'
        return src + '\n' + head + (
            f'[[object]] void main0({sig}, object_data dm_payload_t& dm_payload [[payload]], mesh_grid_properties dm_grid, {draw})\n{{\n{start}'
            f'    if ({lid} == 0u) {mem}[{wg}] = dm_draw[1] + {tg};\n'
            f'    threadgroup_barrier({bar});\n    {call}\n    threadgroup_barrier({bar});\n' + store +
            f'    if ({lid} == 0u) dm_grid.set_threadgroups_per_grid(uint3(min({mem}[{out + 1}], {METAL_MAX_GRID}u), 1u, 1u));\n}}\n')
    vertex, primitive = i['vertex'], i['primitive']
    max_v, max_p = i['max_v'], i['max_p']
    verts = i.get('verts', 3)
    if verts not in TOPOLOGY: raise ValueError(f'ms: primitive vertex count {verts} is not 1, 2 or 3')
    if max_v > METAL_MAX_VERTICES or max_p > METAL_MAX_PRIMITIVES: raise ValueError(f'ms: {max_v} vertices and {max_p} primitives exceed a Metal mesh')
    v_blocks = max(max(max_v, 1) + BLOCK - 1, 0) // BLOCK
    nsys = i.get('primitive_system', 0)   # fallback when primitive_all is absent
    v_stride, p_stride = max(len(vertex), 1) * BLOCK, max(per_primitive(i), 1) * BLOCK   # words of a vertex or primitive attribute block
    p_out = out + v_blocks * len(vertex) * BLOCK   # per-primitive blocks follow all vertex blocks
    word = lambda comps: [f'{mem}[b + {comps[k] * BLOCK}u]' if comps[k] is not None else None for k in range(4)]
    vm = _members(vertex)
    prim_all = i.get('primitive_all')
    if prim_all is not None:
        pm = {n: [prim_all.index((n, c)) if (n, c) in prim_all else None for c in range(4)] for n in dict.fromkeys(c[0] for c in prim_all if isinstance(c[0], int))}
        vmask = prim_all.index(('sys', 0x3a0)) if ('sys', 0x3a0) in prim_all else None
    else:
        pm = {n: [c + nsys if c is not None else None for c in v] for n, v in _members(primitive).items()}
        vmask = None
    pb = primitive_builtins(i)
    if pm or pb:
        i['prim'] = 1   # the build writes mesh_stage.prim from it: Metal 4 specialization zeros per-primitive outputs, so the host builds this mesh shader's pipelines whole
    # Each output as wide as its pixel shaders can see (_width): what Metal counts against a mesh's 32 KB is the declared outputs, and the float4 of every attribute the SPH names
    # put Ocarina of Time's foliage mesh 626fbf48041cb82b (160 vertices, 26 components written) at 35,840 bytes. A location they read that no SPH enables is padded (0,0,0,1)
    read = (lambda n: reads.get(n, 0)) if reads is not None else (lambda n: None)
    miss = sorted(set(reads or ()) - {n for n in vm if isinstance(n, int)} - set(pm))
    vw = {n: _width(c, read(n)) for n, c in vm.items() if isinstance(n, int)}
    pw = {n: _width(c, read(n)) for n, c in pm.items()}
    mw = {n: _width([None] * 4, read(n)) for n in miss}
    # The position is invariant, as a vertex shader's: a game may draw the same geometry with two mesh shaders and test the second for depth equality
    # (Ocarina of Time draws its foliage with a mesh depth pre-pass and a mesh colour pass with depth EQUAL)
    head += ('struct dm_vertex_t {\n    float4 position [[position, invariant]];\n' +
             ('    float point_size [[point_size]];\n' if 'psiz' in vm else '') +
             ''.join(f'    {_type(w)} a{n} [[user(locn{n})]];\n' for n, w in vw.items()) +
             ''.join(f'    {_type(w)} dm_pad{n} [[user(locn{n})]];\n' for n, w in mw.items()) + '};\n' +
             ('struct dm_prim_t {\n' + ''.join(f'    uint {name} [[{attr}]];\n' for name, attr, _ in pb) + ''.join(f'    {_type(w)} p{n} [[user(locn{n})]];\n' for n, w in pw.items()) + '};\n'
              if pm or pb else '') +
             f'using dm_mesh_t = metal::mesh<dm_vertex_t, {"dm_prim_t" if pm or pb else "void"}, {max_v}, {max_p}, metal::topology::{TOPOLOGY[verts]}>;\n')
    v_block = lambda v: f'{out}u + ({v} / {BLOCK}u) * {v_stride}u + {v} % {BLOCK}u'
    p_block = lambda p: f'{p_out}u + ({p} / {BLOCK}u) * {p_stride}u + {p} % {BLOCK}u'
    sets = ''.join(f'            v.point_size = as_type<float>({word(c)[0]});\n' if n == 'psiz' else
                   f'            v.position = {_value(4, word(c))};\n' if n is None else
                   f'            v.a{n} = {_value(vw[n], word(c))};\n' if isinstance(n, int) else '' for n, c in vm.items()) + \
        ''.join(f'            v.dm_pad{n} = {_value(w, [None] * 4)};\n' for n, w in mw.items())
    psets = ''.join(f'            p.{name} = {mem}[b + {k * BLOCK}u];\n' for name, _, k in pb) + ''.join(f'            p.p{n} = {_value(pw[n], word(c))};\n' for n, c in pm.items())
    if None not in vm: raise ValueError('ms: its SPH enables no position component')

    def entry(name, gl):
        # With a task the payload is the input, its word 0 the workgroup's number among the task's launches, as the hardware leaves it (+0 is not a word the task writes: it starts at +4).
        # Lane 0 is the sole writer of mem[0..3] (and of mem[4] in both the payload copy and the zero loop when pay == 0), so one barrier before dm_stage_body orders all initial writes.
        pay_pad = f'    for (uint i = {inp + pay}u + {lid}; i < {out}u; i += {thr}u) {mem}[i] = 0u;\n' if pay_copy and inp + pay < out else ''
        fill = ((('' if spill else fence) + (f'    dm_in_t dm_in = {{ dm_spill + dm_payload.off, {tg} }};\n' if sin else '') + f'    if ({lid} == 0u) {mem}[{wg}] = {tg};\n') if pspill else
                (f'    for (uint i = {lid}; i < {pay}u; i += {thr}u) {mem}[{inp}u + i] = dm_payload.w[i];\n' + pay_pad +
                 f'    if ({lid} == 0u) {{ {mem}[{wg}] = {tg}; {mem}[1] = 0u; {mem}[2] = 0u; {mem}[3] = 0u; {mem}[{inp}] = {tg}; }}\n')) if i['task'] else f'    if ({lid} == 0u) {mem}[{wg}] = dm_block.first + {tg};\n'
        v_loop = (f'        for (uint n = {lid}; n < {max_v}u; n += {thr}u)\n        {{\n            uint b = {v_block("n")};\n            dm_vertex_t v;\n{sets}' +
                  ('            v.position.z = fma(v.position.z, 0.5, v.position.w * 0.5);\n' if gl else '') +
                  '            dm_out.set_vertex(n, v);\n        }\n')
        p_loop = (f'        for (uint n = {lid}; n < np; n += {thr}u)\n        {{\n            uint b = {p_block("n")};\n            dm_prim_t p;\n{psets}            dm_out.set_primitive(n, p);\n        }}\n'
                  if pm or pb else '')
        # Per-primitive ViewportMask (SPH 0x4f bit 0, attr 0x3a0): Ampere lowers SV_CullPrimitive to ViewportMask = cull ? 0 : 1.
        # Collapsing culled triangles/lines to degenerate vertex 0 drops them before rasterization with zero fragment work.
        if vmask is not None and verts >= 2:
            i_loop = (f'        for (uint n = {lid}; n < np * {verts}u; n += {thr}u)\n        {{\n'
                      f'            uint at = {prim + 4}u + n;\n'
                      f'            uint p = n / {verts}u;\n'
                      f'            uint pb = {p_block("p")};\n'
                      f'            dm_out.set_index(n, {mem}[pb + {vmask * BLOCK}u] != 0u ? (({mem}[at >> 2] >> ((at & 3u) * 8u)) & 0xffu) : 0u);\n        }}\n')
        else:
            i_loop = (f'        for (uint n = {lid}; n < np * {verts}u; n += {thr}u)\n        {{\n            uint at = {prim + 4}u + n;\n            dm_out.set_index(n, ({mem}[at >> 2] >> ((at & 3u) * 8u)) & 0xffu);\n        }}\n')
        return (f'[[mesh]] void {name}({sig}, dm_mesh_t dm_out' + (', const object_data dm_payload_t& dm_payload [[payload]]' if i['task'] else ', const object_data dm_block_t& dm_block [[payload]]') +
                scr + f')\n{{\n{start}{fill}'
                f'    threadgroup_barrier({bar});\n    {call}\n    threadgroup_barrier({bar});\n'
                f'    uint np = min({mem}[{prim >> 2}] >> 24, {max_p}u);\n'
                f'    if ({lid} == 0u) dm_out.set_primitive_count(np);\n'
                f'    if (np > 0u)\n    {{\n{v_loop}{p_loop}{i_loop}    }}\n' + release + '}\n')
    if i['task']: return src + '\n' + head + entry('main0', True) + '\n' + entry('main0_z', False)
    # The object function of a mesh shader with no task: one thread a block of METAL_MAX_GRID workgroups
    head += 'struct dm_block_t { uint first; };\n'
    obj = (f'[[object]] void main0_o(object_data dm_block_t& dm_block [[payload]], mesh_grid_properties dm_grid, uint dm_otg [[threadgroup_position_in_grid]], {draw})\n{{\n'
           f'    uint b = dm_otg * {METAL_MAX_GRID}u;\n    dm_block.first = dm_draw[1] + b;\n'
           f'    dm_grid.set_threadgroups_per_grid(uint3(min(dm_draw[0] - b, {METAL_MAX_GRID}u), 1u, 1u));\n}}\n')
    return src + '\n' + head + entry('main0', True) + '\n' + entry('main0_z', False) + '\n' + obj
