#!/usr/bin/env python3
# The rewrites dmsh_build.py makes in a translated shader's MSL before it compiles it, where Metal or the translator falls short of what the Switch code does: precise
# arithmetic (precise), warp-synchronous shared memory fences (tg_fence), LDSM's barriers ordering device memory (ldsm_barriers), 64-bit products (mul_extended), float atomic adds (float_add_msl), uniform words tested against constants, which the front end would
# fold into switches (uniform_tests), Ampere's HMMA as simdgroup matrices (hmma_msl), shared-memory stores (shared_store_msl), threadgroup memory
# past Metal's limit (tg_spill), one copy of the raw global memory lookup's search (raw_noinline), texture gathers with offsets (gather_offsets), border colours Metal has no sampler state for (border_emu), a pixel shader's depth snapped to
# its position (frag_z_snap), a discarded path's returns without output writes (discard_outputs), multiple conditional discards unified into one branch (discard_unify) and the 0 / -1 mask of a tested bit 0 without its compare (bit0_mask). Functions of the MSL text and the library ABI only, with no build state,
# so tests import them. Part of the translation chain (dmsh_chain.FILES) and of every shader's cache key (dmsh_build.py CODE_FP).
import bisect, collections, itertools, os, re
import dmsh_abi as abi, dmsh_side

# spirv-cross writes the translator's FMin / FMax / FClamp as fast::min / max / clamp, whose result for a NaN operand is the GPU's choice; Maxwell's FMNMX returns the other operand
# and its saturation gives 0, as Metal's precise:: functions (IEEE fmin / fmax) do on every GPU. The M4 Pro's fast ones happen to agree, an A20 Pro's do not: Super Mario Galaxy 2's
# GX lighting takes max(0, NaN) from light directions left at zero, and the half of Mario its fill light faces came out white on the iPhone (GitHub issue 72; vk_shaders.py PRECISE)
def precise(msl): return re.sub(r'\bfast::(min|max|clamp)\(', r'precise::\1(', msl)

TRUNC_CONV = os.environ.get('DMSH_TRUNC_CONV', '1') != '0'   # DMSH_TRUNC_CONV=0 turns trunc_conversion off (in dmsh_build.CODE_FP)
def trunc_conversion(msl, skip=False):   # Metal's float -> int conversion rounds toward zero, so a trunc() whose every use converts drops
    """float _A = trunc(X); whose other uses are only int(_A) / uint(_A) (and swizzles of them), or max(_A, 0.0) read only by uint(), becomes float _A = X;. The same result for every
    input: NaN, inf and out-of-range values saturate the same way with or without the trunc (checked against a model of Maxwell's F2I: T-200 bench v3).
    Not applied to mesh or object (task) stage shaders, nor to the vertex shaders and geometry kernels dmsh_mesh.compose joins into a geometry mesh (the parts are rewritten before
    they are joined, so the skip is on the parts: trunc_skipped): a workaround for a platform limit, not a semantic exception (docs/reference/shaders.md, open). On the M2
    (AGXMetalG14G), OoT's foliage mesh pipeline (object a7f22b4a795ff4d1, mesh f85bb2e8d78b864c, fragment 72fba2ec8558f6d4) kills the GPU compiler service
    (XPC_ERROR_CONNECTION_INTERRUPTED) when this pass removes any one of three of the mesh shader's four int(trunc(x)) truncs (_1132, _1138 or _1142 alone is enough;
    _378 alone is not: t200o12sub); the same pipeline crashed the service in older
    chains without this pass (T-200, nutmeg/t200/o12crash). Unknown: why those three and not the fourth (what the compiler trips on), whether other GPU
    families or later compilers do the same, and whether other games' mesh shaders hit it. Mesh / object shaders are few and the measured gain is in fragment shaders.
    DMSH_TRUNC_CONV=0 (TRUNC_CONV), or skip (trunc_skipped), returns the source as it is."""
    if skip or not TRUNC_CONV: return msl
    L = msl.split('\n')
    def uses(v): return [l for l in L if re.search(r'\b%s\b' % v, l) and not re.match(r'\s*(?:float\d?|half\d?) %s = ' % v, l)]
    for i, l in enumerate(L):
        m = re.match(r'(\s*)(float\d?) (_\d+) = trunc\((.+)\);$', l)
        if not m: continue
        v = m.group(3); U = uses(v); ok = bool(U)
        for u in U:
            conv = len(re.findall(r'\bu?int\d?\(%s(?:\.[xyzw])?\)' % v, u)); mx = len(re.findall(r'\bmax\(%s, 0\.0\)' % v, u))
            if len(re.findall(r'\b%s\b' % v, u)) != conv + mx: ok = False; break
            if mx:
                mm = re.match(r'\s*float\d? (_\d+) = max\(%s, 0\.0\);$' % v, u)
                if not mm: ok = False; break
                w = mm.group(1); W = uses(w)
                if not W or any(len(re.findall(r'\b%s\b' % w, x)) != len(re.findall(r'\buint\d?\(%s(?:\.[xyzw])?\)' % w, x)) for x in W): ok = False; break
        if ok: L[i] = f'{m.group(1)}{m.group(2)} {v} = {m.group(4)};'
    return '\n'.join(L)

def mesh_parts(mesh_pairs): return {k for p in mesh_pairs for k in p}   # the vertex and geometry keys of the (vertex, geometry) pairs composed into meshes, for trunc_skipped
def trunc_skipped(key, mesh_stage, parts):
    """Whether dmsh_build.py leaves trunc_conversion out of shader key: a mesh or object stage shader (mesh_stage), or a part (mesh_parts) of a (vertex, geometry) pair dmsh_build.py
    composes into a mesh (dmsh_chain.mesh_pairs; dmsh_mesh.compose joins the vertex shader's finished source with the geometry shader's lean kernel, both rewritten before they are
    joined). Those parts also serve their non-mesh pipelines, which keep their truncs too: a few shaders, the same output."""
    return bool(mesh_stage) or key in parts

PER_VERTEX_BASE = 64   # the translator's Declarations.PerVertexLocationBase: dm_pv<L>_<v> is at user(locn<64 + 3L + v>), past every attribute's own location
PER_VERTEX_IN = re.compile(r'\n    float4 dm_pv(\d+)_([012]) \[\[user\(locn(\d+)\)(?:, flat)?\]\];')
VERTEX_INDEX = ('first', 'second', 'third')
METAL4 = 'vertex_value<'   # in a source that needs MSL 4.0 (ios_metal.compile)
def per_vertex(msl):
    """A user attribute as each vertex of the triangle holds it, which Ampere's LDTRAM reads in a pixel shader (fragment shader barycentrics: Resident Evil 4's shaders weigh
    the three values with the barycentric coordinates themselves). SPIRV-Cross has no MSL form of SPIR-V's PerVertexKHR, so the translator declares each vertex read as a flat
    input of its own, dm_pv<L>_<v> at user(locn<64 + 3L + v>) (InstEmitAmpereMem ALdTram). Here the reads of attribute L become one vertex_value<float4> at user(locn<L>), which the
    vertex shader's output there feeds, and each read that vertex's get(vertex_index::...): the vertices the [[barycentric_coord]] weights refer to, as on NVIDIA.
    vertex_value is MSL 4.0 (macOS 26, iOS 26): the Mac's deployment target has it, and ios_metal.compile compiles a source using it with -std=metal4.0.
    Raises ValueError when attribute L is also an ordinary input of the shader, which one location cannot be at once (no game known)"""
    found = list(PER_VERTEX_IN.finditer(msl))
    if not found: return msl
    for m in found:
        if int(m[3]) != PER_VERTEX_BASE + 3 * int(m[1]) + int(m[2]): raise ValueError(f'per-vertex input dm_pv{m[1]}_{m[2]} at user(locn{m[3]}), not at the translator\'s location')
    locs = sorted({int(m[1]) for m in found})
    st = re.search(r'\nstruct main0_in\n\{(\n.*?)\n\};', msl, re.S)
    if not st or not all(st.start(1) <= m.start() < st.end(1) for m in found): raise ValueError('per-vertex inputs outside main0_in')
    both = [l for l in locs if re.search(rf'\[\[user\(locn{l}\)', st[1])]
    if both: raise ValueError(f'attribute {both[0]} read both per vertex and as an ordinary input')
    decls = ''.join(f'\n    vertex_value<float4> dm_pv{l} [[user(locn{l})]];' for l in locs)
    out = msl[:found[0].start()] + decls + ''.join(msl[a.end():b.start()] for a, b in zip(found, found[1:])) + msl[found[-1].end():]
    return re.sub(r'\.dm_pv(\d+)_([012])\b', lambda m: f'.dm_pv{m[1]}.get(vertex_index::{VERTEX_INDEX[int(m[2])]})', out)

BIT0_AND = re.compile(r'^[ \t]*(u?int) (_\d+) = ([^;\n]+) & 1u?;$', re.M)
BIT0_LOOSER = re.compile(r'\|\||&&|[|^?,]')   # an operator binding looser than &: `a | b & 1` is a | (b & 1), not bit 0
def bit0_operand(e):   # the left operand outside its parentheses binds at least as tightly as &
    while True:
        f = re.sub(r'\([^()]*\)', '', e)
        if f == e: return not BIT0_LOOSER.search(e)
        e = f
BIT0_TEST = re.compile(r'^[ \t]*bool (_\d+) = (_\d+) != 0u?;$', re.M)
BIT0_MASK = re.compile(r'= (_\d+) \? \(-1\) : 0;')
BIT0_WRITE = re.compile(r'\b(_\d+)\b[ \t]*(?:<<|>>|[-+*/%&|^])?=(?!=)')   # an assignment, plain or compound, a declaration's too
BIT0_OTHER = re.compile(r'(?:\+\+|--)[ \t]*(_\d+)\b|\b(_\d+)[ \t]*(?:\+\+|--)|&(_\d+)\b')   # an increment, or the temporary's address
BIT0_BODY = re.compile(r'^\{\n.*?^\}$', re.M | re.S)   # a function's body: its braces alone in column 0
def bit0_mask(msl):
    """The 0 / -1 mask of a tested bit 0, written from the bit and not from its compare. The translator makes a predicate of `x & 1` twice over: the compare
    `bool b = (x & 1) != 0`, and where the Switch code keeps the predicate in a register, its integer form `b ? -1 : 0`. Where the shader also branches on b the compare has
    two users in the AIR, a sign extension and a branch, and Apple's GPU compiler for the M3 and later (applegpu_g15 and up, macOS 26 and 27) can pick a bit-test jump it has
    no encoding for: `LLVM ERROR: Failed to encode.` under llvm::MCObjectStreamer::emitInstruction, which ends the compiler service while a pipeline with the shader is built
    (XPC_ERROR_CONNECTION_INTERRUPTED). It needs x in a uniform the compiler's per-draw constant program has loaded and no room left there for the test itself, so one
    shader in thousands with the idiom meets it: PRAGMATA's pixel shader c4ac3ca598cea32e (`AND` of a constant buffer word with 1, its predicate kept and branched on).
    With the mask as `-(x & 1)`, the same value, the compare is left with its branch alone. Only a declaration `int a = ... & 1;` with a declaration `bool b = a != 0;`
    counts, neither assigned again (SPIRV-Cross temporaries); b is in scope where the mask is taken, so a is. Other shaders come back as the same object"""
    if ' ? (-1) : 0;' not in msl: return msl
    def body(f):   # one function: SPIRV-Cross numbers its temporaries by function, and the build's extra entry points repeat a body
        src = f[0]
        if ' ? (-1) : 0;' not in src: return src
        bits = {m[2]: m[1] for m in BIT0_AND.finditer(src) if bit0_operand(m[3])}
        tests = {m[1]: m[2] for m in BIT0_TEST.finditer(src) if m[2] in bits}
        writes = collections.Counter(m[1] for m in BIT0_WRITE.finditer(src))   # a temporary written once, in its declaration
        other = {m[1] or m[2] or m[3] for m in BIT0_OTHER.finditer(src)}
        tests = {b: a for b, a in tests.items() if writes[a] == 1 and writes[b] == 1 and a not in other and b not in other}
        def mask(m):
            a = tests.get(m[1])
            if a is None: return m[0]
            return '= -%s;   // bit 0 as a mask (bit0_mask)' % (a if bits[a] == 'int' else 'int(%s)' % a)
        return BIT0_MASK.sub(mask, src) if tests else src
    out = BIT0_BODY.sub(body, msl)
    return out if out != msl else msl

TG_FENCE = 'atomic_thread_fence(mem_flags::mem_threadgroup, memory_order_seq_cst, thread_scope_simdgroup);'
TG_FENCE_FN = re.compile(r'\bvoid dmsh_tg_fence\(\)\s*\{')   # tg_fence looks for the name 'dmsh_tg_fence' before it runs this: a change of the name here is one there too
def tg_fence(src):
    """Warp-synchronous shared memory. Ampere code relies on lockstep warps and leaves the barrier out of small scans (Unreal's GPU radix sort downsweep d032ce5090303e01
    at 0x2eb0: STS / LDS [x-4] / STS / LDS [x-8]); for one thread the load and the earlier store do not alias, so Metal moves the load above the store and reads another
    lane's old value (Orbitals: Niagara's sorted index list wrong every frame, PR #1775). The translator calls dmsh_tg_fence() before each shared memory load that some path
    reaches from a shared memory store with no barrier between (SharedMemoryFence.cs). Its body there is a memory barrier at workgroup scope, which SPIRV-Cross prints as a
    threadgroup-scope fence on every memory (MSL 3.2); here it becomes a simdgroup-scope fence on threadgroup memory, which is the order a warp needs and, not being
    an execution barrier, safe in divergent code. A kernel whose arrays spill to device memory gets the device scope too (tg_spill, after this). The text rule before it put a
    fence after every threadgroup store: 25,108 in 699 of Ocarina of Time's shaders, and Apple's compiler crashed on a foliage mesh pipeline on an M2 (GitHub issue #2481)"""
    if 'dmsh_tg_fence' not in src: return src   # every helper match needs its name; let the pattern check its declaration
    m = TG_FENCE_FN.search(src)
    if not m: return src
    return src[:m.end()] + '\n    ' + TG_FENCE + '\n' + src[block_end(src, m.end() - 1):]

# LDSM's brackets. The translator puts a subgroup barrier before each matrix load's per-lane reads, so that the rows the other lanes stored have landed, and one after, so that
# no lane's next store reaches the rows before every lane has read them (InstEmitAmpereTensor.ALdsm); spirv-cross writes both as simdgroup_barrier(mem_flags::mem_threadgroup).
# On Apple's AGX1 GPUs (M1/M2 applegpu_g13s/g14s and A14-A16 g13p/g14p/g15p; verified with metal-tt 32023.922.4, macOS 27.2.1), Apple's GPU backend emits no hardware barrier
# instruction for simdgroup_barrier(mem_flags::mem_threadgroup) (identical to mem_none) or for simdgroup/threadgroup atomic_thread_fence(mem_threadgroup), so a lane's next
# store into the rows overtakes another lane's in-flight read. Tears of the Kingdom - Switch 2 Edition's movie network, second layer c6c355bcbd668eca (one SIMD group a
# threadgroup, M2 Pro, macOS 27.2.1), run offline on a captured frame: its weight groups stage into the same bytes, and the first input rows' staging follows the last of them;
# at the call sites of the multiplies 450 lane values of 215 threadgroups held, in place of the last group's weights, zero or the input data that staging had just stored there,
# and 23 of those threadgroups wrote their channels 10 and 11 wrong for their whole life (12 of 12 runs wrong, 10 to 29 threadgroups each; the frame as the game ran it: 29,538
# outputs; with the GPU busier every run had nearly every output 1-10 % off). Adding mem_flags::mem_device makes AGX1 emit the 2-byte memory fence `f5 96` at every barrier site
# (without a threadgroup-wide `68 00` barrier or L2 flush; on M3+/A17+ g15s-g17s/g16p-g18p both forms emit zero barrier instructions): 0 of 154 runs wrong (with mem_device alone
# 0 of 26; on the second bracket alone 0 of 61, on the first alone wrong in every run; threadgroup_barrier 0 of 9; a fence after it 8 to 10 of 25 wrong; dispatch time 4.70
# against 4.68 ms). The flag order matches spirv-cross, tg_spill and dmsh_meshstage._device so spilled kernels do not duplicate mem_device. The scope stays the SIMD group's,
# since a threadgroup_barrier is every thread's to reach and a warp may run an LDSM alone. These are the kernel text's: hmma_msl, which runs after this, writes its helper with
# five simdgroup_barrier(mem_flags::mem_threadgroup) calls of its own (three post-read), left as they were since no run showed them failing
LDSM_BARRIER = 'simdgroup_barrier(mem_flags::mem_threadgroup)'
LDSM_BARRIER_DEVICE = 'simdgroup_barrier(mem_flags::mem_device | mem_flags::mem_threadgroup)'
def ldsm_barriers(src):
    """LDSM's brackets order device memory as well: on AGX1 (M1/M2, A14-A16) that emits the hardware memory fence `f5 96` so the barrier waits for in-flight reads (see the note above)"""
    return src.replace(LDSM_BARRIER, LDSM_BARRIER_DEVICE) if LDSM_BARRIER in src else src

# A float add to storage memory whose result nothing reads (RED.F32, InstEmitMemory EmitAtomicAddF32) reaches the MSL as a compare-and-swap loop on the word. Metal has
# atomic_float on device memory (MSL 3.0, which the Mac's and the iPhone's deployment targets both compile at), but the translator cannot ask for it: its storage buffers are uint arrays,
# and a float pointer to one is an OpBitcast that logical addressing forbids, which spirv-cross then writes as a reinterpret_cast of the loaded value, not its address. agl's
# scene analysis adds every thread's value into the same few words, so the loops retried for each other: Ocarina of Time's 6e28359aa3558f61 (one workgroup of 256 threads,
# four words) took 0.25 ms a frame and 1bba09ec4bc8ff67 0.40 ms on a MacBook Air M4, under 0.13 ms each as one atomic_fetch_add; the exposure the same (PR #1930). Only the
# exact loop spirv-cross writes, on the same word for the load and the swap, is replaced: the word and sum are local to the do-block, so its result is read nowhere. The retry flag
# is declared outside the block and may be read later: keep it as false, the only value on normal loop exit. Anything else
# (an add through the memory pool table, a bounded buffer's guarded swap, shared memory, an ATOM whose result is used) stays a loop, which is correct and only slower. test_dmsh_ampere_alu.py FloatRed checks that
# the translator's loop still has this shape
# The add is `old + v`, or spvFAdd(old, v) where the translator marks it exact (XLATE_REDUCED=0): one atomic add has nothing to contract, so both become the native add.
FLOAT_ADD = re.compile(r'(?m)^(?P<ind> *)bool (?P<again>_\d+);\n(?P=ind)do\n(?P=ind)\{\n'
                       r'(?P=ind)    float (?P<old>_\d+) = as_type<float>\((?P<addr>[^\n]*?)\);\n'
                       r'(?P=ind)    float (?P<sum>_\d+) = (?:(?P=old) \+ (?P<val>[^;\n]+)|spvFAdd\((?P=old), (?P<valp>[^;\n]+)\));\n'
                       r'(?P=ind)    uint (?P<want>_\d+) = as_type<uint>\((?P=old)\);\n(?P=ind)    uint (?P<seen>_\d+);\n(?P=ind)    do\n(?P=ind)    \{\n(?P=ind)        (?P=seen) = (?P=want);\n'
                       r'(?P=ind)    \} while \(!atomic_compare_exchange_weak_explicit\(\(device atomic_uint\*\)&(?P<addr2>[^\n]*?), &(?P=seen), as_type<uint>\((?P=sum)\), '
                       r'memory_order_relaxed, memory_order_relaxed\) && (?P=seen) == (?P=want)\);\n'
                       r'(?P=ind)    uint (?P<found>_\d+) = (?P=seen);\n(?P=ind)    (?P=again) = int\((?P=found)\) != as_type<int>\((?P=old)\);\n(?P=ind)\} while \((?P=again)\);\n')
# Same loop on a storage buffer guarded by TranslationFlags.MetalStorageBounds: out of bounds, the load yields 0.0f and the swap returns 0u, so the loop exits without writing
FLOAT_ADD_BOUND = re.compile(r'(?m)^(?P<ind> *)bool (?P<again>_\d+);\n(?P=ind)do\n(?P=ind)\{\n'
                             r'(?P=ind)    bool (?P<c1>_\d+) = (?P<cond1>[^;\n]+);\n'
                             r'(?P=ind)    float (?P<old>_\d+) = as_type<float>\((?P=c1) \? (?P<buf1>\(\*\w+\.\w+\)\._m0)\[(?:(?P=c1) \? (?P<idx1>[^:\n]+) : 0|(?P<bi1>int\((?P=c1)\)))\] : 0u\);\n'
                             r'(?P=ind)    float (?P<sum>_\d+) = (?:(?P=old) \+ (?P<val>[^;\n]+)|spvFAdd\((?P=old), (?P<valp>[^;\n]+)\));\n'
                             r'(?P=ind)    bool (?P<c2>_\d+) = (?P<cond2>[^;\n]+);\n'
                             r'(?P=ind)    uint (?P<want>_\d+) = as_type<uint>\((?P=old)\);\n'
                             r'(?P=ind)    uint (?P<res>_\d+);\n'
                             r'(?P=ind)    if \((?P=c2)\)\n(?P=ind)    \{\n'
                             r'(?P=ind)        uint (?P<seen>_\d+);\n(?P=ind)        do\n(?P=ind)        \{\n(?P=ind)            (?P=seen) = (?P=want);\n'
                             r'(?P=ind)        \} while \(!atomic_compare_exchange_weak_explicit\(\(device atomic_uint\*\)&(?P<buf2>\(\*\w+\.\w+\)\._m0)\[(?:(?P=c2) \? (?P<idx2>[^:\n]+) : 0|(?P<bi2>int\((?P=c2)\)))\], &(?P=seen), as_type<uint>\((?P=sum)\), '
                             r'memory_order_relaxed, memory_order_relaxed\) && (?P=seen) == (?P=want)\);\n'
                             r'(?P=ind)        (?P=res) = (?P=seen);\n'
                             r'(?P=ind)    \}\n(?P=ind)    else\n(?P=ind)    \{\n(?P=ind)        (?P=res) = 0u;\n(?P=ind)    \}\n'
                             r'(?P=ind)    uint (?P<found>_\d+) = (?P=res);\n(?P=ind)    (?P=again) = int\((?P=found)\) != as_type<int>\((?P=old)\);\n(?P=ind)\} while \((?P=again)\);\n')
# Sized storage bindings add a fallback load and compare-and-swap through the same page table.
FLOAT_ADD_SPARSE = re.compile(
    r'(?m)^(?P<ind> *)bool (?P<again>_\d+);\n(?P=ind)do\n(?P=ind)\{\n'
    r'(?P=ind)    bool (?P<c1>_\d+) = (?P<cond>[^;\n]+);\n'
    r'(?P=ind)    float (?P<old>_\d+) = as_type<float>\(dmsh_sparse_storage_load\((?P=c1), (?P<page>[^,\n]+, [^,\n]+), '
    r'(?:(?P=c1) \? (?P<buf>\(\*\w+\.\w+\)\._m0)\[(?:(?P=c1) \? (?P<idx>[^:\n]+) : 0|(?P<bi>int\((?P=c1)\)))\] : 0u'
    r'|select\(0u, (?P<bufs>\(\*\w+\.\w+\)\._m0)\[(?P=c1) \? (?P<idxs>[^:\n]+) : 0\], (?P=c1)\))\)\);\n'
    r'(?P=ind)    float (?P<sum>_\d+) = (?:(?P=old) \+ (?P<val>[^;\n]+)|spvFAdd\((?P=old), (?P<valp>[^;\n]+)\));\n'
    r'(?P=ind)    bool (?P<c2>_\d+) = (?P=cond);\n'
    r'(?P=ind)    uint (?P<want>_\d+) = as_type<uint>\((?P=old)\);\n'
    r'(?P=ind)    uint (?P<new>_\d+) = as_type<uint>\((?P=sum)\);\n'
    r'(?P=ind)    uint (?P<res>_\d+);\n(?P=ind)    if \((?P=c2)\)\s*\{\s*'
    r'uint (?P<seen>_\d+);\s*do\s*\{\s*(?P=seen) = (?P=want);\s*\} while \(!atomic_compare_exchange_weak_explicit\(\(device atomic_uint\*\)&(?P<buf2>\(\*\w+\.\w+\)\._m0)'
    r'\[(?:(?P=c2) \? (?P<idx2>[^:\n]+) : 0|(?P<bi2>int\((?P=c2)\)))\], &(?P=seen), (?P=new), memory_order_relaxed, memory_order_relaxed\) && (?P=seen) == (?P=want)\);\s*'
    r'(?P=res) = (?P=seen);\s*\}\s*else\s*\{\s*'
    r'ulong (?P<a2>_\d+) = dmsh_sparse_storage_address\((?P=page)\);\s*'
    r'uint (?P<result>_\d+);\s*if \((?P=a2) != 0ul\)\s*\{\s*'
    r'uint (?P<seen2>_\d+);\s*do\s*\{\s*(?P=seen2) = (?P=want);\s*\} while \(!atomic_compare_exchange_weak_explicit\(\(device atomic_uint\*\)\(reinterpret_cast<device uint\*>\((?P=a2)\)\), '
    r'&(?P=seen2), (?P=new), memory_order_relaxed, memory_order_relaxed\) && (?P=seen2) == (?P=want)\);\s*(?P=result) = (?P=seen2);\s*\}\s*else\s*\{\s*(?P=result) = 0u;\s*\}\s*'
    r'(?P=res) = (?P=result);\s*\}\n'
    r'(?P=ind)    uint (?P<found>_\d+) = (?P=res);\n(?P=ind)    (?P=again) = int\((?P=found)\) != as_type<int>\((?P=old)\);\n(?P=ind)\} while \((?P=again)\);\n')
# Workaround for Apple's AGX3 GPU compiler defect (AIR-NT 32023.922, GitHub issue #2825): on M5 / M5 Pro (applegpu_g17g / g17s, macOS 26.x) and M5 iPad Pro / iPhone 17 (applegpu_g17g /
# g18p, iOS 26.x), an inline atomic_fetch_add_explicit on a dispatch-uniform device atomic_float* hoists @llvm.agx3.disable.smashing.float into agc.main.constant_program, where GlobalISel
# aborts MTLCompilerService with "cannot select". Calling atomic_fetch_add_explicit through a noinline leaf helper keeps the intrinsic out of the constant program while keeping hardware float atomics.
FLOAT_ADD_HELPER = ('#ifndef DM_ATOMIC_ADD_F32\n#define DM_ATOMIC_ADD_F32\n'
                    'static __attribute__((noinline)) void dm_atomic_add_f32(device atomic_float* p, float v) '
                    '{ atomic_fetch_add_explicit(p, v, memory_order_relaxed); }\n#endif\n')
def float_add_msl(msl):
    if 'atomic_compare_exchange_weak_explicit' not in msl: return msl
    out = FLOAT_ADD.sub(lambda m: m.group(0) if m.group('addr') != m.group('addr2') else
                        f"{m.group('ind')}dm_atomic_add_f32((device atomic_float*)&{m.group('addr')}, {m.group('val') or m.group('valp')});\n"
                        f"{m.group('ind')}bool {m.group('again')} = false;\n", msl)
    def bound_sub(m):
        idx1 = '1' if m.group('bi1') else m.group('idx1')
        idx2 = '1' if m.group('bi2') else m.group('idx2')
        if m.group('cond1') != m.group('cond2') or m.group('buf1') != m.group('buf2') or idx1 != idx2:
            return m.group(0)
        return (f"{m.group('ind')}if ({m.group('cond1')})\n{m.group('ind')}{{\n"
                f"{m.group('ind')}    dm_atomic_add_f32((device atomic_float*)&{m.group('buf1')}[{idx1}], {m.group('val') or m.group('valp')});\n"
                f"{m.group('ind')}}}\n{m.group('ind')}bool {m.group('again')} = false;\n")
    out = FLOAT_ADD_BOUND.sub(bound_sub, out)
    def sparse_sub(m):
        buf = m['buf'] or m['bufs']
        idx = '1' if m['bi'] else (m['idx'] or m['idxs'])
        if buf != m['buf2'] or idx != ('1' if m['bi2'] else m['idx2']): return m[0]
        i, v = m['ind'], m['val'] or m['valp']
        return (f"{i}if ({m['cond']})\n{i}{{\n{i}    dm_atomic_add_f32((device atomic_float*)&{buf}[{idx}], {v});\n{i}}}\n"
                f"{i}else\n{i}{{\n{i}    ulong {m['a2']} = dmsh_sparse_storage_address({m['page']});\n"
                f"{i}    if ({m['a2']} != 0ul) dm_atomic_add_f32(reinterpret_cast<device atomic_float*>({m['a2']}), {v});\n{i}}}\n"
                f"{i}bool {m['again']} = false;\n")
    if 'dmsh_sparse_storage_address' in out: out = FLOAT_ADD_SPARSE.sub(sparse_sub, out)
    if out == msl or '#define DM_ATOMIC_ADD_F32' in out: return out
    head = re.search(r'^using namespace metal;\n', out, re.M)
    if not head: raise ValueError('float_add_msl: no "using namespace metal;" to put dm_atomic_add_f32 after')
    return out[:head.end()] + FLOAT_ADD_HELPER + out[head.end():]

# spirv-cross writes OpUMulExtended / OpSMulExtended as calls of an optnone template, spvMulExtended, as Metal's compiler may fail on an inlined mulhi (spirv_msl.cpp,
# SPVFuncImplMulExtended). The barrier keeps every product a call that is never folded: Switch 2 shaders divide by constants through the high word of a product (Ocarina of Time
# has 348,587 such calls, all scalar uint by a literal, 98% by a power of two), and its NDVE title movie ran 6.9% faster on an M1 Pro with its 5,679 others inline (PR #1741).
# Scalar operands get overloads that take the halves of the 64-bit product, with no mulhi; overload resolution prefers them to the template, and vectors keep the template.
def mul_extended(msl):
    helper = re.compile(r'template<typename T, typename U, typename V>\s*\[\[clang::optnone\]\] T spvMulExtended\(V l, V r\)\s*\{\s*return T\{U\(l \* r\), U\(mulhi\(l, r\)\)\};\s*\}\n')
    found = list(helper.finditer(msl)) if 'spvMulExtended' in msl else []
    if len(found) != 1 or 'spvMulExtended(uint l, uint r)' in msl: return msl
    scalar = ''.join(f'template<typename T, typename U> static inline __attribute__((always_inline)) T spvMulExtended({t} l, {t} r) {{ {w} p = {w}(l) * {w}(r); return T{{U(p), U(p >> 32)}}; }}\n'
                     for t, w in (('uint', 'ulong'), ('int', 'long')))
    return msl[:found[0].end()] + scalar + msl[found[0].end():]

# A read of a game uniform slot at a computed offset, as the translator bounds it (TranslationFlags.MetalUniformBounds, GitHub issue #1860): the value when the slot's bound size
# (the size table, bank DMSH_CBSIZE_BANK) holds its index, else 0, and out of bounds the read's index is row 0, so it stays inside the binding
# (bool _5 = word < size; _5 ? c[_5 ? _3 : 0][_4] : 0.0). Reads at fixed offsets are not bounded in the shader: the host gives a binding shorter than they reach zeros up to there
# (the reflection's "fixed", nvn_mtl.m ub_padded; GitHub issue #2066).
# The translator's bounded read is a load and a choice (OpLoad, then OpSelect: the word is read wherever the size says, and only its value is chosen), but spirv-cross writes OpSelect
# on a scalar as a conditional expression and forwards the load into it, cond ? read : 0, which reads only when the condition holds: Metal's compiler makes a branch, a load inside it
# and a phi of every bounded read (seen in its LLVM IR at -O1 and -O2), where select(0, read, cond) is one load and a select. select_guards writes every bounded read as that select,
# the translator's own meaning.
# The branches are also what an M1's compiler gets wrong (GitHub PR #2127, macOS 26 on an M1 Pro, when reads at fixed offsets were bounded so too): OCTOPATH TRAVELER's tree material
# (pixel shader 040208cd98c2ac2f) wrote a wrong volumetric lightmap word to G-buffer target 5 whenever a tree dither-faded, with every guard true; the lighting made NaN of it and
# depth of field spread that into blue, green and white blocks. Which compiler step fails is not known (the same source was right at -O0, without the guards and with select; not
# seen on newer Macs or an iPhone).
# A bounded read select_guards cannot write as a select is an error (ValueError), so a change in what spirv-cross writes cannot bring the branches back unseen
_GSIZE = r'\(\(\*spvDescriptorSet0\.[a-z]+_c%d\)\._m0\[\d\]\.[xyzw] >> (?:2|4)u\)' % abi.CBSIZE_BANK   # a slot's size in words or vec4 rows
_GZERO = r'0(?:\.0|u)?'
def _gchoice(cond, read):   # cond ? read : 0 as spirv-cross writes it, in parentheses (those after a name or > are a call's) or not as the expression around it needs
    return re.compile('|'.join(form % (n, cond, n, read % n, n, _GZERO) for n, form in
                               ((1, r'(?<![\w>])\((?P<q%d>%s) \? (?P<r%d>%s) : (?P<z%d>%s)\)'), (2, r'(?P<q%d>%s) \? (?P<r%d>%s) : (?P<z%d>%s)(?![\w.])'))))
# The comparisons start with the text "bool ", which re skips to: with \b first it tried them at every character of every source. The lookbehind takes that text in and is the \b
# (no word character before it), so the matches are the same (test_shader_rewrites.py GuardScans)
_GBOOL = re.compile(r'bool (?<!\wbool )(_\d+) = [^;\n]* < %s;' % _GSIZE)   # the condition, a value of its own: the read's index and its choice both use it
_GROW = _gchoice(r'_\d+', r'\(\*spvDescriptorSet0\.[a-z]+_c\d+\)\._m0\[(?P<i%s>_\d+) \? [^\]\n]+ : 0\](?:\[[^\]\n]+\]|\.[xyzw])')
_GLEFT = re.compile(r'%s\) \?' % _GSIZE)
# A bounded storage buffer's read (TranslationFlags.MetalStorageBounds, GitHub issue #2618): the same choice, the word when it lies in the memory the host bound there (the length table,
# bank DMSH_SBLEN_BANK: bool _5 = (uint(idx) + before) < total) else 0, and out of bounds the index is word 0, inside the binding (_5 ? buf[_5 ? idx : 0] : 0u). Written as a select too:
# the load needs no branch, and its words stay plain for wide_loads (dmsh_wide.py)
_STABLE = r'\(\*spvDescriptorSet0\.[a-z]+_c%d\)\._m0\[\d+\]\.[xyzw]' % abi.SBLEN_BANK
_SBOOL = re.compile(r'bool (?<!\wbool )(_\d+) = \(uint\(_\d+\) \+ %s\) < %s;' % (_STABLE, _STABLE))
_SROW = _gchoice(r'_\d+', r'\(\*spvDescriptorSet0\.[a-z]+_s\d+\)\._m0\[(?P<i%s>_\d+) \? [^\]\n]+ : 0\]')
_GNAME = re.compile(r'(?<!\[)\b(_\d+) \?')   # a choice on a name; a read's index has its own, after the bracket
# _GROW, _SROW and _GNAME have no text to skip to (an alternation, a lookbehind), and re tried them at every character of a source with bounded reads. Each is tried only where
# one of its matches can start, found from text every match holds, and the pattern itself decides there: the matches, their order and the result are those of sub and finditer
# (GuardScans)
_GREAD = ' ? (*spvDescriptorSet0.'   # follows the condition of every choice of a read

def _gsub(pat, repl, msl):
    """pat.sub(repl, msl) for a _gchoice pattern: a match starts at its condition, the last _ before a _GREAD, or at the parenthesis before that"""
    k = msl.find(_GREAD)
    if k < 0: return msl
    out, pos, low = [], 0, 0   # copied up to pos; no match starts before low (the end of the last match, or past a _GREAD that began none)
    while k >= 0:
        s = msl.rfind('_', low, k)
        m = (pat.match(msl, s - 1) if s > pos and msl[s - 1] == '(' else None) or (pat.match(msl, s) if s >= 0 else None)
        if m: out += (msl[pos:m.start()], repl(m)); pos = low = m.end()
        else: low = k + 1
        k = msl.find(_GREAD, low)
    out.append(msl[pos:])
    return ''.join(out)

def _gleft(msl, conds):
    """The first match of _GNAME whose name is in conds, or None: a match ends with a " ?" and starts at the last _ before it"""
    k, low = msl.find(' ?'), 0
    while k >= 0:
        s = msl.rfind('_', low, k)
        m = _GNAME.match(msl, s) if s >= 0 else None
        if m and m.group(1) in conds: return m
        low = k + 2; k = msl.find(' ?', low)
    return None

def select_guards(msl):
    if 'spvDescriptorSet0' not in msl: return msl
    bools, sbools = set(_GBOOL.findall(msl)), set(_SBOOL.findall(msl))
    def select(m, conds):
        n = '1' if m.group('q1') else '2'; c = m.group('q' + n)
        if c not in conds or m.group('i' + n) != c: return m.group(0)
        return 'select(%s, %s, %s)' % (m.group('z' + n), m.group('r' + n), c)
    if bools: msl = _gsub(_GROW, lambda m: select(m, bools), msl)
    if sbools: msl = _gsub(_SROW, lambda m: select(m, sbools), msl)
    left = _GLEFT.search(msl)
    conds = bools | sbools   # no condition names: no choice can be left over from one, so only the scan below is skipped (the size test above always runs)
    if not left and conds: left = _gleft(msl, conds)
    if left: raise ValueError('a bounded uniform or storage read is not written as a select: ' + msl[msl.rfind('\n', 0, left.start()) + 1:left.end() + 100].split('\n')[0].strip()[:160])
    return msl

# A game uniform word tested against integer constants, as the translator writes a GLSL switch (Ryujinx's structurizer: one test of the word per case, flags for the fall-throughs,
# the cases nested in each other): bool _5 = as_type<int>((*spvDescriptorSet0.fp_c5)._m0[16].w) != 102. The Metal front end's SimplifyCFG (at -O1 too) folds a chain of blocks
# that each hold only such a test of one value into a switch, whose cases jump into the nested blocks past their joins. Apple's GPU compiler then takes a pixel shader with dozens of
# such switches for hours and tens of gigabytes (applegpu-nt, metal-tt 32023.922): Nintendo Switch Sports Resort's material pixel shader 692008b305ce264f (42 switches) ran past
# 10 minutes and 13 GB alone where it had taken 7 s, and the Mac app's pipeline archive spent 15 hours on four pipelines. The reads were plain since the host pads a short binding
# (select_guards): before that, each read's bounds test sat in the test's block and nothing was folded. Each tested read becomes a volatile load of its word
# (dm_uword), which the front end can neither merge with the next test's nor move out of its block, so no chain is folded; a uniform load per test is less than the bounds test
# each read had then. Only words of the game's uniform slots (c3 and up) tested against a constant more than once: a single test is no chain, and the driver's banks (c0 to c2)
# are left as written, since later rewrites look for their reads (dmsh_entry.vs_base_instance) and the host fills them. Returns the shader unchanged when there are none
_UTEST_READ = r'(u?int)>\((\(\*spvDescriptorSet0\.[a-z]+_c(?:[3-9]|\d\d)\)\._m0\[\d+\])\.([xyzw])\)'   # after as_type<: game slots c3 and up, not the driver's banks
# A literal start lets re skip to casts. The lookbehinds include that consumed prefix, so they still check the characters before the cast; spans and groups stay the same.
# The prefix is written three times, at the start and in both lookbehinds: a change to one is a change to all three (test_shader_rewrites.py UniformMatchScan holds this
# pattern to the one it replaced, match by match)
_UTEST = re.compile(r'as_type<(?:(?<![\w.]as_type<)%s(?= [!=]= -?\d+u?(?![\w.]))|(?<=[!=]= as_type<)%s)' %
                   (_UTEST_READ, _UTEST_READ.replace('(u?int)', '(?P<t2>u?int)').replace(r'(\(\*', r'(?P<r2>\(\*').replace('([xyzw])', '(?P<c2>[xyzw])')))
_UTEST_LEFT = re.compile(r'(?<![\w.])-?\d+u? [!=]= $')
UWORD = ('#ifndef DM_UWORD\n#define DM_UWORD\ntemplate<typename T, int N> static inline __attribute__((always_inline)) T dm_uword(const constant vec<T, N>& v, int i) '
         '{ return ((const volatile constant T*)&v)[i]; }\n#endif\n')
def uniform_tests(msl):
    if 'spvDescriptorSet0' not in msl or 'as_type<' not in msl: return msl
    def parts(m):
        if m.group(1): return m.group(1), m.group(2), m.group(3)
        if not _UTEST_LEFT.search(msl, max(0, m.start() - 16), m.start()): return None   # [!=]= after something other than a constant
        return m.group('t2'), m.group('r2'), m.group('c2')
    found = [(m, p) for m in _UTEST.finditer(msl) for p in [parts(m)] if p]
    tested = collections.Counter(r + c for _, (_, r, c) in found)
    chains = {w for w, n in tested.items() if n > 1}
    if not chains: return msl
    out, at = [], 0
    for m, (t, r, c) in found:
        if r + c not in chains: continue
        out += [msl[at:m.start()], 'as_type<%s>(dm_uword(%s, %d))' % (t, r, 'xyzw'.index(c))]; at = m.end()
    body = ''.join(out) + msl[at:]
    head = re.search(r'^using namespace metal;\n', body, re.M)
    if not head: raise ValueError('uniform tests: no "using namespace metal;" to put dm_uword after')
    return body[:head.end()] + UWORD + body[head.end():]

# Ampere HMMA.16816 with an f16 accumulator (agl's upscaler networks, the NDVE video networks) reaches the MSL as calls of dmsh_hmma16816_f16(lane, block, A0..A3, B0, B1, C0, C1,
# flags, A's LDSM address, A0..A3's offsets, A's row stride, out D1) → D0, the subgroup's 256-word block of the scratch shared memory as the last argument (InstEmitAmpereTensor.AHmma,
# TensorPass, HelperFunctionManager.GenerateHmma16816F16). The translator's body computes D lane by lane from the block; here it becomes simdgroup_matrix code over the same block:
# A row-major (halves 0..255, 16 a row), B transposed (256..383, row n, 16 halves of k, loaded transposed), C / D row-major (384..511, 8 a row). Per HMMA on an M4 Pro: 1.08 ns
# a SIMD-group against 5.4 for the shuffle emulation. TensorPass's flags (constants at each call) let a call skip the block where a matrix is already in the SIMD-group's
# registers: each function that calls the helper holds 8 accumulator slots (acc, two matrices each) and A's four matrices (am) and passes them by reference, so the Metal
# compiler, inlining the helper, keeps them in registers. A chain's accumulator stays in its slot from one call to the next (FlagCSlot / FlagDSlot), a call with the previous
# call's A loads none (FlagAReuse), C = 0 is a multiply (FlagCZero), and A an LDSM read is loaded from shared memory where it read it (FlagADirect: row 0 of matrix i at lane 0's
# row address + offset i, rows stride bytes apart, transposed for .MT88), which leaves the LDSM's own per-lane code unused. That needs the caller's shared memory array: the
# one threadgroup array the calling functions declare besides the scratch, passed as one more argument; with no such array FlagADirect is ignored and A goes through the block.
# Where the LDSM's rows are not strided (agl's NDSR reads their addresses from a table), FlagAGather: each lane copies the 16-byte row whose address it holds into the block,
# where A's register holding that matrix lies, which also leaves the LDSM's per-lane code (four shuffles) unused; on an M4 Pro a chain of such HMMAs took 3.1 ns an HMMA and
# SIMD-group against 6.0, with the same bits (the same array; ignored without it). A that is the D of two earlier calls (a network's next layer, FlagAFromD) is taken from
# the keep slots (dk, 24 pairs) those calls left their D in (FlagDKeep), with no trip through the block; a D used only that way is not written to the registers (FlagDKeepOnly).
# B that is MOVM.MT88 of two registers (FlagBMovm: a layer's activations, transposed for the next) is those registers stored where B goes and loaded without the transpose:
# the same matrix, and the MOVM's per-lane code (two shuffles a lane) goes unused.
# On the NDVE networks of Ocarina of Time's movies (14 dispatches a frame) the frame's compute went from 26.7 to 18.9 ms on an M4 (8 GPU cores)
# (shaders.md, HMMA chains keep their matrices in the SIMD-group)
HMMA_BODY = '''{
    threadgroup uint* s = &%(scr)s[uint(%(blk)s)];
    threadgroup half* h = (threadgroup half*)s;
    const int f = int(%(fl)s), k = ((f >> 8) & 7) * 2, xs = ((f >> 12) & 31) * 2, ys = ((f >> 17) & 31) * 2, ks = ((f >> 22) & 31) * 2;
    const bool areuse = f & 1, cslot = f & 2, dslot = f & 4, czero = f & 8, adirect = %(adirect)s, agather = %(agather)s, afromd = f & 128, dkeep = f & 2048, donly = f & (1 << 27), bmovm = f & (1 << 28);
    const bool btake = bmode >= 0 && (bmode & 1), bfill = bmode >= 0 && !(bmode & 1); const int bk = (bmode >> 1) * 2;
    uint g = uint(%(lane)s) >> 2, t = uint(%(lane)s) & 3;
    if (!areuse && agather) {
        // The row of LDSM matrix lane / 8 whose address this lane holds, 16 bytes, to where A's register that holds that matrix lies (q: A0..A3, rows 8 (q & 1), words 4 (q >> 1))
        const int m = int(uint(%(lane)s) >> 3), r = int(uint(%(lane)s) & 7);
        const int q = int(%(ao0)s) == m ? 0 : int(%(ao1)s) == m ? 1 : int(%(ao2)s) == m ? 2 : 3;
        threadgroup uint* src = %(shm_words)s + (uint(%(aaddr)s) >> 2); threadgroup uint* dst = s + (r + 8 * (q & 1)) * 8 + 4 * (q >> 1);
        const uint w0 = src[0], w1 = src[1], w2 = src[2], w3 = src[3];
        dst[0] = w0; dst[1] = w1; dst[2] = w2; dst[3] = w3;
    } else if (!areuse && !adirect && !afromd) { s[g * 8 + t] = uint(%(a0)s); s[(g + 8) * 8 + t] = uint(%(a1)s); s[g * 8 + 4 + t] = uint(%(a2)s); s[(g + 8) * 8 + 4 + t] = uint(%(a3)s); }
    if (!btake && bmovm) { s[128 + g * 8 + t] = uint(%(bx0)s); s[128 + g * 8 + 4 + t] = uint(%(bx1)s); }   // B = the matrices before MOVM.MT88 as they lie (loaded untransposed below)
    else if (!btake) { s[128 + g * 8 + t] = uint(%(b0)s); s[128 + g * 8 + 4 + t] = uint(%(b1)s); }
    if (!cslot && !czero) { s[192 + g * 4 + t] = uint(%(acc0)s); s[192 + (g + 8) * 4 + t] = uint(%(acc1)s); }
    if (!btake || (!areuse && !adirect && !afromd) || (!cslot && !czero)) simdgroup_barrier(mem_flags::mem_threadgroup);
    if (!areuse && adirect) {
        threadgroup half* x = %(shm_base)s + (int(simd_broadcast(uint(%(aaddr)s), ushort(0))) >> 1);
        const ulong st = ulong(uint(%(astr)s) >> 1); const bool tr = f & 32;
        simdgroup_load(am[0], x + (int(%(ao0)s) >> 1), st, ulong2(0, 0), tr); simdgroup_load(am[1], x + (int(%(ao2)s) >> 1), st, ulong2(0, 0), tr);
        simdgroup_load(am[2], x + (int(%(ao1)s) >> 1), st, ulong2(0, 0), tr); simdgroup_load(am[3], x + (int(%(ao3)s) >> 1), st, ulong2(0, 0), tr);
    } else if (!areuse && afromd) {   // A's rows 0-15 at k 0-7 are call x's D, at k 8-15 call y's
        am[0] = dk[xs]; am[2] = dk[xs + 1]; am[1] = dk[ys]; am[3] = dk[ys + 1];
    } else if (!areuse && agather) {   // each 8 x 8 block holds an LDSM matrix as it lies in memory: transposed for .MT88
        const bool tr = f & 32;
        simdgroup_load(am[0], h, 16, ulong2(0, 0), tr); simdgroup_load(am[1], h + 8, 16, ulong2(0, 0), tr);
        simdgroup_load(am[2], h + 128, 16, ulong2(0, 0), tr); simdgroup_load(am[3], h + 136, 16, ulong2(0, 0), tr);
    } else if (!areuse) {
        simdgroup_load(am[0], h, 16, ulong2(0, 0)); simdgroup_load(am[1], h, 16, ulong2(8, 0)); simdgroup_load(am[2], h, 16, ulong2(0, 8)); simdgroup_load(am[3], h, 16, ulong2(8, 8));
    }
    // C and D in the call's own matrices: a slot is read only for a chain's C (cslot) and written only for its D (dslot). A call outside every chain has slot 0 in its
    // flags (no slot bits); working in acc[0..1] it overwrote the accumulator a chain held there between its two calls (Ocarina of Time's agl_ndsr_vr networks: 2,515 such
    // calls in 30 shaders, dotted rows across fog and light, GitHub issue #1537). The flags are constants at each inlined call, so the copies cost nothing
    // Ampere adds each 8 products to the accumulator and rounds once to f16, k 0-7 then k 8-15 (N_FMA 8 in Khattak and Mikaitis's A100 model, which matches recorded
    // A100 output in 5,000 of 5,000 cases), where simdgroup_half8x8 rounds after every product (2,420 of them). So each block runs in f32 (each product of two halves
    // exact, the sum in order) and its result is rounded to f16 (RNE): an f16 C, the first block's result and D are the only roundings
    // simdgroup_multiply_accumulate takes a float result from half operands and a half C. A lane's thread_elements() are the same two places in a half and a
    // float matrix, so the rounding is two conversions a lane. Rounding through a multiply-accumulate with zero A and B into a half result gives the same bits but
    // made the network twice as slow (NDSR's fa3033d05c0a41d6: 0.59 ms against 0.32 on an M5 Max). dm/gfx/msl/ndve_engine.metal's hmma() rounds the same way
    simdgroup_half8x8 b0, b1, c0, c1;
    simdgroup_float8x8 f0, f1;
    if (btake) { b0 = bm[bk]; b1 = bm[bk + 1]; }
    else { simdgroup_load(b0, h + 256, 16, ulong2(0, 0), !bmovm); simdgroup_load(b1, h + 256, 16, ulong2(8, 0), !bmovm); if (bfill) { bm[bk] = b0; bm[bk + 1] = b1; } }
    if (czero) { c0 = make_filled_simdgroup_matrix<half, 8, 8>(0.0h); c1 = c0; }
    else if (cslot) { c0 = acc[k]; c1 = acc[k + 1]; }
    else { simdgroup_load(c0, h + 384, 8, ulong2(0, 0)); simdgroup_load(c1, h + 384, 8, ulong2(0, 8)); }
    simdgroup_multiply_accumulate(f0, am[0], b0, c0); simdgroup_multiply_accumulate(f1, am[2], b0, c1);
    for (int i = 0; i < 2; i++) { c0.thread_elements()[i] = half(f0.thread_elements()[i]); c1.thread_elements()[i] = half(f1.thread_elements()[i]); }   // the first block's rounding
    simdgroup_multiply_accumulate(f0, am[1], b1, c0); simdgroup_multiply_accumulate(f1, am[3], b1, c1);
    for (int i = 0; i < 2; i++) { c0.thread_elements()[i] = half(f0.thread_elements()[i]); c1.thread_elements()[i] = half(f1.thread_elements()[i]); }
    if (dslot) { acc[k] = c0; acc[k + 1] = c1; simdgroup_barrier(mem_flags::mem_threadgroup); %(d1)s = 0; return 0; }
    if (dkeep) { dk[ks] = c0; dk[ks + 1] = c1; }   // a later call's A (FlagAFromD)
    if (donly) { simdgroup_barrier(mem_flags::mem_threadgroup); %(d1)s = 0; return 0; }
    simdgroup_store(c0, h + 384, 8, ulong2(0, 0)); simdgroup_store(c1, h + 384, 8, ulong2(0, 8));
    simdgroup_barrier(mem_flags::mem_threadgroup);
    uint d0 = s[192 + g * 4 + t], d1 = s[192 + (g + 8) * 4 + t];
    simdgroup_barrier(mem_flags::mem_threadgroup);
    %(d1)s = as_type<%(dt)s>(d1);
    return as_type<%(rt)s>(d0);
}'''

HMMA_ARGS = ['lane', 'blk', 'a0', 'a1', 'a2', 'a3', 'b0', 'b1', 'acc0', 'acc1', 'fl', 'aaddr', 'ao0', 'ao1', 'ao2', 'ao3', 'astr', 'bx0', 'bx1', 'd1']

HMMA_CALL = re.compile(r'\bdmsh_hmma16816_f16\(([^()]*)\)')

TG_ARRAY = re.compile(r'^[ \t]+threadgroup (spvUnsafeArray<uint, \d+>) (\w+);[ \t]*$', re.M)

def split_params(text):   # commas inside template arguments (spvUnsafeArray<uint, N>) do not separate parameters
    params, depth, cur = [], 0, ''
    for ch in text + ',':
        depth += {'<': 1, '>': -1}.get(ch, 0)
        if ch == ',' and depth == 0: params.append(cur.strip()); cur = ''
        else: cur += ch
    return params

BRACE = re.compile(r'[{}]')

FUNC_OPEN = re.compile(r'(?=\n\{\n)')   # where a line holding only a brace starts, overlapping ones included

def block_end(src, start):   # the index of the brace closing the block opened at src[start] (start itself when it is no brace); the regular expression steps from brace to brace
    if start < len(src) and src[start] not in '{}': return start
    depth = 0
    for b in BRACE.finditer(src, start):
        depth += 1 if b.group() == '{' else -1
        if depth == 0: return b.start()
    raise ValueError('dmsh_hmma16816_f16: block not closed')

# Compute loop containment, based on uncraftablexd / FifteenPen's #2254 and computerguy526 / uncraftablexd's #2709. A platform workaround, not the runaway's cause's fix:
# committed GPU work can survive process exit and wedge the Mac (#2664). The per-function budget also counts nested and consecutive loops; legitimate work can exhaust it.
# Only compute is guarded. A GPU-written abort word shortens the submission's other loops; CPU writes to a running kernel were unreliable. Helpers carry the same state, but
# have their own function budget. A loop containing an execution barrier (also through calls) has a fresh private budget, only raises the abort, and never reads it:
# differing work before or inside it must not make threads leave its barriers on different iterations. Cap hits record a loop site separately
# for each kernel, so a kernel shortened by another's abort is not blamed. Source sites are written into the reflection; the host reports hits after completion, once per kernel.
LOOP_CAP = 1 << 18
LOOP_ABORT_EVERY = 1024
_LOOP = re.compile(r'\b(for|while)\s*\(')
_LOOP_COMMENT = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"', re.S)


def compute_loops(msl):
    """(MSL, loop sites): cap compute entry functions and their reachable helpers, carrying the submission's abort and kernel's hit record through callers.
    SPIRV-Cross's function braces stand alone; loop bodies may be compact (the chain's matrix helpers). Other stages and loop-free compute shaders are unchanged."""
    if not re.search(r'^kernel\s+void\s+main0\s*\(', msl, re.M): return msl, []
    fns = []
    for m in FUNC_OPEN.finditer(msl):
        close = m.start() - 1
        if close < 0 or msl[close] != ')': continue
        depth, op = 1, close
        while depth and op:
            op -= 1; depth += (msl[op] == ')') - (msl[op] == '(')
        name = re.search(r'(\w+)\s*$', msl[:op])
        if not name: continue
        start = msl.rfind('\n', 0, op) + 1
        body = m.end() + 2
        end = block_end(msl, body - 1)
        fns.append((name[1], start, op, close, body, end))
    names = {f[0] for f in fns}
    calls = {n: set() for n in names}
    bodies = {n: '' for n in names}
    def code(text): return _LOOP_COMMENT.sub(lambda m: re.sub(r'[^\n]', ' ', m[0]), text)
    for n, _, _, _, b, e in fns: bodies[n] += code(msl[b:e])
    def uses(text, n): return re.search(rf'\b{re.escape(n)}\s*(?:<[^;\n()]*>)?\s*\(', text)
    for n in names: calls[n] = {c for c in names if uses(bodies[n], c)}
    def grow(seed, edges):
        found = set(seed)
        while True:
            more = {n for n in names if edges(n, found)} - found
            if not more: return found
            found |= more
    reach = grow({'main0'}, lambda n, s: any(n in calls[c] for c in s))
    loops = {n for n in reach if _LOOP.search(bodies[n])}
    guarded = grow(loops, lambda n, s: bool(calls[n] & s)) & reach
    if not loops: return msl, []
    if re.search(rf'\[\[buffer\({abi.LOOP_SLOT}\)\]\]', msl): raise ValueError(f'compute buffer {abi.LOOP_SLOT} is taken')
    barriers = grow({n for n in names if re.search(r'\b(?:threadgroup|simdgroup)_barrier\s*\(', bodies[n])}, lambda n, s: bool(calls[n] & s))
    edits, sites = [], []
    def call_edits(text):
        out = []
        for c in guarded:
            for call in re.finditer(rf'\b{re.escape(c)}\s*(?:<[^;\n()]*>)?\s*\(', code(text)):
                tail = dmsh_side._close(text, call.end(), '(', ')')
                if tail < 0: raise ValueError(f'loop containment: unclosed call to {c}')
                out.append((tail - 1, (', ' if text[call.end():tail - 1].strip() else '') + 'dm_loop'))
        return out
    for n, _, op, close, b, e in fns:
        if n not in guarded: continue
        param = 'device dm_loop_state& dm_loop' + (f' [[buffer({abi.LOOP_SLOT})]]' if n == 'main0' else '')
        edits.append((close, close, (', ' if msl[op + 1:close].strip() else '') + param))
        body, conditions = msl[b:e], []
        masked = code(body)
        if n in loops: edits.append((b, b, '\n    uint dm_lg = 0u;'))
        for loop in _LOOP.finditer(masked):
            close = dmsh_side._close(masked, loop.end(), '(', ')') - 1
            if close < 0: raise ValueError(f'loop containment: unclosed condition in {n}')
            lo, hi = loop.end(), close
            if loop[1] == 'for':
                semis = [m.start() for m in re.finditer(';', masked[lo:hi])]
                if len(semis) != 2: raise ValueError(f'loop containment: unknown loop in {n}')
                lo, hi = lo + semis[0] + 1, lo + semis[1]
            after = close + 1
            while after < len(masked) and masked[after].isspace(): after += 1
            before = masked[:loop.start()].rstrip()
            begin = loop.start()
            if loop[1] == 'while' and after < len(masked) and masked[after] == ';' and before.endswith('}'):
                # A do/while: locate its body backwards, including any nested blocks.
                depth, start = 1, len(before) - 1
                while depth and start:
                    start -= 1; depth += (masked[start] == '}') - (masked[start] == '{')
                do = re.search(r'\bdo\s*$', masked[:start])
                if not do: raise ValueError(f'loop containment: no do in {n}')
                begin, end = do.start(), after + 1
                inside = masked[start:len(before)]
            elif after < len(masked) and masked[after] == '{':
                end = block_end(masked, after) + 1
                inside = masked[after:end]
            else:
                end = masked.find(';', after)
                if end < 0: raise ValueError(f'loop containment: no loop body in {n}')
                inside = masked[after:end]
                end += 1
            context = masked[loop.end():close] + inside
            barrier = bool(re.search(r'\b(?:threadgroup|simdgroup)_barrier\s*\(', context)) or any(uses(context, c) for c in barriers)
            site = len(sites) + 1
            sites.append({'site': site, 'function': n, 'line': msl.count('\n', 0, b + loop.start()) + 1, 'barrier': barrier})
            counter = f'dm_lg_b{site}' if barrier else 'dm_lg'
            if barrier:
                edits.extend(((b + begin, b + begin, f'{{ uint {counter} = 0u; '), (b + end, b + end, ' }')))
            check = f'dm_lg_{"cap" if barrier else "go"}({counter}, dm_loop, {site}u)'
            out = body[lo:hi].strip() or 'true'
            for at, text in sorted(call_edits(out), reverse=True): out = out[:at] + text + out[at:]
            edits.append((b + lo, b + hi, f'({out}) && {check} /* dm_loop_site {site}: {n} */'))
            conditions.append((lo, hi))
        # Calls inside conditions were rewritten with their condition; the remaining calls include loop-free wrappers and nested calls in ordinary statements.
        for at, text in call_edits(body):
            if not any(lo <= at <= hi for lo, hi in conditions): edits.append((b + at, b + at, text))
    for a, b, text in sorted(edits, reverse=True): msl = msl[:a] + text + msl[b:]
    head = re.search(r'^using namespace metal;\s*\n', msl, re.M)
    if not head: raise ValueError('loop containment: no metal namespace')
    helper = f'''
struct dm_loop_state
{{
    device atomic_uint* abort;
    atomic_uint hit;
}};
static inline __attribute__((always_inline)) bool dm_lg_cap(thread uint& n, device dm_loop_state& s, uint site)
{{
    if (++n < {LOOP_CAP}u) return true;
    if (n == {LOOP_CAP}u)
    {{
        atomic_fetch_min_explicit(&s.hit, site, memory_order_relaxed);
        atomic_store_explicit(s.abort, 1u, memory_order_relaxed);
    }}
    return false;
}}
// Metal 32023.922 on the M6 can generate a quadratic slowdown when an inline atomic
// load shares a loop with device writes, even before the first poll.
static __attribute__((noinline)) uint dm_lg_read_abort(device atomic_uint* abort)
{{
    return atomic_load_explicit(abort, memory_order_relaxed);
}}
static inline __attribute__((always_inline)) bool dm_lg_go(thread uint& n, device dm_loop_state& s, uint site)
{{
    if (!dm_lg_cap(n, s, site)) return false;
    return (n & {LOOP_ABORT_EVERY - 1}u) != 0u || dm_lg_read_abort(s.abort) == 0u;
}}
'''
    return msl[:head.end()] + helper + msl[head.end():], sites

# B kept in the SIMD-group (hmma_bslots). The lanes hold B in registers and the matrix hardware fills its matrices only from memory: a lane writing its elements through
# thread_elements() from SIMD shuffles (the 8x8 lane layout measured on an M6: lane l holds row (l/16)*4 + (l/2)%4, columns 2(l%2) + 4((l/8)%2) and the next) took a chain of
# calls 1.716 ms against 1.448 through the scratch, and every operand that way 8.9 ms. So B's trip through the block (2 stores, a barrier, 2 loads) cannot get cheaper; it can only
# be left out where it repeats. B's trip is a fifth of a chain whose A and C stay in the SIMD-group (1.147 ms with none, 24 threadgroups of 4 SIMD-groups, as these networks run)
HMMA_COPY = re.compile(r'(?:as_type<\w+>|int|uint|float|half|short|ushort)?\((\w+)\)|(\w+)')

HMMA_DECL = re.compile(r'^[ \t]*(?:const[ \t]+)?[A-Za-z_]\w*(?:<[^<>;]*>)?[ \t]+(\w+)[ \t]*=[ \t]*([^;\n]+);', re.M)

HMMA_WRITE = re.compile(r'\b(\w+)[ \t]*(?:<<|>>|[-+*/%&|^])?=(?!=)|\+\+[ \t]*(\w+)|\b(\w+)[ \t]*\+\+|--[ \t]*(\w+)|\b(\w+)[ \t]*--|&[ \t]*(\w+)')

def hmma_bslots(msl, open_at, end, fcalls, writers):
    """The calls of one function (open_at, end: its braces; fcalls: (match, arguments) in text order) → {call start: slot * 2 (keeps its B) or slot * 2 + 1 (takes it)}.
    Two calls have the same B when their B arguments are the same variables after following copies (x, as_type<T>(x), int(x) ...) down to a variable written once in the function
    and declared at its top level, so that its value is the same everywhere after its declaration. A variable a call writes (an out argument: the helper's D1, an argument of a
    function with a non-const thread reference, one whose address is taken) is written more than once by that count. The first call of a B that stands at the function's top level
    keeps its two matrices in a slot, and the calls of that B after it in the text take them: a statement at the top level runs before everything written after it"""
    body = msl[open_at:end]
    writes = collections.Counter(next(g for g in w.groups() if g) for w in HMMA_WRITE.finditer(body))
    for c, args in fcalls: writes[args[HMMA_ARGS.index('d1')]] += 1
    for name in writers:
        for w in re.finditer(r'\b%s\(' % name, body):
            paren_depth, j = 1, w.end()
            while paren_depth and j < len(body): paren_depth += {'(': 1, ')': -1}.get(body[j], 0); j += 1
            writes.update(re.findall(r'\b[A-Za-z_]\w*\b', body[w.end():j]))
    braces = [(b.start() + open_at, 1 if b.group() == '{' else -1) for b in BRACE.finditer(body)]
    at, depth_after = [p for p, _ in braces], list(itertools.accumulate(d for _, d in braces))
    def depth(pos): k = bisect.bisect_left(at, pos) - 1; return depth_after[k] if k >= 0 else 0   # 1: the function's top level
    decls = {}
    for d in HMMA_DECL.finditer(body): decls.setdefault(d.group(1), (d.group(2).strip(), d.start(1) + open_at))
    def canon(name):
        for _ in range(64):
            if writes[name] != 1 or name not in decls: return None
            init, pos = decls[name]
            m = HMMA_COPY.fullmatch(init)
            inner = m and (m.group(1) or m.group(2))
            if not inner or inner[0].isdigit(): return name if depth(pos) == 1 else None
            name = inner
        return None
    by_b = collections.defaultdict(list)
    for c, args in fcalls:
        k = (canon(args[HMMA_ARGS.index('b0')]), canon(args[HMMA_ARGS.index('b1')]))
        if None not in k: by_b[k].append(c.start())
    modes, slot = {}, 0
    for starts in by_b.values():
        first = next((i for i, st in enumerate(starts) if depth(st) == 1), None)
        if first is None or first == len(starts) - 1: continue
        modes[starts[first]] = slot * 2
        modes.update((st, slot * 2 + 1) for st in starts[first + 1:])
        slot += 1
    return modes

def hmma_msl(msl):
    m = re.search(r'\n(\w+) dmsh_hmma16816_f16\(([^)]*)\)\n\{', msl)
    if not m: return msl
    params = split_params(m.group(2))
    scr = [x for x in params if x.startswith('threadgroup ')]
    plain = [x for x in params if not x.startswith('threadgroup ')]
    if len(scr) != 1 or len(plain) != len(HMMA_ARGS): raise ValueError('dmsh_hmma16816_f16: unexpected parameters ' + m.group(2)[:200])
    def group1(pattern, text, how=re.search):   # the first group of a match the helper's signature must have
        found = how(pattern, text)
        if not found: raise ValueError('dmsh_hmma16816_f16: unexpected parameter ' + text[:100])
        return found.group(1)
    name = lambda x: group1(r'(\w+)$', x)
    v = dict(zip(HMMA_ARGS, [name(x) for x in plain]), scr=name(scr[0]), dt=group1(r'thread (\w+)&', plain[-1], re.match), rt=m.group(1))
    body_end = block_end(msl, m.end() - 1)
    # The calls, and the functions they are in: where each opens its body (a brace at the start of a line), and the shared memory array it declares besides the scratch.
    # A function's opening and end are found once (opens, ends): a network's function holds hundreds of calls in up to 1.8 MB of MSL, and a scan per call took Ocarina of Time's 71 HMMA
    # shaders 578 s of one core. A call's function opens at the last line holding only a brace that ends before the call (overlapping ones included, as rfind would find them)
    opens = [o.start() for o in FUNC_OPEN.finditer(msl)]
    calls, callers, ends = [], {}, {}
    for c in HMMA_CALL.finditer(msl):
        if m.start() <= c.start() <= body_end: continue
        k = bisect.bisect_right(opens, c.start() - 3) - 1
        open_at = opens[k] + 1 if k >= 0 else 0
        if open_at > 0 and open_at not in ends: ends[open_at] = block_end(msl, open_at)
        if open_at <= 0 or ends[open_at] < c.start(): raise ValueError('dmsh_hmma16816_f16: a call outside a function body')
        if open_at not in callers:
            scratch = split_params(c.group(1))[-1]
            arrays = [(t, n) for t, n in TG_ARRAY.findall(msl, open_at, ends[open_at]) if n != scratch]
            callers[open_at] = arrays[0] if len(arrays) == 1 else None
        calls.append((c, open_at))
    if not calls: return msl
    shared = set(callers.values())
    direct = len(shared) == 1 and None not in shared
    writers = {f.group(1) for f in re.finditer(r'\b(\w+)\(([^()]*)\)\s*\{', msl) if re.search(r'\bthread (?!const\b)[\w<>, ]+&', f.group(2)) and f.group(1) != 'dmsh_hmma16816_f16'}
    modes = {}
    for open_at in callers:
        modes.update(hmma_bslots(msl, open_at, ends[open_at], [(c, split_params(c.group(1))) for c, o in calls if o == open_at], writers))
    nb = max([2] + [(v // 2 + 1) * 2 for v in modes.values()])
    extra = (', thread simdgroup_half8x8 (&acc)[16], thread simdgroup_half8x8 (&am)[4], thread simdgroup_half8x8 (&bm)[%d], thread simdgroup_half8x8 (&dk)[48], const int bmode' % nb
             + (', threadgroup %s& dm_shm' % next(iter(shared))[0] if direct else ''))
    v.update(adirect='(f & 16) != 0' if direct else 'false', agather='(f & 64) != 0' if direct else 'false',
             shm_base='(threadgroup half*)&dm_shm[0]' if direct else '(threadgroup half*)nullptr', shm_words='(threadgroup uint*)&dm_shm[0]' if direct else '(threadgroup uint*)nullptr')
    # Edits of the original text, applied from its end: the helper itself, each call's added arguments (the caller's matrices and shared memory), each caller's matrices
    edits = [(m.start(), body_end + 1, '\n%s dmsh_hmma16816_f16(%s%s)\n%s' % (m.group(1), m.group(2), extra, HMMA_BODY % v))]   # spirv-cross has it inlined (always_inline, the line before)
    edits += [(c.end() - 1, c.end() - 1, ', dm_acc, dm_am, dm_bm, dm_dk, %d' % modes.get(c.start(), -1) + (', ' + callers[open_at][1] if direct else '')) for c, open_at in calls]
    edits += [(open_at + 2, open_at + 2, '    simdgroup_half8x8 dm_acc[16], dm_am[4], dm_bm[%d], dm_dk[48];\n' % nb) for open_at in callers]
    for a, b, text in sorted(edits, key=lambda e: e[0], reverse=True):
        msl = msl[:a] + text + msl[b:]
    return msl

# Shared memory byte and half-word stores (STS.U8 / STS.U16, and the bytes a task or mesh shader writes to its stage memory: its primitive indices and count) reach the MSL as calls of
# dmsh_shared_store8_<id> / dmsh_shared_store16_<id>(byte offset, value, the shared memory array) (HelperFunctionManager.GenerateSharedStore). The translator's body is upstream Ryujinx's
# compare-and-swap loop on the word, as SPIR-V has no narrower store into a uint array; Metal's threadgroup memory takes byte stores, so the body becomes one store of the byte or half-word.
# That is the console's store: no atomic, and two lanes writing the same byte leave one of their values. In the loop, the 32 lanes of a mesh shader writing neighbouring bytes contended four
# to a word and retried; Ocarina of Time's foliage mesh shaders (ten such stores a lane) took 8.3-8.6 ms of GPU a frame on an M3 Pro (shaders.md, Stage memory byte stores through a
# compare-and-swap loop). The narrow pointer aliases the uint array for the compiler's type-based alias analysis (uchar, and the may_alias ushort, are "omnipotent char"), so the word loads
# around the store keep their order. tg_spill later turns the address space to device with the rest of the function
SHARED_STORE = re.compile(r'\nvoid (dmsh_shared_store(8|16)_\d+)\(([^)]*)\)\n\{')

SHARED_ALIAS = 'typedef ushort __attribute__((may_alias)) dm_ushort_alias;   // a half-word that may alias the shared memory\'s words (see shared_store_msl)\n'

def shared_store_msl(msl):
    if 'dmsh_shared_store' not in msl: return msl
    found = list(SHARED_STORE.finditer(msl))
    if not found: raise ValueError('dmsh_shared_store: no definition of the expected form')
    out, at = [], 0
    for m in found:
        params = split_params(m.group(3))
        scalar = [re.fullmatch(r'thread const u?int& (\w+)', p) for p in params[:2]]
        arr = re.fullmatch(r'(threadgroup|device) spvUnsafeArray<uint, \d+>& (\w+)', params[2]) if len(params) == 3 else None
        if not arr or not scalar[0] or not scalar[1]: raise ValueError('dmsh_shared_store: unexpected parameters ' + m.group(3)[:160])
        off, val = scalar[0].group(1), scalar[1].group(1)
        space, mem = arr.groups()
        store = (f'(({space} uchar*)&{mem}[0])[uint({off})] = uchar(uint({val}));' if m.group(2) == '8' else
                 f'(({space} dm_ushort_alias*)&{mem}[0])[uint({off}) >> 1u] = ushort(uint({val}));')   # a half-word store is aligned (Maxwell faults on a misaligned one)
        out.append(msl[at:m.end()] + '\n    ' + store + '\n')
        at = block_end(msl, m.end() - 1)
    out.append(msl[at:])
    src = ''.join(out)
    if any(m.group(2) == '16' for m in found):
        u = src.find('using namespace metal;\n')
        if u < 0: raise ValueError('dmsh_shared_store: no using namespace metal')
        u += len('using namespace metal;\n'); src = src[:u] + SHARED_ALIAS + src[u:]
    return src

# A compute shader's local size as the kernel's [[max_total_threads_per_threadgroup]]. A Metal compute pipeline's maxTotalThreadsPerThreadgroup is not fixed at 1,024: on GPUs without
# Dynamic Caching (the M1 and M2, applegpu_g13* / g14*, and the iPhone GPUs of their generation) it falls with the registers the kernel's code takes, 1,024 threads at up to 52 32-bit
# registers, 512 at up to 104, 384 at 128, and the GPU compiler chooses the registers without knowing the size the host will dispatch. The host dispatches the Switch shader's own local size
# (nvn_mtl.m), so a kernel compiled past that size's budget gets a dispatch larger than its pipeline allows, which runs no invocation: Ocarina of Time's froxel light injection 9ed48d1011f1b48b
# (8x8x8) took 128 registers on applegpu_g14g once its 195 uniform reads at computed offsets were bounded as selects (918e9f34) and 104, exactly the 512-thread budget, as plain reads, and its
# 128x72x96 volumes stayed zero on M2s, so the forest haze was gone (issue #2425); on the M3 and later (g15 / g16) every size up to 1,024 fits and the code is the same with the attribute.
# With it, the compiler fits the kernel to the size (spilling where it must), as it does for a pipeline descriptor's maxTotalThreadsPerThreadgroup. Only sizes above 384 get it: 128
# registers, the most a thread has, still allow 384, so no smaller size can be refused, and on g13 / g14 the attribute changes the code of most kernels that already fit (a 64-thread kernel's
# registers and spill go down a little), which those sizes are left out of. The line goes before the kernel's, which tools match at the start of a line. local: the translator's [x, y, z];
# a missing or out-of-range size leaves the shader as it is
MAX_THREADS = 1024   # Metal's limit for a compute threadgroup on every Apple GPU
ALWAYS_FITS = 384   # threads a pipeline allows at the most registers a thread can take (128) on g13 / g14

def max_threads(msl, local):
    if not local or len(local) != 3 or any(not isinstance(v, int) or v < 1 for v in local): return msl
    n = local[0] * local[1] * local[2]
    if n <= ALWAYS_FITS or n > MAX_THREADS or '[[max_total_threads_per_threadgroup(' in msl: return msl
    return re.sub(r'^(kernel void main0\()', '[[max_total_threads_per_threadgroup(%d)]]\n\\1' % n, msl, count=1, flags=re.M)

# Compute shared memory past Metal's limit: Apple's GPUs give a kernel 32 KB of threadgroup memory (maxThreadgroupMemoryLength), and Metal refuses a pipeline that declares more, while Ampere
# gives up to 100 KB. Mario Kart World's DrivePassShaderDefault has 168 compute shaders of 48 KB (spvUnsafeArray<uint, 12288>), seven of them run on the way to the first race; refused, their
# dispatches were skipped. Such a kernel takes its threadgroup arrays from a device buffer the host binds (abi.TG_SLOT): one slice of the arrays' total per workgroup, at the workgroup's index in
# the whole grid, so no two workgroups of a dispatch share one (the host sizes the buffer from the grid: nvn_mtl.m dispatch). A slice index modulo 512 shared them: Apple's GPUs start workgroups in
# no order, and an M6 ran groups 512 apart at the same time from 1,024 groups up (shaders.md, Compute shared memory past 32 KB). Its threadgroup barriers order device memory too, and threadgroup
# atomics become device atomics. Returns the shader and the bytes per workgroup (0: unchanged)
TG_DECL = re.compile(r'^([ \t]*)threadgroup (spvUnsafeArray<(\w+), (\d+)>|\w+) (\w+)(?:\[(\d+)\])?;[ \t]*$', re.M)

TG_BYTES = {'uint': 4, 'int': 4, 'float': 4, 'uint2': 8, 'int2': 8, 'float2': 8, 'uint3': 16, 'int3': 16, 'float3': 16, 'uint4': 16, 'int4': 16, 'float4': 16,
            'half': 2, 'short': 2, 'ushort': 2, 'half2': 4, 'half4': 8, 'char': 1, 'uchar': 1}

def tg_spill(msl):
    m = re.search(r'\bkernel\s+void\s+main0\s*\(', msl)
    if not m: return msl, 0
    decls, total = [], 0
    for d in TG_DECL.finditer(msl, m.end()):
        elem = d.group(3) or d.group(2); n = int(d.group(4) or d.group(6) or 1)
        if elem not in TG_BYTES: raise ValueError(f'threadgroup array of {elem}')
        decls.append((d, total)); total += (TG_BYTES[elem] * n + 15) & ~15
    if total <= abi.TG_MAX: return msl, 0
    depth = 1; i = m.end()   # the parameter list's end: its attributes hold parentheses ([[buffer(0)]])
    while depth: depth += {'(': 1, ')': -1}.get(msl[i], 0); i += 1
    sig_end = i - 1
    params = msl[m.end():sig_end]
    g = re.search(r'uint3 (\w+) \[\[threadgroup_position_in_grid\]\]', params)
    gid = g.group(1) if g else 'dm_tgid'
    add = ('' if g else ', uint3 dm_tgid [[threadgroup_position_in_grid]]') + f', uint3 dm_ntg [[threadgroups_per_grid]], device uchar* dm_tg [[buffer({abi.TG_SLOT})]]'
    out, at = [], 0
    for k, (d, off) in enumerate(decls):
        out.append(msl[at:d.start()])
        t = d.group(2) + (f'[{d.group(6)}]' if d.group(6) else '')
        if k == 0: out.append(f'{d.group(1)}ulong dm_tgbase = ((ulong({gid}.z) * dm_ntg.y + {gid}.y) * dm_ntg.x + {gid}.x) * {total}ul;\n')   # in 64 bits: past 87,381 workgroups of 48 KB the byte offset takes more than 32
        if d.group(6): out.append(f'{d.group(1)}device {d.group(2)} (&{d.group(5)})[{d.group(6)}] = *(device {d.group(2)} (*)[{d.group(6)}])(dm_tg + dm_tgbase + {off});')
        else: out.append(f'{d.group(1)}device {t}& {d.group(5)} = *(device {t}*)(dm_tg + dm_tgbase + {off});')
        at = d.end()
    out.append(msl[at:])
    src = ''.join(out)
    e = src.index(params, m.start()) + len(params)
    src = src[:e] + add + src[e:]
    lines = src.split('\n')
    for n, ln in enumerate(lines):   # the rest of the address space (helper parameters, atomics); the array template's own threadgroup overloads stay
        if 'operator [] (size_t pos)' in ln: continue
        ln = re.sub(r'\bthreadgroup\b(?=\s)', 'device', ln)
        ln = re.sub(r'(?<!mem_device \| )mem_flags::mem_threadgroup\b', 'mem_flags::mem_device | mem_flags::mem_threadgroup', ln)
        lines[n] = ln
    return '\n'.join(lines), total

# textureGatherOffsets: spirv-cross's spvGatherConstOffsets passes coffsets[i] from a loop to gather(), whose offset Metal takes only as a constant expression. At -O1 the loop stays and
# the compiler takes it anyway: the gathers then read texels at offsets that differ between lanes and between runs, with no error. agl's NDSR upscaler builds its input tile this way, so
# some of its lanes saw zeros and the network drew dotted rows in smooth areas of the picture (the same frame, three pictures). Each call becomes its four gathers, offsets written out.
# Offsets that form a 2x2 square (b, b+(1,0), b+(0,1), b+(1,1), in any order) take one gather at b instead: each offset's texel is the (i0, j0) corner of its own footprint, and with
# integer offsets those corners are the four texels of b's footprint, each wrapped on its own either way (Metal's order: x (i0, j1), y (i1, j1), z (i1, j0), w (i0, j0)). agl's NDSR
# networks build their input tile from such squares: 27 of Ocarina of Time's 32 shaders with gather offsets, all compute, 3 to 15 squares each
GATHER_QUAD = {(0, 0): 'w', (1, 0): 'z', (0, 1): 'x', (1, 1): 'y'}

def gather_quad(off):
    """off: the four offsets as written (int2(a), int2(a, b)) → (the square's corner b as MSL, the swizzle that puts its texels in the offsets' order), or None"""
    xy = []
    for o in off:
        m = re.fullmatch(r'int2\(\s*(-?\d+)\s*(?:,\s*(-?\d+)\s*)?\)', o)
        if not m: return None
        xy.append((int(m.group(1)), int(m.group(2) if m.group(2) is not None else m.group(1))))
    bx, by = min(x for x, _ in xy), min(y for _, y in xy)
    rel = [(x - bx, y - by) for x, y in xy]
    if sorted(rel) != sorted(GATHER_QUAD): return None
    return f'int2({bx}, {by})', ''.join(GATHER_QUAD[r] for r in rel)

# A raw global access's pool table lookup (GlobalToStorage TryGenerateRawStorageOp) checks the entry it chose last at the access and, past it, calls dmsh_raw_find (GetRawFindFunction:
# the chunk's hint, a binary search), one function per shader that the translator names. spirv-cross writes every function always_inline (it ignores SPIR-V's DontInline), so with the
# access helpers inlined Metal's compiler built a copy of the search at every access: Ocarina of Time's foliage mesh shader 3439aaa071d868ae makes 141, and its task / mesh pipeline
# took 1.9 s to compile cold on an M2 Air (25 s for the route's 54 at the first start), while the GPU waited at its first draw (Native mesh pipelines compiled at their first draw).
# Written noinline, it is one function the misses branch to. Only the search: the last entry's check and the access stay inline, since keeping the whole access helper apart
# put the last entry and the vector words behind the call at every access (2.5 ms of a 15 ms frame on an M4 Pro)
# Workaround for Apple's M1/M2 mesh compiler: some mesh programs calling this helper crash in MachineOperand::setReg. Keep the search inline in every final mesh library,
# including one composed from vertex/geometry sources already rewritten noinline. Other stages retain one search; the compiler defect itself remains open.
RAW_FIND = re.compile(r'\nstatic (?:inline __attribute__\(\(always_inline\)\)|__attribute__\(\(noinline\)\))\n(\w+ dmsh_raw_find\w*\()')
def raw_noinline(msl, stage='cs'):
    attr = 'inline __attribute__((always_inline))' if stage == 'ms' else '__attribute__((noinline))'
    return RAW_FIND.sub(lambda m: '\nstatic ' + attr + '\n' + m.group(1), msl) if 'dmsh_raw_find' in msl else msl

# Workaround for Apple's M1/M2 (G13/G14) Metal backend (#3524): a two-entry raw global memory helper that reads and writes its 10 or 12 caller-owned cache words
# directly through thread uint& parameters renders wrong addresses once inlined on G13/G14 (Ocarina of Time's flat distant trees ac2f3feb11427426 / f85bb2e8d78b864c
# and cream flower tips 4c7d6be5a7717c8d), regardless of Slot A/B declaration order (49406fa83 alone still failed on M2 Pro). Copying the cache references to local uints
# on helper entry and writing them back before every return keeps the exact same semantics and 2-entry cache while changing LLVM SROA PHI promotion order so the helper-local
# delta/skip PHIs precede the cache PHIs, which renders clean on M2 Pro. dmsh_raw_base (the coalescer, skipped on task/mesh stages) is left untouched.
RAW_CACHE_HELPER = re.compile(
    r'(?m)^(int|uint|float|void) (\w+)\(([^)\n]*\b(?:const )?device \w+& \w+(?:, (?:const )?device \w+& \w+)*(?:, thread uint& _\d+){10,12}[^)\n]*)\)\n\{\n'
)
def raw_cache_by_value(msl):
    if 'dmsh_raw_find(' not in msl: return msl
    out, pos = [], 0
    for m in RAW_CACHE_HELPER.finditer(msl):
        if m.group(2).startswith('dmsh_raw_base') or m.start() < pos: continue
        end = msl.index('\n}\n', m.end()) + 1
        body = msl[m.end():end]
        if 'dmsh_raw_find(' not in body: continue
        refs = re.findall(r'thread uint& (_\d+)', m.group(3))
        if len(refs) not in (10, 12): continue
        head = m.group(0)
        for r in refs: head = re.sub(r'thread uint& ' + r + r'\b', 'thread uint& p' + r, head)
        back = ' '.join(f'p{r} = {r};' for r in refs)
        new_body = re.sub(r'(?m)^(\s+)return\b', rf'\1{back}\n\1return', body)
        if m.group(1) == 'void':
            tail_lines = [ln.strip() for ln in new_body.splitlines() if ln.strip()]
            if not tail_lines or not tail_lines[-1].startswith('return'):
                new_body = new_body + f'    {back}\n'
        out.append(msl[pos:m.start()] + head + ''.join(f'    uint {r} = p{r};\n' for r in refs) + new_body)
        pos = end
    return ''.join(out) + msl[pos:]

# Sized sparse storage helpers (Instructions.cs EmitSparseStorageHelpers): spirv-cross writes every SPIR-V function always_inline, ignoring SPIR-V's FunctionControlMask.
# Forcing always_inline expands thousands of CFG diamonds into main0 on large loop-heavy shaders (Mario Kart World 1.8.0 a92b80b99ab276b9: 2,396 loads), hanging Apple's
# Metal frontend (metalfe-32023.922.4) in LICMPass / MemorySSAUpdater::getPreviousDefRecursive (GitHub issue #3661). Dropping always_inline to plain static lets LLVM inline
# the helper on normal shaders while keeping giant shaders outlined. Keep always_inline on mesh shaders to avoid Apple's M1/M2 MachineOperand::setReg crash (same as raw_noinline).
# Gate the sparse page-table fallback behind dm_sparse_off (abi.SPARSE_OFF_FC): when the host specializes dm_sparse_off = true (every bounded storage binding fits in its direct
# Metal buffer), each helper folds to a trivial return and LLVM eliminates every call and page-table branch (Witcher 3 Switch 2 9d12b8f75054a4a2: 244 calls, ~2.75x faster on M6).
SPARSE_LIVE_FC = (f'constant bool dm_sparse_off [[function_constant({abi.SPARSE_OFF_FC})]];\n'
                  'constant bool dm_sparse_live = !is_function_constant_defined(dm_sparse_off) || !dm_sparse_off;\n')
SPARSE_STORAGE_HELPER = re.compile(
    r'\nstatic(?: inline __attribute__\(\(always_inline\)\))?\n'
    r'(\w+ dmsh_sparse_storage_(load|store|address)\(([^)]*)\)\n\{\n)'
)
def sparse_storage_inline(msl, stage='cs'):
    if 'dmsh_sparse_storage_' not in msl: return msl
    attr = ' inline __attribute__((always_inline))' if stage == 'ms' else ''
    def sub(m):
        head, kind, params = m.group(1), m.group(2), m.group(3)
        end = m.end()
        if msl[end:end + 28].lstrip().startswith('if (!dm_sparse_live)'):
            return '\nstatic' + attr + '\n' + head
        if kind == 'load':
            parts = [p.strip() for p in params.split(',')]
            ret = parts[-1].split()[-1] if len(parts) >= 4 else '0u'
            guard = f'    if (!dm_sparse_live) return {ret};\n'
        elif kind == 'store':
            guard = '    if (!dm_sparse_live) return;\n'
        else:
            guard = '    if (!dm_sparse_live) return 0ul;\n'
        return '\nstatic' + attr + '\n' + head + guard
    out = SPARSE_STORAGE_HELPER.sub(sub, msl)
    if 'dm_sparse_off' not in out:
        k = out.index('\n', out.index('using namespace metal;')) + 1
        out = out[:k] + SPARSE_LIVE_FC + out[k:]
    return out

# Work around SIGBUS in Apple's mesh backend at the macOS 26.6 minimum (issue #2825).
# Keep SPIRV-Cross helpers with subgroup inputs out of line. Ordinary inlining can still crash on these helpers.
# SPIRV-Cross hands those inputs to helpers by reference (thread uint& gl_SubgroupInvocationID). Once out of line, Apple's backend (-O1 and up, 26.6 and 27.0 minimums)
# reads gl_SubgroupInvocationID through that reference as one value for the whole SIMD group when one noinline helper passes it on to another: Ocarina of Time's
# scan helpers then gave every lane the same exclusive prefix sum, its mesh shaders wrote out of their groups and the GPU hung or faulted after loading a save.
# Pass them by value: they are SPIR-V Input builtins, never written, so a copy has the same meaning.
MESH_SUBGROUP_HELPER = re.compile(r'(?m)^static inline __attribute__\(\(always_inline\)\)(?=\n\w+ \w+\([^\n]*\bgl_Subgroup\w*\b)')
MESH_SUBGROUP_REF = re.compile(r'\bthread (\w+)& (gl_Subgroup\w+)\b')
def mesh_subgroup_noinline(msl):
    return MESH_SUBGROUP_REF.sub(r'\1 \2', MESH_SUBGROUP_HELPER.sub('static __attribute__((noinline))', msl))

GATHER4 = 'template<typename T> static inline __attribute__((always_inline)) vec<T, 4> dm_gather4(T a, T b, T c, T d) { return vec<T, 4>(a, b, c, d); }\n'

def gather_offsets(msl):
    if 'spvGather' not in msl: return msl   # both gather helper names need this prefix
    if not re.search(r'\bspvGather(Compare)?ConstOffsets\(spvDesc|= spvGather(Compare)?ConstOffsets\(', msl): return msl
    arrays = {}
    for m in re.finditer(r'\bconstant spvUnsafeArray<int2, 4> (\w+) = spvUnsafeArray<int2, 4>\(\{ (.*?) \}\);', msl):
        off = re.findall(r'int2\([^()]*\)', m.group(2))
        if len(off) != 4: raise ValueError('gather offsets: unexpected array ' + m.group(0)[:120])
        arrays[m.group(1)] = off
    out, i = [], 0
    for m in re.finditer(r'\bspvGather(Compare)?ConstOffsets\((?=[^)]*?\w)', msl):
        if m.start() < i or msl[m.end():m.end() + 6] == 'const ': continue   # the wrappers' own definitions
        depth, args, cur, j = 1, [], '', m.end()
        while depth:
            ch = msl[j]; j += 1
            depth += {'(': 1, ')': -1}.get(ch, 0)
            if depth == 0 or (ch == ',' and depth == 1): args.append(cur.strip()); cur = ''
            else: cur += ch
        cmp = bool(m.group(1)); base = 3 if cmp else 4
        if len(args) <= base or args[2] not in arrays: raise ValueError('gather offsets: unexpected call ' + msl[m.start():j][:160])
        tex, smp, off, rest = args[0], args[1], arrays[args[2]], ', '.join(args[base:])
        tail = '' if cmp else ', ' + args[3]
        fn = 'gather_compare' if cmp else 'gather'
        quad = gather_quad(off)
        if quad: out += [msl[i:m.start()], f'({tex}.{fn}({smp}, {rest}, {quad[0]}{tail}).{quad[1]})']
        else: out += [msl[i:m.start()], 'dm_gather4(' + ', '.join(f'{tex}.{fn}({smp}, {rest}, {o}{tail}).w' for o in off) + ')']
        i = j
    out.append(msl[i:])
    msl = ''.join(out)
    if 'dm_gather4(' not in msl: return msl
    k = msl.index('\n', msl.index('using namespace metal;')) + 1
    return msl[:k] + GATHER4 + msl[k:]

# Border colours: Maxwell's sampler takes any RGBA border colour, Metal's only transparent black, opaque black or opaque white, and the host's sampler gets the nearest of them
# (nvn_border.h). A filtered sample is linear in the border colour, r = Σ w·texel + w_border·B, so two samples through samplers that differ only in their border colour give the rest:
# with Metal colours Bn (the sampler) and Bw (its twin), r = s_n + (s_w - s_n)·k, k = (B - Bn) / (Bw - Bn) per channel. Each sampler member a shader samples gets a twin member
# <member>_w and a bit in the block the shader reads (abi.KIND_BORDER: a mask word, then k per bit); the host sets the bit only for a sampler whose colour Metal lacks and whose wrap
# mode reaches the border, so every other sample costs a uniform branch and the twin sample runs only there. Tears of the Kingdom's grass bend map (ff9def5b3c418851) samples the
# previous map with clamp-to-border and border 0.5 (upright): read as transparent black, every row that scrolled in flattened the grass. Samples through sampler arrays, compares
# and gathers keep the nearest Metal colour
BORDER_HELPERS = f'''
struct dm_border_t {{ uint mask; float4 k[{abi.BORDER_SAMPLERS}]; }};
static inline __attribute__((always_inline)) float4 dm_bmix(float4 r, float4 w, float4 k) {{ return r + (w - r) * k; }}
static inline __attribute__((always_inline)) float dm_bmix(float r, float w, float4 k) {{ return r + (w - r) * k.x; }}
template<typename V, typename T, typename... A> static inline __attribute__((always_inline)) V dm_bs(V r, constant dm_border_t* b, uint i, T t, sampler w, A... a)
{{
    if (DM_BORDER_LIVE && (b->mask >> i & 1u)) r = dm_bmix(r, t.sample(w, a...), b->k[i]);
    return r;
}}
'''

# The corrections also depend on the function constant abi.BORDER_FC: the host sets it (true: off) for a pipeline whose draw or dispatch binds no sampler with a twin, the usual case,
# and the twin samples are compiled out with the registers they kept live. A uniform branch still costs them: Ocarina of Time's 1080p material passes spilled 300-400 bytes a thread,
# 1.5 ms of a 26.7 ms frame on a MacBook Air M4, and its kernels, NDSR's network among them, 0.25 ms more (PR #1929); Splatoon Raiders' c0ae76e0ca76b574 spilled 592 bytes a thread
# and none without them (PR #1203). A pipeline the host does not specialize leaves the constant undefined: every sample corrects as its bit says
BORDER_LIVE_FC = (f'constant bool dm_border_off [[function_constant({abi.BORDER_FC})]];\n'
                  'constant bool dm_border_live = !is_function_constant_defined(dm_border_off) || !dm_border_off;\n#define DM_BORDER_LIVE dm_border_live\n')

# T-204 RS1 (Cardamom's family review; Nutmeg, chain side; Paprika, host side). Ryujinx's render scaling reads the support buffer's table _m5[i].x: the scaled texelFetch helper
# compares |scale| with 1.0 and returns the coordinate unscaled when equal, and fragment shaders divide gl_FragCoord by _m5[0].x. This host never scales: nvn_mtl.m's support-buffer
# fill writes 1.0 into all 73 entries (render_scale_off), and nothing else writes them (dmsh_fetch.py relies on it too). Under the function constant abi.RSCALE_FC, which the host
# sets beside that fill, each read becomes the constant 1.0, so the helper returns its coordinate and x / 1.0 is x: exact by the host's invariant. Undefined (a host that does not
# set it, or one that scales), every read loads the table as before
RSCALE_FC_DECL = (f'constant bool dm_rscale_one [[function_constant({abi.RSCALE_FC})]];\n'
                  'constant bool dm_rs1 = is_function_constant_defined(dm_rscale_one) && dm_rscale_one;\n')
# DMSH_RS1=0 turns it off (in dmsh_build.CODE_FP)
RS1 = os.environ.get('DMSH_RS1', '1') != '0'
_RSCALE_READ = re.compile(r'^(\s*float (_\d+) = )((?:\(\*spvDescriptorSet0\.support_buffer\)|support_buffer)\._m5\[[^\]]+\]\.x);$', re.M)

def render_scale_one(msl):
    """float S = <support_buffer>._m5[I].x; → float S = dm_rs1 ? 1.0 : <support_buffer>._m5[I].x; with the function constant declared once (see RSCALE_FC_DECL)"""
    if not RS1: return msl
    out, n = _RSCALE_READ.subn(lambda m: f'{m.group(1)}dm_rs1 ? 1.0 : {m.group(3)};', msl)
    if not n: return msl
    return out.replace('using namespace metal;\n', 'using namespace metal;\n' + RSCALE_FC_DECL, 1)

def border_emu(msl):
    """The samples of the argument buffer's textures through its sampler members, T.sample(S, args) → dm_bs(T.sample(S, args), block, bit, T, S_w, args) (see BORDER_HELPERS);
    the source unchanged when it samples through none. Only samples of float textures: an integer texture is not filtered, and its border colour is Maxwell's integer one, which
    the host does not correct (it keeps Metal's nearest)"""
    body = re.search(r'struct spvDescriptorSetBuffer0\s*\{(.*?)\};', msl, re.S)
    if not body: return msl
    # members with attributes after their id too (see reflect): the twins' ids go after every one of them
    members = [(m.group(1).strip(), m.group(2), int(m.group(3))) for m in re.finditer(r'^\s*(.+?)\s+(\w+)\s*\[\[id\((\d+)\)(?:\s*,\s*\w+\(\d+\))*\]\];', body.group(1), re.M)]
    samplers = [n for ty, n, _ in members if ty == 'sampler']
    ftex = {n for ty, n, _ in members if re.fullmatch(r'(texture|depth)\w*<float(,.*)?>', ty)}
    call = re.compile(r'spvDescriptorSet0\.(\w+)\.sample\(spvDescriptorSet0\.(\w+), ')
    used = {m.group(2) for m in call.finditer(msl) if m.group(1) in ftex}
    bit = {n: i for i, n in enumerate([n for n in samplers if n in used][:abi.BORDER_SAMPLERS])}
    if not bit: return msl
    def width(ty):   # argument buffer entries a member takes
        a = re.fullmatch(r'array<.*,\s*(\d+)>', ty); return int(a.group(1)) if a else 1
    nid = max(aid + width(ty) for ty, _, aid in members)   # the new members go after every entry spirv-cross gave out
    add = ''.join(f'    sampler {n}{abi.BORDER_TWIN} [[id({nid + i})]];\n' for n, i in bit.items()) + f'    constant dm_border_t* {abi.BORDER_MEMBER} [[id({nid + len(bit)})]];\n'
    end = body.end(1)
    msl = msl[:end] + ('' if msl[end - 1] == '\n' else '\n') + add + msl[end:]
    for m in reversed([m for m in call.finditer(msl) if m.group(2) in bit and m.group(1) in ftex]):   # the last first: a sample inside another's arguments is rewritten before the outer one copies them
        depth, i = 1, m.end()
        while depth:
            depth += {'(': 1, ')': -1}.get(msl[i], 0); i += 1
        args = msl[m.end():i - 1]
        twin = f'spvDescriptorSet0.{m.group(2)}{abi.BORDER_TWIN}'
        msl = msl[:m.start()] + f'dm_bs({msl[m.start():i]}, spvDescriptorSet0.{abi.BORDER_MEMBER}, {bit[m.group(2)]}u, spvDescriptorSet0.{m.group(1)}, {twin}, {args})' + msl[i:]
    return msl.replace('using namespace metal;\n', 'using namespace metal;\n' + BORDER_LIVE_FC + BORDER_HELPERS, 1)

# gl_FragCoord.z against a depth the shader read. NVIDIA stores a fragment's depth as the z its pixel shader reads, so a shader can test a fragment against a depth image of its own surface and
# find them equal. Apple's GPU stores a value below the [[position]].z its fragment shader reads at some pixels: by up to one ulp of z plus a fraction of the depth's step across a pixel
# (dm/gfx/tests/t_zsnap.m: 0.2% of a perspective triangle's pixels, 2% of flat ones, none above, the largest gap one ulp plus 2^-23 of fwidth(z)); writing [[position]].z as the depth would
# keep them equal, but takes the depth test after the shader, and the depth a prepass stores would then fail an EQUAL pass on the same geometry (Metroid Dread's G-buffer).
# Ocarina of Time's mist discards a fragment whose gl_FragCoord.z is above the depth its depth-only pass stored, and lost its own surface at scattered pixels: dark dots flickering in the mist.
# So where gl_FragCoord.z and a value read from a texture meet in one comparison of main0, through any arithmetic on either side (the mist's z > d; z * k > d * k), the z read takes that value
# when it lies in the window the stored depth of the fragment's own surface can take, [z - ulp(z) - 2^-20 fwidth(z), z): the comparison then sees the equality NVIDIA's does, whatever its
# operator. A value outside the window, a read whose texture value comes after it or in a block it does not see, and z read in another function stay as they were
ZSNAP = ('static inline __attribute__((always_inline)) float dm_zsnap(float z, float d, float zw)   // see frag_z_snap\n'
         '{\n    float lo = as_type<float>(as_type<int>(z) - 1) - zw * 0x1p-20f;\n    return (z > 0.0f && d < z && d >= lo) ? d : z;\n}\n')

ZSNAP_WIDTH = 'dm_zw'

def frag_z_snap(msl):
    """→ (msl with each paired gl_FragCoord.z read in main0 as dm_zsnap(gl_FragCoord.z, <texture value>, dm_zw) and dm_zw = fwidth(gl_FragCoord.z) first in main0's body, the number of reads).
    main0's body is dm_body_main0's when it has one (dmsh_side.shared_body: a library's sources), the build's rewrite comes before that"""
    if 'gl_FragCoord.z' not in msl: return msl, 0
    shared = dmsh_side.body(msl)
    try: e = None if shared else dmsh_side.entry(msl, 'main0')
    except ValueError: return msl, 0
    if shared: head, end = shared[1:]; params = re.findall(r'[^,]+', msl[shared[0]:head])
    elif e: head, end, params = e['head'], e['end'], e['params']
    else: return msl, 0
    if not any(re.search(r'\bfloat4 gl_FragCoord( \[\[position\]\])?\)?$', p.strip()) for p in params): return msl, 0
    first = msl.find('{', head) + 1
    lines = msl[first:end - 1].split('\n')
    zr, xr, scope, line_of = {}, {}, {}, {}   # each local's gl_FragCoord.z reads and texture values it is computed from; the blocks it is declared in; its line
    stack, blocks, pairs = [0], 0, {}
    for i, ln in enumerate(lines):
        m = re.match(r'\s*(?:const )?(float|bool|int|uint)\s+(_\d+) = (.+);$', ln)
        if m:
            ty, v, ex = m.groups(); refs = re.findall(r'\b_\d+\b', ex)
            z = set().union(*(zr.get(r, set()) for r in refs)); x = set().union(*(xr.get(r, set()) for r in refs))
            if ex == 'gl_FragCoord.z': z = {v}
            elif ty == 'float' and re.search(r'\.(sample|read)\(', ex) and not z: x = {v}   # a scalar read from a texture (a depth image); not sample_compare or gather
            zr[v], xr[v], scope[v], line_of[v] = z, x, tuple(stack), i
            c = re.fullmatch(r'(_\d+) (?:<=|>=|<|>|==|!=) (_\d+)', ex) if ty == 'bool' else None
            if c:
                a, b = c.groups()
                for zs, xs in ((a, b), (b, a)):
                    if zr.get(zs) and xr.get(xs) and not xr.get(zs) and not zr.get(xs):
                        for zv in zr[zs]: pairs.setdefault(zv, set()).update(xs_ for xs_ in xr[xs])
        for ch in re.findall(r'[{}]', ln):
            if ch == '{': blocks += 1; stack.append(blocks)
            elif len(stack) > 1: stack.pop()
    n = 0
    for zv in sorted(pairs, key=lambda v: line_of[v]):
        xs = [x for x in sorted(pairs[zv], key=lambda v: line_of[v]) if line_of[x] < line_of[zv] and scope[zv][:len(scope[x])] == scope[x]]   # declared before the read, in a block it sees
        if not xs: continue
        expr = 'gl_FragCoord.z'
        for x in xs: expr = f'dm_zsnap({expr}, {x}, {ZSNAP_WIDTH})'
        i = line_of[zv]; lines[i] = lines[i].replace(f'{zv} = gl_FragCoord.z;', f'{zv} = {expr};'); n += 1
    if not n: return msl, 0
    body = f'\n    float {ZSNAP_WIDTH} = fwidth(gl_FragCoord.z);' + '\n'.join(lines)   # in uniform control flow, before anything the body does
    msl = msl[:first] + body + msl[end - 1:]
    return msl.replace('using namespace metal;\n', 'using namespace metal;\n\n' + ZSNAP, 1), n


# NVIDIA's float blender with "zero times anything is zero" on. The 3D engine has a method for it (SET_BLEND_FLOAT_OPTION, 0x670, bit ZERO_TIMES_ANYTHING_IS_ZERO in NVIDIA's published class
# headers), and NVN's driver sets it in its start-up command list: the word 0x80010670 (an immediate write of 1) is in the sdk module of Ocarina of Time and of 12 of 14 other games looked at.
# So a blend term whose weight is 0 is 0 whatever the colour, where IEEE (and Direct3D 11, which wants the NaN kept "including 0.0 blend weights") gives 0 x NaN = 0 x Inf = NaN: a pixel
# shader may leave NaN in the colour of a pixel it adds nothing to and say so with alpha 0, and under SRC_ALPHA blending the target keeps its value. Apple's blender multiplies as IEEE does,
# stores the NaN (0 x Inf too; only a factor of ZERO itself leaves its term out: dm/gfx/tests/t_blend_zero.m, on an M6), and every later pass that reads the target spreads it.
# Ocarina of Time's half-resolution mist shader 5ad65c0eefd09c7f averages hit positions over a layer whose density is 0 there (a positive hit count, a weight sum of 0: 1/0 x 0; its FMULs
# carry no .FMZ, so the translation is exact) and writes them with alpha 0 into an RGBA16F target blended SRC_ALPHA / ONE_MINUS_SRC_ALPHA. The mist composite carried the NaN into the scene
# and bloom turned each into a white cloud.
# The rule belongs to the blender, so it depends on the draw's blend state, which a shader does not know: the host gives it (nvn_mtl.m bz_bind) as a word at fragment buffer
# DMSH_BLEND_BUFFER, DMSH_BLEND_ZERO_BITS bits per colour output: where the output's source colour weight is zero (dmsh_abi.h has the cases), a non-finite rgb is returned as 0, which is
# what the zero weight makes of it. With blending off, on a target that is not floating point, or with a weight the alpha does not make zero, the output's bits are 0 and it is returned as
# it is: NVIDIA stores that NaN or Inf too. This part never changes a finite colour, nor the alpha.
# Not covered, as a shader cannot see it: a NaN or Inf already in the target under a zero destination weight, and a non-finite weight on a colour of 0.
# The guard goes into main0 before the build makes its other entry points, so each of them has it: they call main0's body (dmsh_side.shared_body: main0_u, main0_f and
# the side library's) and take main0's parameters, the word's among them. It is written as a call, not as stores to out, which dmsh_entry.fs_uint reads to tell what a shader writes
# The same call rounds what goes into a normalized target as NVIDIA's colour unit does (the struct's second word, round, DMSH_BLEND_ROUND_BITS a colour output, from nvn_mtl.m rop_word).
# The two convert a float colour differently where it lies within rounding of a half step: Apple stores the nearest integer to the exact x * (2^n - 1) (dm/gfx/tests/t_rop_round.m
# measures it, an M6), NVIDIA's rounds the float32 product to nearest even. Sonic Frontiers writes its G-buffer material flags as the constant 66.5 / 255 in float32
# (0.2607843279838562): exactly 66.5 once multiplied in float32, so 66 on the Switch, but 66.5000036 exactly, so 67 on the Mac, whose bit 0 sends the lighting to an ambient
# the G-buffer leaves black. Here the colour becomes rint(float32(saturate(c) * scale)) / scale, which Apple's conversion stores as that integer. Only where the stored value is the
# conversion of the shader's colour: blending off, MIN or MAX (they pick one of two stored values) or a logic operation; a blended sum is rounded after the blend, which a shader cannot reach.
# A 16-bit float target (ROUND_F16) takes the float converted toward zero: NVIDIA's colour unit converts a float into a narrower float that way (Direct3D's conversion rule, which the
# hardware implements for every API). macOS M4 Pro / M5 Pro do the same, while iPad Pro M4 / iPhone 17 Pro Max round to nearest even, half an ulp either way. Super Mario Bros. Wonder
# draws the player behind the course's back layer with its own linear depth in an RG16F target, and later compares that half against the scene's linear depth plus 1e-5 (a fraction of
# the half ulp at that depth): where the nearest-even half lay above the float, the player showed as the silhouette colour. Here the float is truncated by its bits to what a half holds:
# the top 10 mantissa bits in the normal range, fewer below it (the half denormal grid), a signed zero below that grid, the largest finite half for an overflow (the conversion rule
# clamps), NaN and Inf kept; the result is a half's exact value, which Apple's conversion stores as it is.
BLEND_ZERO = '''struct dm_blend_state { uint zero; uint round; };   // see dmsh_rewrite.py blend_zero
static inline __attribute__((always_inline)) float4 dm_bz(float4 c, uint m)
{
    m &= %du;
    if (!((m == 1u && c.w == 0.0f) || (m == 2u && c.w == 1.0f))) return c;
    return float4(select(c.xyz, float3(0.0f), (as_type<uint3>(c.xyz) & uint3(0x7f800000u)) == uint3(0x7f800000u)), c.w);   // NaN or Inf by its bits: fast math may assume there is none
}
static inline __attribute__((always_inline)) float4 dm_rop(float4 c, uint m)
{
    m &= %du;
    if (m == 0u) return c;
    if (m == %du) {   // a 16-bit float target: the float truncated to a half's bits (toward zero), by the float32 exponent e
        uint4 u = as_type<uint4>(c), e = (u >> 23u) & 0xffu, sg = u & 0x80000000u;
        uint4 t = u & ~((uint4(1u) << (126u - clamp(e, 103u, 113u))) - 1u);   // 10 mantissa bits from e = 113 (2^-14, the smallest normal half), one fewer per exponent below
        t = select(t, sg, e < 103u);   // below the half denormal grid (2^-24): a signed zero
        t = select(t, sg | 0x477fe000u, e > 142u);   // past 65504: the largest finite half
        return as_type<float4>(select(t, u, e == 255u));   // NaN and Inf as they are
    }
    float4 s = m == %du ? float4(255.0f) : (m == %du ? float4(65535.0f) : float4(1023.0f, 1023.0f, 1023.0f, 3.0f));
    return rint(precise::clamp(c, 0.0f, 1.0f) * s) / s;   // precise: NaN goes to 0, as both store it; the product is float32's, rint rounds it to nearest even
}
constant bool dm_blend_off [[function_constant(%d)]];   // abi.BLEND_OFF_FC: the pipeline's blend words are both 0 (nvn_mtl.m fn_off), so nothing to fix up
static inline __attribute__((always_inline)) void dm_blend0(thread main0_out& dm_o, constant dm_blend_state& dm_s)
{
    if (is_function_constant_defined(dm_blend_off) && dm_blend_off) return;
    uint m = dm_s.zero, r = dm_s.round;
    if ((m | r) == 0u) return;
%s}
'''
BLEND_ZERO_PARAM = f'constant dm_blend_state& dm_blend [[buffer({abi.BLEND_BUFFER})]]'


# A discarded path writes no outputs. Maxwell's KIL marks a fragment discarded without ending the program; games follow it with a branch to the end (EXIT), and the translator
# writes that as `if (c) { discard_fragment(); }` followed later by `if (c) { out.<member> = ...; return out; }` (or an unconditional `discard_fragment(); ... return out;`),
# onto which blend_zero also inserts `dm_blend0(out, dm_blend);`. Nothing a discarded fragment returns is ever written, yet on an M2 Pro (applegpu_g14s, macOS 27.2) Mario + Rabbids
# Sparks of Hope's wet-ground box decal (5a384a75f082fbf0, three such box tests) painted blocks of green and black around its box at -O1 (0/12 at -O0 and 0/12 once the discarded
# returns drop their output writes and blend guard, while --force-zero-initialized-variables, safe math and dropping dm_blend0 alone still corrupted 7-9/12: docs/reference/shaders.md,
# A discarded path that writes its outputs). We track lexical block dominance across main0's body with a scope stack: an immutable-bool `if (c) { discard_fragment(); }` marks `c`
# discarded for the remainder of its enclosing block (and nested blocks, reset at switch case/default labels), and an unconditional `discard_fragment();` marks the remainder of its
# block discarded. Immediately before `return out;` in any discarded block, contiguous preceding pure `out.<member> = ...;` assignments and `dm_blend0(out, dm_blend);` calls are
# dropped in place. Control flow is untouched in MSL so convergent ops (derivatives, implicit-LOD samples) keep their helper lanes; metal -O1 can then drop dead phis/selects and
# fold pure intervening code into direct exits where no convergent op sits between.
_DISCARD_COMMENT = re.compile(r'//[^\n]*|/\*.*?\*/', re.S)
_DISCARD_COND = re.compile(r'^([ \t]*)if \((!?_\d+)\)$')
_DISCARD_CASE = re.compile(r'^[ \t]*(?:case\b[^:]*:|default\s*:)')
_OUT_WRITE = re.compile(r'^out\.\w+(?:\.[xyzw]{1,4})? = ([^;\n]+);$')
_PURE_OUT_CALLS = frozenset({
    'as_type', 'static_cast',
    'float', 'float2', 'float3', 'float4', 'half', 'half2', 'half3', 'half4',
    'int', 'int2', 'int3', 'int4', 'uint', 'uint2', 'uint3', 'uint4',
    'short', 'short2', 'short3', 'short4', 'ushort', 'ushort2', 'ushort3', 'ushort4',
    'bool', 'bool2', 'bool3', 'bool4',
})
_PURE_EXPR_CALLS = _PURE_OUT_CALLS | frozenset({'abs', 'fabs', 'isnan', 'isinf', 'sign'})
_PURE_SCALAR_DECL = re.compile(r'^[ \t]*(?:bool|float|int|uint|half|short|ushort)\s+(_\d+)\s*=\s*([^;\n]+);$', re.M)
_CONJ_PAIR = re.compile(r'^(!?_\d+)\s*&&\s*(!?_\d+)$')
_UNIFY_UNSAFE = re.compile(
    r'\b(?:for|while|do)\b|\.write\s*\(|\batomic_\w+|reinterpret_cast\s*<|'
    r'\._m\d+\[[^\n;]*?(?<![=!<>])=(?!=)|'
    r'\b(?:dmsh_raw_|dmsh_sparse_|dm_atomic_|dmsh_tg_fence|threadgroup_barrier|simdgroup_barrier)\w*'
)


def _pure_out_rhs(rhs):
    """True when the RHS of an `out.<member> = rhs;` assignment has no side effects (no assignments, increments, or non-cast/constructor calls)."""
    if re.search(r'(?<![=!<>])=(?!=)|\+\+|--', rhs): return False
    return all(m.group(1) in _PURE_OUT_CALLS for m in re.finditer(r'\b([A-Za-z_]\w*)\s*(?:<[A-Za-z0-9_ ,]+>)?\s*\(', rhs))


def _is_dead_output_stmt(s):
    if s == 'dm_blend0(out, dm_blend);': return True
    m = _OUT_WRITE.match(s)
    return bool(m and _pure_out_rhs(m.group(1)))


def _ssa_writes_and_addr(masked_body):
    writes = collections.Counter(re.findall(r'\b(_\d+)\s*(?:[+\-*/%&|^]?=(?!=)|\+\+|--)', masked_body))
    addr = set(re.findall(r'(?<![&\w])&\s*(_\d+)\b', masked_body))
    return writes, addr


def _immutable_bools(masked_body, full_msl):
    """Set of `_N` boolean temporaries in main0's body declared with an initializer, assigned exactly once, and never aliased by address or mutable reference."""
    if re.search(r'\bthread\s+bool\s*[&*]', full_msl): return set()
    decls = set(re.findall(r'\bbool\s+(_\d+)\s*=', masked_body))
    if not decls: return set()
    writes, addr = _ssa_writes_and_addr(masked_body)
    return {v for v in decls if writes[v] == 1 and v not in addr}


def _ssa_pure_defs(masked_body, full_msl):
    """Map of single-assignment pure scalar temporaries `_N` → RHS expression, for matching recomputed SSA predicates (e.g. `if (a && !b)` vs `if (!b) { if (a') ... }`)."""
    if re.search(r'\bthread\s+(?:bool|float|int|uint|half|short|ushort)\s*[&*]', full_msl): return {}
    writes, addr = _ssa_writes_and_addr(masked_body)
    defs = {}
    for m in _PURE_SCALAR_DECL.finditer(masked_body):
        v, rhs = m.group(1), m.group(2).strip()
        if writes[v] != 1 or v in addr: continue
        if re.search(r'(?<![=!<>])=(?!=)|\+\+|--', rhs): continue
        if not all(c.group(1) in _PURE_EXPR_CALLS for c in re.finditer(r'\b([A-Za-z_]\w*)\s*(?:<[A-Za-z0-9_ ,]+>)?\s*\(', rhs)): continue
        if not all(writes[r] == 1 and r not in addr for r in re.findall(r'\b(_\d+)\b', rhs)): continue
        defs[v] = rhs
    return defs


def _canon_expr(expr, defs, depth=0):
    expr = expr.strip()
    if depth >= 8: return expr
    if re.fullmatch(r'_\d+', expr) and expr in defs:
        return _canon_expr(defs[expr], defs, depth + 1)
    if expr.startswith('!!'):
        return _canon_expr(expr[2:], defs, depth + 1)
    if re.fullmatch(r'!_\d+', expr) and expr[1:] in defs:
        inner = defs[expr[1:]].strip()
        if re.fullmatch(r'!_\d+', inner):
            return _canon_expr(inner[1:], defs, depth + 1)
        return '!(' + _canon_expr(inner, defs, depth + 1) + ')'
    return re.sub(r'\b(_\d+)\b', lambda m: f'({_canon_expr(defs[m.group(1)], defs, depth + 1)})' if m.group(1) in defs else m.group(1), expr)


def _bool_conjuncts(cond, defs, immut, depth=0):
    """Frozenset of canonical conjuncts implied by immutable condition `cond` (`_N` or `!_N`), or None if `cond` is not immutable."""
    if cond.lstrip('!') not in immut: return None
    if depth < 8 and not cond.startswith('!') and cond in defs:
        m = _CONJ_PAIR.match(defs[cond])
        if m:
            a = _bool_conjuncts(m.group(1), defs, immut, depth + 1)
            b = _bool_conjuncts(m.group(2), defs, immut, depth + 1)
            if a is not None and b is not None: return a | b
    return frozenset((_canon_expr(cond, defs),))


def _prev_nonempty_line(m_lines, idx):
    for j in range(idx - 1, -1, -1):
        s = m_lines[j].strip()
        if s: return s
    return '{'


def _discard_outputs(body, full_msl):   # main0's body (with outer braces) → (rewritten body, count of cleaned returns)
    masked = _DISCARD_COMMENT.sub(lambda m: re.sub(r'[^\n]', ' ', m.group(0)), body)
    if re.search(r'\bgoto\b', masked): return body, 0
    immut = _immutable_bools(masked, full_msl)
    defs = _ssa_pure_defs(masked, full_msl)
    raw_lines = body.splitlines(True)
    m_lines = masked.splitlines()
    # Each scope frame: [killed_all, killed_conds, killed_conj_sets, active_conjs, blk_indent, stmt_floor]
    # stmt_floor is the earliest line index in this block that backward stripping before `return out;` may examine.
    stack = [[False, set(), set(), frozenset(), None, 0]]
    drop, k = set(), 0
    prev_nonempty = '{'
    i, n = 0, len(m_lines)
    while i < n:
        ml = m_lines[i]
        mlr = ml.rstrip()
        ms = mlr.strip()
        # 4-line `if (c)\n{\n    discard_fragment();\n}`: marks immutable `c` discarded in the current block and its descendants
        dm = _DISCARD_COND.match(mlr)
        if dm and i + 3 < n:
            ind, cond = dm.group(1), dm.group(2)
            if (m_lines[i + 1].rstrip() == ind + '{' and
                    m_lines[i + 2].rstrip() == ind + '    discard_fragment();' and
                    m_lines[i + 3].rstrip() == ind + '}'):
                if cond.lstrip('!') in immut:
                    stack[-1][1].add(cond)
                    cs = _bool_conjuncts(cond, defs, immut)
                    if cs: stack[-1][2].add(cs)
                stack[-1][5] = i + 4
                prev_nonempty = '}'
                i += 4
                continue
        # 2-line `if (c)\n{`: if `c` (or the conjunction of active enclosing `if`s) is already discarded in this scope, the entire `if` block is discarded
        if dm and i + 1 < n:
            ind, cond = dm.group(1), dm.group(2)
            if m_lines[i + 1].rstrip() == ind + '{':
                cs = _bool_conjuncts(cond, defs, immut)
                active = stack[-1][3] | (cs or frozenset())
                killed = stack[-1][0] or (cond in stack[-1][1]) or any(kc <= active for kc in stack[-1][2])
                stack.append([killed, set(stack[-1][1]), set(stack[-1][2]), active, ind + '    ', i + 2])
                prev_nonempty = '{'
                i += 2
                continue
        # Switch case/default label can be entered without passing earlier cases: reset current block's kill state to its parent
        if _DISCARD_CASE.match(mlr) and len(stack) >= 2:
            parent = stack[-2]
            stack[-1][0], stack[-1][1], stack[-1][2], stack[-1][3], stack[-1][4], stack[-1][5] = (
                parent[0], set(parent[1]), set(parent[2]), parent[3], None, i + 1
            )
            prev_nonempty = ms
            i += 1
            continue
        # Unconditional `discard_fragment();` directly in the current block (not under an unbraced if/else/loop)
        if ms == 'discard_fragment();' and prev_nonempty[-1] in ';{}:':
            cur_ind = ml[:len(ml) - len(ml.lstrip(' \t'))]
            if stack[-1][4] is None or cur_ind == stack[-1][4]:
                stack[-1][0] = True
                stack[-1][5] = i + 1
                prev_nonempty = ms
                i += 1
                continue
        # `return out;` in a discarded block: drop immediately preceding pure `out.<member> = ...;` and `dm_blend0(out, dm_blend);` lines
        if ms == 'return out;' and stack[-1][0] and prev_nonempty[-1] in ';{}:':
            cur_ind = ml[:len(ml) - len(ml.lstrip(' \t'))]
            if stack[-1][4] is None or cur_ind == stack[-1][4]:
                j, stripped = i - 1, []
                while j >= stack[-1][5]:
                    jm = m_lines[j]
                    js = jm.strip()
                    if not js: break
                    j_ind = jm[:len(jm) - len(jm.lstrip(' \t'))]
                    if j_ind != cur_ind or '/*' in raw_lines[j] or '*/' in raw_lines[j] or not _is_dead_output_stmt(js): break
                    if _prev_nonempty_line(m_lines, j)[-1] not in ';{}:': break   # never strip the single-statement body of an unbraced if/else/loop
                    stripped.append(j)
                    j -= 1
                if stripped:
                    drop.update(stripped)
                    k += 1
            stack[-1][5] = i + 1
            prev_nonempty = ms
            i += 1
            continue
        # Track all other braces on the line; fail closed on unbalanced braces
        if '{' in ml or '}' in ml:
            for ch in ml:
                if ch == '{':
                    blk_ind = (ml[:len(ml) - len(ml.lstrip(' \t'))] + '    ') if ms == '{' else None
                    stack.append([stack[-1][0], set(stack[-1][1]), set(stack[-1][2]), stack[-1][3], blk_ind, i + 1])
                elif ch == '}':
                    if len(stack) == 1: return body, 0
                    stack.pop()
                    stack[-1][5] = i + 1
        elif ms and stack[-1][4] is None:
            stack[-1][4] = ml[:len(ml) - len(ml.lstrip(' \t'))]
        if ms: prev_nonempty = ms
        i += 1
    if len(stack) != 1 or not k: return body, 0
    return ''.join(ln for idx, ln in enumerate(raw_lines) if idx not in drop), k


def discard_outputs(msl):
    """→ (msl whose returns on already-discarded paths drop dead output writes and blend guards, the number of returns cleaned).
    Tracks lexical block dominance across main0: `if (c) { discard_fragment(); }` (immutable bool `c`) marks `c` (and its pure SSA
    conjuncts) discarded for the rest of its block (and nested blocks, reset at switch `case:`/`default:`), and an unconditional
    `discard_fragment();` marks the rest of its block discarded. Contiguous pure `out.<member> = ...;` writes and `dm_blend0(out, dm_blend);`
    calls directly before `return out;` in any discarded block are dropped in place without moving control flow. Unchanged (0) when main0
    has no `discard_fragment();`, does not return `main0_out`, has its body shared already, uses `goto`, or has unbalanced braces."""
    if 'discard_fragment();' not in msl or dmsh_side.body(msl): return msl, 0
    try: e = dmsh_side.entry(msl, 'main0')
    except ValueError: return msl, 0
    if not e or e['ret'] != 'main0_out': return msl, 0
    body, k = _discard_outputs(msl[e['head']:e['end']], msl)
    return (msl[:e['head']] + body + msl[e['end']:], k) if k else (msl, 0)


def _match_discarded_return_block(m_lines, raw_lines, start, immut, defs, killed_conj_sets):
    """Match a top-level (indent 4) pure discarded early-return block starting at `start`:
    one or more nested `if (c)\\n{\\n...}` whose body has only dead output writes / `dm_blend0` followed by `return out;`,
    and whose accumulated conjuncts are a superset of an already-recorded discard condition.
    Returns exclusive end line index, or None."""
    n = len(m_lines)
    i = start
    ind = '    '
    conjs = frozenset()
    depth = 0
    while i + 1 < n:
        dm = _DISCARD_COND.match(m_lines[i].rstrip())
        if not dm or dm.group(1) != ind or m_lines[i + 1].rstrip() != ind + '{': break
        cs = _bool_conjuncts(dm.group(2), defs, immut)
        if cs is None: return None
        conjs = conjs | cs
        depth += 1
        ind += '    '
        i += 2
    if not depth or not any(kc <= conjs for kc in killed_conj_sets): return None
    # Inner body: optional dead output writes / dm_blend0, then `return out;`
    while i < n:
        ms = m_lines[i].strip()
        if not ms: return None
        if ms == 'return out;':
            if m_lines[i].rstrip() != ind + 'return out;': return None
            i += 1
            break
        if m_lines[i][:len(m_lines[i]) - len(m_lines[i].lstrip(' \t'))] != ind: return None
        if '/*' in raw_lines[i] or '*/' in raw_lines[i] or not _is_dead_output_stmt(ms): return None
        i += 1
    else:
        return None
    # Matching closing braces from inner depth back out to indent 4
    for d in range(depth, 0, -1):
        close_ind = '    ' * d
        if i >= n or m_lines[i].rstrip() != close_ind + '}': return None
        i += 1
    # Must not be followed by an `else` clause at the same level
    j = i
    while j < n and not m_lines[j].strip(): j += 1
    if j < n and re.match(r'^    else\b', m_lines[j]): return None
    return i


def _discard_unify(body, full_msl):
    """Unify multiple top-level conditional `discard_fragment();` + discarded early returns in main0 into a single
    non-short-circuit `bool dm_disc` accumulation and one structured exit branch. Returns (rewritten_body, unified_discards)."""
    masked = _DISCARD_COMMENT.sub(lambda m: re.sub(r'[^\n]', ' ', m.group(0)), body)
    if re.search(r'\bgoto\b|\bdm_disc\b', masked): return body, 0
    raw_lines = body.splitlines(True)
    m_lines = masked.splitlines()
    n = len(m_lines)
    out_decl = next((idx for idx, l in enumerate(m_lines) if l.rstrip() == '    main0_out out = {};'), None)
    if out_decl is None: return body, 0
    immut = _immutable_bools(masked, full_msl)
    defs = _ssa_pure_defs(masked, full_msl)
    # Scan main0 body tracking brace depth; every `discard_fragment();` must be a top-level (depth 1) 4-line `if (c) { discard_fragment(); }`
    discards = []       # list of (start, end, cond)
    disc_returns = []   # list of (start, end)
    killed_conjs = set()
    depth = 0
    i = 0
    while i < n:
        ml = m_lines[i]
        mlr = ml.rstrip()
        ms = mlr.strip()
        if depth == 1:
            dm = _DISCARD_COND.match(mlr)
            if dm and dm.group(1) == '    ' and i + 3 < n and (
                m_lines[i + 1].rstrip() == '    {' and
                m_lines[i + 2].rstrip() == '        discard_fragment();' and
                m_lines[i + 3].rstrip() == '    }'
            ):
                # Must not be followed by `else`
                j = i + 4
                while j < n and not m_lines[j].strip(): j += 1
                if j < n and re.match(r'^    else\b', m_lines[j]): return body, 0
                cond = dm.group(2)
                cs = _bool_conjuncts(cond, defs, immut)
                if cs is None: return body, 0
                discards.append((i, i + 4, cond))
                killed_conjs.add(cs)
                i += 4
                continue
            if killed_conjs:
                end = _match_discarded_return_block(m_lines, raw_lines, i, immut, defs, killed_conjs)
                if end is not None:
                    disc_returns.append((i, end))
                    i = end
                    continue
        if 'discard_fragment' in ms: return body, 0   # nested or non-standard discard: fail closed
        for ch in ml:
            if ch == '{': depth += 1
            elif ch == '}':
                depth -= 1
                if depth < 0: return body, 0
        i += 1
    if depth != 0 or len(discards) < 2 or not disc_returns: return body, 0
    first_disc = discards[0][0]
    last_disc_end = discards[-1][1]
    ret_lines = {idx for a, b in disc_returns for idx in range(a, b)}
    insert_end_at = None
    if disc_returns[-1][0] >= last_disc_end:
        # Case 1: last discard has a matching discarded early-return block; replace it with the single structured exit
        exit_kind = 'early'
        check_end = disc_returns[-1][1]
    else:
        # Case 2: last discard has no early return of its own; place single discard before the final top-level `return out;`
        exit_kind = 'end'
        j = n - 1
        while j >= 0 and m_lines[j].rstrip() != '}': j -= 1
        j -= 1
        while j >= 0 and not m_lines[j].strip(): j -= 1
        if j < last_disc_end or m_lines[j].rstrip() != '    return out;': return body, 0
        check_end = j
        insert_end_at = j
        if j > 0 and m_lines[j - 1].rstrip() == '    dm_blend0(out, dm_blend);':
            insert_end_at = j - 1
    # Soundness check across the collapsed region: no loops, no memory writes/atomics/raw pointers/barriers,
    # no live `return`s, and no `out.` accesses before `last_disc_end` (or anywhere in Case 1) outside matched discarded returns
    for idx in range(first_disc, check_end):
        if idx in ret_lines: continue
        line = m_lines[idx]
        if _UNIFY_UNSAFE.search(line): return body, 0
        if re.search(r'\breturn\b', line): return body, 0
        if (exit_kind == 'early' or idx < last_disc_end) and re.search(r'\bout\.', line): return body, 0
    # Build rewritten body
    disc_by_start = {a: (b, cond) for a, b, cond in discards}
    ret_by_start = {a: b for a, b in disc_returns}
    last_ret_start = disc_returns[-1][0] if exit_kind == 'early' else -1
    out_parts = []
    i = 0
    while i < n:
        if i == out_decl:
            out_parts.append(raw_lines[i])
            out_parts.append('    bool dm_disc = false;\n')
            i += 1
        elif i in disc_by_start:
            end, cond = disc_by_start[i]
            out_parts.append(f'    dm_disc |= ({cond});\n')
            i = end
        elif i in ret_by_start:
            end = ret_by_start[i]
            if i == last_ret_start:
                out_parts.append('    if (dm_disc)\n    {\n        discard_fragment();\n        return out;\n    }\n')
            i = end
        else:
            if i == insert_end_at:
                out_parts.append('    if (dm_disc)\n    {\n        discard_fragment();\n    }\n')
            out_parts.append(raw_lines[i])
            i += 1
    return ''.join(out_parts), len(discards)


# Workaround for Apple's Metal 4 GPU compiler defect (MTL4Compiler / AGXMetalG16* on Apple M4 Pro/Max, macOS 27.2–27.2.1, Metal 32023.922, GitHub issue #1723):
# when optimizing (-O1/-O2, without optnone) a fragment shader with multiple conditional `discard_fragment();` / early-return branches (or a short-circuit `||`
# multi-predecessor CFG diamond into `discard_fragment(); return out;`), MTL4Compiler miscompiles the execution mask on divergent 2x2 quads, leaking black
# `out = 0` pixels into the G-buffer and wedging the M4 shader cores (`firmware-detected lockup` / `CDM Kill timeout`), while Metal 3 (MTLDevice) and -O0
# produce exact results. Accumulating all top-level discard predicates with non-short-circuit bitwise `|=` into `bool dm_disc` and emitting a single
# structured `if (dm_disc)` exit preserves quad derivatives for intervening implicit-LOD samples and compiles cleanly on both Metal 3 and Metal 4.
def discard_unify(msl):
    """→ (msl with multiple top-level conditional discards unified into one non-short-circuit branch, number of unified discards).
    Unchanged (0) when main0 has fewer than 2 `discard_fragment();` calls, has no discarded early returns, does not return `main0_out`,
    has its body shared already, contains non-top-level discards, loops, writes/atomics or live returns across the collapsed span."""
    if msl.count('discard_fragment();') < 2 or dmsh_side.body(msl): return msl, 0
    try: e = dmsh_side.entry(msl, 'main0')
    except ValueError: return msl, 0
    if not e or e['ret'] != 'main0_out': return msl, 0
    body, k = _discard_unify(msl[e['head']:e['end']], msl)
    return (msl[:e['head']] + body + msl[e['end']:], k) if k else (msl, 0)


def blend_zero(msl):
    """→ (msl with dm_blend0(out, dm_blend); before each `return out;` line of main0, the word as main0's last parameter and the helpers before main0, the number of returns guarded).
    Unchanged (0) when main0 has no float4 colour output, is not of a shape dmsh_side.entry knows, has its body shared already, or returns other than on a line of its own"""
    st = re.search(r'struct main0_out\s*\{(.*?)\};', msl, re.S)
    cols = [(nm, int(c)) for ty, nm, c in re.findall(r'^\s*(\w+)\s+(\w+)\s*\[\[color\((\d+)\)\]\];', st.group(1), re.M) if ty == 'float4'] if st else []   # not index(1): a second blend source
    if not cols or 'dm_blend0(' in msl or f'[[buffer({abi.BLEND_BUFFER})]]' in msl or dmsh_side.body(msl): return msl, 0
    try: e = dmsh_side.entry(msl, 'main0')
    except ValueError: return msl, 0
    if not e or e['ret'] != 'main0_out': return msl, 0
    body = msl[e['head']:e['end']]
    n = len(re.findall(r'\breturn\b', body))
    body, k = re.subn(r'^([ \t]*)return out;$', lambda m: f'{m.group(1)}dm_blend0(out, dm_blend);\n{m.group(1)}return out;', body, flags=re.M)
    if not k or k != n: return msl, 0
    bits, rb = abi.BLEND_ZERO_BITS, abi.BLEND_ROUND_BITS
    helper = BLEND_ZERO % ((1 << bits) - 1, (1 << rb) - 1, abi.ROUND_F16, abi.ROUND_8, abi.ROUND_16, abi.BLEND_OFF_FC,
                           ''.join(f'    dm_o.{nm} = dm_rop(dm_bz(dm_o.{nm}, m >> {bits * c}u), r >> {rb * c}u);\n' for nm, c in cols))
    return msl[:e['start']] + helper + '\n' + msl[e['start']:e['head'] - 1] + (', ' if e['params'] else '') + BLEND_ZERO_PARAM + ')' + body + msl[e['end']:], k


# SHFL with a constant lane as Metal's quad and up shuffles (T-204 W1, T-247 W1-D). The translator lowers SHFL to a spirv-cross helper that computes the source lane from the
# Ampere operands (c[4:0] clamp, c[12:8] segment mask) and reads it with spvSubgroupShuffle, a per-lane dynamic index that Apple's GPU expands into several shuffles; the same
# read with a lane relation the compiler can see is one shuffle. Exact against the helper (same lanes read, same result and predicate), applied call site by call site only when
# the helper's whole decode is Ampere's (QUAD_DECODE) and the site's lane operand and c are single-assignment constants:
#   R1 IDX with c = 0x1C03 (segment 0x1C: the lane's quad; clamp 3: every quad lane in range, so the predicate is always 1) and k in 0..3 -> quad_broadcast(v, k), predicate -1
#   R2 BFLY with c = 0x1C03 and k in 1..3 -> quad_shuffle_xor(v, k), predicate -1
#   R3 UP with c = 0 (no segment: the lowest lane is 0, all simd_shuffle_up reaches) and delta 1..16 -> a copy of the helper for that delta reading simd_shuffle_up(v, delta); its bounds test
#      and predicate stay, so a lane below the delta keeps its own value with predicate 0. The delta is a literal, so it is uniform across the SIMD-group as Metal requires.
# Metal's quad is SIMD lanes 4i..4i+3, the numbering spvSubgroupShuffle uses. Lanes read are the helper's, so inactive lanes are no new hazard; nothing here proves lanes active.
# Quad functions only in fragment and kernel functions (stage ps / cs, not mesh); vertex and domain functions have no SIMD-group functions (dmsh_build.spv_single_lane).
# DMSH_QUAD_SHFL=0 turns it off (in dmsh_build.CODE_FP).
QUAD_SHFL = os.environ.get('DMSH_QUAD_SHFL', '1') != '0'
QUAD_HEAD = ('int $CL = $C & 31;', 'uint $B = uint(int(uint($C) >> uint(8)));', 'int $M = int($B) & 31;', 'float $L = as_type<float>(gl_SubgroupInvocationID);',
             'int $LO = as_type<int>($L) & $M;', 'int $N = ~$M;', 'int $X = $CL & $N;', 'int $HI = $X | $LO;')
QUAD_TAIL = ('$P = $OK ? (-1) : 0;', 'float $S = spvSubgroupShuffle(as_type<float>($VAL), uint($SRC));', 'uint $R = uint($OK ? as_type<int>($S) : $VAL);', 'return int($R);')
QUAD_DECODE = {
    'IDX': QUAD_HEAD + ('int $N2 = ~$M;', 'int $Y = $K & $N2;', 'int $SRC = $Y | $LO;', 'bool $OK = uint($SRC) <= uint($HI);') + QUAD_TAIL,
    'BFLY': QUAD_HEAD + ('int $SRC = as_type<int>($L) ^ $K;', 'bool $OK = uint($SRC) <= uint($HI);') + QUAD_TAIL,
    'UP': QUAD_HEAD[1:5] + ('int $SRC = as_type<int>($L) - $K;', 'bool $OK = $SRC >= $LO;') + QUAD_TAIL}
_QUAD_PARAMS = ('VAL', 'K', 'C', 'P')
def _quad_pattern(lines):
    seen, out = set(), []
    for line in lines:
        parts = re.split(r'\$([A-Z0-9]+)', line); rx = ''
        for i, t in enumerate(parts):
            if i % 2 == 0: rx += re.escape(t)
            elif t in seen: rx += f'(?P={t})'
            else: seen.add(t); rx += f'(?P<{t}>_\\d+)'
        out.append(rx)
    return re.compile(r'\{\n[ \t]*' + r'\n[ \t]*'.join(out) + r'\n\}')
QUAD_DECODE_RE = {k: _quad_pattern(v) for k, v in QUAD_DECODE.items()}
QUAD_HELPER = re.compile(r'^(?:static inline __attribute__\(\(always_inline\)\)\n)?int (?P<name>_\d+)\(thread const int& (?P<VAL>_\d+), thread const int& (?P<K>_\d+), '
                         r'thread const int& (?P<C>_\d+), thread int& (?P<P>_\d+), thread uint& gl_SubgroupInvocationID\)\n(?P<body>\{\n.*?\n\})', re.M | re.S)
QUAD_RULES = {'IDX': (0x1C03, range(0, 4)), 'BFLY': (0x1C03, range(1, 4)), 'UP': (0, range(1, 17))}   # kind -> (c, the lane operand's range)
def _quad_consts(body, helpers):
    """{name: value} of the function body's ints assigned once from a literal and otherwise only read as a shuffle helper's lane operand or c"""
    out = {}
    for m in re.finditer(r'\bint (_\d+) = (-?\d+);', body):
        v = m.group(1)
        uses = [u.start() for u in re.finditer(rf'(?<![\w.]){v}\b', body)]
        args = {a.start(i) for a in re.finditer(rf'\b(?:{"|".join(helpers)})\(_\d+, (_\d+), (_\d+), _\d+, gl_SubgroupInvocationID\);', body)
                for i in (1, 2) if a.group(i) == v} if helpers else set()
        if all(u == m.start(1) or u in args for u in uses): out[v] = int(m.group(2))
    return out
def quad_shuffles(msl, stage):
    """→ (msl, {'R1': n, 'R2': n, 'R3': n})"""
    n = {'R1': 0, 'R2': 0, 'R3': 0}
    if not QUAD_SHFL or stage in ('vs', 'ds') or 'spvSubgroupShuffle(' not in msl: return msl, n
    quad = stage in ('ps', 'cs')
    helpers = {}
    for h in QUAD_HELPER.finditer(msl):
        for kind, rx in QUAD_DECODE_RE.items():
            d = rx.fullmatch(h.group('body'))
            if d and all(d.group(p) == h.group(p) for p in _QUAD_PARAMS): helpers[h.group('name')] = (kind, h); break
    if not helpers: return msl, n
    call = re.compile(rf'^(?P<ind>[ \t]*)int (?P<r>_\d+) = (?P<h>{"|".join(helpers)})\((?P<v>_\d+), (?P<k>_\d+), (?P<c>_\d+), (?P<p>_\d+), gl_SubgroupInvocationID\);$', re.M)
    edits, clones = [], {}
    depth, start = 0, None
    for b in BRACE.finditer(msl):   # top-level blocks: the functions whose constants a call site may use
        if b.group() == '{':
            if depth == 0: start = b.start()
            depth += 1; continue
        depth -= 1
        if depth: continue
        body = msl[start:b.end()]
        if not call.search(body): continue
        consts = _quad_consts(body, helpers)
        for m in call.finditer(body):
            kind, h = helpers[m['h']]
            c, lanes = QUAD_RULES[kind]
            k = consts.get(m['k'])
            if consts.get(m['c']) != c or k not in lanes: continue
            if kind == 'UP':
                clone = f"{m['h']}_up{k}"
                clones.setdefault(m['h'], {})[k] = clone
                rep = f"{m['ind']}int {m['r']} = {clone}({m['v']}, {m['k']}, {m['c']}, {m['p']}, gl_SubgroupInvocationID);"; n['R3'] += 1
            elif quad:
                op = 'quad_broadcast' if kind == 'IDX' else 'quad_shuffle_xor'
                rep = f"{m['ind']}{m['p']} = -1; int {m['r']} = as_type<int>({op}(as_type<float>({m['v']}), ushort({k})));"; n['R1' if kind == 'IDX' else 'R2'] += 1
            else: continue
            edits.append((start + m.start(), start + m.end(), rep))
    for name, ks in clones.items():   # each delta's helper after the original one
        _, h = helpers[name]
        d = QUAD_DECODE_RE['UP'].fullmatch(h.group('body'))
        read = f"spvSubgroupShuffle(as_type<float>({d['VAL']}), uint({d['SRC']}))"
        text = ''.join('\n\n' + h.group(0).replace(f'int {name}(', f'int {ks[k]}(', 1).replace(read, f"simd_shuffle_up(as_type<float>({d['VAL']}), ushort({k}))", 1) for k in sorted(ks))
        edits.append((h.end(), h.end(), text))
    for s, e, rep in sorted(edits, reverse=True): msl = msl[:s] + rep + msl[e:]
    return msl, n

# ---------- Direct binding (T-230): a pixel shader's fixed-slot textures and their samplers as [[texture(n)]] / [[sampler(n)]] parameters ----------
# Each sample through the argument buffer first loads the texture's and the sampler's descriptors from it. Bound to the fragment stage's own slots, the shader reads them
# directly: on Ocarina of Time's 70 hottest pixel shaders, 3.3 % less fragment time (median), bit-exact (nutmeg T-230 bench, @spec pipelines). The argument buffer struct keeps
# every member, so its layout, the reflection's arg_ids and every other binding are unchanged; the host writes each member as before and also binds the same resource ID to
# the binding's "direct" slot (nvn_mtl.m). Only scalar textures the host binds from a fixed slot (kind tex) and each one's own sampler (<name>Smplr) take part: no arrays,
# pools, handle tables, buffer textures, images or border twins (_w). The plan is made once per shader from its plain source and applied to every unit cut from it (the alpha
# test and logic operation entries, the readable-tile version), so a slot means one binding in all of them; a texture a unit no longer reads keeps its unused parameter.
# Off by default (DMSH_DIRECT_BIND=1 turns it on; in dmsh_build.CODE_FP): the host side that binds the direct slots is not on main yet (T-230 host redesign,
# notes/.specs/t230-direct-bind-main.md), and a direct parameter nothing binds reads an unbound texture. Off, direct_plan gives [] and no binding gets a "direct" slot
DIRECT_BIND = os.environ.get('DMSH_DIRECT_BIND', '0') == '1'
DIRECT_MAX_TEX, DIRECT_MAX_SAMP = 31, 16   # Metal 4 argument tables: 16 samplers; the host's fragment table takes 32 textures
_DIRECT_ENTRY = 'constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]]'

def direct_plan(msl, bindings):
    """→ [(member name, 'tex' | 'samp', msl type, slot)] for a pixel shader's plain source and reflection; [] when nothing qualifies or the source has no fragment entry"""
    if not DIRECT_BIND or _DIRECT_ENTRY not in msl: return []
    by = {b['msl_name']: b for b in bindings}
    def uses(nm): return len(re.findall(r'\bspvDescriptorSet0\.%s\b' % re.escape(nm), msl))
    tex = [b for b in bindings if b.get('kind') == abi.KIND_TEX and re.match(r'(texture|depth)\w*<', b['msl_type']) and uses(b['msl_name'])]
    samp_kinds = (abi.KIND_SAMP, abi.KIND_SAMP_TEX, abi.KIND_SAMP_ID, abi.KIND_SAMP_UBO)
    keep_t, keep_s = [], []
    for b in sorted(tex, key=lambda b: (-uses(b['msl_name']), b['arg_id'])):   # the most-read first, within the table's limits
        s = by.get(b['msl_name'] + 'Smplr')
        s = s if s and s['msl_type'] == 'sampler' and s.get('kind') in samp_kinds and 'border_bit' not in s and uses(s['msl_name']) else None
        if len(keep_t) >= DIRECT_MAX_TEX or (s and len(keep_s) >= DIRECT_MAX_SAMP): continue
        keep_t.append(b)
        if s: keep_s.append(s)
    plan = [(b['msl_name'], 'tex', b['msl_type'], i) for i, b in enumerate(sorted(keep_t, key=lambda b: b['arg_id']))]
    return plan + [(b['msl_name'], 'samp', 'sampler', i) for i, b in enumerate(sorted(keep_s, key=lambda b: b['arg_id']))]

def direct_apply(msl, plan):
    """The plan on one source: entry points declare the parameters at their slots, every helper that takes the argument buffer takes them too and every call passes them on,
    and the members' reads use them. Raises ValueError when the source has no fragment entry to give them"""
    if not plan or f' d_{plan[0][0]} [[' in msl: return msl   # nothing to do, or done already (the plain source after ps_libraries' fallback)
    if _DIRECT_ENTRY not in msl: raise ValueError('direct binding: no fragment entry with the argument buffer')
    decl = ', '.join(f'{ty} d_{nm} [[{"texture" if k == "tex" else "sampler"}({slot})]]' for nm, k, ty, slot in plan)
    plain = ', '.join(f'{ty} d_{nm}' for nm, k, ty, slot in plan); args = ', '.join(f'd_{nm}' for nm, *_ in plan)
    out = msl.replace(_DIRECT_ENTRY, _DIRECT_ENTRY + ', ' + decl)   # every fragment entry point
    out = re.sub(r'constant spvDescriptorSetBuffer0& spvDescriptorSet0(?! \[\[)(?=\s*[,)])', lambda m: m.group(0) + ', ' + plain, out)   # helpers that take it
    out = re.sub(r'(?<!& )(?<![\w&.])spvDescriptorSet0(?=\s*[,)])', 'spvDescriptorSet0, ' + args, out)   # calls that pass it (not a parameter: '& spvDescriptorSet0')
    for nm, *_ in plan: out = re.sub(r'\bspvDescriptorSet0\.%s\b' % re.escape(nm), f'd_{nm}', out)
    return out
