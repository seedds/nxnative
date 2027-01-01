"""Compact engine-wide and opt-in engine-scoped rewriter patches (Trinity, Anvil, Saber, gsys, Unreal)."""

import bisect
import struct

import nso_asm
from loader_census import adrp, ldr64
from nso_match import Function, MatchError, _pc_relative, _relative, _signed, adrp_add_target

from .common import _bl_target, _is_branch_or_ret


# Trinity's refreshRate default is FPS30 (1) when the configuration has no
# value. Select FPS60 (0) on that path. The game uses the same setting for the
# initial NVN interval and its frame clocks. Explicit config values take the
# other branch. Both parser layouts have the same fallback instruction.
trinity_refresh_rate = [
    {'name': 'Trinity 60 fps refresh rate', 'size': size, 'fingerprints': [fingerprint],
     'cuts': [(0x3e0, '28008052', '08008052', 'default refreshRate to FPS60')]}
    for size, fingerprint in (
        (2824, '895e8ea3bfca304a45d6c32dc8fa6e0d3fa7a89e4cc5d1f3fe6401675f863eaa'),
        (2768, 'acc4988bc1d3552528238b5c3054e43d41a968f151b2841067c7f807e3d43637'),
    )
]


# Anvil's indirect culling initializer clears the instance counts through an R32F buffer image.
# The next dispatch uses R32UI atomics on the same words. The pass records its first barrier
# after both dispatches, so a late clear can erase the entries the culling pass appended.
# The clear binder serves other shaders too. Patch its caller in the culling pass,
# reusing the engine's own NVN barrier entry and command buffer immediately after the clear.
def _anvil_nvn_global(img, text, text_end, sym):
    """Resolve an Anvil NVN proc pointer global initialized via nvnDeviceGetProcAddress(sym)."""
    needle = sym + b'\x00'
    pos = img.find(needle, text_end)
    if pos < 0 or img.find(needle, pos + 1) >= 0:
        raise MatchError(f'Anvil: expected unique {sym.decode()} string')
    refs = [4 * i for i in range(len(text) - 1)
            if (text[i] & 0x9f000000) == 0x90000000 and adrp_add_target(img, 4 * i) == pos]
    if len(refs) != 1:
        raise MatchError(f'Anvil: expected 1 reference to {sym.decode()}, found {len(refs)}')
    ri = refs[0] // 4
    # Advance past the first call (nvnDeviceGetProcAddress) and capture its store before the next call.
    call_i = next((j for j in range(ri + 1, min(len(text) - 2, ri + 10))
                   if (text[j] & 0xfc000000) == 0x94000000 or (text[j] & 0xfffffc1f) == 0xd63f0000), None)
    if call_i is None:
        raise MatchError(f'Anvil: no GetProcAddress call after {sym.decode()}')
    stores = []
    for j in range(call_i + 1, min(len(text) - 1, call_i + 10)):
        if (text[j] & 0xfc000000) == 0x94000000 or (text[j] & 0xfffffc1f) == 0xd63f0000:
            break
        p = adrp(text[j], 4 * j)
        if p is None:
            continue
        rd, page = p
        for k in range(j + 1, min(len(text), j + 6)):
            u = text[k]
            if (u & 0xffc0001f) == 0xf9000000 and ((u >> 5) & 31) == rd:  # str x0, [xR, #lo]
                stores.append(page + ((u >> 10) & 0xfff) * 8)
                break
    if len(stores) != 1:
        raise MatchError(f'Anvil: expected 1 global store for {sym.decode()}, found {len(stores)}')
    return stores[0]


def _anvil_loads_global(words, fn_start, target_addr, idx):
    """If words[idx] is adrp + ldr xR, [xR, #lo] loading target_addr, return (lo_idx, rd), else None."""
    p = adrp(words[idx], fn_start + 4 * idx)
    if p is None or p[1] != (target_addr & ~0xfff):
        return None
    rd, lo = p[0], (target_addr & 0xfff) // 8
    for j in range(idx + 1, min(len(words), idx + 6)):
        u = words[j]
        if (u & 0xffc00000) == 0xf9400000 and ((u >> 5) & 31) == rd and ((u >> 10) & 0xfff) == lo:
            return j, u & 31
        if (u & 0x7c000000) == 0x14000000 or (u & 0xfe000000) == 0xd6000000:
            break
    return None


def _anvil_1d_dispatch_info(fn, disp_g, bar_g):
    """Verify an Anvil 1D compute binder (w2=1, w3=1) with conditional nvnCommandBufferBarrier; return (ctx_reg, cmd_off, cbuf_off) or None."""
    words, start = fn.words, fn.start
    hits = []
    for i in range(6, len(words) - 6):
        res = _anvil_loads_global(words, start, disp_g, i)
        if res is None:
            continue
        lo_j, fn_reg = res
        win = words[i:min(len(words), lo_j + 6)]
        if not ((0x320003e2 in win or 0x52800022 in win) and (0x320003e3 in win or 0x52800023 in win)):
            continue
        if (0xd63f0000 | (fn_reg << 5)) not in win:  # blr x<fn_reg>
            continue
        # Command buffer load `ldr x0, [xW, #cbuf_off]` in the dispatch window.
        cbuf_loads = [u for u in win if (u & 0xffc0001f) == 0xf9400000 and ((u >> 5) & 31) != fn_reg]
        if len(cbuf_loads) != 1:
            continue
        wrap_reg = (cbuf_loads[0] >> 5) & 31
        cbuf_off = ((cbuf_loads[0] >> 10) & 0xfff) * 8
        # Preceding `ldr xT, [xCtx, #cmd_off]; ldr xW, [xT]; ... ldp wA, wB, [xW, #0x20]; orr w1, wA, wB; cbnz w1, bar; str xzr, [xW, #0x20]`.
        if words[i - 1] != (0xf900101f | (wrap_reg << 5)):  # str xzr, [xW, #0x20]
            continue
        cbnz_w = words[i - 2]
        if (cbnz_w & 0xff00001f) != 0x35000001:  # cbnz w1, bar_target
            continue
        bar_i = (i - 2) + _signed((cbnz_w >> 5) & 0x7ffff, 19)
        if not (0 <= bar_i <= len(words) - 4):
            continue
        # Verify barrier path loads bar_g and x0 = [xW, #cbuf_off] and calls blr.
        bar_res = _anvil_loads_global(words, start, bar_g, bar_i)
        if bar_res is None:
            continue
        bar_lo, bar_reg = bar_res
        bar_win = words[bar_i:min(len(words), bar_lo + 3)]
        if (0xf9400000 | ((cbuf_off // 8) << 10) | (wrap_reg << 5)) not in bar_win:
            continue
        if (0xd63f0000 | (bar_reg << 5)) not in bar_win:
            continue
        # Locate `ldr xT, [xCtx, #cmd_off]; ldr xW, [xT]` before `ldp [xW, #0x20]`.
        pre = words[max(0, i - 9):i - 3]
        wrap_ldr = next((k for k, u in enumerate(pre) if (u & 0xfffffc1f) == (0xf9400000 | wrap_reg)), None)
        if wrap_ldr is None or wrap_ldr == 0:
            continue
        t_reg = (pre[wrap_ldr] >> 5) & 31
        cmd_ldr = pre[wrap_ldr - 1]
        if (cmd_ldr & 0xffc0001f) != (0xf9400000 | t_reg):
            continue
        ctx_reg = (cmd_ldr >> 5) & 31
        cmd_off = ((cmd_ldr >> 10) & 0xfff) * 8
        hits.append((ctx_reg, cmd_off, cbuf_off))
    return hits[0] if len(hits) == 1 else None


def _locate_anvil_indirect_count_barrier(module):
    """Locate Anvil's indirect culling pass (clear + cull binders and NVN barrier pointer) structurally."""
    img, text_end, text = module.image, module.text_end, module.text
    layout_needle = b'FillBatchInstanceBufferLayout\x00'
    layout_pos = img.find(layout_needle, text_end)
    if layout_pos < 0 or img.find(layout_needle, layout_pos + 1) >= 0:
        raise MatchError('Anvil: FillBatchInstanceBufferLayout string not found uniquely')

    bar_g = _anvil_nvn_global(img, text, text_end, b'nvnCommandBufferBarrier')
    disp_g = _anvil_nvn_global(img, text, text_end, b'nvnCommandBufferDispatchCompute')

    starts = sorted(module.functions)

    def fn_of(addr):
        pos = bisect.bisect_right(starts, addr) - 1
        if pos >= 0:
            s = starts[pos]
            if s <= addr < module.functions[s]:
                return s
        return None

    # 1. Locate FillBatchInstanceBufferLayout constructor.
    layout_refs = [4 * i for i in range(len(text) - 1)
                   if (text[i] & 0x9f000000) == 0x90000000 and adrp_add_target(img, 4 * i) == layout_pos]
    if len(layout_refs) != 1:
        raise MatchError(f'Anvil: expected 1 FillBatchInstanceBufferLayout reference, found {len(layout_refs)}')
    ctor = fn_of(layout_refs[0])
    if ctor is None:
        raise MatchError('Anvil: FillBatchInstanceBufferLayout reference outside unwind function')

    # 2. Among callers of ctor, find the unique 1D compute clear binder taking graphics context in x1.
    ctor_caller_fns = sorted({s for i, w in enumerate(text)
                              if (w & 0xfc000000) == 0x94000000
                              and 4 * (i + _signed(w & 0x3ffffff, 26)) == ctor
                              and (s := fn_of(4 * i)) is not None})
    clear_hits = []
    for s in ctor_caller_fns:
        fn = Function(module, s, [])
        info = _anvil_1d_dispatch_info(fn, disp_g, bar_g)
        if info is None:
            continue
        binder_ctx, cmd_off, cbuf_off = info
        # Confirm x1 (the clear binder's second argument) is saved into binder_ctx in the prologue.
        if not (19 <= binder_ctx <= 28) or (0xaa0103e0 | binder_ctx) not in fn.words[:24]:
            continue
        clear_hits.append((s, cmd_off, cbuf_off))
    if len(clear_hits) != 1:
        raise MatchError(f'Anvil: expected 1 clear compute binder, found {len(clear_hits)}')
    (clear_start, cmd_off, cbuf_off), = clear_hits

    # 3. Among callers of clear, find the unique culling pass calling clear (x5=x6=0) then a second 1D cull binder with no barrier between.
    pass_hits = []
    for i, w in enumerate(text):
        if (w & 0xfc000000) != 0x94000000 or 4 * (i + _signed(w & 0x3ffffff, 26)) != clear_start:
            continue
        caller_start = fn_of(4 * i)
        if caller_start is None:
            continue
        cfn = Function(module, caller_start, [])
        ci = (4 * i - caller_start) // 4
        pre = cfn.words[max(0, ci - 8):ci]
        if 0xaa1f03e5 not in pre or 0xaa1f03e6 not in pre:  # mov x5, xzr; mov x6, xzr
            continue
        ctx_moves = [(u >> 16) & 31 for u in pre if (u & 0xffe0ffff) == 0xaa0003e1 and 19 <= ((u >> 16) & 31) <= 28]
        if len(ctx_moves) != 1:
            continue
        ctx_reg = ctx_moves[0]
        # Verify clear_call + 4 does not consume a return value in x0 or trampoline scratch (x1, x8).
        if ci + 1 >= len(cfn.words):
            continue
        post_w = cfn.words[ci + 1]
        if (post_w & 0x7e00001f) in (0x34000000, 0x36000000):  # cbz/cbnz/tbz/tbnz x0/w0
            continue
        md = getattr(module, 'md', None)
        if md is not None:
            post_ins = list(md.disasm(struct.pack('<I', post_w), caller_start + 4 * (ci + 1)))
            if len(post_ins) != 1:
                continue
            post_rd = {post_ins[0].reg_name(r) for r in post_ins[0].regs_access()[0]}
            if post_rd & {'x0', 'w0', 'x1', 'w1', 'x8', 'w8'}:
                continue
        # Scan forward within 24 instructions for the cull 1D compute binder call passing x2 = x<ctx_reg>.
        cull_matches = []
        for k in range(ci + 1, min(len(cfn.words), ci + 24)):
            if _anvil_loads_global(cfn.words, caller_start, bar_g, k) is not None:
                break  # An existing barrier between clear and cull means this pass is already ordered.
            wk = cfn.words[k]
            if (wk & 0xfc000000) != 0x94000000:
                continue
            tgt = caller_start + 4 * k + 4 * _signed(wk & 0x3ffffff, 26)
            if tgt == clear_start or tgt not in module.functions:
                continue
            if (0xaa0003e2 | (ctx_reg << 16)) not in cfn.words[max(ci + 1, k - 6):k]:  # mov x2, x<ctx_reg>
                continue
            cinfo = _anvil_1d_dispatch_info(Function(module, tgt, []), disp_g, bar_g)
            if cinfo is not None and cinfo[1:] == (cmd_off, cbuf_off):
                cull_matches.append((4 * k, tgt))
        if len(cull_matches) == 1:
            cull_call_off, cull_start = cull_matches[0]
            pass_hits.append((
                caller_start,
                {
                    'clear_call': 4 * ci,
                    'cull_call': cull_call_off,
                    'ctx_reg': ctx_reg,
                    'cmd_off': cmd_off,
                    'cbuf_off': cbuf_off,
                    'barrier': bar_g - caller_start,
                },
                {'clear': clear_start, 'cull': cull_start},
            ))
    if len(pass_hits) != 1:
        raise MatchError(f'Anvil: expected 1 indirect culling pass, found {len(pass_hits)}')
    return pass_hits[0]


def anvil_indirect_count_barrier(ctx):
    clear = ctx.others['clear']
    cull = ctx.others['cull']
    if clear is None or cull is None:
        return
    f = ctx.found
    clear_call = ctx.base + f['clear_call']
    cull_call = ctx.base + f['cull_call']
    ctx_reg, cmd_off, cbuf_off = f['ctx_reg'], f['cmd_off'], f['cbuf_off']
    barrier = ctx.base + f['barrier']
    ctx.site(clear_call, nso_asm.BL(clear_call, clear).to_bytes(4, 'little').hex())
    ctx.site(cull_call, nso_asm.BL(cull_call, cull).to_bytes(4, 'little').hex())
    entry = ctx.here()
    ctx.emit(nso_asm.STP_PRE(31, 30, 31, -16))
    ctx.emit(nso_asm.BL(ctx.here(), clear))
    ctx.emit(nso_asm.LDRX(8, ctx_reg, cmd_off // 8))
    ctx.emit(nso_asm.LDRX(8, 8))
    ctx.emit(nso_asm.LDRX(0, 8, cbuf_off // 8))
    ctx.emit(0x52800221)  # mov w1, #0x11 (ORDER_PRIMITIVES | INVALIDATE_TEXTURE)
    ctx.emit(nso_asm.ADRP(8, ctx.here(), barrier))
    ctx.emit(nso_asm.LDRX(8, 8, (barrier & 0xfff) // 8))
    ctx.emit(nso_asm.BLR(8))
    ctx.emit(nso_asm.LDP_POST(31, 30, 31, 16))
    ctx.emit(nso_asm.BR(30))
    ctx.put(clear_call, [nso_asm.BL(clear_call, entry)], 'Anvil: order the indirect count clear before culling')


def _locate_saber_visibility_barrier(module):
    """Locate Saber's visibility clear/compact pass and NVN barrier dispatcher structurally."""
    img, text_end = module.image, module.text_end
    starts = sorted(module.functions)
    pat6 = bytes.fromhex('e0071f32e103182ae2030032')  # mov w0, #6; mov w1, w24; mov w2, #1
    hits, pos = [], 0
    while True:
        idx = img.find(pat6, pos, text_end)
        if idx < 0:
            break
        hits.append(idx)
        pos = idx + 4
    if len(hits) != 1:
        raise MatchError(f'expected 1 Saber visibility pass-6 dispatch, found {len(hits)}')
    clear_setup = hits[0]
    fn_idx = bisect.bisect_right(starts, clear_setup) - 1
    if fn_idx < 0 or clear_setup >= module.functions[starts[fn_idx]]:
        raise MatchError(f'Saber visibility pass at {clear_setup:#x} is outside unwind functions')
    vis = starts[fn_idx]
    vis_end = module.functions[vis]
    clear = clear_setup + 12
    direct = _bl_target(struct.unpack_from('<I', img, clear)[0], clear)
    if direct not in module.functions:
        raise MatchError('Saber visibility pass clear target missing')

    pass0_at = clear + 0x40
    if pass0_at + 12 > vis_end or img[pass0_at:pass0_at + 12] != bytes.fromhex('e0031f2ae103182ae203152a'):
        raise MatchError('Saber visibility pass 0 dispatch mismatch')
    # Scan for pass 2 indirect dispatch (`ldr x1, [x20, #0xab0]; mov w0, #2; bl indirect; mov w0, #3; mov w1, w24; mov w2, #1`).
    test = indirect = renderer_off = None
    for p in range(clear + 0x80, min(vis_end - 28, clear + 0x100), 4):
        if img[p:p + 8] != bytes.fromhex('815a45f9e0031f32'):
            continue
        tgt = _bl_target(struct.unpack_from('<I', img, p + 8)[0], p + 8)
        if tgt not in module.functions:
            continue
        if img[p + 12:p + 24] != bytes.fromhex('e0070032e103182ae2030032'):
            continue
        w_ren = struct.unpack_from('<I', img, p + 28)[0]
        if (w_ren & 0xffc003ff) != 0xf9400320:  # ldr x0, [x25, #renderer_off]
            continue
        test, indirect = p + 8, tgt
        renderer_off = ((w_ren >> 10) & 0xfff) * 8
        break
    if test is None or renderer_off is None or renderer_off % 8:
        raise MatchError('Saber visibility pass 2/3 compaction pattern mismatch')

    # Locate the unique NVN command-buffer barrier GOT slot used with `ldr x8, [x19, #0x29e0]; adrp x9; mov w1, #8; ldr x9; add x0, x8, #0xa0; blr x9`.
    pat_call = bytes.fromhex('0081029120013fd6')
    barrier_gots, barrier_cand = set(), None
    pos = 0
    while True:
        idx = img.find(pat_call, pos, text_end)
        if idx < 0:
            break
        if idx >= 16:
            w_ctx, w_adrp, w_mov, w_ldr = struct.unpack_from('<4I', img, idx - 16)
            if w_ctx == 0xf954f268 and w_mov == 0x321d03e1:
                page = adrp(w_adrp, idx - 12)
                ld = ldr64(w_ldr)
                if page is not None and ld is not None and page[0] == 9 and ld[:2] == (9, 9):
                    barrier_gots.add(page[1] + ld[2])
                    bi = bisect.bisect_right(starts, idx - 16) - 1
                    if bi >= 0 and idx + 8 <= module.functions[starts[bi]] and barrier_cand is None:
                        barrier_cand = (starts[bi], idx - 16 - starts[bi])
        pos = idx + 4
    if len(barrier_gots) != 1 or barrier_cand is None:
        raise MatchError(f'expected 1 Saber NVN barrier GOT slot, found {len(barrier_gots)}')
    barrier_fn, barrier_off = barrier_cand
    return vis, {
        'clear_off': clear - vis,
        'pass0_off': pass0_at - vis,
        'test_off': test - vis,
        'renderer_off': renderer_off,
        'barrier_off': barrier_off,
    }, {'direct': direct, 'indirect': indirect, 'barrier': barrier_fn}


# Saber clears the visibility bitset (6), sets bits with atomic ORs (0 and 2),
# then compacts it (3). Order both dependencies for static and dynamic objects.
# Keep the barriers in this pass, outside the shared dispatchers.
def saber_visibility_barrier(ctx):
    direct, indirect, barrier_path = ctx.others['direct'], ctx.others['indirect'], ctx.others['barrier']
    if None in (direct, indirect, barrier_path):
        return
    f = ctx.found
    clear, test = ctx.base + f['clear_off'], ctx.base + f['test_off']
    pass0 = ctx.base + f['pass0_off']
    renderer_off, barrier_off = f['renderer_off'], f['barrier_off']
    ldr_ren_hex = (0xf9400320 | ((renderer_off // 8) << 10)).to_bytes(4, 'little').hex()
    ctx.site(clear - 12, 'e0071f32e103182ae2030032')  # pass 6, group count, 1
    ctx.site(pass0, 'e0031f2ae103182ae203152a')       # pass 0, group count, views
    ctx.site(test - 8, '815a45f9e0031f32')            # indirect buffer and pass 2
    ctx.site(test + 4, 'e0070032e103182ae2030032')    # pass 3, group count, 1
    ctx.site(test + 0x14, ldr_ren_hex)                # renderer from the global slot on x25
    ctx.site(barrier_path + barrier_off, '68f254f9')  # current context at renderer + 0x29e0
    ctx.site(barrier_path + barrier_off + 0x10, '0081029120013fd6')  # command buffer at +0xa0, blr x9
    barrier = ctx.address(barrier_path + barrier_off + 4, barrier_path + barrier_off + 12)
    for call, target, why in ((clear, direct, 'order visibility clear before atomic writes'),
                              (test, indirect, 'order visibility writes before compaction')):
        ctx.site(call, nso_asm.BL(call, target).to_bytes(4, 'little').hex())
        entry = ctx.here()
        ctx.emit(nso_asm.STP_PRE(31, 30, 31, -16))
        ctx.emit(nso_asm.BL(ctx.here(), target))
        ctx.emit(nso_asm.LDRX(8, 25, renderer_off // 8))
        ctx.emit(nso_asm.LDRX(8, 8, 0x29e0 // 8))
        ctx.emit(nso_asm.ADDI(0, 8, 0xa0))
        ctx.emit(0x52800421)  # mov w1, #0x21 (ORDER_PRIMITIVES | INVALIDATE_SHADER)
        ctx.emit(nso_asm.ADRP(9, ctx.here(), barrier))
        ctx.emit(nso_asm.LDRX(9, 9, (barrier & 0xfff) // 8))
        ctx.emit(nso_asm.LDP_POST(31, 30, 31, 16))
        ctx.emit(nso_asm.BR(9))
        ctx.put(call, [nso_asm.BL(call, entry)], 'Saber: ' + why)


def _locate_gsys_model_cmd_pool(module):
    """Locate gsys::ModelResource::create's command-pool allocation and agl::GPUMemMgr::alloc structurally."""
    ws = module.text
    starts = sorted(module.functions)

    def fn_of(pc):
        i = bisect.bisect_right(starts, pc) - 1
        if i >= 0 and starts[i] <= pc < module.functions[starts[i]]:
            return starts[i]
        return None

    def parse_alloc_impl(fn_s):
        fn_e = module.functions[fn_s]
        if fn_e - fn_s > 0x100:
            return None
        fws = ws[fn_s // 4:fn_e // 4]
        if not any((u & 0xffffffe0) == 0x3940a000 for u in fws):   # ldrb w*, [x0, #0x28]
            return None
        if 0x7900541f not in fws or 0xf900181f not in fws:        # strh wzr, [x0, #0x2a]; str xzr, [x0, #0x30]
            return None
        adrps, got_pair, mgr_alloc = {}, None, None
        for idx, u in enumerate(fws):
            pc = fn_s + idx * 4
            p = adrp(u, pc)
            if p is not None:
                adrps[p[0]] = pc
                continue
            ld = ldr64(u)
            if got_pair is None and ld is not None and ld[1] in adrps:
                got_pair = (adrps.pop(ld[1]) - fn_s, pc - fn_s, ld[0])
            elif (t2 := _bl_target(u, pc)) is not None and t2 in module.functions:
                mgr_alloc = t2
        if got_pair is None or mgr_alloc is None:
            return None
        if not any(u == (0xf9400000 | (got_pair[2] << 5)) for u in fws[got_pair[1] // 4 + 1:]):   # ldr x0, [xG]
            return None
        return fn_s, got_pair[0], got_pair[1], mgr_alloc

    hits = []
    for k, w in enumerate(ws):
        if (w & 0xfffffc00) != 0x91080c00:   # add xTmp, xSize, #0x203
            continue
        r_tmp, r_size = w & 31, (w >> 5) & 31
        if r_tmp == 31 or r_size == 31 or r_tmp == r_size:
            continue
        s = fn_of(k * 4)
        if s is None:
            continue
        end_k = module.functions[s] // 4
        and_k = bl_k = None
        has_w3_4 = has_w4_1 = False
        alloc_fn = None
        for j in range(k + 1, min(end_k, k + 12)):
            u = ws[j]
            if u == (0x927ef401 | (r_tmp << 5)):   # and x1, xTmp, #~3
                and_k = j
            elif u in (0x52800083, 0x321e03e3):    # mov w3, #4
                has_w3_4 = True
            elif u in (0x52800024, 0x320003e4):    # mov w4, #1
                has_w4_1 = True
            elif (t := _bl_target(u, j * 4)) is not None:
                bl_k, alloc_fn = j, t
                break
            elif _is_branch_or_ret(u):
                break
        if and_k is None or bl_k is None or alloc_fn is None or not (has_w3_4 and has_w4_1) or alloc_fn not in module.functions:
            continue
        # Confirm add xSize, xSize, #0x200 follows after bl GPUMemBlockBase::alloc.
        if not any(ws[j] == (0x91080000 | (r_size << 5) | r_size) for j in range(bl_k + 1, min(end_k, bl_k + 28))):
            continue
        # Verify no branch target enters k..bl_k, stub scratch (x8, x9, x10, NZCV) is dead, and x1 survives to bl.
        fn = Function(module, s, [])
        targets = fn.branch_targets()
        if any(j * 4 in targets for j in range(k + 1, bl_k + 1)):
            continue
        mid_bytes = bytes(module.image[(and_k + 1) * 4:bl_k * 4])
        mid_ins = list(module.md.disasm(mid_bytes, (and_k + 1) * 4))
        if len(mid_ins) * 4 != len(mid_bytes):
            continue
        scratch = {'x8', 'w8', 'x9', 'w9', 'x10', 'w10', 'nzcv'}
        if any(({op.reg_name(r) for r in op.regs_access()[0]} & scratch)
               or ({op.reg_name(r) for r in op.regs_access()[1]} & {'x1', 'w1'})
               for op in mid_ins):
            continue

        impl_info = parse_alloc_impl(alloc_fn)
        if impl_info is None and module.functions[alloc_fn] - alloc_fn <= 0xa0:
            for p in range(alloc_fn, module.functions[alloc_fn], 4):
                t2 = _bl_target(ws[p // 4], p)
                if t2 is not None and t2 in module.functions:
                    impl_info = parse_alloc_impl(t2)
                    if impl_info is not None:
                        break
        if impl_info is None:
            continue
        alloc_impl, adrp_off, ldr_off, mgr_alloc = impl_info

        # Verify GPUMemMgr::alloc layout: align4K(x3), single-block #0x108, flags_off (tbz #0 + ubfx #1,#1), min_pool_off.
        me = module.functions[mgr_alloc]
        mws = ws[mgr_alloc // 4:me // 4]
        if not any((u & 0xffffffe0) == 0x913ffc60 for u in mws):   # add x*, x3, #0xfff
            continue
        if not any((u & 0xffffffe0) == 0x52802100 for u in mws):   # mov w*, #0x108
            continue
        flags_cands = set()
        for idx in range(len(mws) - 1):
            u, u1 = mws[idx], mws[idx + 1]
            if (u & 0xffc00000) == 0x39400000:
                rd, rn, off = u & 31, (u >> 5) & 31, (u >> 10) & 0xfff
                if 19 <= rn <= 28 and u1 == (0x53010400 | (rd << 5) | rd):   # ubfx wR, wR, #1, #1
                    if any((mws[j] & 0xffffffe0) == (0x39400000 | (off << 10) | (rn << 5))
                           and any((mws[j2] & 0xfff8001f) == (0x36000000 | (mws[j] & 31))
                                   for j2 in range(j + 1, min(len(mws), j + 4)))
                           for j in range(idx)):
                        flags_cands.add((rn, off))
        if len(flags_cands) != 1:
            continue
        mgr_reg, flags_off = next(iter(flags_cands))
        pool_cands = set()
        for idx, u in enumerate(mws):
            if (u & 0xffc003e0) == (0xf9400000 | (mgr_reg << 5)):
                rp = u & 31
                poff = ((u >> 10) & 0xfff) * 8
                for j in range(idx + 1, min(len(mws) - 1, idx + 12)):
                    if mws[j] == (0x913ffc00 | (rp << 5) | rp) and mws[j + 1] == (0x9274cc06 | (rp << 5)):
                        pool_cands.add(poff)
        if len(pool_cands) != 1:
            continue
        min_pool_off = next(iter(pool_cands))
        if min_pool_off % 8 or min_pool_off >= 0x8000 or flags_off >= 0x1000:
            continue
        hits.append((
            s,
            {'site_off': and_k * 4 - s, 'src_reg': r_tmp, 'adrp_off': adrp_off,
             'ldr_off': ldr_off, 'flags_off': flags_off, 'min_pool_off': min_pool_off},
            {'GPUMemBlockBase::allocImpl': alloc_impl, 'GPUMemMgr::alloc': mgr_alloc},
        ))

    if len(hits) != 1:
        raise MatchError(f'expected 1 gsys ModelResource::create cmd pool site, found {len(hits)}')
    return hits[0]


def gsys_model_cmd_pool_round(ctx):
    """Round gsys::ModelResource::create's one-shot command-memory pool request up to the
    backing pool size so agl::GPUMemMgr does not allocate unused sub-allocator free-list
    metadata when compact host NVN recordings are smaller than Switch NVN1 pushbuffers.

    agl::GPUMemMgr::createPool sizes a new pool to pool_size = max(align4K(req), min_pool_size)
    (min_pool_size at [GPUMemMgr + min_pool_off], 0x4000 in Breath of the Wild) and allocates
    32 * min(pool_size >> 9, 0x80) + 0x240 bytes of sub-allocator metadata before the 4 KB-aligned
    pool whenever pool_size - req >= 0x200, against 0x260 bytes (1 node) when slack < 0x200.
    Compact host records are smaller than Switch NVN1's fixed 16-slot vertex attrib/stream writes
    (0x2678 vs 0x3e54 on BotW's FldObj_RuinStatueKnight_A-03), turning slack < 0x200 into
    slack >= 0x200 in the same 0x4000 pool and jumping metadata 0x260 -> 0x640 (+0x3e0 B), which
    pushes the 4 KB-aligned pool up a page and overflows the model's RSTB resource heap.
    ModelResource::create allocates this mem_type=1 command pool once right before the model's
    FrameHeap is sealed (x19 for recording is untouched), so rounding req to pool_size uses zero
    extra GPU memory and keeps metadata at 0x260 without changing GPUMemPool's lifetime.
    """
    alloc_impl = ctx.others['GPUMemBlockBase::allocImpl']
    if alloc_impl is None or ctx.others['GPUMemMgr::alloc'] is None:
        return
    f = getattr(ctx, 'found', None) or {'site_off': 0xc1c, 'src_reg': 8, 'adrp_off': 0x2c, 'ldr_off': 0x34, 'flags_off': 0x80, 'min_pool_off': 0x78}
    gpumem_got = ctx.address(alloc_impl + f['adrp_off'], alloc_impl + f['ldr_off'])
    assert gpumem_got % 8 == 0
    site = ctx.base + f['site_off']
    orig_word = 0x927ef401 | (f['src_reg'] << 5)   # and x1, x<src_reg>, #0xfffffffffffffffc
    ctx.site(site, struct.pack('<I', orig_word).hex())

    # x8, x9, x10 and NZCV are verified dead before bl GPUMemBlockBase::alloc.
    start = ctx.here()
    ctx.emit(orig_word)   # and  x1, x<src_reg>, #~3 (original req_size; kept if mgr is null or single-block mode)
    ctx.emit(0x913ffc28)  # add  x8, x1, #0xfff
    ctx.emit(0x9274cd08)  # and  x8, x8, #~0xfff (align4K(req_size))
    ctx.emit(nso_asm.ADRP(9, ctx.here(), gpumem_got))
    ctx.emit(nso_asm.LDRX(9, 9, (gpumem_got & 0xfff) // 8))
    ctx.emit(0xf9400129)  # ldr  x9, [x9] (agl::GPUMemMgr::sInstance)
    cbz_at = ctx.here()
    ctx.emit(0xb4000109)  # cbz  x9, done (+32)
    ctx.emit(0x3940012a | (f['flags_off'] << 10))         # ldrb w10, [x9, #flags_off] (GPUMemMgr flags)
    tbnz_at = ctx.here()
    ctx.emit(0x370000ca)  # tbnz w10, #0, done (+24: single-block pool mode uses align4K(req) + 0x108)
    ctx.emit(0xf9400129 | ((f['min_pool_off'] // 8) << 10))  # ldr  x9, [x9, #min_pool_off] (GPUMemMgr min_pool_size)
    ctx.emit(0x913ffd29)  # add  x9, x9, #0xfff
    ctx.emit(0x9274cd29)  # and  x9, x9, #~0xfff (align4K(min_pool_size))
    ctx.emit(0xeb09011f)  # cmp  x8, x9
    ctx.emit(0x9a898101)  # csel x1, x8, x9, hi (max(align4K(req_size), align4K(min_pool_size)))
    assert ctx.here() == cbz_at + 32 and ctx.here() == tbnz_at + 24
    ctx.emit(nso_asm.B(ctx.here(), site + 4))
    ctx.put(site, [nso_asm.B(site, start)],
            'gsys::ModelResource::create: round one-shot command pool request to pool size to avoid unused GPUMemMgr free-list metadata')


def _locate_unreal_movie_end_marker(module):
    """Locate UE4's Switch movie output handler that folds empty end-of-stream markers into its shared video frame interval."""
    img, ws = module.image, module.text
    if b'_ZN5movie7Decoder' not in img:
        raise MatchError('module does not reference movie::Decoder')

    def base_reg_num(op, reg_id):
        name = op.reg_name(reg_id)
        if len(name) >= 2 and name[0] in 'wx' and name[1:].isdigit():
            return int(name[1:])
        return None

    hits = []
    for fn, end in sorted(module.functions.items()):
        if not (0xa0 <= end - fn <= 0x400):
            continue
        fws = ws[fn // 4:end // 4]
        if 0xd5033bbf not in fws:  # dmb ish (TQueue enqueue barrier)
            continue
        if not any((w & 0xfffffc00) == 0xf9403000 for w in fws):  # ldr xT, [xV, #0x60] (AcquireOutputBufferIndex)
            continue

        # 1. Locate `blr xT` for AcquireOutputBufferIndex (vtable +0x60, 4 stack-slot out pointers in x1..x4) + `cbnz w0, exit`.
        call_k = None
        dec_reg = idx_sp = ts_sp = flags_sp = rem_sp = None
        for k in range(6, len(fws) - 4):
            w = fws[k]
            if (w & 0xfffffc1f) != 0xd63f0000:  # blr xT
                continue
            treg = (w >> 5) & 31
            if treg == 31 or (fws[k + 1] & 0xff00001f) != 0x35000000:  # cbnz w0, exit
                continue
            sp_args = {}
            vt_src = vt_60 = x0_src = None
            for j in range(k - 1, max(-1, k - 12), -1):
                wj = fws[j]
                if _relative(wj) or (wj & 0xfffffc1f) in (0xd63f0000, 0xd61f0000) or wj in (0xd65f03c0, 0xd65f0bff, 0xd65f0fff):
                    break
                if (wj & 0xffc003e0) == 0x910003e0 and (wj & 31) in (1, 2, 3, 4):  # add x1..x4, sp, #imm
                    sp_args.setdefault(wj & 31, (wj >> 10) & 0xfff)
                elif vt_60 is None and (wj & 0xfffffc00) == 0xf9403000 and (wj & 31) == treg:
                    vt_60 = (wj >> 5) & 31
                elif vt_60 is not None and vt_src is None and (wj & 0xfffffc00) == 0xf9400000 and (wj & 31) == vt_60:
                    vt_src = (wj >> 5) & 31
                elif x0_src is None and (wj & 0xffe0ffff) == 0xaa0003e0:  # mov x0, xDec
                    x0_src = (wj >> 16) & 31
            if (len(sp_args) == 4 and len(set(sp_args.values())) == 4
                    and vt_src is not None and (x0_src == vt_src or (x0_src is None and vt_src == 0))):
                if sp_args[2] % 8 == 0 and sp_args[3] % 4 == 0 and sp_args[4] % 4 == 0:
                    call_k = k
                    dec_reg = vt_src
                    idx_sp, ts_sp, flags_sp, rem_sp = sp_args[1], sp_args[2], sp_args[3], sp_args[4]
                    break
        if call_k is None or dec_reg is None or idx_sp is None or ts_sp is None or flags_sp is None or rem_sp is None:
            continue

        # 2. Locate the video-vs-audio decoder check right after `cbnz w0, exit`:
        #    ldr xTmp, [xThis, #off]; cmp xTmp, xDec; b.eq video_timing (or b.ne raw_path)
        br_k = None
        for k in range(call_k + 2, min(len(fws) - 2, call_k + 8)):
            w = fws[k]
            if (w & 0xff00001e) == 0x54000000:  # b.eq (0) or b.ne (1)
                if k >= call_k + 4 and (fws[k - 1] & 0xffe0fc1f) == 0xeb00001f:  # cmp xN, xM
                    rn, rm = (fws[k - 1] >> 5) & 31, (fws[k - 1] >> 16) & 31
                    if dec_reg in (rn, rm):
                        other = rm if rn == dec_reg else rn
                        if (fws[k - 2] & 0xffc0001f) == (0xf9400000 | other) and ((fws[k - 2] >> 5) & 31) != 31:
                            br_k = k
                            break
        if br_k is None:
            continue

        br_w = fws[br_k]
        br_tgt = fn + br_k * 4 + _signed((br_w >> 5) & 0x7ffff, 19) * 4
        if not (fn < br_tgt < end):
            continue
        if (br_w & 1) == 0:  # b.eq video_timing; raw_path immediately follows
            raw_k, video_k = br_k + 1, (br_tgt - fn) // 4
        else:  # b.ne raw_path; video_timing immediately follows
            video_k, raw_k = br_k + 1, (br_tgt - fn) // 4
        if not (raw_k + 1 < len(fws) and video_k < len(fws)):
            continue

        # 3. Verify raw_path is `ldr xTsOut, [sp, #ts_sp]; b enqueue`.
        raw_ldr, raw_b = fws[raw_k], fws[raw_k + 1]
        ldr_ts_sp = 0xf94003e0 | ((ts_sp // 8) << 10)
        if (raw_ldr & 0xffffffe0) != ldr_ts_sp or (raw_b & 0xfc000000) != 0x14000000:
            continue
        ts_out_reg = raw_ldr & 31
        if ts_out_reg == 31:
            continue
        enq_addr = fn + (raw_k + 1) * 4 + _signed(raw_b & 0x3ffffff, 26) * 4
        if not (fn + video_k * 4 < enq_addr < end):
            continue
        enq_k = (enq_addr - fn) // 4

        # 4. Verify video_timing..enqueue updates a static global with a timestamp difference (`sub`)
        #    and does NOT inspect `outFlags` (fail closed if a newer UE4 build already skips EOS).
        ldr_flags_sp = 0xb94003e0 | ((flags_sp // 4) << 10)
        ldr_rem_sp = 0xb94003e0 | ((rem_sp // 4) << 10)
        vseq = fws[video_k:enq_k]
        if any((w & 0xffffffe0) == ldr_flags_sp for w in vseq):
            continue
        if not any((w & 0xffffffe0) == ldr_ts_sp for w in vseq):
            continue
        if not any((w & 0xff20fc00) == 0xcb000000 for w in vseq):  # 64-bit sub (delta = ts - prev_ts)
            continue

        # Track adrp pages defined before or inside video_timing and verify the same global slot is both stored and loaded.
        adrp_pages = {}
        for j in range(enq_k):
            if (ad := adrp(fws[j], fn + j * 4)) is not None:
                adrp_pages[ad[0]] = ad[1]
        g_stores, g_loads = set(), set()
        for w in vseq:
            if (w & 0xffc00000) == 0xf9000000:  # str xRt, [xRn, #imm]
                rn = (w >> 5) & 31
                if rn in adrp_pages:
                    g_stores.add(adrp_pages[rn] + ((w >> 10) & 0xfff) * 8)
            elif (ld := ldr64(w)) is not None:
                _, rn, off = ld
                if rn in adrp_pages:
                    g_loads.add(adrp_pages[rn] + off)
        if not (g_stores & g_loads):
            continue

        # 5. Verify enqueue..end performs TQueue enqueue (`dmb ish`), checks `outFlags == 4` (EndOfStream),
        #    and loops back on `outRemaining > 0` (`cmp wR, #0; b.gt`).
        eseq = fws[enq_k:]
        if 0xd5033bbf not in eseq:
            continue
        eos_ok = False
        for j in range(len(eseq) - 1):
            if (eseq[j] & 0xffffffe0) == ldr_flags_sp:
                freg = eseq[j] & 31
                if any(eseq[m] == (0x7100101f | (freg << 5)) for m in range(j + 1, min(len(eseq), j + 4))):
                    eos_ok = True
                    break
        if not eos_ok:
            continue
        loop_ok = False
        for j in range(len(eseq) - 2):
            if (eseq[j] & 0xffffffe0) == ldr_rem_sp:
                rreg = eseq[j] & 31
                if eseq[j + 1] == (0x7100001f | (rreg << 5)) and (eseq[j + 2] & 0xff00001f) == 0x5400000c:  # b.gt
                    tgt = fn + (enq_k + j + 2) * 4 + _signed((eseq[j + 2] >> 5) & 0x7ffff, 19) * 4
                    if fn < tgt <= fn + call_k * 4:
                        loop_ok = True
                        break
        if not loop_ok:
            continue

        # 6. Verify displaced instruction at `video_k` is a non-PC-relative load writing a scratch register (x0..x17)
        #    that is dead on entry to `raw_path -> enqueue`.
        site_word = fws[video_k]
        if _pc_relative(site_word):
            continue
        # Accept unsigned-offset load (ldrb/ldrh/ldr w/ldr x) into caller-saved scratch_reg (0..17), with rd != rn.
        if (site_word & 0x3fc00000) != 0x39400000:
            continue
        scratch_reg = site_word & 31
        base_rn = (site_word >> 5) & 31
        if scratch_reg > 17 or scratch_reg == base_rn or scratch_reg == ts_out_reg:
            continue
        md = getattr(module, 'md', None)
        if md is None:
            from capstone import CS_ARCH_ARM64, CS_MODE_ARM, Cs
            md = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
            md.detail = True
        enq_bytes = struct.pack('<' + 'I' * len(eseq), *eseq)
        dead = False
        for op in md.disasm(enq_bytes, enq_addr):
            if op.mnemonic == 'bl':
                dead = True
                break
            reads, writes = op.regs_access()
            if any(base_reg_num(op, r) == scratch_reg for r in reads):
                dead = False
                break
            if any(base_reg_num(op, r) == scratch_reg for r in writes):
                dead = True
                break
            if op.mnemonic.startswith(('b', 'cb', 'tb')) or op.mnemonic == 'ret':
                break
        if not dead:
            continue

        hits.append((
            fn,
            {
                'site_off': video_k * 4,
                'raw_off': raw_k * 4,
                'flags_sp': flags_sp,
                'scratch_reg': scratch_reg,
                'site_word': site_word,
            },
        ))
    if len(hits) != 1:
        raise MatchError(f'expected 1 Unreal movie end marker handler, found {len(hits)}')
    return hits[0]


def unreal_movie_end_marker(ctx):
    # UE4's Switch player uses a shared frame interval to join loops. A zero-time end
    # marker after the last picture makes that interval negative, so the next movie's
    # first timestamp wraps. Keep the SDK marker and queue it through the existing
    # raw-timestamp path, without running the video timing code (reference/movies.md).
    f = ctx.found
    site = ctx.base + f['site_off']
    raw = ctx.base + f['raw_off']
    flags_sp = f['flags_sp']
    scratch = f['scratch_reg']
    site_word = f['site_word']
    ctx.site(site, struct.pack('<I', site_word).hex())
    start = ctx.here()
    ctx.emit(0xb94003e0 | ((flags_sp // 4) << 10) | scratch)  # ldr w<scratch>, [sp, #flags_sp]
    ctx.emit(0x37100060 | scratch)                             # tbnz w<scratch>, #2, +12 (BufferFlags_EndOfStream)
    ctx.emit(site_word)                                        # displaced first instruction of video timing
    ctx.emit(nso_asm.B(ctx.here(), site + 4))
    ctx.emit(nso_asm.B(ctx.here(), raw))
    ctx.put(site, [nso_asm.B(site, start)], 'Unreal movie player: exclude end markers from video frame timing')
