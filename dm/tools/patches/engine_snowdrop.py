"""Snowdrop engine-wide rewriter patches (unused slot pool shrink, luminance histogram barrier)."""

import bisect
import struct

import nso_asm
import snowdrop_pools
from loader_census import adrp
from nso_match import Function, MatchError, _relative, _signed


def _locate_snowdrop_unused_slot_pool(module):
    """Locate Snowdrop's guarded startup initializer reserving 4,194,304 x 272-byte slots before the three-pool allocator."""
    if snowdrop_pools.find(module.image, module.text_end)[0] is None:
        raise MatchError('not a Snowdrop three-pool engine binary')
    ws = module.text
    starts = sorted(module.functions)
    hits = []

    def fn_of(addr):
        i = bisect.bisect_right(starts, addr) - 1
        if i >= 0 and starts[i] <= addr < module.functions[starts[i]]:
            return starts[i]
        return None

    for idx_abs, w_cnt in enumerate(ws):
        if w_cnt not in (0x52a00801, 0x320a03e1):  # mov w1, #0x400000 (movz or orr bitmask)
            continue
        fn_start = fn_of(idx_abs * 4)
        if fn_start is None:
            continue
        fn_end = module.functions[fn_start]
        base_i = fn_start // 4
        fws = ws[base_i:fn_end // 4]
        w1_k = idx_abs - base_i
        # Find the direct bl right after mov w1, #0x400000 (straight-line arg setup).
        bl_k = None
        for k in range(w1_k + 1, min(len(fws), w1_k + 8)):
            u = fws[k]
            if (u & 0xfc000000) == 0x94000000:
                bl_k = k
                break
            if _relative(u) or u in (0xd65f03c0, 0xd65f0bff, 0xd65f0fff):
                break
            if (u & 31) == 1 and (u & 0xffc00000) not in (0xb9000000, 0xf9000000, 0x39000000):
                break
        if bl_k is None:
            continue
        arg_lo = max(0, bl_k - 7)
        # Verify Pool::Init(xP, 0x400000, 0x110, 0, 0): w2=#0x110, w3=0, w4=0, mov x0, xP.
        w2_ks = [k for k in range(arg_lo, bl_k) if fws[k] == 0x52802202]
        w3_ks = [k for k in range(arg_lo, bl_k) if fws[k] in (0x2a1f03e3, 0xaa1f03e3, 0x52800003)]
        w4_ks = [k for k in range(arg_lo, bl_k) if fws[k] in (0x2a1f03e4, 0xaa1f03e4, 0x52800004)]
        x0_ks = [k for k in range(arg_lo, bl_k)
                 if (fws[k] & 0xffe0ffff) == 0xaa0003e0 and 19 <= ((fws[k] >> 16) & 31) <= 28]
        if not (w2_ks and w3_ks and w4_ks and len(x0_ks) == 1):
            continue
        r_pool = (fws[x0_ks[0]] >> 16) & 31
        setup_lo = min(w1_k, w2_ks[-1], w3_ks[-1], w4_ks[-1], x0_ks[0])
        if any(_relative(fws[k]) or fws[k] in (0xd65f03c0, 0xd65f0bff, 0xd65f0fff) for k in range(setup_lo, bl_k)):
            continue
        # Reject any branch landing inside the argument setup window.
        fn = Function(module, fn_start, [])
        targets = fn.branch_targets()
        if any(fn_start + j * 4 in targets for j in range(setup_lo + 1, bl_k + 1)):
            continue
        # Verify the pool pointer xP was materialized from a GOT/BSS address before the call.
        got_ok = False
        for m in range(bl_k - 1, -1, -1):
            um = fws[m]
            is_ldr = (um & 0xffc0001f) == (0xf9400000 | r_pool)
            is_add = (um & 0xffc0001f) == (0x91000000 | r_pool)
            if not (is_ldr or is_add):
                continue
            rp = (um >> 5) & 31
            if any((fws[k] & 0x9f00001f) == (0x90000000 | rp) for k in range(max(0, m - 5), m)):
                got_ok = True
                break
        if not got_ok:
            continue
        # Verify the callee computes umull x3, w2, w1 (slot_size * slot_count).
        callee = (base_i + bl_k) * 4 + _signed(fws[bl_k] & 0x3ffffff, 26) * 4
        if callee not in module.functions:
            continue
        callee_ws = ws[callee // 4:min(module.functions[callee] // 4, callee // 4 + 10)]
        if not any(u in (0x9ba17c43, 0x9ba27c23) for u in callee_ws):  # umull x3, w2, w1 / umull x3, w1, w2
            continue
        # Verify post-call check: tbz/cbz w0, skip; ldr xT, [xP, #off1]; str xT, [xP, #off2].
        if bl_k + 3 >= len(fws):
            continue
        w_chk, w_ld, w_st = fws[bl_k + 1], fws[bl_k + 2], fws[bl_k + 3]
        if (w_chk & 0xfff8001f) != 0x36000000 and (w_chk & 0xff00001f) != 0x34000000:
            continue
        if (w_ld & 0xffc003e0) != (0xf9400000 | (r_pool << 5)):
            continue
        r_tmp = w_ld & 31
        off1 = ((w_ld >> 10) & 0xfff) * 8
        if (w_st & 0xffc003ff) != (0xf9000000 | (r_pool << 5) | r_tmp):
            continue
        off2 = ((w_st >> 10) & 0xfff) * 8
        if off1 == off2:
            continue
        # Verify guarded static initializer imports (__cxa_guard_acquire, memset, __cxa_guard_release).
        imports = set()
        for k, u in enumerate(fws):
            if (u & 0x7c000000) == 0x14000000:  # b or bl
                tgt = (base_i + k) * 4 + _signed(u & 0x3ffffff, 26) * 4
                sym = module._plt_import(tgt)
                if sym:
                    imports.add(sym)
        if not {'__cxa_guard_acquire', '__cxa_guard_release', 'memset'} <= imports:
            continue
        hits.append((
            fn_start,
            [(
                w1_k * 4,
                struct.pack('<I', w_cnt).hex(),
                '2100a052',
                'Snowdrop unused 272-byte slot pool: 4,194,304 → 65,536 slots, 1.06 GiB → 17 MiB (mov w1,#0x10000)',
            )],
        ))
    if len(hits) != 1:
        raise MatchError(f'expected 1 Snowdrop unused 272-byte slot pool initializer, found {len(hits)}')
    return hits


# Snowdrop's Gfx_Histogram::Compute dispatches histogram_compute_clear.mshader (1x1x1)
# to zero its 4 KB R32F/R32UI ComputeBuffer (1,024 luminance bins) with barrierAfter=0,
# then immediately dispatches histogram_compute.mshader to atomically accumulate into the
# same buffer with no nvnCommandBufferBarrier in between. Under Metal 4's concurrent
# compute encoder (DM_NVN_DISPATCH_BARRIER=game), a late clear erases histogram counts
# and drives CPU auto-exposure to max whiteout (GitHub issue #3659).
def _locate_snowdrop_histogram_clear_barrier(module):
    """Locate Snowdrop's Gfx_Histogram clear->fill dispatch pair and NVN barrier GOT structurally."""
    img, text, text_end = module.image, module.text, module.text_end
    syms = (
        b'shaders/modules/graphics/postfx/hdr/histogram_compute_clear.mshader',
        b'shaders/modules/graphics/postfx/hdr/histogram_compute.mshader',
        b'Gfx_Histogram/ComputeBuffer',
        b'Gfx_Histogram/Staging',
        b'nvnCommandBufferBarrier',
        b'nvnCommandBufferDispatchCompute',
    )
    pos_map = {}
    for sym in syms:
        needle = sym + b'\x00'
        pos = img.find(needle, text_end)
        if pos < 0 or img.find(needle, pos + 1) >= 0:
            raise MatchError(f'Snowdrop: expected unique {sym.decode()} string')
        pos_map[sym] = pos

    # Single scan over .text for adrp + add references to all six strings.
    pg_to_targets = {}
    for sym, pos in pos_map.items():
        pg_to_targets.setdefault(pos & ~0xfff, []).append((sym, pos & 0xfff))
    refs = {sym: [] for sym in syms}
    for i, w in enumerate(text):
        p = adrp(w, 4 * i)
        if p is None:
            continue
        rd, pg = p
        tlist = pg_to_targets.get(pg)
        if not tlist:
            continue
        for j in range(i + 1, min(len(text), i + 8)):
            u = text[j]
            if (u & 0xffc00000) == 0x91000000 and ((u >> 5) & 31) == rd:
                lo = (u >> 10) & 0xfff
                for sym, tlo in tlist:
                    if lo == tlo:
                        refs[sym].append(4 * i)
                if (u & 31) == rd:
                    break
            elif ((u & 0x9f00001f) == (0x90000000 | rd)
                  or (u & 0xfc000000) == 0x94000000
                  or (u & 0xfffffc1f) == 0xd63f0000):
                break
    for sym in syms:
        if len(refs[sym]) != 1:
            raise MatchError(f'Snowdrop: expected 1 reference to {sym.decode()}, found {len(refs[sym])}')

    starts = sorted(module.functions)

    def fn_of(addr):
        pos = bisect.bisect_right(starts, addr) - 1
        if pos >= 0 and starts[pos] <= addr < module.functions[starts[pos]]:
            return starts[pos]
        return None

    def nvn_got_from_ref(ref_pc, sym):
        ri = ref_pc // 4
        call_i = next((j for j in range(ri + 1, min(len(text) - 2, ri + 10))
                       if (text[j] & 0xfc000000) == 0x94000000 or (text[j] & 0xfffffc1f) == 0xd63f0000), None)
        if call_i is None:
            raise MatchError(f'Snowdrop: no GetProcAddress call after {sym.decode()}')
        stores = []
        for j in range(call_i + 1, min(len(text) - 2, call_i + 10)):
            if (text[j] & 0xfc000000) == 0x94000000 or (text[j] & 0xfffffc1f) == 0xd63f0000:
                break
            p = adrp(text[j], 4 * j)
            if p is None:
                continue
            rd, page = p
            u1, u2 = text[j + 1], text[j + 2]
            if (u1 & 0xffc00000) == 0xf9400000 and ((u1 >> 5) & 31) == rd:
                rptr = u1 & 31
                got = page + ((u1 >> 10) & 0xfff) * 8
                if (u2 & 0xfffffc1f) == 0xf9000000 and ((u2 >> 5) & 31) == rptr:  # str x0, [xPtr]
                    stores.append(got)
        if len(stores) != 1:
            raise MatchError(f'Snowdrop: expected 1 GOT store for {sym.decode()}, found {len(stores)}')
        return stores[0]

    bar_got = nvn_got_from_ref(refs[b'nvnCommandBufferBarrier'][0], b'nvnCommandBufferBarrier')
    disp_got = nvn_got_from_ref(refs[b'nvnCommandBufferDispatchCompute'][0], b'nvnCommandBufferDispatchCompute')
    if bar_got % 8 != 0:
        raise MatchError('Snowdrop: unaligned nvnCommandBufferBarrier GOT slot')

    # Derive the NVNcommandBuffer offset inside Snowdrop's command context from the unique DispatchCompute wrapper.
    disp_init_fn = fn_of(refs[b'nvnCommandBufferDispatchCompute'][0])
    disp_pg, disp_lo = disp_got & ~0xfff, (disp_got & 0xfff) // 8
    disp_fns = set()
    for i, w in enumerate(text):
        p = adrp(w, 4 * i)
        if p is None or p[1] != disp_pg or i + 1 >= len(text):
            continue
        u = text[i + 1]
        if (u & 0xffc00000) == 0xf9400000 and ((u >> 5) & 31) == p[0] and ((u >> 10) & 0xfff) == disp_lo:
            f = fn_of(4 * i)
            if f is not None and f != disp_init_fn:
                disp_fns.add(f)
    if len(disp_fns) != 1:
        raise MatchError(f'Snowdrop: expected 1 DispatchCompute wrapper, found {len(disp_fns)}')
    df = Function(module, next(iter(disp_fns)), [])
    cbuf_offs = []
    for k, u in enumerate(df.words[:12]):
        if (u & 0xff800000) == 0x52800000:  # movz wR, #imm16
            r = u & 31
            imm = (u >> 5) & 0xffff
            for kk in range(k + 1, min(len(df.words), k + 5)):
                v = df.words[kk]
                if (v & 0xffffffe0) == (0x8b000000 | (r << 16)):  # add xD, x0, xR
                    cbuf_offs.append(imm)
    if len(cbuf_offs) != 1 or not (0 <= cbuf_offs[0] < 0x10000):
        raise MatchError(f'Snowdrop: expected 1 NVNcommandBuffer offset in DispatchCompute wrapper, found {cbuf_offs}')
    cbuf_off = cbuf_offs[0]

    # Resolve Gfx_Histogram::ComputeShared shader and buffer field offsets from its initializer.
    clr_ref = refs[b'shaders/modules/graphics/postfx/hdr/histogram_compute_clear.mshader'][0]
    fil_ref = refs[b'shaders/modules/graphics/postfx/hdr/histogram_compute.mshader'][0]
    buf_ref = refs[b'Gfx_Histogram/ComputeBuffer'][0]
    init_fn = fn_of(clr_ref)
    if init_fn is None or fn_of(fil_ref) != init_fn or fn_of(buf_ref) != init_fn:
        raise MatchError('Snowdrop: Gfx_Histogram::ComputeShared strings not in one function')
    ifn = Function(module, init_fn, [])

    def find_store_off(ref_pc, base_reg=None):
        start_k = (ref_pc - init_fn) // 4
        for k in range(start_k, min(len(ifn.words), start_k + 45)):
            u = ifn.words[k]
            if (u & 0xffc0001f) == 0xf9000000:  # str x0, [xN, #off]
                rn = (u >> 5) & 31
                if 19 <= rn <= 28 and (base_reg is None or rn == base_reg):
                    return rn, ((u >> 10) & 0xfff) * 8
        raise MatchError(f'Snowdrop: field store not found after {ref_pc:#x}')

    base_reg, clear_sh_off = find_store_off(clr_ref)
    _, fill_sh_off = find_store_off(fil_ref, base_reg)
    _, buf_off = find_store_off(buf_ref, base_reg)

    # Locate the clear->fill dispatch pair in Gfx_Histogram::Compute (anchored by Gfx_Histogram/Staging).
    stg_ref = refs[b'Gfx_Histogram/Staging'][0]
    comp_fn = fn_of(stg_ref)
    if comp_fn is None:
        raise MatchError('Snowdrop: Gfx_Histogram/Staging outside unwind function')
    cfn = Function(module, comp_fn, [])
    stg_k = (stg_ref - comp_fn) // 4
    bar_pg = bar_got & ~0xfff
    hits = []
    for k in range(stg_k):
        u = cfn.words[k]
        if (u & 0xfffffc1f) != (0xf9400001 | ((clear_sh_off // 8) << 10)):  # ldr x1, [xS, #clear_sh_off]
            continue
        blrs = [j for j in range(k + 1, min(stg_k, k + 16)) if (cfn.words[j] & 0xfffffc1f) == 0xd63f0000]
        if len(blrs) < 2:
            continue
        set1, disp1 = blrs[0], blrs[1]
        win1 = cfn.words[set1 + 1:disp1]
        # Verify DispatchCompute(ctx, 1, 1, 1, barrier=0).
        if not (any(w in (0x52800021, 0x320003e1) for w in win1)
                and any(w in (0x52800022, 0x320003e2) for w in win1)
                and any(w in (0x52800023, 0x320003e3) for w in win1)
                and any(w in (0x2a1f03e4, 0xaa1f03e4, 0x52800004) for w in win1)):
            continue
        ctx_moves = [(w >> 16) & 31 for w in win1 if (w & 0xffe0ffff) == 0xaa0003e0 and 19 <= ((w >> 16) & 31) <= 28]
        if len(ctx_moves) != 1:
            continue
        ctx_reg = ctx_moves[0]
        disp_reg = (cfn.words[disp1] >> 5) & 31
        if disp_reg in (0, 1, 2, 3, 4) or disp_reg >= 16:
            continue
        vt_loads = [((w >> 10) & 0xfff) * 8 for w in win1 if (w & 0xffc0001f) == (0xf9400000 | disp_reg)]
        if not vt_loads:
            continue
        disp_vt_off = vt_loads[-1]
        # Verify post-call instruction does not read trampoline scratch (x0/w0, x1/w1, x8/w8).
        if disp1 + 1 >= stg_k:
            continue
        post_w = cfn.words[disp1 + 1]
        if (post_w & 0x7e00001f) in (0x34000000, 0x36000000):  # cbz/cbnz/tbz/tbnz x0/w0
            continue
        md = getattr(module, 'md', None)
        if md is not None:
            post_ins = list(md.disasm(struct.pack('<I', post_w), comp_fn + 4 * (disp1 + 1)))
            if len(post_ins) != 1:
                continue
            post_rd = {post_ins[0].reg_name(r) for r in post_ins[0].regs_access()[0]}
            if post_rd & {'x0', 'w0', 'x1', 'w1', 'x8', 'w8'}:
                continue
        # Verify the immediately following bind of ComputeBuffer + fill shader + DispatchCompute with no barrier between.
        sub = cfn.words[disp1 + 1:min(stg_k, disp1 + 26)]
        has_buf = any((w & 0xfffffc1f) == (0xf9400002 | ((buf_off // 8) << 10)) for w in sub)
        has_fil = any((w & 0xfffffc1f) == (0xf9400001 | ((fill_sh_off // 8) << 10)) for w in sub)
        sub_blrs = [j for j, w in enumerate(sub) if (w & 0xfffffc1f) == 0xd63f0000]
        if not (has_buf and has_fil and len(sub_blrs) >= 2):
            continue
        fill_disp_k = disp1 + 1 + sub_blrs[1]
        win2 = cfn.words[disp1 + 1 + sub_blrs[0] + 1:fill_disp_k]
        fill_disp_reg = (cfn.words[fill_disp_k] >> 5) & 31
        same_vt = any((w & 0xffc0001f) == (0xf9400000 | fill_disp_reg) and ((w >> 10) & 0xfff) * 8 == disp_vt_off for w in win2)
        same_ctx = (0xaa0003e0 | (ctx_reg << 16)) in win2
        if not (same_vt and same_ctx):
            continue
        if any((adrp(cfn.words[j], comp_fn + 4 * j) or (None, None))[1] == bar_pg for j in range(disp1 + 1, fill_disp_k)):
            continue
        hits.append((
            comp_fn,
            {
                'clear_call': 4 * disp1,
                'fill_call': 4 * fill_disp_k,
                'ctx_reg': ctx_reg,
                'disp_reg': disp_reg,
                'fill_disp_reg': fill_disp_reg,
                'cbuf_off': cbuf_off,
                'bar_got': bar_got - comp_fn,
            },
        ))
    if len(hits) != 1:
        raise MatchError(f'Snowdrop: expected 1 Gfx_Histogram clear->fill site, found {len(hits)}')
    return hits[0]


def snowdrop_histogram_clear_barrier(ctx):
    f = ctx.found
    clear_call = ctx.base + f['clear_call']
    fill_call = ctx.base + f['fill_call']
    ctx_reg, disp_reg, fill_disp_reg = f['ctx_reg'], f['disp_reg'], f['fill_disp_reg']
    cbuf_off = f['cbuf_off']
    bar_got = ctx.base + f['bar_got']
    ctx.site(clear_call, nso_asm.BLR(disp_reg).to_bytes(4, 'little').hex())
    ctx.site(fill_call, nso_asm.BLR(fill_disp_reg).to_bytes(4, 'little').hex())
    entry = ctx.here()
    ctx.emit(nso_asm.STP_PRE(31, 30, 31, -16))
    ctx.emit(nso_asm.BLR(disp_reg))
    ctx.emit(0x52800008 | (cbuf_off << 5))  # movz w8, #cbuf_off
    ctx.emit(nso_asm.ADDR(0, ctx_reg, 8))   # add x0, x<ctx_reg>, x8 (&cmdContext->nvnCmdBuf)
    ctx.emit(0x52800621)                    # movz w1, #0x31 (ORDER_PRIMITIVES | INVALIDATE_TEXTURE | INVALIDATE_SHADER)
    ctx.emit(nso_asm.ADRP(8, ctx.here(), bar_got))
    ctx.emit(nso_asm.LDRX(8, 8, (bar_got & 0xfff) // 8))
    ctx.emit(nso_asm.LDRX(8, 8))
    ctx.emit(nso_asm.BLR(8))
    ctx.emit(nso_asm.LDP_POST(31, 30, 31, 16))
    ctx.emit(nso_asm.BR(30))
    ctx.put(clear_call, [nso_asm.BL(clear_call, entry)],
            'Snowdrop histogram: wait for luminance histogram clear before dispatching atomic fill')
