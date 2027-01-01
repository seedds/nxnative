"""REDengine 3 engine-wide rewriter patches (VA reservation shrink, 4.04 & 3.x luminance histogram barriers)."""

import bisect
import struct

import nso_asm
from loader_census import adrp, ldr64
from nso_match import MatchError, _relative, _signed, adrp_add_target


def _locate_redengine_va_reserve(module):
    """Locate REDengine 3's 48 GiB AllocateAddressRegion wrapper and its 8 GiB + 32 GiB sub-range initializer."""
    ws = module.text
    starts = sorted(module.functions)

    def fn_of(addr):
        i = bisect.bisect_right(starts, addr) - 1
        if i >= 0 and starts[i] <= addr < module.functions[starts[i]]:
            return starts[i]
        return None

    va1_hits = []
    for fn, sites in module.callers('_ZN2nn2os21AllocateAddressRegionEPmm').items():
        end = module.functions[fn]
        if len(sites) != 1 or end - fn > 128:
            continue
        fws = ws[fn // 4:end // 4]
        bl_k = sites[0] // 4
        win_lo = max(0, bl_k - 6)
        mov48 = [k for k in range(win_lo, bl_k) if fws[k] in (0xd2c00181, 0xb25e07e1)]  # mov x1, #0xc00000000 (movz or orr)
        if len(mov48) != 1:
            continue
        k48 = mov48[0]
        if any(_relative(fws[k]) or fws[k] in (0xd65f03c0, 0xd65f0bff, 0xd65f0fff) for k in range(k48, bl_k)):
            continue
        if any((fws[k] & 31) == 1 and (fws[k] & 0xffc00000) not in (0xb9000000, 0xf9000000, 0x39000000)
               for k in range(k48 + 1, bl_k)):
            continue
        # x0 receives &g_va_base via adrp xR + add x0, xR, #imm before bl.
        has_x0_addr = False
        for k in range(win_lo, bl_k):
            if (fws[k] & 0xffc0001f) == 0x91000000:
                r = (fws[k] >> 5) & 31
                if any((fws[j] & 0x9f00001f) == (0x90000000 | r) for j in range(win_lo, k)):
                    has_x0_addr = True
                    break
        if not has_x0_addr:
            continue
        # Post-call stores page size 0x1000.
        if not any((fws[k] & ~0x1f) in (0x321403e0, 0x52820000) for k in range(bl_k + 1, len(fws))):
            continue
        va1_hits.append((
            fn,
            [(
                k48 * 4,
                struct.pack('<I', fws[k48]).hex(),
                '0100b6d2',
                'REDengine 3 VA reservation: mov x1,#0xc00000000 (48 GiB) → #0xb0000000 (2.75 GiB)',
            )],
        ))
    if len(va1_hits) != 1:
        raise MatchError(f'expected 1 REDengine 3 48 GiB VA reservation wrapper, found {len(va1_hits)}')

    seen_fns = set()
    va2_hits = []
    for idx_abs, w in enumerate(ws):
        if (w & ~0x1f) not in (0xd2c00040, 0xb25f03e0):  # mov xR, #0x200000000 (8 GiB: movz or orr)
            continue
        fn = fn_of(idx_abs * 4)
        if fn is None or fn in seen_fns:
            continue
        seen_fns.add(fn)
        end = module.functions[fn]
        if end - fn > 256:
            continue
        fws = ws[fn // 4:end // 4]
        i8 = [k for k, u in enumerate(fws) if (u & ~0x1f) in (0xd2c00040, 0xb25f03e0)]
        i32 = [k for k, u in enumerate(fws) if (u & ~0x1f) in (0xd2c00100, 0xb25d03e0)]  # 32 GiB
        if len(i8) != 1 or len(i32) != 1 or i8[0] >= i32[0]:
            continue
        k8, k32 = i8[0], i32[0]
        r8, r32 = fws[k8] & 31, fws[k32] & 31
        if r8 > 28 or r32 > 28:
            continue
        bls_mid = [k for k in range(k8 + 1, k32) if (fws[k] & 0xfc000000) == 0x94000000]
        bls_end = [k for k in range(k32 + 1, len(fws)) if (fws[k] & 0xfc000000) == 0x94000000]
        if not (bls_mid and bls_end):
            continue
        if not any((fws[k] & ~0x1f) in (0x320007e0, 0x52800060, 0xb24007e0, 0xd2800060)
                   for k in range(bls_mid[-1] + 1, bls_end[-1])):
            continue
        va2_hits.append((
            fn,
            [
                (
                    k8 * 4,
                    struct.pack('<I', fws[k8]).hex(),
                    struct.pack('<I', 0xd2a30000 | r8).hex(),
                    f'REDengine 3 small-block VA range: mov x{r8},#0x200000000 (8 GiB) → #0x18000000 (384 MiB)',
                ),
                (
                    k32 * 4,
                    struct.pack('<I', fws[k32]).hex(),
                    struct.pack('<I', 0xd2b20000 | r32).hex(),
                    f'REDengine 3 TLSF heap VA range: mov x{r32},#0x800000000 (32 GiB) → #0x90000000 (2.25 GiB)',
                ),
            ],
        ))
    if len(va2_hits) != 1:
        raise MatchError(f'expected 1 REDengine 3 sub-range VA initializer, found {len(va2_hits)}')
    return [va1_hits[0], va2_hits[0]]


# REDengine 3 (The Witcher 3: Wild Hunt) clears its 256-bin (1,024-byte) luminance histogram SSBO with a compute shader and immediately dispatches the atomic fill into
# the same SSBO with no nvnCommandBufferBarrier between them (it only records barrier 0x21 = ORDER_PRIMITIVES | INVALIDATE_SHADER between fill and reduce). Under NVN's
# barrier model, Metal 4's concurrent compute encoder can overlap clear and fill, dropping histogram counts until the reducer writes NaN and eye adaptation latches max
# exposure permanently (GitHub issue #3048, docs/reference/rendering.md#compute-histogram-clear-races-its-atomic-fill).
# - 4.04 (0100E67012924000 v262144): ClearBuffer (0xf58c9c, size 0xbc) is a standalone void helper whose sole caller is eye adaptation (0xfe1880), and Barrier0x21
#   (0x864d80, size 0x28) is a 0-arg void tail-call wrapper for nvnCommandBufferBarrier(cmd, 0x21). Replacing ClearBuffer's final ret (+0xb8) with b Barrier0x21 emits the
#   missing barrier right after the compute clear with zero trampoline overhead.
# - 3.7 (0100E67012924000 v0 main+0x1c46e70; 0100BFE00E9CA000 3.7 main+0x1c50800): ClearBuffer and the barrier call are inlined into the 0xd42c-byte eye-adaptation
#   function. The trampoline calls nvnCommandBufferBarrier(cmd, 0x21) before dispatching the fill at +0x6f4 using the same command-buffer lookup the game uses at +0x798..+0x7cc.
def _locate_redengine_histogram_clear_barrier_404(module):
    """Locate REDengine 3 4.04's ClearBuffer helper and nvnCommandBufferBarrier(0x21) tail-call wrapper."""
    img, text_end, ws = module.image, module.text_end, module.text
    needle = b'nvnCommandBufferBarrier\x00'
    s_off = img.find(needle, text_end)
    if s_off < 0 or img.find(needle, s_off + 1) >= 0:
        raise MatchError('expected unique nvnCommandBufferBarrier string')
    refs = [i for i in range(len(ws) - 1)
            if (ws[i] & 0x9f00001f) == 0x90000001 and adrp_add_target(img, i * 4) == s_off]
    if len(refs) != 1:
        raise MatchError(f'expected 1 nvnCommandBufferBarrier string reference, found {len(refs)}')

    # Follow the GetProcAddress call after the string load to find where the function pointer is stored.
    ref_i = refs[0]
    call_i = None
    for k in range(ref_i + 2, min(len(ws), ref_i + 14)):
        w = ws[k]
        if (w & 0xfffffc1f) == 0xd63f0000 or (w & 0xfc000000) == 0x94000000:
            call_i = k
            break
        if _relative(w) or w in (0xd65f03c0, 0xd65f0bff, 0xd65f0fff) or (w & 0xfffffc1f) == 0xd61f0000:
            break
    if call_i is None:
        raise MatchError('no GetProcAddress call after nvnCommandBufferBarrier string load')

    bar_slot = None
    is_got = False
    adrp_page, got_addr = {}, {}
    for k in range(call_i + 1, min(len(ws), call_i + 18)):
        w = ws[k]
        if _relative(w) or (w & 0xfffffc1f) in (0xd63f0000, 0xd61f0000) or w in (0xd65f03c0, 0xd65f0bff, 0xd65f0fff):
            break
        if (ad := adrp(w, k * 4)) is not None:
            r, pg = ad
            adrp_page[r] = pg
            got_addr.pop(r, None)
        elif (ld := ldr64(w)) is not None:
            rd, rn, off = ld
            if rn in adrp_page:
                got_addr[rd] = adrp_page[rn] + off
            else:
                got_addr.pop(rd, None)
            adrp_page.pop(rd, None)
        elif (w & 0xffc0001f) == 0xf9000000:  # str x0, [xRn, #imm]
            rn = (w >> 5) & 31
            off = ((w >> 10) & 0xfff) * 8
            if off == 0 and rn in got_addr:
                bar_slot, is_got = got_addr[rn], True
                break
            if rn in adrp_page:
                bar_slot, is_got = adrp_page[rn] + off, False
                break
    if bar_slot is None:
        raise MatchError('cannot locate nvnCommandBufferBarrier proc-pointer slot')

    # Locate Barrier0x21: sole 0-arg void 1-bl tail-call wrapper invoking nvnCommandBufferBarrier(cmd, 0x21).
    barriers = []
    for fn, end in sorted(module.functions.items()):
        if not (0x18 <= end - fn <= 0x50):
            continue
        fws = ws[fn // 4:end // 4]
        if (fws[-1] & 0xfffffc1f) != 0xd61f0000:  # tail br xT
            continue
        tail_reg = (fws[-1] >> 5) & 31
        if tail_reg == 31 or 0x52800421 not in fws:  # mov w1, #0x21
            continue
        if not any((w & 0xfffffc1f) == 0x91010000 and ((w >> 5) & 31) != 31 for w in fws[:-1]):  # add x0, xR, #0x40
            continue
        bl_count = 0
        bad = False
        b_adrp, b_got, b_fn = {}, set(), set()
        for k, w in enumerate(fws[:-1]):
            if (w & 0xfc000000) == 0x94000000:
                bl_count += 1
                for r in range(19):
                    b_adrp.pop(r, None)
                    b_got.discard(r)
                    b_fn.discard(r)
                continue
            if _relative(w) or (w & 0xfffffc1f) in (0xd63f0000, 0xd61f0000) or w in (0xd65f03c0, 0xd65f0bff, 0xd65f0fff):
                bad = True
                break
            if (ad := adrp(w, fn + k * 4)) is not None:
                r, pg = ad
                b_adrp[r] = pg
                b_got.discard(r)
                b_fn.discard(r)
            elif (ld := ldr64(w)) is not None:
                rd, rn, off = ld
                if is_got:
                    if off == 0 and rn in b_got:
                        b_fn.add(rd)
                        b_got.discard(rd)
                    elif rn in b_adrp and b_adrp[rn] + off == bar_slot:
                        b_got.add(rd)
                        b_fn.discard(rd)
                    else:
                        b_got.discard(rd)
                        b_fn.discard(rd)
                else:
                    if rn in b_adrp and b_adrp[rn] + off == bar_slot:
                        b_fn.add(rd)
                    else:
                        b_fn.discard(rd)
                b_adrp.pop(rd, None)
        if not bad and bl_count == 1 and tail_reg in b_fn:
            barriers.append(fn)
    if len(barriers) != 1:
        raise MatchError(f'expected 1 REDengine 3 4.04 Barrier0x21 wrapper, found {len(barriers)}')
    barrier_fn = barriers[0]

    def has_vtable68_dispatch_1d(seq):
        if not any(w in (0x52800022, 0x320003e2) for w in seq):  # mov w2, #1
            return False
        if not any(w in (0x52800023, 0x320003e3) for w in seq):  # mov w3, #1
            return False
        for k in range(len(seq) - 2):
            w0, w1, w2 = seq[k], seq[k + 1], seq[k + 2]
            if (w0 & 0xffffffe0) == 0xf9400000:  # ldr xD, [x0]
                d = w0 & 31
                if d != 31 and w1 == (0xf9403400 | (d << 5) | d) and w2 == (0xd63f0000 | (d << 5)):
                    return True
        return False

    def is_clear_buffer(fn):
        end = module.functions.get(fn)
        if end is None or not (0x40 <= end - fn <= 0x200):
            return False
        fws = ws[fn // 4:end // 4]
        if fws[-1] != 0xd65f03c0:  # single final ret
            return False
        for k, w in enumerate(fws[:-1]):
            if w in (0xd65f03c0, 0xd65f0bff, 0xd65f0fff) or (w & 0xfffffc1f) == 0xd61f0000:
                return False
            if (w & 0xfc000000) == 0x94000000:
                continue
            rel = _relative(w)
            if rel and not (fn <= fn + k * 4 + rel[1] < end):
                return False
        if not has_vtable68_dispatch_1d(fws):
            return False
        # Verify 64-thread 1D uint32-word workgroup calculation: ((bytes >> 2) + 0x3f) >> 6 -> w1.
        for i, w in enumerate(fws):
            if (w & 0xfffffc00) != 0x53027c00:  # lsr wA, wB, #2
                continue
            ra = w & 31
            for j in range(i + 1, min(len(fws), i + 6)):
                wj = fws[j]
                if (wj & 0xfffffc00) == 0x1100fc00 and ((wj >> 5) & 31) == ra:  # add wC, wA, #0x3f
                    rc = wj & 31
                    for m in range(j + 1, min(len(fws), j + 6)):
                        wm = fws[m]
                        if (wm & 0xfffffc1f) == 0x53067c01 and ((wm >> 5) & 31) == rc:  # lsr w1, wC, #6
                            return True
        return False

    # Find ClearBuffer as the callee called before Barrier0x21 (with a 1D compute fill dispatch between them).
    starts = sorted(module.functions)

    def fn_of(addr):
        i = bisect.bisect_right(starts, addr) - 1
        if i >= 0 and starts[i] <= addr < module.functions[starts[i]]:
            return starts[i]
        return None

    bar_calls = []
    for i, w in enumerate(ws):
        if (w & 0xfc000000) == 0x94000000 and i * 4 + _signed(w & 0x3ffffff, 26) * 4 == barrier_fn:
            cfn = fn_of(i * 4)
            if cfn is not None:
                bar_calls.append((cfn, i * 4))

    clear_hits = set()
    for cfn, bar_at in bar_calls:
        for i in range(cfn // 4, bar_at // 4):
            w = ws[i]
            if (w & 0xfc000000) != 0x94000000:
                continue
            callee = i * 4 + _signed(w & 0x3ffffff, 26) * 4
            if is_clear_buffer(callee) and has_vtable68_dispatch_1d(ws[i + 1:bar_at // 4]):
                clear_hits.add(callee)
    if len(clear_hits) != 1:
        raise MatchError(f'expected 1 REDengine 3 4.04 ClearBuffer helper, found {len(clear_hits)}')
    clear_fn = next(iter(clear_hits))
    ret_off = (module.functions[clear_fn] - 4) - clear_fn
    if abs(barrier_fn - (clear_fn + ret_off)) >= 0x8000000:
        raise MatchError('REDengine 3 4.04 Barrier0x21 out of direct branch range from ClearBuffer')
    return clear_fn, {'ret_off': ret_off}, {'barrier': barrier_fn}


def redengine_histogram_clear_barrier_404(ctx):
    barrier = ctx.others.get('barrier')
    if barrier is None:
        return
    ret_off = ctx.base + ctx.found['ret_off']
    ctx.site(ret_off, 'c0035fd6')
    ctx.put(ret_off, [nso_asm.B(ret_off, barrier)],
            'REDengine 3 ClearBuffer: tail-call nvnCommandBufferBarrier(0x21) after compute clear')


def _locate_redengine_histogram_clear_barrier_3x(module):
    """Locate REDengine 3.x's inlined luminance histogram fill dispatch and post-fill nvnCommandBufferBarrier(0x21)."""
    img, text_end = module.image, module.text_end
    starts = sorted(module.functions)
    pat = bytes.fromhex('2104805200013fd6')  # mov w1, #0x21; blr x8
    hits = []
    pos = 0
    while True:
        idx = img.find(pat, pos, text_end)
        if idx < 0:
            break
        pos = idx + 4
        if idx < 48:
            continue
        i = bisect.bisect_right(starts, idx) - 1
        if i < 0 or idx >= module.functions[starts[i]]:
            continue
        fn = starts[i]
        fn_end = module.functions[fn]
        if fn_end - fn < 0x4000 or idx - fn < 0x80:
            continue
        w_add = struct.unpack_from('<I', img, idx - 12)[0]
        w_bar_adrp = struct.unpack_from('<I', img, idx - 8)[0]
        w_bar_ldr = struct.unpack_from('<I', img, idx - 4)[0]
        if w_add != 0x91010100 or (w_bar_adrp & 0x9f00001f) != 0x90000008 or (w_bar_ldr & 0xffc003ff) != 0xf9400108:
            continue
        lu = struct.unpack_from('<9I', img, idx - 48)
        if not (
            (lu[0] & 0xffe0001f) == 0x52800009      # mov w9, #idx_lo
            and lu[1] == 0x72a00029                 # movk w9, #1, lsl #16
            and lu[2] == 0x52845e0a                 # mov w10, #0x22f0
            and lu[3] == 0xb8696909                 # ldr w9, [x8, x9]
            and lu[4] == 0x51000529                 # sub w9, w9, #1
            and lu[5] == 0x9baa2128                 # umaddl x8, w9, w10, x8
            and (lu[6] & 0xffe0001f) == 0x52800009  # mov w9, #cmd_lo
            and lu[7] == 0x72a00ec9                 # movk w9, #0x76, lsl #16
            and lu[8] == 0xf8696908                 # ldr x8, [x8, x9]
        ):
            continue
        lo = max(fn, idx - 0x160)
        fill_hits = []
        for off in range(idx - 48 - 28, lo - 1, -4):
            if struct.unpack_from('<I', img, off)[0] != 0xd63f0100:  # blr x8
                continue
            p0, p1, p2, p3, p4, p5 = struct.unpack_from('<6I', img, off + 4)
            if not (
                (p0 & 0xffc003ff) == 0x910003e0       # add x0, sp, #imm
                and p1 == 0x2a1f03e1                  # mov w1, wzr
                and (p2 & 0xffc003ff) == 0xb90003ff   # str wzr, [sp, #imm]
                and (p3 & 0xfc000000) == 0x94000000   # bl ...
                and (p4 & 0x9f00001f) == 0x90000008   # adrp x8, device_state
                and (p5 & 0xffc003ff) == 0xf9400108   # ldr x8, [x8, #off]
            ):
                continue
            pre_lo = max(fn, off - 40)
            pre = list(struct.unpack_from(f'<{(off - pre_lo) // 4}I', img, pre_lo))
            vt = [k for k in range(len(pre) - 1) if pre[k] == 0xf9400008 and pre[k + 1] == 0xf9403508]
            if not vt:
                continue
            tail = pre[vt[-1] + 2:]
            if any(_relative(u) or u in (0xd65f03c0, 0xd65f0bff, 0xd65f0fff) for u in tail):
                continue
            if 0x320003e2 in tail and 0x320003e3 in tail and any((u & 0xffe0ffff) == 0x2a0003e1 for u in tail):
                fill_hits.append(off)
        if len(fill_hits) == 1:
            hits.append((
                fn,
                {
                    'fill_off': fill_hits[0] - fn,
                    'dev_off': fill_hits[0] + 20 - fn,
                    'lookup_off': idx - 48 - fn,
                    'barrier_off': idx - 8 - fn,
                    'lookup': lu,
                },
            ))
    if len(hits) != 1:
        raise MatchError(f'expected 1 REDengine 3.x histogram fill/barrier site, found {len(hits)}')
    return hits[0]


def redengine_histogram_clear_barrier_37(ctx):
    base = ctx.base
    found = ctx.found
    fill_call = base + found['fill_off']
    lookup_off = base + found['lookup_off']
    barrier_off = base + found['barrier_off']
    lookup = found['lookup']
    ctx.site(fill_call, '00013fd6')
    ctx.site(lookup_off, b''.join(struct.pack('<I', w) for w in lookup).hex() + '00010191')
    ctx.site(barrier_off + 8, '2104805200013fd6')
    device_state = ctx.address(base + found['dev_off'])
    barrier = ctx.address(barrier_off)
    start = ctx.here()
    emit = ctx.emit

    emit(nso_asm.STP_PRE(0, 1, 31, -0x30))
    emit(nso_asm.STP(2, 3, 31, 0x10))
    emit(nso_asm.STP(8, 30, 31, 0x20))

    # The same current-command-buffer lookup the game uses after the fill.
    emit(nso_asm.ADRP(8, ctx.here(), device_state))
    emit(nso_asm.LDRX(8, 8, (device_state & 0xFFF) // 8))
    for word in lookup:
        emit(word)
    emit(nso_asm.ADDI(0, 8, 0x40))
    emit(nso_asm.ADRP(8, ctx.here(), barrier))
    emit(nso_asm.LDRX(8, 8, (barrier & 0xFFF) // 8))
    emit(0x52800421)  # mov w1, #0x21
    emit(nso_asm.BLR(8))

    emit(nso_asm.LDP(8, 30, 31, 0x20))
    emit(nso_asm.LDP(2, 3, 31, 0x10))
    emit(nso_asm.LDP_POST(0, 1, 31, 0x30))
    emit(nso_asm.BR(8))  # Original fill call with its arguments and return address.
    ctx.put(fill_call, [nso_asm.BL(fill_call, start)],
            'REDengine 3 histogram: wait for luminance histogram clear before dispatching fill')
