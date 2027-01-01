# FINAL FANTASY TACTICS - The Ivalice Chronicles (010038B015560000): the rewriter's patches of this game's own builds. dm/tools/patch_nso.py loads every profile's patches.py;
# MATCH_STUBS as described there ("Registered patches"). Patches of Nintendo SDK module builds are in dm/tools/sdk_patches.py
import struct

from nso_asm import B, LDRX, STRX
from nso_match import MatchError, _signed

# The job system wakes one worker of a pool through the pool's single auto-clear event. A job goes into worker k's own queue (main+0x154c0), and if k's state reads asleep the
# caller signals the event (main+0x12554 on 1.0.0 / 1.4.0 / 1.5.1, from the per-worker dispatch loops, the single-job submits and the shutdown). The SDK event wakes one condition
# waiter, by priority then FIFO (matching the host and Horizon); it cannot target k's queue. The woken worker runs only its own queue (worker loop main+0x15ce0) and sleeps again,
# so with two workers in one pool (threads 0x1006 / 0x1007, later pinned to core 2) the signal went to the wrong one: the main thread waited forever on a dispatch at boot in 4 of
# 6 Mac runs, and in a run that got through, a job sat in worker 0's queue for 12 s.
#
# The wait wrapper (main+0x12500, {event, pending}) already signals the event once more when it atomically clears a nonzero pending word at [x0, #pending_off] (+8) after waking,
# and nothing in main sets it. The stub replaces only the signal wrapper's first instruction (ldr x0, [x0]) with a trampoline that stores x0 (nonzero) to [x0, #pending_off], runs
# the original load, and returns to site + 4 (the build's own `b SignalEvent`, left untouched so PLT shifts across updates do not matter).
#
# Structural anchor: locate the wait wrapper among direct callers of nn::os::WaitEvent by its atomic clear of [arg0 + pending_off] and conditional tail-call re-signal of
# nn::os::SignalEvent, read the worker struct's event-wrapper field offset from the worker loop calling it, and identify the unique 8-byte `ldr x0, [x0]; b SignalEvent` wrapper
# called after an UnlockMutex + asleep-state (== 1) check with that same field offset (excluding the identical adjacent wrapper at main+0x1254c).

_sym_wait_event = '_ZN2nn2os9WaitEventEPNS0_9EventTypeE'
_sym_signal_event = '_ZN2nn2os11SignalEventEPNS0_9EventTypeE'
_sym_unlock_mutex = '_ZN2nn2os11UnlockMutexEPNS0_9MutexTypeE'
_ldr_x0_x0 = 0xf9400000
_ret_word = 0xd65f03c0
_nop_word = 0xd503201f


def _is_epilogue_word(w):
    return (w == _nop_word
            or (w & 0xffc003e0) == 0xa94003e0   # ldp xRt, xRt2, [sp, #imm]
            or (w & 0xffc003e0) == 0xa8c003e0   # ldp xRt, xRt2, [sp], #imm
            or (w & 0xffc003e0) == 0xf94003e0   # ldr xRt, [sp, #imm]
            or (w & 0xffe00fe0) == 0xf84007e0   # ldr xRt, [sp], #simm
            or (w & 0xff8003ff) == 0x910003ff)  # add sp, sp, #imm


def _is_prologue_store(w):
    return ((w & 0xffc003e0) == 0xa90003e0      # stp xRt, xRt2, [sp, #imm]
            or (w & 0xffc003e0) == 0xa98003e0   # stp xRt, xRt2, [sp, #imm]!
            or (w & 0xffc003e0) == 0xf90003e0   # str xRt, [sp, #imm]
            or (w & 0xffe00fe0) == 0xf8000fe0   # str xRt, [sp, #simm]!
            or (w & 0xff8003ff) == 0xd10003ff   # sub sp, sp, #imm
            or (w & 0xff8003e0) == 0x910003e0)  # add xRd, sp, #imm (mov x29, sp)


def _branch_target(addr, w):
    if (w & 0x7c000000) == 0x14000000:
        return ('bl' if (w >> 31) else 'b'), addr + _signed(w & 0x3ffffff, 26) * 4
    return None, None


def _track_arg0_step(w, arg_off):
    """Advance arg0-derived pointer offsets across mov/add/post-index-ldr; return (ok, loaded_event_from_arg0)."""
    if w == _nop_word or _is_prologue_store(w):
        if (w & 0xff8003e0) == 0x910003e0:
            arg_off.pop(w & 31, None)
        return True, False
    if (w & 0xffe0ffe0) == 0xaa0003e0:  # mov xRd, xRm
        rd, rm = w & 31, (w >> 16) & 31
        if rd != 31:
            if rm in arg_off:
                arg_off[rd] = arg_off[rm]
            else:
                arg_off.pop(rd, None)
        return True, False
    if (w & 0xff800000) == 0x91000000:  # add xRd, xRn, #imm
        rd, rn = w & 31, (w >> 5) & 31
        if rd != 31:
            if rn != 31 and rn in arg_off:
                imm = ((w >> 10) & 0xfff) << (12 if (w >> 22) & 1 else 0)
                arg_off[rd] = arg_off[rn] + imm
            else:
                arg_off.pop(rd, None)
        return True, False
    if (w & 0xffe00c00) == 0xf8400400:  # ldr xRt, [xRn], #simm9 (post-index)
        rt, rn = w & 31, (w >> 5) & 31
        simm = _signed((w >> 12) & 0x1ff, 9)
        loaded = rt == 0 and arg_off.get(rn) == 0
        if rn in arg_off and rn != rt:
            arg_off[rn] += simm
        arg_off.pop(rt, None)
        return True, loaded
    if (w & 0xffc00000) == 0xf9400000:  # ldr xRt, [xRn, #uimm]
        rt, rn = w & 31, (w >> 5) & 31
        off = ((w >> 10) & 0xfff) * 8
        loaded = rt == 0 and off == 0 and arg_off.get(rn) == 0
        arg_off.pop(rt, None)
        return True, loaded
    return False, False


def _match_wait_wrapper(module, start, end, wait_offs):
    """Return pending_off if [start, end) is the {event, pending} wait wrapper, else None."""
    if len(wait_offs) != 1 or not (0x24 <= end - start <= 0x100):
        return None
    wait_idx = wait_offs[0] // 4
    words = struct.unpack_from('<' + 'I' * ((end - start) // 4), module.image, start)
    arg_off = {0: 0}
    loaded_event = False
    for w in words[:wait_idx]:
        ok, did_load = _track_arg0_step(w, arg_off)
        if not ok:
            return None
        loaded_event = loaded_event or did_load
    if not loaded_event:
        return None
    # bl WaitEvent clobbers caller-saved registers x0..x18.
    arg_off = {r: off for r, off in arg_off.items() if 19 <= r <= 28}
    i = wait_idx + 1
    while i + 3 < len(words):
        w = words[i]
        if (w & 0xffff7c00) == 0xc85f7c00:  # ld(a)xr xVal, [xP]
            break
        ok, _ = _track_arg0_step(w, arg_off)
        if not ok:
            return None
        i += 1
    if i + 3 >= len(words):
        return None
    ldxr, stxr, loop_br, br = words[i:i + 4]
    if (ldxr & 0xffff7c00) != 0xc85f7c00:
        return None
    val_reg, p_reg = ldxr & 31, (ldxr >> 5) & 31
    if val_reg == 31 or p_reg not in arg_off:
        return None
    pending_off = arg_off[p_reg]
    if pending_off <= 0 or pending_off % 8 != 0 or pending_off > 0x7ff8:
        return None
    if (stxr & 0xffe07c1f) != 0xc8007c1f or ((stxr >> 5) & 31) != p_reg:
        return None
    st_reg = (stxr >> 16) & 31
    if st_reg == 31:
        return None
    if (loop_br & 0xff00001f) != (0x35000000 | st_reg):  # cbnz wSt, ldxr
        return None
    if start + (i + 2) * 4 + _signed((loop_br >> 5) & 0x7ffff, 19) * 4 != start + i * 4:
        return None
    # Branch on cleared pending value: cbz xVal -> return block, or cbnz xVal -> re-signal block.
    br_addr = start + (i + 3) * 4
    br_target = br_addr + _signed((br >> 5) & 0x7ffff, 19) * 4
    if not (start <= br_target < end) or br_target % 4:
        return None
    if (br & 0xff00001f) == (0xb4000000 | val_reg):      # cbz xVal, ret_block
        sig_idx, ret_idx = i + 4, (br_target - start) // 4
    elif (br & 0xff00001f) == (0xb5000000 | val_reg):    # cbnz xVal, sig_block
        ret_idx, sig_idx = i + 4, (br_target - start) // 4
    else:
        return None
    # Verify return block: epilogue-only ending in ret.
    j = ret_idx
    while j < len(words) and j - ret_idx <= 8 and _is_epilogue_word(words[j]):
        j += 1
    if j >= len(words) or words[j] != _ret_word:
        return None
    # Verify re-signal block: ldr x0, [xBase] (arg0 + 0) + epilogue ending in `b SignalEvent`.
    k = sig_idx
    reloaded = False
    while k < len(words) and k - sig_idx <= 10:
        w = words[k]
        if (w & 0xffc00000) == 0xf9400000:
            rt, rn = w & 31, (w >> 5) & 31
            off = ((w >> 10) & 0xfff) * 8
            if rt == 0 and off == 0 and arg_off.get(rn) == 0:
                reloaded = True
                k += 1
                continue
        if _is_epilogue_word(w):
            k += 1
            continue
        kind, tgt = _branch_target(start + k * 4, w)
        if kind == 'b' and reloaded and module._plt_import(tgt) == _sym_signal_event:
            return pending_off
        return None
    return None


def _direct_callers(module, target):
    """Return [(fn_start, call_addr, kind)] for every direct b/bl to target inside a verified function."""
    words = module.text
    out = []
    for fs, fe in module.functions.items():
        for idx in range(fs // 4, fe // 4):
            w = words[idx]
            if (w & 0x7c000000) != 0x14000000:
                continue
            addr = idx * 4
            if addr + _signed(w & 0x3ffffff, 26) * 4 == target:
                out.append((fs, addr, 'bl' if (w >> 31) else 'b'))
    return out


def _event_off_before_wait(module, fn_start, call_addr, unlock_plts):
    """Extract the worker struct's event-wrapper offset from `ldr x0, [xW, #off]` feeding `bl wait_fn`."""
    fn_end = module.functions[fn_start]
    words = module.text
    # Require the worker loop to call UnlockMutex somewhere before waiting.
    has_unlock = False
    for idx in range(fn_start // 4, call_addr // 4):
        kind, tgt = _branch_target(idx * 4, words[idx])
        if kind == 'bl' and tgt in unlock_plts:
            has_unlock = True
            break
    if not has_unlock:
        return None
    lo = max(fn_start, call_addr - 24)
    for addr in range(call_addr - 4, lo - 4, -4):
        w = words[addr // 4]
        if (w & 0x7c000000) == 0x14000000 or (w & 0xfe000000) == 0x54000000 or (w & 0x7e000000) == 0x34000000:
            break
        if (w & 0xffc0001f) == 0xf9400000:  # ldr x0, [xRn, #uimm]
            rn = (w >> 5) & 31
            off = ((w >> 10) & 0xfff) * 8
            if rn != 31 and off > 0 and fn_end >= call_addr + 4:
                return off
            return None
        if (w & 0xffe0ffe0) == 0xaa0003e0 and (w & 31) == 0:  # mov x0, xRm overwrites x0
            return None
        if (w & 0xff80001f) == 0x91000000:  # add x0, ... overwrites x0
            return None
    return None


def _is_pool_wake_call(module, fn_start, call_addr, kind, event_off, unlock_plts):
    """Check `ldr wS, [xW, #state]; ...; bl UnlockMutex; cmp wS, #1; b.ne; ...; ldr x0, [xW, #event_off]; bl/b sig`."""
    words = module.text
    # Step 1: locate `ldr x0, [xW, #event_off]` feeding the call (allowing epilogue restores before a tail-call `b`).
    lo_ldr = max(fn_start, call_addr - (32 if kind == 'b' else 16))
    ldr_addr = worker_reg = None
    for addr in range(call_addr - 4, lo_ldr - 4, -4):
        w = words[addr // 4]
        if (w & 0xffc0001f) == 0xf9400000:
            rn = (w >> 5) & 31
            off = ((w >> 10) & 0xfff) * 8
            if rn != 31 and off == event_off:
                ldr_addr, worker_reg = addr, rn
                break
            return False
        if (w & 0x7c000000) == 0x14000000 or (w & 0xfe000000) == 0x54000000 or (w & 0x7e000000) == 0x34000000:
            return False
    if ldr_addr is None or worker_reg is None:
        return False
    # Step 2: immediately before ldr_addr, expect `cmp wS, #1; b.ne` after `bl UnlockMutex` reading `wS` from `[xW, #state]`.
    lo_chk = max(fn_start, ldr_addr - 40)
    bne_addr = cmp_addr = state_reg = unlock_addr = None
    for addr in range(ldr_addr - 4, lo_chk - 4, -4):
        w = words[addr // 4]
        if bne_addr is None:
            if (w & 0xff00001f) == 0x54000001:  # b.ne
                bne_addr = addr
            elif (w & 0xffc00000) == 0xb9400000 or w == _nop_word:  # optional arg load (e.g. ldr w1, [xW, #id])
                continue
            else:
                return False
        elif cmp_addr is None:
            if (w & 0xfffffc1f) == 0x7100041f:  # cmp wS, #1
                cmp_addr, state_reg = addr, (w >> 5) & 31
            else:
                return False
        elif unlock_addr is None:
            k, tgt = _branch_target(addr, w)
            if k == 'bl' and tgt in unlock_plts:
                unlock_addr = addr
                break
            if k is not None or (w & 0xfe000000) == 0x54000000 or (w & 0x7e000000) == 0x34000000:
                return False
        else:
            break
    if unlock_addr is None or state_reg is None:
        return False
    # Step 3: verify wS was loaded from the same worker pointer [xW, #state_off] just before UnlockMutex.
    for addr in range(unlock_addr - 4, max(fn_start, unlock_addr - 16) - 4, -4):
        w = words[addr // 4]
        if (w & 0x7c000000) == 0x14000000 or (w & 0xfe000000) == 0x54000000 or (w & 0x7e000000) == 0x34000000:
            break
        if (w & 0xffc0001f) == (0xb9400000 | state_reg) and ((w >> 5) & 31) == worker_reg:
            return True
    return False


def _locate_job_pool_wake(module):
    wait_hits = []
    for start, offs in sorted(module.callers(_sym_wait_event).items()):
        pending_off = _match_wait_wrapper(module, start, module.functions[start], offs)
        if pending_off is not None:
            wait_hits.append((start, pending_off))
    if len(wait_hits) != 1:
        raise MatchError(f'job pool wait wrapper: {len(wait_hits)} matches (need exactly one)')
    wait_fn, pending_off = wait_hits[0]

    unlock_plts = set()
    for s, offs in module.callers(_sym_unlock_mutex).items():
        for off in offs:
            addr = s + off
            w = module.text[addr // 4]
            unlock_plts.add(addr + _signed(w & 0x3ffffff, 26) * 4)
    if not unlock_plts:
        raise MatchError('job pool wake-up: no UnlockMutex PLT target found')

    event_offs = set()
    for fs, call_addr, kind in _direct_callers(module, wait_fn):
        if kind != 'bl':
            continue
        off = _event_off_before_wait(module, fs, call_addr, unlock_plts)
        if off is not None:
            event_offs.add(off)
    if len(event_offs) != 1:
        raise MatchError(f'job pool worker wait site: {len(event_offs)} distinct event-wrapper offsets (need exactly one)')
    event_off, = event_offs

    sig_candidates = []
    for s, e in sorted(module.functions.items()):
        if e - s != 8:
            continue
        w0, w1 = struct.unpack_from('<2I', module.image, s)
        if w0 != _ldr_x0_x0:
            continue
        kind, tgt = _branch_target(s + 4, w1)
        if kind == 'b' and module._plt_import(tgt) == _sym_signal_event:
            sig_candidates.append(s)

    matched_sig = []
    for cand in sig_candidates:
        if any(_is_pool_wake_call(module, fs, call_addr, kind, event_off, unlock_plts)
               for fs, call_addr, kind in _direct_callers(module, cand)):
            matched_sig.append(cand)
    if len(matched_sig) != 1:
        raise MatchError(f'job pool signal wrapper: {len(matched_sig)} matches among {len(sig_candidates)} SignalEvent wrappers (need exactly one)')
    return matched_sig[0], pending_off, {'wait wrapper': wait_fn}


def job_pool_wake(ctx):
    if ctx.others.get('wait wrapper') is None:
        return
    site = ctx.base
    pending_off = ctx.found if isinstance(ctx.found, int) else 8
    ctx.site(site, '000040f9')  # ldr x0, [x0]
    start = ctx.here()
    ctx.emit(STRX(0, 0, pending_off // 8))  # str x0, [x0, #pending_off] (pending = nonzero: the woken worker signals once more)
    ctx.emit(LDRX(0, 0))                    # ldr x0, [x0] (original instruction)
    ctx.emit(B(ctx.here(), site + 4))       # back to the build's own `b SignalEvent`
    ctx.put(site, [B(site, start)], 'job pool wake: set pending = nonzero before SignalEvent')


MATCH_STUBS = {'main': [
    {
        'name': 'job pool wake-up',
        'anchor': 'nn::os::WaitEvent/SignalEvent job-pool wrapper',
        'locate': _locate_job_pool_wake,
        'others': ['wait wrapper'],
        'reviewed': [8],
        'stub': job_pool_wake,
    },
]}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open (cannot close yet, or left open on purpose); checked: what was checked on game files (else a judgement)
BINDING = [
    {'what': 'job pool wake-up', 'now': 'game', 'goal': 'game', 'purpose': 'race',
     'checked': '1.0.0 (v0) and 1.4.0 (v393216) mains: structural WaitEvent/SignalEvent wrapper locator verified byte-identical against baseline rewrite and zero false positives across 10 unrelated mains (2026-12-16)',
     'why': "a lost wake-up in the game's own job pool, not a host or SDK difference; structurally matched across updates via WaitEvent/SignalEvent wrappers and worker wake callers"},
]
