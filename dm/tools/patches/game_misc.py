"""Compact shared multi-SKU game patches (Let's Go, Sonic Forces, LUNAR, Peace Walker, SORA)."""

import struct

import nso_asm
from loader_census import adrp, got_values, ldr64
from nso_match import Function, MatchError, _signed


def check_lets_go_period_table(module, start):
    # Match the relocated table behind the constructor's ADRP/LDR, whose
    # address the fingerprint normalizes across builds.
    page_word, load_word = struct.unpack_from('<II', module.image, start + 0xc0)
    page = adrp(page_word, start + 0xc0)
    load = ldr64(load_word)
    if page is None or load is None or page[0] != load[1]:
        raise MatchError('the frame-period table load does not match')
    table = got_values(module.image).get(page[1] + load[2])
    periods = struct.pack('<QQ', 16_666_667, 33_333_334)
    if table is None or table < module.text_end or module.image[table:table + len(periods)] != periods:
        raise MatchError('the first two frame periods are not 16,666,667 and 33,333,334 ns')


# Both Let's Go profiles import this rule through their MATCH_CUTS. The framework constructor initializes the
# periods that drive presentation and simulation. Their application override
# resets the simulation period every update, so the two cuts apply together.
lets_go_frame_periods = {
    'name': 'one-tick render and simulation periods',
    'functions': [
        {'size': 0x224,
         'fingerprints': ['2ceb7798508227178c3b40a4a1cab7d56793ccedf9727f84185b533edc596b94'],
         'check': check_lets_go_period_table,
         'cuts': [(0xc8, '080540f9', '080140f9', 'initialize both frame periods from the one-tick entry')]},
        {'size': 0x18,
         'fingerprints': ['81673279c08d7094e975f22e4d974b45e6b994714cb3257a3ff11ccb06bba883'],
         'cuts': [(0x10, 'e2030032', '02008052', 'select the one-tick simulation period on every update')]},
    ],
}

lets_go_frame_period_binding = [{
    'what': 'one-tick render and simulation periods',
    'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
    'why': "the profiles choose a faster default and the game's application override sets the simulation period. Both functions and the relocated period table must match",
    'checked': 'Pikachu and Eevee 1.0.0 and 1.0.2 match both functions and the period table offline',
}]


# Both SONIC FORCES profiles opt in. Select divisor 1 at startup and on the
# loading event to render after each 1/60 s update. Keep the engine's clock
# and its scene rate setter.
sonic_forces_render_divisor = {
    'name': 'SONIC FORCES 60 fps render cadence',
    'functions': [
        {'size': 0x190,
         'fingerprints': ['2d5627557df471674b783c04ea9a975b80ec0d5b1d608ed554044243ff3d0805',
                          'd07fad55c21b4af52ce8a564de98abb8b7e00ed55668a2b37b84d5123ef5ae8c'],
         'cuts': [(0xe4, 'e8031f32', 'e8030032', 'Start with one update per render')]},
        {'size': 0xb4,
         'fingerprints': ['d698a698b2dd9e8f066e5019a2d22f410c5ff98639876d870425a000ffa7854e'],
         'cuts': [(0x48, 'e1031f32', 'e1030032', 'Keep one update per render at load')]},
    ],
}

sonic_forces_render_binding = [{
    'what': sonic_forces_render_divisor['name'], 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
    'checked': 'Both functions matched in 1.0.0 and 1.1.0. The call sites, divisor stores and 1.1.0 runtime cadence were checked on release 0100111004460000',
    'why': 'The title selects the render divisor in its own startup and loading event. The host already honors its one-refresh present interval.',
}]


def _locate_lunar_control_buffer(module):
    """Locate LUNAR's NVN command-buffer recording cursor and verify cur2's dedicated 1 MiB allocation."""
    from nso_match import _signed

    img = module.image
    words = memoryview(img[:min(module.text_end, len(img)) // 4 * 4]).cast('I')

    def adrp_tgt(pc, w):
        return (pc & ~0xfff) + (_signed(((w >> 5) & 0x7ffff) << 2 | ((w >> 29) & 3), 21) << 12)

    rec_hits = []
    block1_tail = (0x52808002, 0xf9400109, 0x8b090009, 0xaa1403e0, 0xd1000529, 0x8a0a0121, 0xf9000101)
    for start, end in module.functions.items():
        if end - start < 0x180:
            continue
        si, ei = start // 4, end // 4
        for idx in range(si, ei - 24):
            # Buffer 1: mov w3, #0x100000 ... adrp x8, p1; neg x10, x0; ldr x8, [x8, #imm1]; mov w2, #0x400 ... str x1, [x8]
            if words[idx] != 0x52a00203:
                continue
            for j in range(idx + 6, min(idx + 18, ei - 10)):
                w_a, w_n, w_l1 = words[j], words[j + 1], words[j + 2]
                if ((w_a & 0x9f00001f) != 0x90000008 or w_n != 0xcb0003ea
                        or (w_l1 & 0xffc003ff) != 0xf9400108
                        or tuple(words[j + 3:j + 10]) != block1_tail):
                    continue
                p1 = adrp_tgt(j * 4, w_a)
                imm1 = ((w_l1 >> 10) & 0xfff) * 8
                # Buffer 2 follows with its own 1 MiB slice and 1 KiB AddControlMemory reservation.
                for k in range(j + 12, min(j + 30, ei - 14)):
                    if words[k] != 0x52a00203:
                        continue
                    for m in range(k + 6, min(k + 18, ei - 5)):
                        wa2, wn2, wl2, wm2 = words[m], words[m + 1], words[m + 2], words[m + 3]
                        if ((wa2 & 0x9f00001f) != 0x90000008 or wn2 != 0xcb0003ea
                                or (wl2 & 0xffc003ff) != 0xf9400108 or wm2 != 0x52808002):
                            continue
                        p2 = adrp_tgt(m * 4, wa2)
                        imm2 = ((wl2 >> 10) & 0xfff) * 8
                        cur1 = p1 + imm1
                        cur2 = p2 + imm2
                        if p1 == p2 and cur1 != cur2:
                            rec_hits.append((start, j * 4 + 8, (j + 9) * 4, w_l1, m * 4 + 8, cur2, imm2))
    if len(rec_hits) != 1:
        raise MatchError(f'expected 1 LUNAR control-buffer recording site, found {len(rec_hits)}')
    rec_fn, ldr_off, str_off, old_ldr_w, ldr2_off, cur2, imm2 = rec_hits[0]

    # Verify cur2 is referenced solely by: initializer (writes NULL), 1 MiB allocator (writes 0x100000 alloc), and rec_fn[ldr2_off].
    cur2_page, cur2_off = cur2 & ~0xfff, cur2 & 0xfff
    by_fn = {}
    for s, e in module.functions.items():
        regs = {}
        for p in range(s, e, 4):
            w = words[p // 4]
            if (w & 0x9f000000) == 0x90000000:
                regs[w & 31] = adrp_tgt(p, w)
            elif (w & 0xffc00000) == 0xf9400000:
                rn = (w >> 5) & 31
                if rn in regs and regs[rn] == cur2_page and ((w >> 10) & 0xfff) * 8 == cur2_off:
                    by_fn.setdefault(s, []).append((p, w & 31))
    if len(by_fn) != 3 or rec_fn not in by_fn:
        raise MatchError(f'cur2 at {cur2:#x} has unexpected user functions: {[hex(x) for x in sorted(by_fn)]}')
    if [p for p, _ in by_fn[rec_fn]] != [ldr2_off]:
        raise MatchError(f'unexpected cur2 access inside recording function {rec_fn:#x}')

    has_init = has_alloc = False
    for fn, accs in by_fn.items():
        if fn == rec_fn:
            continue
        p_load, r_cur = accs[-1]
        fn_end = module.functions[fn]
        slice_words = words[p_load // 4:min(p_load + 0x20, fn_end) // 4]
        if any(w == (0xf900001f | (r_cur << 5)) for w in slice_words):
            has_init = True
        if any(w == (0xf9000000 | (r_cur << 5)) for w in slice_words):
            back = words[max(fn, p_load - 0x40) // 4:p_load // 4]
            if any(back[idx] == 0x52a00200 and (back[idx + 1] & 0xfc000000) == 0x94000000 for idx in range(len(back) - 1)):
                has_alloc = True
    if not (has_init and has_alloc):
        raise MatchError(f'failed cur2 1 MiB allocation/reset proof (init={has_init}, alloc={has_alloc})')

    new_ldr_w = (old_ldr_w & 0xffc003ff) | ((imm2 // 8) << 10)
    return rec_fn, [
        (ldr_off - rec_fn, struct.pack('<I', old_ldr_w).hex(), struct.pack('<I', new_ldr_w).hex(),
         'load the control-only cursor instead of the state cursor'),
        (str_off - rec_fn, '010100f9', '21001091',
         'add x1, x1, #0x400 instead of storing back the aligned cursor'),
    ]


lunar_control_buffer_cursor = {
    'name': 'separate NVN control memory from persistent blend states',
    'locate': _locate_lunar_control_buffer,
}

lunar_control_buffer_cursor_binding = [{
    'what': lunar_control_buffer_cursor['name'],
    'now': 'game',
    'goal': 'game',
    'purpose': 'rendering',
    'checked': '1.0.0 and 1.0.3 control-buffer allocator, initializer, and recording functions verified across both LUNAR 1 (0100DCD01E9EE001) and LUNAR 2 (0100DCD01E9EE002)',
    'why': 'both command buffers shared one cursor; the structural locator verifies the second cursor’s dedicated 1 MiB allocation and exclusive use before switching the first cursor load to it',
}]


# Both METAL GEAR SOLID: Peace Walker - Master Collection Version Program 1 profiles (Western 010099801C4FA001 and Japanese 0100C6F01C4F8001)
# import this rule through their MATCH_STUBS.
#
# The renderer manager drives a dedicated RenderThread (core 2, priority 58) with two manual-clear nn::os events:
#   +0x470 (kick): initialized 0; kick_render (main+0x8ba40 on 1.3.0) signals it; RenderThread (main+0x8bca0) waits and clears it.
#   +0x480 (done): initialized 1; RenderThread signals it after EndFrame (main+0x8bd04); wait_render (main+0x8bbe4) waits and clears it.
#
# Two data races in kick_render / wait_render break on Apple Silicon:
# 1. Premature kick before set_resolve: kick_render signals +0x470 at +0x1c..+0x20, then takes ~90 instructions before calling set_resolve
#    (main+0x9dcc1c at +0x18c) to populate the non-double-buffered MSAA resolve target at [renderer + 0x1210..0x1224], which EndFrame (main+0x9dc694)
#    clears to NULL after every frame. When RenderThread on another core reaches main+0x9d9f08 before set_resolve runs, it dereferences NULL
#    in main+0xf28c (SIGSEGV at addr=0x20). Core preemption does not prevent this because producer (core 0) and RenderThread (core 2) run on different cores.
# 2. Stale done event at boot: +0x480 starts signaled (1), and startup calls kick_render twice without an intervening wait_render (main+0x1f4ae8,
#    then main+0x1f4858). The first wait_render (main+0x1f4864) consumes the stale signal immediately, shifting +0x480 one frame ahead of RenderThread
#    so main+0x1f5e28 returns while RenderThread is still inside frame 4; main thread then enters BeginFrame/EndFrame (main+0x1f863c..+0x1f866c)
#    concurrently with RenderThread, hitting NVN command-buffer re-entry ([RED] BeginRecording re-entered) and concurrent WindowAcquireTexture.
#
# Root-cause synchronization fix (three sites, all position-independent):
# Maintain the invariant "+0x480 == 1 iff RenderThread is idle":
# - wait_render (+0x60..+0x68): return after WaitEvent(+0x480) without clearing +0x480, so repeated waits stay idempotent and +0x480 reflects idle state.
# - kick_render (+0x18): wait for +0x480 (RenderThread idle), clear +0x480 (RenderThread busy), store the do_render flag ([mgr + 0x454]),
#   and skip the premature SignalEvent(+0x470) at +0x1c..+0x20.
# - kick_render (+0x190, after set_resolve and the cbz bypass): signal +0x470 through callee-saved x23 (mgr + 0x180, so [x23, #0x2f0] == mgr + 0x470)
#   so RenderThread only wakes after set_resolve has published [renderer + 0x1210..0x1224].
def _locate_peace_walker_render_thread_sync(module):
    """Locate Peace Walker's render-thread handshake structurally without whole-function hashes."""
    text_end = module.text_end
    words = module.text

    def resolve_thunk(sym):
        hits = []
        for off in range(0, text_end, 4):
            w = words[off // 4]
            if (w & 0xfc000000) == 0x14000000:
                tgt = off + _signed26(w) * 4
                if module._plt_import(tgt) == sym:
                    hits.append(off)
        return hits

    def _signed26(w):
        v = w & 0x3ffffff
        return v - (1 << 26) if v & (1 << 25) else v

    def branch_target(off):
        w = words[off // 4]
        if (w & 0x7c000000) == 0x14000000:
            return off + _signed26(w) * 4
        return None

    sig_thunks = resolve_thunk('_ZN2nn2os11SignalEventEPNS0_9EventTypeE')
    wait_thunks = resolve_thunk('_ZN2nn2os9WaitEventEPNS0_9EventTypeE')
    clr_thunks = resolve_thunk('_ZN2nn2os10ClearEventEPNS0_9EventTypeE')
    if len(clr_thunks) != 1 or not sig_thunks or not wait_thunks:
        raise MatchError('missing unique nn::os event thunks for Peace Walker handshake')
    clr_thunk = clr_thunks[0]

    # Locate the unique `ldr x0, [x0]; b nn::os::ClearEvent` wrapper.
    clr_wraps = [
        s for s, e in module.functions.items()
        if e - s == 8 and words[s // 4] == 0xf9400000
        and (words[(s + 4) // 4] & 0xfc000000) == 0x14000000
        and branch_target(s + 4) == clr_thunk
    ]
    if len(clr_wraps) != 1:
        raise MatchError(f'expected 1 ClearEvent wrapper, found {len(clr_wraps)}')
    clr_wrap = clr_wraps[0]

    # 1. wait_render: caller of clr_wrap tail-calling it after wait_wrap(done_event) and 4 slot resets.
    wait_cands = []
    for s, e in module.functions.items():
        if e - s < 0x40 or (words[(e - 4) // 4] & 0xfc000000) != 0x14000000 or branch_target(e - 4) != clr_wrap:
            continue
        epi = e - 16
        if words[epi // 4:(epi + 12) // 4].tolist() != [0xaa1303e0, 0xa9414ff4, 0xa8c27bfd]:
            continue
        bl_wait = e - 20
        add_done = e - 32
        w_add = words[add_done // 4]
        # add x19, x19, #done_off; mov w1, wzr; mov x0, x19; bl wait_wrap
        if ((w_add & 0xffc003ff) != 0x91000273 or words[(add_done + 4) // 4] != 0x2a1f03e1
                or words[(add_done + 8) // 4] != 0xaa1303e0 or (words[bl_wait // 4] & 0xfc000000) != 0x94000000):
            continue
        wait_wrap = branch_target(bl_wait)
        if wait_wrap is None or wait_wrap not in module.functions:
            continue
        # Verify wait_wrap contains `ldr x0, [x0]; bl wait_thunk; mov w0, #1`.
        we = module.functions[wait_wrap]
        found_wait_thunk = None
        for p in range(wait_wrap, we - 8, 4):
            if words[p // 4] == 0xf9400000 and (words[(p + 4) // 4] & 0xfc000000) == 0x94000000 and words[(p + 8) // 4] == 0x52800020:
                t = branch_target(p + 4)
                if t in wait_thunks:
                    found_wait_thunk = t
        if found_wait_thunk is None:
            continue
        # Verify umaddl x20, w8, w9, x0 with w9=#0x48 and parity load in wait_render.
        if 0x52800909 not in words[s // 4:add_done // 4] or 0x9ba90114 not in words[s // 4:add_done // 4]:
            continue
        done_off = (w_add >> 10) & 0xfff
        wait_cands.append((s, epi - s, done_off, wait_wrap, found_wait_thunk))
    if len(wait_cands) != 1:
        raise MatchError(f'expected 1 Peace Walker wait_render, found {len(wait_cands)}')
    wait_fn, wait_epi_off, done_off, wait_wrap, wait_thunk = wait_cands[0]

    # 2. render_thread: calls wait_wrap, clr_wrap, sig_wrap; sets up kick_event = done_event - 0x10 and reads do_render.
    render_cands = []
    for s, e in module.functions.items():
        if s == wait_fn or e - s < 0x80:
            continue
        calls_clr = any((words[p // 4] & 0xfc000000) == 0x94000000 and branch_target(p) == clr_wrap for p in range(s, e, 4))
        calls_wait = any((words[p // 4] & 0xfc000000) == 0x94000000 and branch_target(p) == wait_wrap for p in range(s, e, 4))
        if not (calls_clr and calls_wait):
            continue
        kick_off = done_off - 0x10
        # add x20, x0, #kick_off (`0x91000014 | (kick_off << 10)`) and add x21, x19, #done_off (`0x91000275 | (done_off << 10)`)
        if (0x91000014 | (kick_off << 10)) not in words[s // 4:e // 4] or (0x91000275 | (done_off << 10)) not in words[s // 4:e // 4]:
            continue
        sig_wrap = found_sig_thunk = do_render_off = None
        for p in range(s, e - 4, 4):
            w = words[p // 4]
            if (w & 0xfc000000) == 0x94000000:
                t = branch_target(p)
                if t is not None and t in module.functions and module.functions[t] - t == 8 and words[t // 4] == 0xf9400000:
                    st = branch_target(t + 4) if (words[(t + 4) // 4] & 0xfc000000) == 0x14000000 else None
                    if st in sig_thunks:
                        sig_wrap, found_sig_thunk = t, st
            if (w & 0xffc003ff) == 0x39400268:  # ldrb w8, [x19, #do_render_off]
                if p + 4 < e and words[(p + 4) // 4] == 0x7100011f:  # cmp w8, #0
                    do_render_off = (w >> 10) & 0xfff
        if sig_wrap is not None and do_render_off is not None:
            render_cands.append((s, sig_wrap, found_sig_thunk, kick_off, do_render_off))
    if len(render_cands) != 1:
        raise MatchError(f'expected 1 Peace Walker render_thread, found {len(render_cands)}')
    render_fn, sig_wrap, sig_thunk, kick_off, do_render_off = render_cands[0]

    # 3. kick_render: caller of sig_wrap matching the exact prologue, strb w1,[x0,#do_render_off], add x0,x0,#kick_off, bl sig_wrap, and x23 slot base.
    kick_cands = []
    for s, e in module.functions.items():
        if e - s < 0x140:
            continue
        # Prologue: stp x29, x30, [sp, #-0x40]!; stp x24, x23, [sp, #0x10]; stp x22, x21, [sp, #0x20]; stp x20, x19, [sp, #0x30]; mov x29, sp; mov x19, x0
        if words[s // 4:(s + 0x18) // 4].tolist() != [0xa9bc7bfd, 0xa9015ff8, 0xa90257f6, 0xa9034ff4, 0x910003fd, 0xaa0003f3]:
            continue
        if (words[(s + 0x18) // 4] != (0x39000001 | (do_render_off << 10))
                or words[(s + 0x1c) // 4] != (0x91000000 | (kick_off << 10))):  # add x0, x0, #kick_off
            continue
        if (words[(s + 0x20) // 4] & 0xfc000000) != 0x94000000 or branch_target(s + 0x20) != sig_wrap:
            continue
        # x20 must be overwritten at +0x2c (`and x20, x8, #1`), with +0x24..+0x28 touching only w8/x0/x19.
        if (words[(s + 0x24) // 4] & 0xffc003ff) != 0xb9400268 or words[(s + 0x28) // 4] != 0xaa1303e0 or words[(s + 0x2c) // 4] != 0x92400114:
            continue
        add_x23 = [p for p in range(s + 0x30, min(s + 0x60, e), 4) if (words[p // 4] & 0xffc003ff) == 0x91000277]
        if len(add_x23) != 1:
            continue
        slot_base = (words[add_x23[0] // 4] >> 10) & 0xfff
        x23_kick_off = kick_off - slot_base
        if x23_kick_off < 0 or x23_kick_off % 8:
            continue
        ends = [
            p for p in range(s + 0x40, e - 16, 4)
            if words[p // 4:(p + 16) // 4].tolist() == [0xa9434ff4, 0xa94257f6, 0xa9415ff8, 0xa8c47bfd]
            and (words[(p + 16) // 4] & 0x7c000000) == 0x14000000
        ]
        if len(ends) != 1 or ends[0] + 20 != e:
            continue
        kick_cands.append((s, {'do_render_off': do_render_off, 'done_off': done_off,
                               'x23_kick_off': x23_kick_off, 'end_off': ends[0] - s, 'wait_epilogue_off': wait_epi_off}))
    if len(kick_cands) != 1:
        raise MatchError(f'expected 1 Peace Walker kick_render, found {len(kick_cands)}')
    kick_fn, found = kick_cands[0]
    if done_off % 8:
        raise MatchError(f'Peace Walker done_event offset {done_off:#x} is not 8-byte aligned')
    return kick_fn, found, {
        'wait_render': wait_fn,
        'render_thread': render_fn,
        'nn_signal_event': sig_thunk,
        'nn_wait_event': wait_thunk,
        'nn_clear_event': clr_thunk,
    }


def peace_walker_render_thread_sync_stub(ctx):
    wait_fn = ctx.others.get('wait_render')
    render_fn = ctx.others.get('render_thread')
    sig_ev = ctx.others.get('nn_signal_event')
    wait_ev = ctx.others.get('nn_wait_event')
    clr_ev = ctx.others.get('nn_clear_event')
    if None in (wait_fn, render_fn, sig_ev, wait_ev, clr_ev):
        return
    f = ctx.found
    do_render = f['do_render_off']
    done_off = f['done_off']
    x23_kick = f['x23_kick_off']
    end_off = f['end_off']
    wait_epi = f['wait_epilogue_off']
    kick = ctx.base
    strb_w1_orig = (0x39000001 | (do_render << 10)).to_bytes(4, 'little').hex()
    ctx.site(kick + 0x18, strb_w1_orig)                                        # strb w1, [x0, #do_render]
    ctx.site(kick + end_off, 'f44f43a9')                                      # ldp x20, x19, [sp, #0x30]
    ctx.site(wait_fn + wait_epi, 'e00313aaf44f41a9fd7bc2a8')                  # mov x0, x19; ldp x20, x19, [sp, #0x10]; ldp x29, x30, [sp], #0x20

    begin = ctx.here()
    ctx.emit(nso_asm.MOVX(20, 1))                                             # save do_render flag (x20 is callee-saved, dead until kick + 0x2c)
    ctx.emit(nso_asm.LDRX(0, 19, done_off // 8))                              # ldr x0, [x19, #done_off] (done EventType*)
    ctx.emit(nso_asm.BL(ctx.here(), wait_ev))                                 # wait until RenderThread is idle
    ctx.emit(nso_asm.LDRX(0, 19, done_off // 8))                              # ldr x0, [x19, #done_off]
    ctx.emit(nso_asm.BL(ctx.here(), clr_ev))                                  # mark RenderThread busy
    ctx.emit(0x39000274 | (do_render << 10))                                  # strb w20, [x19, #do_render] (original instruction while RenderThread is idle)
    ctx.emit(nso_asm.B(ctx.here(), kick + 0x24))                              # skip original add x0, x0, #kick_off; bl sig_wrap

    end = ctx.here()
    ctx.emit(nso_asm.LDRX(0, 23, x23_kick // 8))                              # ldr x0, [x23, #x23_kick] (x23 == mgr + slot_base -> kick EventType*)
    ctx.emit(nso_asm.BL(ctx.here(), sig_ev))                                  # wake RenderThread after set_resolve has published resolve target
    ctx.emit(nso_asm.LDP(20, 19, 31, 0x30))                                   # ldp x20, x19, [sp, #0x30] (original instruction)
    ctx.emit(nso_asm.B(ctx.here(), kick + end_off + 4))

    ctx.put(kick + 0x18, [nso_asm.B(kick + 0x18, begin)], f'kick_render: wait+clear done event (+{done_off:#x}) before writing frame state, defer kick (+{done_off - 0x10:#x})')
    ctx.put(kick + end_off, [nso_asm.B(kick + end_off, end)], f'kick_render: signal RenderThread (+{done_off - 0x10:#x}) after set_resolve')
    ctx.put(wait_fn + wait_epi, [nso_asm.LDP(20, 19, 31, 0x10), nso_asm.LDP_POST(29, 30, 31, 0x20), 0xD65F03C0],
            f'wait_render: keep done event (+{done_off:#x}) signaled while RenderThread is idle')


peace_walker_render_thread_sync = {
    'name': 'render-thread synchronization',
    'anchor': 'the unique ClearEvent/WaitEvent/SignalEvent render-thread handshake',
    'locate': _locate_peace_walker_render_thread_sync,
    'stub': peace_walker_render_thread_sync_stub,
    'others': ['wait_render', 'render_thread', 'nn_signal_event', 'nn_wait_event', 'nn_clear_event'],
    'reviewed': [
        {'do_render_off': 0x454, 'done_off': 0x480, 'x23_kick_off': 0x2f0, 'end_off': 0x190, 'wait_epilogue_off': 0x60},  # 1.3.0
        {'do_render_off': 0x44c, 'done_off': 0x478, 'x23_kick_off': 0x2f0, 'end_off': 0x188, 'wait_epilogue_off': 0x60},  # 1.0.0
    ],
}

peace_walker_render_thread_sync_binding = [{
    'what': 'render-thread synchronization (defer kick past set_resolve, track idle state in done event)', 'now': 'game', 'goal': 'game', 'purpose': 'race',
    'checked': '1.0.0 (main 328c9fe5…) and 1.3.0 (v131072, main bca1a793…): complete kick_render/wait_render/RenderThread structural verification, DM_PROBE happens-before trace, 10/10 Western CPU-loaded Mac runs (2026-11-23), and 6/6 JP Mac runs plus campaign and A17 Pro validation (2026-11-24)',
    'why': "two data races in the game's own render-thread handshake (premature SignalEvent before set_resolve and unwaited startup kick leaving the done event stale), not a host or SDK bug; structurally located across updates and SKUs",
}]

def _find_peace_walker_vblank_setter(module):
    """Locate Peace Walker's unique VBlank mode setter (`mode in 0..3 -> store mode + 1`)."""
    words = module.text
    setters = []
    for start, end in sorted(module.functions.items()):
        if not (0x40 <= end - start <= 0x100):
            continue
        lo, hi = start // 4, end // 4
        matched = False
        for i in range(lo, hi):
            if words[i] != 0x71000c1f:  # cmp w0, #3
                continue
            bhi_idx = skip_idx = None
            for j in range(i + 1, min(i + 5, hi)):
                w = words[j]
                if (w & 0xff00001f) == 0x54000008:  # b.hi
                    tgt = j * 4 + _signed((w >> 5) & 0x7ffff, 19) * 4
                    if start < tgt < end and tgt > j * 4:
                        bhi_idx, skip_idx = j, tgt // 4
                    break
                if (w & 0x7c000000) == 0x14000000 or (w & 0xfe000000) == 0x54000000 or (w & 0x7e000000) == 0x34000000:
                    break
            if bhi_idx is None or skip_idx is None:
                continue
            # Fallthrough block: `add wR, w0, #1` followed by `str wR, [xP]` where `[xP]` was also read earlier.
            ptr_reg = None
            for k in range(bhi_idx + 1, skip_idx - 1):
                wk = words[k]
                if (wk & 0xffffffe0) != 0x11000400:  # add wR, w0, #1
                    continue
                val_reg = wk & 31
                if val_reg == 31:
                    continue
                for m in range(k + 1, min(k + 3, skip_idx)):
                    wm = words[m]
                    if (wm & 0xfffffc1f) == (0xb9000000 | val_reg):  # str wR, [xP]
                        rn = (wm >> 5) & 31
                        if rn != 31:
                            ptr_reg = rn
                            break
                if ptr_reg is not None:
                    break
            if ptr_reg is None:
                continue
            has_old_load = any((words[k] & 0xffffffe0) == (0xb9400000 | (ptr_reg << 5)) for k in range(lo, bhi_idx))
            has_after_bl = any((words[k] & 0xfc000000) == 0x94000000 for k in range(skip_idx, hi))
            if has_old_load and has_after_bl:
                matched = True
                break
        if matched:
            setters.append(start)
    if len(setters) != 1:
        raise MatchError(f'expected 1 Peace Walker VBlank mode setter, found {len(setters)}')
    return setters[0]


def _locate_peace_walker_60_fps(module):
    """Locate Peace Walker's ordinary-frame `csinc wOut, wSrc, wzr, ne` selector via its VBlank mode setter."""
    setter = _find_peace_walker_vblank_setter(module)
    words = module.text
    callers = {}
    for start, end in module.functions.items():
        for idx in range(start // 4, end // 4):
            w = words[idx]
            if (w & 0xfc000000) == 0x94000000 and idx * 4 + _signed(w & 0x3ffffff, 26) * 4 == setter:
                callers.setdefault(start, []).append(idx * 4)
    multi_callers = [(s, cs) for s, cs in sorted(callers.items()) if len(cs) >= 2]
    if len(multi_callers) != 1:
        raise MatchError(f'expected 1 Peace Walker timing selector calling setter {setter:#x} (>=2x), found {len(multi_callers)}')
    fn_start, call_addrs = multi_callers[0]
    fn_end = module.functions[fn_start]
    targets = Function(module, fn_start, []).branch_targets()
    lo, hi = fn_start // 4, fn_end // 4

    hits = []
    for idx in range(lo, hi - 1):
        w = words[idx]
        if (w & 0xfffffc00) != 0x1a9f1400:  # csinc wOut, wSrc, wzr, ne
            continue
        out_reg, src_reg = w & 31, (w >> 5) & 31
        if out_reg == 31 or src_reg == 31 or idx * 4 in targets:
            continue
        # Must be followed immediately by `tbz`/`tbnz wFlag, #0, <inside fn>` branching to the ordinary-frame path.
        nxt = words[idx + 1]
        if (nxt & 0xfef80000) != 0x36000000:
            continue
        nxt_tgt = (idx + 1) * 4 + _signed((nxt >> 5) & 0x3fff, 14) * 4
        if not (fn_start <= nxt_tgt < fn_end):
            continue
        # Preceded within 4 straight-line instructions by `tst wMask, #1` and `ldr wSrc, [xPtr]` without intervening flag-setters.
        saw_tst = saw_ldr = False
        for k in range(idx - 1, max(lo - 1, idx - 5), -1):
            wk = words[k]
            if (wk & 0x7c000000) == 0x14000000 or (wk & 0xfe000000) == 0x54000000 or (wk & 0x7e000000) == 0x34000000:
                break
            if not saw_tst and (wk & 0xfffffc1f) == 0x7200001f and ((wk >> 5) & 31) != 31:  # tst wMask, #1
                saw_tst = True
            elif not saw_tst and (wk & 0x7f000000) in (0x31000000, 0x71000000, 0x2b000000, 0x6b000000, 0x72000000, 0x6a000000):
                break
            if not saw_ldr and (wk & 0xffc0001f) == (0xb9400000 | src_reg) and ((wk >> 5) & 31) != 31:
                saw_ldr = True
        if not (saw_tst and saw_ldr):
            continue
        # Verify every `bl setter` in this function receives `wOut` as its mode argument (`mov w0, wOut`).
        feeds_all = True
        mov_w0_out = 0x2a0003e0 | (out_reg << 16)
        for ca in call_addrs:
            cidx = ca // 4
            fed = False
            for k in range(cidx - 1, max(lo - 1, cidx - 5), -1):
                wk = words[k]
                if wk == mov_w0_out:
                    fed = True
                    break
                if (wk & 0x7c000000) == 0x14000000 or (wk & 0xfe000000) == 0x54000000 or (wk & 0x7e000000) == 0x34000000:
                    break
                if (wk & 0x1f) == 0 and (wk & 0x3b000000) in (0x11000000, 0x2a000000, 0x39000000):
                    break
            if not fed:
                feeds_all = False
                break
        if feeds_all:
            hits.append((idx * 4 - fn_start, w))
    if len(hits) != 1:
        raise MatchError(f'expected 1 Peace Walker timing csinc site in {fn_start:#x}, found {len(hits)}')
    delta, orig = hits[0]
    patched = orig & ~0x400  # csinc wOut, wSrc, wzr, ne -> csel wOut, wSrc, wzr, ne
    return fn_start, [(delta, struct.pack('<I', orig).hex(), struct.pack('<I', patched).hex(),
                       'select one VBlank for ordinary game frames')]


peace_walker_60_fps = {
    'name': 'Peace Walker native 60 Hz timing',
    # Mode 0 waits one display VBlank and advances the game clock by one 60 Hz tick.
    # Use it for the ordinary frame path. Explicit scene rates still come from wSrc.
    'locate': _locate_peace_walker_60_fps,
}

peace_walker_60_fps_binding = [{
    'what': 'Peace Walker native 60 Hz timing', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
    'checked': '1.0.0 (328c9fe5…) and 1.3.0 (bca1a793…) mains: structural VBlank setter + csinc selector verified byte-identical against baseline rewrite and zero false positives across 12 unrelated mains (2026-12-16); 1.3.0 stock and patched Mac campaign runs',
    'why': "Peace Walker selects its display VBlank count and simulation step together. NVN already accepts one refresh per present, and the SDK supplies each VBlank.",
}]


def find_sora_allocator_multiplier(fn):
    """Locate the SORA allocator's 10.0x reservation multiplier before nn::os::AllocateAddressRegion.

    Verifies the straight-line computation before the sole AllocateAddressRegion call
    (64 KiB capacity align, ucvtf, fmov #10.0, fmul, fcvtzu, +0x1fffff, 2 MiB align into a
    callee-saved size register passed in x1, stack slot &out_base in x0) and verifies that
    after the call the size register is used only once (sub x2, xSize, xCap feeding a call)
    besides epilogue stack restores, so lowering 10.0 -> 2.75 keeps capacity and tail bounds in sync.
    """
    from capstone.arm64_const import ARM64_OP_IMM, ARM64_OP_MEM, ARM64_OP_REG
    if len(fn.calls) != 1:
        raise MatchError(f'expected 1 AllocateAddressRegion call in initializer, got {len(fn.calls)}')
    call_idx = fn.calls[0] // 4
    ins = fn._decoded()
    targets = fn.branch_targets()

    def base_reg(name):
        if name in ('fp', 'x29', 'w29'): return 'x29'
        if name in ('lr', 'x30', 'w30'): return 'x30'
        if len(name) >= 2 and name[0] in 'wx' and name[1:].isdigit(): return 'x' + name[1:]
        if len(name) >= 2 and name[0] in 'bhsdqv' and name[1:].isdigit(): return 'v' + name[1:]
        return name

    def reg_num(op, idx, prefix):
        if idx >= len(op.operands) or op.operands[idx].type != ARM64_OP_REG:
            return None
        name = op.reg_name(op.operands[idx].reg)
        if name.startswith(prefix) and name[len(prefix):].isdigit():
            return int(name[len(prefix):])
        return None

    def last_write(reg, before, start):
        want = base_reg(reg)
        for i in range(before - 1, start - 1, -1):
            _, writes = ins[i].regs_access()
            if any(base_reg(ins[i].reg_name(r)) == want for r in writes):
                return i
        return None

    def is_sp_restore(op):
        if op.mnemonic not in ('ldr', 'ldp') or not op.operands:
            return False
        mem = op.operands[-1]
        return mem.type == ARM64_OP_MEM and op.reg_name(mem.mem.base) == 'sp'

    blk_start = call_idx
    while blk_start > max(0, call_idx - 16):
        if fn.start + 4 * blk_start in targets:
            break
        prev = ins[blk_start - 1]
        if prev.mnemonic.startswith(('b', 'cb', 'tb')) or prev.mnemonic == 'ret':
            break
        blk_start -= 1

    # arg0: &out_base on stack (add x0, sp, #imm)
    x0_idx = last_write('x0', call_idx, blk_start)
    if (x0_idx is None or ins[x0_idx].mnemonic != 'add' or len(ins[x0_idx].operands) != 3
            or reg_num(ins[x0_idx], 0, 'x') != 0
            or ins[x0_idx].operands[1].type != ARM64_OP_REG or ins[x0_idx].reg_name(ins[x0_idx].operands[1].reg) != 'sp'
            or ins[x0_idx].operands[2].type != ARM64_OP_IMM):
        raise MatchError('AllocateAddressRegion arg0 is not a stack slot address')
    out_slot = ins[x0_idx].operands[2].imm

    # arg1: mov x1, xSize (callee-saved x19..x28)
    x1_idx = last_write('x1', call_idx, blk_start)
    if x1_idx is None or ins[x1_idx].mnemonic != 'mov' or reg_num(ins[x1_idx], 0, 'x') != 1:
        raise MatchError('AllocateAddressRegion arg1 is not mov x1, xSize')
    size_reg = reg_num(ins[x1_idx], 1, 'x')
    if size_reg is None or not 19 <= size_reg <= 28:
        raise MatchError('AllocateAddressRegion size is not held in a callee-saved register')
    if last_write(f'x{size_reg}', call_idx, x1_idx + 1) is not None:
        raise MatchError('reservation size register overwritten before AllocateAddressRegion')

    # xSize = xTmp & ~0x1fffff (2 MiB alignment)
    align_idx = last_write(f'x{size_reg}', x1_idx, blk_start)
    if (align_idx is None or ins[align_idx].mnemonic != 'and' or len(ins[align_idx].operands) != 3
            or reg_num(ins[align_idx], 0, 'x') != size_reg
            or ins[align_idx].operands[2].type != ARM64_OP_IMM
            or (ins[align_idx].operands[2].imm & 0xffffffffffffffff) != 0xffffffffffe00000):
        raise MatchError('reservation size is not aligned to 2 MiB')
    tmp_reg = reg_num(ins[align_idx], 1, 'x')
    if tmp_reg is None:
        raise MatchError('unexpected source register for 2 MiB alignment')

    # xTmp = xCvt + xMask, with wMask = 0x1fffff
    add_idx = last_write(f'x{tmp_reg}', align_idx, blk_start)
    if (add_idx is None or ins[add_idx].mnemonic != 'add' or len(ins[add_idx].operands) != 3
            or reg_num(ins[add_idx], 0, 'x') != tmp_reg
            or ins[add_idx].operands[2].shift.value != 0 or ins[add_idx].operands[2].ext != 0):
        raise MatchError('2 MiB round-up add not found')
    lhs, rhs = reg_num(ins[add_idx], 1, 'x'), reg_num(ins[add_idx], 2, 'x')
    if lhs is None or rhs is None:
        raise MatchError('2 MiB round-up add operands are not registers')

    cvt_idx = None
    for a, b in ((lhs, rhs), (rhs, lhs)):
        ia, ib = last_write(f'x{a}', add_idx, blk_start), last_write(f'x{b}', add_idx, blk_start)
        if (ia is not None and ib is not None
                and ins[ia].mnemonic == 'fcvtzu' and reg_num(ins[ia], 0, 'x') == a
                and ins[ib].mnemonic == 'mov' and reg_num(ins[ib], 0, 'w') == b
                and ins[ib].operands[1].type == ARM64_OP_IMM and ins[ib].operands[1].imm == 0x1fffff):
            cvt_idx = ia
            break
    if cvt_idx is None:
        raise MatchError('expected fcvtzu + 0x1fffff round-up before 2 MiB alignment')

    prod_fp = reg_num(ins[cvt_idx], 1, 'd')
    if prod_fp is None:
        raise MatchError('fcvtzu input is not a double register')

    # dProd = dCap * dMul, with fmov dMul, #10.0 and ucvtf dCap, xCap
    fmul_idx = last_write(f'd{prod_fp}', cvt_idx, blk_start)
    if fmul_idx is None or ins[fmul_idx].mnemonic != 'fmul' or reg_num(ins[fmul_idx], 0, 'd') != prod_fp:
        raise MatchError('expected fmul feeding fcvtzu')
    fa, fb = reg_num(ins[fmul_idx], 1, 'd'), reg_num(ins[fmul_idx], 2, 'd')
    if fa is None or fb is None:
        raise MatchError('fmul operands are not double registers')

    fmov_idx = ucvtf_idx = None
    for ma, ca in ((fa, fb), (fb, fa)):
        im, ic = last_write(f'd{ma}', fmul_idx, blk_start), last_write(f'd{ca}', fmul_idx, blk_start)
        if (im is not None and ic is not None
                and (fn.words[im] & 0xffffffe0) == 0x1e649000 and (fn.words[im] & 31) == ma
                and ins[ic].mnemonic == 'ucvtf' and reg_num(ins[ic], 0, 'd') == ca):
            fmov_idx, ucvtf_idx = im, ic
            break
    if fmov_idx is None:
        raise MatchError('expected fmov d*, #10.0 and ucvtf d*, xCap feeding fmul')
    if sum(1 for i in range(blk_start, call_idx) if (fn.words[i] & 0xffffffe0) == 0x1e649000) != 1:
        raise MatchError('multiple fmov d*, #10.0 instructions in pre-call block')

    cap_reg = reg_num(ins[ucvtf_idx], 1, 'x')
    if cap_reg is None or not 19 <= cap_reg <= 28 or cap_reg == size_reg:
        raise MatchError('allocator capacity is not in a distinct callee-saved register')
    cap_align = last_write(f'x{cap_reg}', ucvtf_idx, blk_start)
    if (cap_align is None or ins[cap_align].mnemonic != 'and' or len(ins[cap_align].operands) != 3
            or reg_num(ins[cap_align], 0, 'x') != cap_reg or reg_num(ins[cap_align], 1, 'x') != cap_reg
            or ins[cap_align].operands[2].type != ARM64_OP_IMM
            or (ins[cap_align].operands[2].imm & 0xffffffffffffffff) != 0xffffffffffff0000):
        raise MatchError('allocator capacity is not 64 KiB aligned before ucvtf')
    if last_write(f'x{cap_reg}', call_idx, cap_align + 1) is not None:
        raise MatchError('allocator capacity register modified before AllocateAddressRegion')

    # Post-call check: cbz w0, ok; ok loads out_base from [sp, #out_slot]; xSize is only read by one `sub x2, xSize, xCap` feeding a call.
    if (call_idx + 1 >= len(ins) or ins[call_idx + 1].mnemonic != 'cbz'
            or reg_num(ins[call_idx + 1], 0, 'w') != 0
            or len(ins[call_idx + 1].operands) != 2 or ins[call_idx + 1].operands[1].type != ARM64_OP_IMM):
        raise MatchError('expected cbz w0 after AllocateAddressRegion')
    ok_addr = ins[call_idx + 1].operands[1].imm
    if not (fn.start + 4 * (call_idx + 1) < ok_addr < fn.end) or (ok_addr - fn.start) % 4:
        raise MatchError('cbz w0 success target is outside the function')
    ok_idx = (ok_addr - fn.start) // 4
    ok_op = ins[ok_idx]
    if (ok_op.mnemonic != 'ldr' or len(ok_op.operands) != 2 or reg_num(ok_op, 0, 'x') is None
            or ok_op.operands[1].type != ARM64_OP_MEM
            or ok_op.reg_name(ok_op.operands[1].mem.base) != 'sp'
            or ok_op.operands[1].mem.disp != out_slot):
        raise MatchError('AllocateAddressRegion success path does not load returned base from stack slot')
    size_base, cap_base = f'x{size_reg}', f'x{cap_reg}'
    sub_idx = None
    for i in range(call_idx + 1, len(ins)):
        op = ins[i]
        reads, writes = op.regs_access()
        rset = {base_reg(op.reg_name(r)) for r in reads}
        wset = {base_reg(op.reg_name(r)) for r in writes}
        if size_base in wset and not is_sp_restore(op):
            raise MatchError(f'unexpected write to {size_base} at +{i * 4:#x}')
        if size_base in rset:
            if (sub_idx is not None or i <= ok_idx or op.mnemonic != 'sub' or len(op.operands) != 3
                    or reg_num(op, 0, 'x') != 2
                    or reg_num(op, 1, 'x') != size_reg or reg_num(op, 2, 'x') != cap_reg
                    or op.operands[2].shift.value != 0 or op.operands[2].ext != 0):
                raise MatchError(f'unexpected use of {size_base} at +{i * 4:#x}')
            sub_idx = i
    if sub_idx is None:
        raise MatchError(f'tail range sub x2, {size_base}, {cap_base} not found after AllocateAddressRegion')
    for i in range(ok_idx, sub_idx):
        _, writes = ins[i].regs_access()
        if any(base_reg(ins[i].reg_name(r)) == cap_base for r in writes):
            raise MatchError(f'capacity register {cap_base} overwritten before tail range calculation at +{i * 4:#x}')
    fed_call = False
    for i in range(sub_idx + 1, min(sub_idx + 7, len(ins))):
        op = ins[i]
        if op.mnemonic == 'bl':
            fed_call = True
            break
        if op.mnemonic.startswith(('b', 'cb', 'tb')) or op.mnemonic == 'ret':
            break
        _, writes = op.regs_access()
        if any(base_reg(op.reg_name(r)) == 'x2' for r in writes):
            break
    if not fed_call:
        raise MatchError('tail range size in x2 does not feed a direct call')

    old_word = fn.words[fmov_idx]
    rd = old_word & 31
    new_word = 0x1e60d000 | rd  # fmov d<rd>, #2.75
    return [(fmov_idx * 4,
             struct.pack('<I', old_word).hex(),
             struct.pack('<I', new_word).hex(),
             f'SORA allocator: fmov d{rd},#10.0 → fmov d{rd},#2.75')]


# Trails in the Sky 1st Chapter profiles (international 01002C9022770000 and Asian 01001E9023920000)
# import this rule through their MATCH_CUTS. SORA's allocator multiplies its 64 KiB-aligned capacity
# (0x48200000 = 1.13 GiB) by 10.0, rounds up to 2 MiB (11.27 GiB), and uses that size for both
# nn::os::AllocateAddressRegion and the tail free-range end (size - capacity). Lowering 10.0 -> 2.75
# yields a 3.10 GiB region that fits the 3.375 GiB iPhone alias region; alias_only restores 10.0 on Mac.
sora_allocator_reservation = {
    'name': 'SORA allocator reservation multiplier for the iPhone alias region',
    'calls': '_ZN2nn2os21AllocateAddressRegionEPmm',
    'find': find_sora_allocator_multiplier,
    'alias_only': True,
}

sora_allocator_reservation_binding = [{
    'what': sora_allocator_reservation['name'],
    'now': 'game', 'goal': 'engine', 'purpose': 'address space',
    'why': 'the import-anchored SORA initializer computes both the SDK reservation and its tail free range from this multiplier',
    'blocked': 'sharing the cut requires checking the resulting address layout on other SORA titles',
    'checked': '1st Chapter 1.0.0/1.0.6 and 2nd Chapter 1.0.0/1.0.4 match offline; 1.0.6 iPhone-layout boot on Mac; Asian 1.0.6.1 (01001E9023920000, main 6656ba1b…) Mac region check and iPhone 18 Pro Max playtest through Rolent and beyond (2026-12-02)',
}]
