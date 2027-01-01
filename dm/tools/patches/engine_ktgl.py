"""KTGL / Gust engine-wide rewriter patches (inflate batching, KIDS read-ahead, upload retry, boot sysload)."""

import bisect
import struct

import nso_asm
from nso_match import Function, MatchError, _relative, _signed, locator_searches

from .common import _ktgl_flag_readers, _ktgl_op_gprs, _ktgl_reg_dead_at


_boot_sysload_hold = 'Atelier Lydie & Suelle boot system-load banner deadlock'
_boot_nop_hex = struct.pack('<I', 0xd503201f).hex()


def _locate_boot_sysload_hold(module):
    """Locate the boot scene's `cbnz wG, ...` that stalls waiting for a 1.0 s banner timer.

    When SaveLoadNX_ExecuteSystemLoad finishes in under one 60 Hz frame on fast storage,
    the main thread never sees the in-flight status (3) that opens the "Loading System Data"
    banner; the banner stays closed, its 1.0 s timer never ticks, and state 2 loops forever
    once system-data-loaded is set. NOPping the `cbnz` lets state 2 close the dialog (only marks it
    closed when unopened) and advance to state 3 immediately after load completion.
    """
    img = module.image
    fn_of, scan_words = locator_searches(module)
    matches = []

    for pc in scan_words([0x710f9c1f]):  # cmp w0, #0x3e7
        bounds = fn_of(pc)
        if bounds is None or pc + 52 > bounds[1]:
            continue
        w1, w2, w3, w4, w5, w6, w7, w8, w9, w10, w11, w12 = struct.unpack_from('<12I', img, pc + 4)
        if (w1 & 0xff00001f) != 0x54000001:  # b.ne <still loading>
            continue
        if (w2 & 0xffc00000) != 0xbd400000:  # ldr sA, [xB, #timer_off]
            continue
        s_a, x_b = w2 & 31, (w2 >> 5) & 31
        if (w3 & 0xffffffe0) != 0x1e2e1000:  # fmov sC, #1.0
            continue
        s_c = w3 & 31
        if w4 != (0x1e202000 | (s_c << 16) | (s_a << 5)):  # fcmp sA, sC
            continue
        if w5 != 0x540000a5:  # b.pl +20 -> state = 3
            continue
        if (w6 & 0x9f000000) != 0x90000000:  # adrp xG, ...
            continue
        x_g = w6 & 31
        if (w7 & 0xffc003ff) != (0xf9400000 | (x_g << 5) | x_g):  # ldr xG, [xG, #got_off]
            continue
        if w8 != (0x39400000 | (x_g << 5) | x_g):  # ldrb wG, [xG]
            continue
        if (w9 & 0xff00001f) != (0x35000000 | x_g):  # cbnz wG, <return>
            continue
        if (w10 & 0xffc003ff) != (0xf9400000 | (x_b << 5)):  # ldr x0, [xB, #dialog_off]
            continue
        if (w11 & 0xffffffe0) not in (0x320007e0, 0x52800060):  # mov wS, #3
            continue
        w_s = w11 & 31
        if (w12 & 0xffc003ff) != (0xb9000000 | (x_b << 5) | w_s):  # str wS, [xB, #state_off]
            continue
        fn_start = bounds[0]
        cut_off = pc + 36 - fn_start
        matches.append((fn_start, [(cut_off, struct.pack('<I', w9).hex(), _boot_nop_hex, _boot_sysload_hold)]))

    if len(matches) != 1:
        raise MatchError(f'expected 1 boot system-load banner wait, found {len(matches)}')
    return matches[0]


def _locate_ktgl_batch_inflate_tasks(module):
    """Locate KTGL's unbatched 16 KiB parallel compressed-stream inflate reader structurally."""
    ws = module.text
    starts = sorted(module.functions)
    hits = []
    seen_fns = set()

    def fn_of(addr):
        i = bisect.bisect_right(starts, addr) - 1
        if i >= 0 and starts[i] <= addr < module.functions[starts[i]]:
            return starts[i]
        return None

    for idx_abs, w_cap in enumerate(ws):
        if (w_cap & 0xfffffc00) != 0xd34efc00:  # lsr xChunks, xRem, #14
            continue
        r_chunks, r_rem = w_cap & 31, (w_cap >> 5) & 31
        if not (19 <= r_chunks <= 28) or r_rem == 31 or r_chunks == r_rem:
            continue
        fn_start = fn_of(idx_abs * 4)
        if fn_start is None or fn_start in seen_fns:
            continue
        fn_end = module.functions[fn_start]
        fws = ws[fn_start // 4:fn_end // 4]
        # Fast pre-filter: KTGL's compressed stream reader holds its sync/queue pointer past the 16 KiB inline buffer.
        if not any((u & 0xffc00000) == 0xf9400000 and 0x4000 <= (((u >> 10) & 0xfff) * 8) < 0x4100 for u in fws):
            continue
        seen_fns.add(fn_start)
        fn = Function(module, fn_start, [])
        ops = fn._decoded()
        targets = fn.branch_targets()
        cap_idx = idx_abs - fn_start // 4

        # 1. Straight-line from cap_site (lsr xChunks, xRem, #14) -> cbz w/xChunks -> cmp wChunks, #1 -> b.ne loop_entry.
        zero_idx = cmp_idx = loop_idx = None
        cap_ok = True
        for j in range(cap_idx + 1, min(len(fws) - 1, cap_idx + 10)):
            if fn_start + j * 4 in targets:
                cap_ok = False
                break
            u = fws[j]
            if zero_idx is None and (u & 0x7f00001f) == (0x34000000 | r_chunks):  # cbz w/xChunks, zero_tgt
                zero_idx = j + _signed((u >> 5) & 0x7ffff, 19)
                continue
            if u == (0x7100041f | (r_chunks << 5)):  # cmp wChunks, #1
                nxt = fws[j + 1]
                if (nxt & 0xff00001f) == 0x54000001 and fn_start + (j + 1) * 4 not in targets:  # b.ne loop_entry
                    cmp_idx = j
                    loop_idx = (j + 1) + _signed((nxt >> 5) & 0x7ffff, 19)
                break
            op = ops[j]
            if op.mnemonic in _ktgl_flag_readers or _relative(u) or op.mnemonic in ('bl', 'br', 'blr', 'ret', 'retaa', 'retab'):
                cap_ok = False
                break
        if not cap_ok or zero_idx is None or cmp_idx is None or loop_idx is None:
            continue
        if not (cap_idx < loop_idx < len(fws)):
            continue

        # 2. At loop_entry: load [xSelf, #0x40xx], compute chunks + 1 (unbatched), and atomically publish to [xSync, #cnt_off].
        r_self = r_sync = cnt_off = add1_reg = pub_idx = None
        for j in range(loop_idx, min(len(fws), loop_idx + 14)):
            u = fws[j]
            if r_sync is None and (u & 0xffc00000) == 0xf9400000:
                off = ((u >> 10) & 0xfff) * 8
                rs, rb = u & 31, (u >> 5) & 31
                if 0x4000 <= off < 0x4100 and 19 <= rb <= 28 and rs != 31:
                    r_sync, r_self = rs, rb
            if add1_reg is None and (u & 0xffffffe0) == (0x11000400 | (r_chunks << 5)):  # add wT, wChunks, #1
                add1_reg = u & 31
            if r_sync is not None and cnt_off is None and (u & 0xffc003e0) == (0x91000000 | (r_sync << 5)):
                cand_off = (u >> 10) & 0xfff
                r_cnt = u & 31
                if cand_off > 0:
                    for k in range(j + 1, min(len(fws), j + 6)):
                        uk = fws[k]
                        is_swpal = (uk & 0xffe0fc00) == 0xb8e08000 and ((uk >> 5) & 31) == r_cnt
                        is_stlxr = (uk & 0xffe0fc00) == 0x8800fc00 and ((uk >> 5) & 31) == r_cnt
                        if is_swpal or is_stlxr:
                            cnt_off, pub_idx = cand_off, k
                            break
        if r_self is None or r_sync is None or cnt_off is None or add1_reg is None or pub_idx is None:
            continue

        # 3. Per-chunk dispatch loop: vtable +0x40 call on xSelf, fixed +0x4000 stride on xDone, loop count == wChunks.
        disp_back_idx = r_done = add_done_idx = None
        for j in range(pub_idx + 1, len(fws)):
            u = fws[j]
            if (u & 0xff00001f) != 0x54000001:  # b.ne disp_body
                continue
            disp_body = j + _signed((u >> 5) & 0x7ffff, 19)
            if not (pub_idx < disp_body < j):
                continue
            seg = fws[disp_body:j]
            # Confirm vtable +0x40 call on xSelf: ldr xVt, [xSelf]; ldr xFn, [xVt, #0x40]; blr xFn.
            vt_regs = {s & 31 for s in seg if (s & 0xffffffe0) == (0xf9400000 | (r_self << 5))}
            fn_regs = {s & 31 for s in seg if (s & 0xfffffc00) == 0xf9402000 and ((s >> 5) & 31) in vt_regs}
            has_vcall = any(s in {(0xd63f0000 | (r << 5)) for r in fn_regs} for s in seg)
            if not has_vcall:
                continue
            # Confirm fixed 16 KiB increment: add xDone, xDone, #4, lsl #12 (not variable lsl #14 batching).
            done_hits = [
                (disp_body + k, s & 31) for k, s in enumerate(seg)
                if (s & 0xfffffc00) == 0x91401000 and (s & 31) == ((s >> 5) & 31)
                and 19 <= (s & 31) <= 28 and (s & 31) != r_self
            ]
            if len(done_hits) != 1:
                continue
            cand_done_idx, cand_done = done_hits[0]
            # Confirm loop counter compares against wChunks right before b.ne.
            if j < 2:
                continue
            w_cmp = fws[j - 1]
            r_idx = None
            if (w_cmp & 0xffe0fc1f) == 0x6b00001f:  # cmp wA, wB
                a, b = (w_cmp >> 5) & 31, (w_cmp >> 16) & 31
                if a == r_chunks:
                    r_idx = b
                elif b == r_chunks:
                    r_idx = a
            if r_idx is None or not any(s == (0x11000400 | (r_idx << 5) | r_idx) for s in seg[-6:]):
                continue
            disp_back_idx, r_done, add_done_idx = j, cand_done, cand_done_idx
            break
        if disp_back_idx is None or r_done is None or add_done_idx is None:
            continue

        # 4. Drain loop -> next_site: subs xTotal, xTotal, xDone; b.hi tail_inflate.
        next_idx = r_total = None
        for j in range(disp_back_idx + 1, min(len(fws) - 1, disp_back_idx + 48)):
            u = fws[j]
            if (u & 0xffe0fc00) != 0xeb000000:  # subs xD, xN, xM
                continue
            rd, rn, rm = u & 31, (u >> 5) & 31, (u >> 16) & 31
            if rd != rn or rm != r_done or not (19 <= rd <= 28) or rd in (r_self, r_done, r_chunks, r_rem):
                continue
            nxt = fws[j + 1]
            if (nxt & 0xff00001f) != 0x54000008:  # b.hi tail
                continue
            tail_idx = (j + 1) + _signed((nxt >> 5) & 0x7ffff, 19)
            if not (j + 1 < tail_idx < len(fws)):
                continue
            next_idx, r_total = j, rd
            break
        if next_idx is None or r_total is None or zero_idx < next_idx:
            continue

        # Confirm drain loop checks/decrements [xSync, #cnt_off] and calls a work-stealing helper, with no udiv batching.
        parallel_seg = fws[loop_idx:next_idx]
        if any((u & 0xffe0fc00) == 0x1ac00800 for u in parallel_seg):  # udiv (already batched, e.g. Pokopia)
            continue
        drain_seg = fws[disp_back_idx + 1:next_idx]
        has_drain_cnt = any((u & 0xffffffe0) == (0x91000000 | (cnt_off << 10) | (r_sync << 5)) for u in drain_seg)
        has_drain_bl = any((u & 0xfc000000) == 0x94000000 for u in drain_seg)
        if not (has_drain_cnt and has_drain_bl):
            continue

        # 5. Confirm xRem before cap_site was computed as xTotal - xDone (or x3 - xDone with mov xTotal, x3).
        has_mov_x3 = any(u == (0xaa0303e0 | r_total) for u in fws[:cap_idx])
        valid_srcs = {r_total} | ({3} if has_mov_x3 else set())
        if not any(
            (u & 0xdfe0fc00) == 0xcb000000 and (u & 31) == r_rem
            and ((u >> 16) & 31) == r_done and ((u >> 5) & 31) in valid_srcs
            for u in fws[max(0, cap_idx - 24):cap_idx]
        ):
            continue

        # 6. Verify loop-invariant preservation (sp, xSelf, xTotal untouched; xDone updated only by +0x4000)
        #    and scratch liveness (xRem dead at loop_entry and next_site+4; xChunks dead at next_site+4).
        preserved_ok = True
        for j in range(loop_idx, next_idx):
            op = ops[j]
            _, wr = op.regs_access()
            wnames = {op.reg_name(r) for r in wr}
            if 'sp' in wnames:
                preserved_ok = False
                break
            _, wset = _ktgl_op_gprs(op)
            if r_self in wset or r_total in wset:
                preserved_ok = False
                break
            if r_done in wset and j != add_done_idx:
                preserved_ok = False
                break
        if not preserved_ok:
            continue
        if not _ktgl_reg_dead_at(fn, ops, loop_idx, r_rem):
            continue
        if not (_ktgl_reg_dead_at(fn, ops, next_idx + 1, r_rem) and _ktgl_reg_dead_at(fn, ops, next_idx + 1, r_chunks)):
            continue

        hits.append((fn_start, {
            'cap_off': cap_idx * 4,
            'loop_off': loop_idx * 4,
            'next_off': next_idx * 4,
            'r_chunks': r_chunks,
            'r_rem': r_rem,
            'r_total': r_total,
            'r_done': r_done,
            'loop_word': struct.pack('<I', fws[loop_idx]).hex(),
        }))

    if len(hits) != 1:
        raise MatchError(f'expected 1 KTGL unbatched parallel inflate reader, found {len(hits)}')
    return hits[0]


# Koei Tecmo's KTGL compressed stream reader splits reads into 16 KiB chunks and
# enqueues every CInflateTask up front before entering its work-stealing drain
# loop. All tasks share a fixed 16,000-slot slab allocator (0x1f4000 / 0x80)
# whose callers do not null-check the result. On fast host storage (NVMe or warm
# page cache) with all six Switch 2 cores active, two concurrent ~140-153 MB
# shader-package loads request 9,330 + 8,531 = 17,861 slots in one dispatch
# batch and dereference NULL at CInflateTask construction. Cap each parallel
# batch to 512 chunks (8 MiB, <= 2,560 slots across 5 workers) and loop back to
# the parallel dispatch after draining while full 16 KiB chunks remain.
def ktgl_batch_inflate_tasks(ctx):
    f = getattr(ctx, 'found', None) or {
        'cap_off': 0x84,
        'loop_off': 0x140,
        'next_off': 0x2a0,
        'r_chunks': 26,
        'r_rem': 24,
        'r_total': 23,
        'r_done': 19,
        'loop_word': '981a60f9',
    }
    r_chunks, r_rem, r_total, r_done = f['r_chunks'], f['r_rem'], f['r_total'], f['r_done']
    cap_site = ctx.base + f['cap_off']
    loop_entry = ctx.base + f['loop_off']
    next_site = ctx.base + f['next_off']

    batch = 512
    lsr_chunks = 0xd34efc00 | (r_rem << 5) | r_chunks                # lsr xChunks, xRem, #14
    cmp_batch = 0xf100001f | (batch << 10) | (r_chunks << 5)         # cmp xChunks, #512
    bls_skip_mov = 0x54000049                                        # b.ls +8
    mov_batch = 0x52800000 | (batch << 5) | r_chunks                 # mov wChunks, #512
    sub_rem = 0xcb000000 | (r_done << 16) | (r_total << 5) | r_rem   # sub xRem, xTotal, xDone
    subs_total = 0xeb000000 | (r_done << 16) | (r_total << 5) | r_total  # subs xTotal, xTotal, xDone

    ctx.site(cap_site, struct.pack('<I', lsr_chunks).hex())
    ctx.site(loop_entry, f['loop_word'])
    ctx.site(next_site, struct.pack('<I', subs_total).hex())

    # Cap the initial batch size before deciding between 0, 1, or parallel chunks.
    cap_stub = ctx.here()
    ctx.emit(lsr_chunks)
    ctx.emit(cmp_batch)
    ctx.emit(bls_skip_mov)
    ctx.emit(mov_batch)
    ctx.emit(nso_asm.B(ctx.here(), cap_site + 4))

    # After draining a batch, loop while at least one full 16 KiB chunk remains.
    next_stub = ctx.here()
    ctx.emit(sub_rem)
    ctx.emit(lsr_chunks)
    cbz_at = ctx.here()
    ctx.emit(0xb4000000 | (5 << 5) | r_chunks)  # cbz xChunks, +20 (done)
    ctx.emit(cmp_batch)
    ctx.emit(bls_skip_mov)
    ctx.emit(mov_batch)
    ctx.emit(nso_asm.B(ctx.here(), loop_entry))
    assert ctx.here() == cbz_at + 20
    ctx.emit(subs_total)
    ctx.emit(nso_asm.B(ctx.here(), next_site + 4))

    ctx.put(cap_site, [nso_asm.B(cap_site, cap_stub)], 'KTGL: cap parallel CInflateTask batch to 512 chunks')
    ctx.put(next_site, [nso_asm.B(next_site, next_stub)], 'KTGL: loop remaining 16 KiB chunks after draining CInflateTask batch')


_ktgl_read_ahead_reserve = 0x1000000  # up to 16 MiB (capped at heap total / 3) left free for texture upload buffers
_ktgl_upload_retry_tries = 1000       # retry transient upload-buffer OOM every 1 ms up to 1 s before returning NULL


def _locate_ktgl_kids_read_ahead(module):
    """Locate KIDS resource scheduler's async read-ahead buffer allocation structurally."""
    ws = module.text
    fn_of, _ = locator_searches(module)
    hits = []
    seen_fns = set()

    for idx_abs, w in enumerate(ws):
        # Bit-26+ flag test guarding async read-ahead: `lsr wD, wN, #0x1a` or `tst wN, #0xfc000000`.
        if (w & 0xfffffc00) != 0x531a7c00 and (w & 0xfffffc1f) != 0x7206141f:
            continue
        bounds = fn_of(idx_abs * 4)
        if bounds is None:
            continue
        fn_s, fn_e = bounds
        if fn_s in seen_fns:
            continue
        fws = ws[fn_s // 4:fn_e // 4]
        i0 = idx_abs - fn_s // 4
        if i0 + 18 >= len(fws):
            continue

        # Must branch out on flag != 0 within 4 instructions (`cbnz wD` or `tbnz wD, #0`).
        branch_k = None
        for k in range(i0 + 1, min(len(fws), i0 + 5)):
            uk = fws[k]
            if (uk & 0xff000000) == 0x35000000 or (uk & 0xfff80000) == 0x37000000:
                branch_k = k
                break
        if branch_k is None:
            continue

        # Adjacent 4-byte atomic fields on the scheduler object: in-flight count (+off) and limit (+off+4).
        adds = []
        for k in range(branch_k + 1, min(len(fws), branch_k + 15)):
            uk = fws[k]
            if (uk & 0xffc00000) == 0x91000000:
                rd, rn, imm = uk & 31, (uk >> 5) & 31, (uk >> 10) & 0xfff
                if rd != 31 and rn != 31 and imm >= 0x40:
                    adds.append((k, rd, rn, imm))
        pair = None
        for a_i, (ka, ra, base_a, off_a) in enumerate(adds):
            for kb, rb, base_b, off_b in adds[a_i + 1:]:
                if base_a == base_b and off_b == off_a + 4 and ra != rb:
                    pair = (ka, ra, kb, rb)
                    break
            if pair:
                break
        if pair is None:
            continue
        ka, r_cnt, kb, r_lim = pair

        # Atomic increment of [r_cnt] and atomic load of [r_lim] (LL/SC on Switch 1, LSE on Switch 2).
        seg_atom = fws[ka + 1:min(len(fws), kb + 14)]
        has_inc_llsc = (
            any((u & 0xffffffe0) == (0x885ffc00 | (r_cnt << 5)) for u in seg_atom)
            and any((u & 0xffe0ffe0) == (0x8800fc00 | (r_cnt << 5)) for u in seg_atom)
        )
        has_inc_lse = any((u & 0xffe0ffe0) == (0xb8e00000 | (r_cnt << 5)) for u in seg_atom)
        has_lim_llsc = any((u & 0xffffffe0) == (0x885ffc00 | (r_lim << 5)) for u in seg_atom)
        has_lim_lse = any((u & 0xffe0ffe0) == (0x88e0fc00 | (r_lim << 5)) for u in seg_atom)
        if not ((has_inc_llsc or has_inc_lse) and (has_lim_llsc or has_lim_lse)):
            continue

        # Limit comparison `cmp w*, w*` + `b.gt` / `b.le`.
        cmp_k = None
        for k in range(kb + 1, min(len(fws) - 1, kb + 16)):
            u = fws[k]
            if (u & 0xffe0fc1f) == 0x6b00001f and (fws[k + 1] & 0xff00001f) in (0x5400000c, 0x5400000d):
                cmp_k = k
                break
        if cmp_k is None:
            continue

        # Read-ahead buffer allocation: `ldr xV, [x0]` ... `ldr xF, [xV, #0x30]` ... `blr xF; cbz x0, dec_tgt`.
        alloc_k = alloc_reg = dec_idx = None
        for k in range(cmp_k + 2, min(len(fws) - 2, cmp_k + 32)):
            uk = fws[k]
            if (uk & 0xfffffc00) != 0xf9401800:
                continue
            r_fn, r_vt = uk & 31, (uk >> 5) & 31
            if r_fn in (0, 1, 2, 31):
                continue
            if not any(fws[j] == (0xf9400000 | r_vt) for j in range(max(cmp_k + 2, k - 8), k)):
                continue
            for b_k in range(k + 1, min(len(fws) - 1, k + 3)):
                if fws[b_k] == (0xd63f0000 | (r_fn << 5)):
                    w_cbz = fws[b_k + 1]
                    if (w_cbz & 0xff00001f) == 0xb4000000:
                        tgt = b_k + 1 + _signed((w_cbz >> 5) & 0x7ffff, 19)
                        if 0 <= tgt < len(fws):
                            alloc_k, alloc_reg, dec_idx = b_k, r_fn, tgt
                    break
            if alloc_k is not None:
                break
        if alloc_k is None or alloc_reg is None or dec_idx is None:
            continue

        # Failure path at dec_idx atomically decrements [r_cnt] before taking the direct-read fallback.
        dec_seg = fws[dec_idx:min(len(fws), dec_idx + 8)]
        has_dec_llsc = (
            any((u & 0xffffffe0) == (0x885ffc00 | (r_cnt << 5)) for u in dec_seg)
            and any((u & 0xfffffc00) == 0x51000400 for u in dec_seg)
        )
        has_dec_lse = any((u & 0xffe0ffe0) == (0xb8e00000 | (r_cnt << 5)) for u in dec_seg)
        if not (has_dec_llsc or has_dec_lse):
            continue

        seen_fns.add(fn_s)
        hits.append((fn_s, {'call_off': alloc_k * 4, 'alloc_reg': alloc_reg}))

    if len(hits) != 1:
        raise MatchError(f'expected 1 KIDS read-ahead buffer allocation, found {len(hits)}')
    return hits[0]


# Koei Tecmo's KIDS resource scheduler reads compressed files ahead into a KTGL heap
# with no file-count cap in titles like Age of Calamity (limit = 2^31 - 1). On fast
# host storage, read-ahead fills a shared graphics heap faster than KIDSTaskScheduler
# workers unpack textures, leaving no room for KTGL's temporary upload buffers; texture
# creation then fails without re-queuing and BackReadThread waits forever (#4663).
# Query the KTGL allocator's read-only GetTotalSize (+0x28) and GetMaxAllocatableSize
# (+0x10) before allocating and return NULL (taking KIDS's built-in direct-read path)
# when less than min(16 MiB, total / 3) contiguous room would remain.
def ktgl_kids_read_ahead_reserve(ctx):
    f = getattr(ctx, 'found', None) or {'call_off': 0x26c, 'alloc_reg': 8}
    alloc_reg = f['alloc_reg']
    call = ctx.base + f['call_off']
    orig_blr = 0xd63f0000 | (alloc_reg << 5)
    ctx.site(call, struct.pack('<I', orig_blr).hex())

    here, emit = ctx.here, ctx.emit
    start = here()
    for w in (
        0xa9bc7bfd,                           # stp x29, x30, [sp, #-0x40]!
        0x910003fd,                           # mov x29, sp
        0xa90107e0,                           # stp x0, x1, [sp, #0x10]      heap, size
        0xa90203e2 | (alloc_reg << 10),       # stp x2, xAlloc, [sp, #0x20]  &param, Allocate
        0xf9400008,                           # ldr x8, [x0]                 vtable
        0xf9401508,                           # ldr x8, [x8, #0x28]          heap->GetTotalSize
        0xd63f0100,                           # blr x8
        0xb4000000 | (17 << 5),               # cbz x0, do_alloc (+17)       unbounded/0 total: skip check
        0x52800069,                           # mov w9, #3
        0x9ac90809,                           # udiv x9, x0, x9              total / 3
        0xd2a0000a | ((_ktgl_read_ahead_reserve >> 16) << 5),  # movz x10, #0x100, lsl #16 (16 MiB)
        0xeb0a013f,                           # cmp x9, x10
        0x9a898149,                           # csel x9, x10, x9, hi         reserve = min(total / 3, 16 MiB)
        0xf9400fea,                           # ldr x10, [sp, #0x18]         size
        0xab09014a,                           # adds x10, x10, x9            need = size + reserve
        0x54000002 | (14 << 5),               # b.cs ret_null (+14)          overflow -> no room
        0xf9001bea,                           # str x10, [sp, #0x30]         save need
        0xf9400be0,                           # ldr x0, [sp, #0x10]          heap
        0xf9400008,                           # ldr x8, [x0]                 vtable
        0xf9400908,                           # ldr x8, [x8, #0x10]          heap->GetMaxAllocatableSize
        0xd63f0100,                           # blr x8
        0xf9401be9,                           # ldr x9, [sp, #0x30]          need
        0xeb09001f,                           # cmp x0, x9
        0x54000003 | (6 << 5),                # b.lo ret_null (+6)           max_free < size + reserve
        # do_alloc:
        0xa94107e0,                           # ldp x0, x1, [sp, #0x10]      heap, size
        0xa94223e2,                           # ldp x2, x8, [sp, #0x20]      &param, Allocate
        0xd63f0100,                           # blr x8
        0xa8c47bfd,                           # ldp x29, x30, [sp], #0x40
        0xd65f03c0,                           # ret
        # ret_null:
        0xaa1f03e0,                           # mov x0, xzr
        0xa8c47bfd,                           # ldp x29, x30, [sp], #0x40
        0xd65f03c0,                           # ret
    ):
        emit(w)
    ctx.put(call, [nso_asm.BL(call, start)],
            f'KIDS read-ahead: leave up to {_ktgl_read_ahead_reserve >> 20} MiB (total / 3) contiguous room in heap')


def _locate_ktgl_upload_buffer(module):
    """Locate KTGL's NVN texture upload buffer allocator (size + 0x1c8) and nn::os::SleepThread PLT structurally."""
    ws = module.text
    fn_of, _ = locator_searches(module)
    hits = []
    seen_fns = set()

    for idx_abs, w in enumerate(ws):
        # `add x1, xN, #0x1c8` computes the allocation size argument for the NVN upload buffer + header.
        if (w & 0xfffffc1f) != 0x91072001:
            continue
        bounds = fn_of(idx_abs * 4)
        if bounds is None:
            continue
        fn_s, fn_e = bounds
        if fn_s in seen_fns or not (0x100 <= fn_e - fn_s <= 0x480):
            continue
        fws = ws[fn_s // 4:fn_e // 4]
        i0 = idx_abs - fn_s // 4

        # AllocParam on stack (`mov w*, #5`, `mov x2, sp`) right before the allocation.
        pre = fws[max(0, i0 - 16):i0]
        if not (0x910003e2 in pre and any((u & 0xffffffe0) == 0x528000a0 for u in pre)):
            continue

        # Virtual `heap->Allocate` (vtable +0x30) call followed by `cbz x0, fail`.
        alloc_k = alloc_reg = None
        for b_k in range(i0 + 1, min(len(fws) - 2, i0 + 6)):
            ub = fws[b_k]
            if (ub & 0xfffffc1f) == 0xd63f0000:
                r_fn = (ub >> 5) & 31
                if r_fn in (0, 1, 2, 31):
                    continue
                if any((u & 0xfffffc1f) == (0xf9401800 | r_fn) for u in fws[max(0, b_k - 6):b_k]):
                    for c_k in range(b_k + 1, min(len(fws), b_k + 3)):
                        if (fws[c_k] & 0xff00001f) == 0xb4000000:
                            alloc_k, alloc_reg = b_k, r_fn
                            break
                break
        if alloc_k is None or alloc_reg is None:
            continue

        # Post-call NVN upload buffer initialization: `#0x1c7` alignment rounding and `#0x22` pool flags.
        post = fws[alloc_k + 1:]
        has_1c7 = any((u & 0xffc00000) == 0x91000000 and ((u >> 10) & 0xfff) == 0x1c7 for u in post[:24])
        has_22 = any((u & 0xffffffe0) == 0x52800440 for u in post)
        if not (has_1c7 and has_22):
            continue

        seen_fns.add(fn_s)
        hits.append((fn_s, {'call_off': alloc_k * 4, 'alloc_reg': alloc_reg}))

    if len(hits) != 1:
        raise MatchError(f'expected 1 KTGL upload buffer allocation, found {len(hits)}')

    sleeps = set()
    for fn, sites in module.callers('_ZN2nn2os11SleepThreadENS_8TimeSpanE').items():
        for off in sites:
            uw = ws[(fn + off) // 4]
            if (uw & 0xfc000000) == 0x94000000:
                sleeps.add(fn + off + _signed(uw & 0x3ffffff, 26) * 4)
    if len(sleeps) != 1:
        raise MatchError(f'expected 1 nn::os::SleepThread PLT stub, found {len(sleeps)}')

    fn_s, found = hits[0]
    return fn_s, found, {'SleepThread': sleeps.pop()}


# Defensive second line for #4663: if multiple KIDSTaskScheduler workers concurrently
# allocate large NVN texture upload buffers and transiently exhaust the graphics heap,
# KTGL's failure exit silently drops the texture without re-queuing it. Intercept the
# `blr xAlloc` call site so the exact caller arguments (including stack AllocParam) are
# preserved with zero register-liveness assumptions, retrying every 1 ms up to 1,000
# times on the cold NULL path before returning NULL to the original failure branch.
def ktgl_upload_buffer_retry(ctx):
    sleep = ctx.others.get('SleepThread')
    if sleep is None:
        return
    f = getattr(ctx, 'found', None) or {'call_off': 0x118, 'alloc_reg': 8}
    alloc_reg = f['alloc_reg']
    call = ctx.base + f['call_off']
    orig_blr = 0xd63f0000 | (alloc_reg << 5)
    ctx.site(call, struct.pack('<I', orig_blr).hex())

    here, emit = ctx.here, ctx.emit
    start = here()
    for w in (
        0xa9bc7bfd,                           # stp x29, x30, [sp, #-0x40]!
        0x910003fd,                           # mov x29, sp
        0xa90107e0,                           # stp x0, x1, [sp, #0x10]      heap, size
        0xa90203e2 | (alloc_reg << 10),       # stp x2, xAlloc, [sp, #0x20]  &param, Allocate
        orig_blr,                             # blr xAlloc                   fast path
        0xb5000000 | (14 << 5),               # cbnz x0, out (+14)
        0x52800008 | (_ktgl_upload_retry_tries << 5),  # mov w8, #1000
        0xb90033e8,                           # str w8, [sp, #0x30]
    ):
        emit(w)
    loop = here()
    emit(0x52884800)                          # mov w0, #0x4240
    emit(0x72a001e0)                          # movk w0, #0xf, lsl #16       1,000,000 ns (1 ms)
    emit(nso_asm.BL(here(), sleep))           # bl nn::os::SleepThread
    for w in (
        0xa94107e0,                           # ldp x0, x1, [sp, #0x10]
        0xa94223e2,                           # ldp x2, x8, [sp, #0x20]
        0xd63f0100,                           # blr x8
        0xb5000000 | (5 << 5),                # cbnz x0, out (+5)
        0xb94033e8,                           # ldr w8, [sp, #0x30]
        0x71000508,                           # subs w8, w8, #1
        0xb90033e8,                           # str w8, [sp, #0x30]
    ):
        emit(w)
    emit(0x54000001 | (((loop - here()) // 4 & 0x7ffff) << 5))  # b.ne loop
    # out:
    emit(0xa8c47bfd)                          # ldp x29, x30, [sp], #0x40
    emit(0xd65f03c0)                          # ret
    ctx.put(call, [nso_asm.BL(call, start)],
            f'KTGL texture upload buffer: retry NULL allocation every 1 ms up to {_ktgl_upload_retry_tries} times')
