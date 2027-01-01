# Digimon Story Time Stranger selects 30 fps twice in its startup code. Both calls use the MVGL rate setter with a variable time step.
# Select 60 through the same setter. The engine already computes the CPU frame budget and present interval from that rate.
# The separate Frame Rate option handler still passes its selected value to the setter.
#
# Its PoseManager (three PoseWorker threads) also drops its queue mutex (mutex_A, +0x10) too early in two places:
# 1. WorkerRun (1.2.2 main+0xb7f3b0): when the last worker parks with pending == 0 and sleeping_workers.size() == 3, it sets state = 0 and
#    unlocks mutex_A (+0x168) before locking main_cv_mu (+0x1e4) and clearing main_waiting (+0x04). If a new >=8-job batch starts and main enters
#    WaitAll (setting main_waiting = 1) in that gap, the stale worker clears main_waiting and signals main_cv early, so main runs QueueReset
#    (&queue1, &queue2) unlocked while workers are draining the new batch — either zero-filling queue1 during vec.resize (worker pops NULL and
#    faults at str x25, [x28, #0x380]) or clearing vec.end = vec.begin without decrementing pending (all three workers livelock forever in their
#    mutex_A/mutex_B loop and main blocks forever in WaitAll). Keeping mutex_A held across main_cv_mu preserves strict lock order
#    (WaitAll drops mutex_A before taking main_cv_mu and never takes mutex_A/mutex_B under main_cv_mu).
# 2. Enqueue (1.2.2 main+0xb7ebc0): when state == 0, it unlocks mutex_A (+0x94), reads queue2 size unlocked, writes state = 1 unlocked, and
#    re-locks mutex_A (+0xd0). Keeping mutex_A held across the threshold check and state transition avoids concurrent Enqueue races.
import bisect
import struct

from nso_asm import B, NOP
from nso_match import Function, MatchError, _relative, _signed, adrp_add_target

rate = 'Time Stranger 60 fps startup'
pose = 'PoseManager lock scope'

_pose_worker_str = b'PoseWorker%02d\0'
_sym_lock_mutex = '_ZN2nn2os9LockMutexEPNS0_9MutexTypeE'
_sym_unlock_mutex = '_ZN2nn2os11UnlockMutexEPNS0_9MutexTypeE'
_sym_std_lock = '_ZNSt3__15mutex4lockEv'
_sym_std_unlock = '_ZNSt3__15mutex6unlockEv'
_sym_std_notify = '_ZNSt3__118condition_variable10notify_oneEv'


def _word_hex(word):
    return (word & 0xffffffff).to_bytes(4, 'little').hex()


def _bl_target(pc, word):
    if (word & 0xfc000000) != 0x94000000:
        return None
    return pc + _signed(word & 0x3ffffff, 26) * 4


def _b_target(pc, word):
    if (word & 0xfc000000) != 0x14000000:
        return None
    return pc + _signed(word & 0x3ffffff, 26) * 4


def _direct_bl_callers(module, targets):
    """Map {fn_start: [word_index, ...]} for unwind functions calling any address in targets via BL."""
    targets = set(targets)
    if not targets:
        return {}
    words = module.text
    out = {}
    for start, end in module.functions.items():
        for i in range(start // 4, end // 4):
            w = words[i]
            if (w & 0xfc000000) != 0x94000000:
                continue
            tgt = i * 4 + _signed(w & 0x3ffffff, 26) * 4
            if tgt in targets:
                out.setdefault(start, []).append(i - start // 4)
    return out


def _import_targets(module, sym):
    """Return PLT entry addresses for sym plus any 4-byte `b <plt>` thunks wrapping them."""
    plts = set()
    for start, offsets in module.callers(sym).items():
        for off in offsets:
            tgt = _bl_target(start + off, struct.unpack_from('<I', module.image, start + off)[0])
            if tgt is not None:
                plts.add(tgt)
    # Also scan 4-byte unwind thunks jumping directly to a PLT stub (e.g. LockMutex/UnlockMutex wrappers).
    thunks = set()
    img = module.image
    for start, end in module.functions.items():
        if end - start != 4:
            continue
        w, = struct.unpack_from('<I', img, start)
        tgt = _b_target(start, w)
        if tgt is not None and module._plt_import(tgt) == sym:
            plts.add(tgt)
            thunks.add(start)
    return plts | thunks


def _locate_rate_startup(module):
    """Locate both `mov w0, #30; mov w1, wzr` startup callers of the MVGL frame-rate setter."""
    img = module.image
    text_end = min(module.text_end, len(img))
    starts = sorted(module.functions)

    # 1. Locate inner MVGL budget setter computing round(1,000,000 / fps) via 2,000,000 (0x1e8480)
    #    and comparing fps against 61 (`cmp w0, #0x3d; cset w0, lt`).
    inner_cands = set()
    pos = 0
    while True:
        hit = img.find(b'\x90\x90\x52', pos, text_end)  # movz wR, #0x8480 (0x52909000 | R)
        if hit < 0:
            break
        pos = hit + 1
        if hit % 4 != 1:
            continue
        at = hit - 1
        w = struct.unpack_from('<I', img, at)[0]
        if (w & 0xffffffe0) != 0x52909000:
            continue
        idx = bisect.bisect_right(starts, at) - 1
        if idx >= 0:
            fn_start = starts[idx]
            if fn_start <= at < module.functions[fn_start]:
                inner_cands.add(fn_start)

    inner_hits = []
    for fn_start in sorted(inner_cands):
        fn_end = module.functions[fn_start]
        if fn_end - fn_start > 0x80:
            continue
        ws = Function(module, fn_start, []).words
        mov_reg = None
        for i in range(len(ws) - 1):
            if ((ws[i] & 0xffffffe0) == 0x52909000
                    and (ws[i + 1] & 0xffffffe0) == 0x72a003c0
                    and (ws[i] & 31) == (ws[i + 1] & 31)):
                mov_reg = ws[i] & 31
                break
        if mov_reg is None:
            continue
        want_sdiv = 0x1ac00c00 | (mov_reg << 5) | mov_reg  # sdiv wR, wR, w0
        want_add1 = 0x11000400 | (mov_reg << 5) | mov_reg  # add wR, wR, #1
        want_asr1 = 0x13017c00 | (mov_reg << 5) | mov_reg  # asr wR, wR, #1
        has_tail_b = _b_target(fn_end - 4, ws[-1]) is not None
        if (want_sdiv in ws and 0x7100f41f in ws and 0x1a9fa7e0 in ws
                and want_add1 in ws and want_asr1 in ws and has_tail_b):
            inner_hits.append(fn_start)

    if len(inner_hits) != 1:
        raise MatchError(f'expected 1 MVGL frame-budget setter, found {len(inner_hits)}')
    inner_fn = inner_hits[0]

    # 2. Locate the unique outer MVGL rate setter calling inner_fn: saves w1, stores w0, calls inner_fn, stores w1 byte.
    outer_callers = _direct_bl_callers(module, {inner_fn})
    outer_hits = []
    for fn_start, call_idxs in sorted(outer_callers.items()):
        if len(call_idxs) != 1:
            continue
        ws = Function(module, fn_start, []).words
        ci = call_idxs[0]
        stores_w0 = any((w & 0xffc0001f) == 0xb9000000 for w in ws[:ci])
        saves_w1 = [w & 31 for w in ws[:ci] if (w & 0xffffffe0) == 0x2a0103e0]
        stores_flag = any(
            (w & 0xffc00000) == 0x39000000 and (w & 31) in saves_w1
            for w in ws[ci + 1:]
        )
        if stores_w0 and saves_w1 and stores_flag:
            outer_hits.append(fn_start)

    if len(outer_hits) != 1:
        raise MatchError(f'expected 1 MVGL rate setter wrapper, found {len(outer_hits)}')
    outer_fn = outer_hits[0]

    # 3. Locate both startup callers passing `mov w0, #30` (`0x528003c0`) and `mov w1, wzr` (`0x2a1f03e1`).
    rate_callers = _direct_bl_callers(module, {outer_fn})
    sites = []
    for fn_start, call_idxs in sorted(rate_callers.items()):
        fn = Function(module, fn_start, [])
        ws = fn.words
        targets = fn.branch_targets()
        fn_hits = []
        for ci in call_idxs:
            mov30_i = None
            saw_w1_zero = False
            for k in range(ci - 1, max(-1, ci - 5), -1):
                if (fn_start + (k + 1) * 4) in targets:
                    break
                u = ws[k]
                if _relative(u) or (u & 0xfc000000) == 0x94000000 or u == 0xd65f03c0:
                    break
                if u == 0x528003c0:  # mov w0, #30
                    mov30_i = k
                elif u == 0x2a1f03e1:  # mov w1, wzr
                    saw_w1_zero = True
                elif (u & 0x1f) == 0 and (u & 0x9f000000) != 0x90000000:
                    # Any other write to w0/x0 between mov #30 and bl invalidates the constant arg.
                    if mov30_i is None:
                        break
            if mov30_i is not None and saw_w1_zero:
                fn_hits.append(mov30_i * 4)
        if len(fn_hits) > 1:
            raise MatchError(f'ambiguous 30 fps rate calls in {fn_start:#x}')
        if len(fn_hits) == 1:
            sites.append((fn_start, fn_hits[0]))

    if len(sites) != 2:
        raise MatchError(f'expected 2 Time Stranger 30 fps startup callers, found {len(sites)}')
    reasons = ('Startup frame rate 30 to 60', 'Post-initialization frame rate 30 to 60')
    return [
        (fn_start, [(delta, 'c0038052', '80078052', reason)])
        for (fn_start, delta), reason in zip(sites, reasons)
    ]


def _match_pose_enqueue(fn, lock_targets, unlock_targets):
    """Verify PoseManager::Enqueue and return its 3 function-relative cuts, or None."""
    ws = fn.words
    fn_start = fn.start
    targets = fn.branch_targets()
    n = len(ws)
    hits = []

    for i, w in enumerate(ws):
        # Cut 1 candidate: `mov x0, x<mu_reg>; bl UnlockMutex` right before queue2 length check (`cmp wR, #8; b.ge`).
        if (w & 0xffe0ffff) != 0xaa0003e0 or i + 10 >= n:
            continue
        mu_reg = (w >> 16) & 31
        if not (19 <= mu_reg <= 28):
            continue
        unlock_tgt = _bl_target(fn_start + (i + 1) * 4, ws[i + 1])
        if unlock_tgt not in unlock_targets:
            continue
        if (fn_start + (i + 1) * 4) in targets or (fn_start + (i + 2) * 4) in targets:
            continue
        # Confirm entry already holds mutex_A via `mov x0, x<mu_reg>; bl LockMutex` before this block.
        held_before = any(
            ws[k] == w and _bl_target(fn_start + (k + 1) * 4, ws[k + 1]) in lock_targets
            for k in range(i - 1)
        )
        if not held_before:
            continue

        # Queue2 size check: straight-line `lsr xR, xR, #3` + `cmp wR, #8` + `b.ge set_state` within 8 insns.
        bge_i = None
        set_state_i = None
        saw_lsr3 = False
        saw_cmp8 = False
        for j in range(i + 2, min(i + 12, n)):
            if (fn_start + j * 4) in targets:
                break
            u = ws[j]
            if (u & 0xfffffc00) == 0xd343fc00:  # lsr xD, xN, #3
                saw_lsr3 = True
            elif (u & 0xfffffc1f) == 0x7100201f:  # cmp wN, #8
                saw_cmp8 = True
            elif saw_lsr3 and saw_cmp8 and (u & 0xff00001f) == 0x5400000a:  # b.ge
                br = _relative(u)
                if br is not None:
                    tgt_i = j + br[1] // 4
                    if j + 2 < tgt_i < n:
                        bge_i = j
                        set_state_i = tgt_i
                break
            elif _relative(u) or (u & 0xfc000000) == 0x94000000 or u == 0xd65f03c0:
                break
        if bge_i is None or set_state_i is None:
            continue

        # Cut 2: early epilogue right after `b.ge` (`<restores>; ret`), with no interior branch targets.
        cut2_i = bge_i + 1
        ret_i = set_state_i - 1
        if ws[ret_i] != 0xd65f03c0 or ret_i <= cut2_i:
            continue
        if any((fn_start + k * 4) in targets for k in range(cut2_i, ret_i + 1)):
            continue
        early_restores = ws[cut2_i:ret_i]

        # Cut 3: at `set_state_i`: `mov wT, #1; stlr wT, [xThis]; mov x0, x<mu_reg>; bl LockMutex`.
        if set_state_i + 3 >= n:
            continue
        m1, stlr_w, mov_mu, bl_lock = ws[set_state_i:set_state_i + 4]
        if (m1 & 0xffffffe0) != 0x52800020:  # movz wT, #1
            continue
        wt = m1 & 31
        if (stlr_w & 0xfffffc1f) != (0x889ffc00 | wt):  # stlr wT, [xThis]
            continue
        if mov_mu != w or _bl_target(fn_start + (set_state_i + 3) * 4, bl_lock) not in lock_targets:
            continue
        cut3_i = set_state_i + 2
        if (fn_start + (cut3_i + 1) * 4) in targets or (fn_start + (cut3_i + 2) * 4) in targets:
            continue

        # Locate the matching tail-unlock epilogue: `mov x0, x<mu_reg>` + identical restores + `b UnlockMutex`.
        epi_hits = []
        rlen = len(early_restores)
        for k in range(cut3_i + 2, n - rlen - 1):
            if (ws[k] == w
                    and ws[k + 1:k + 1 + rlen] == early_restores
                    and _b_target(fn_start + (k + 1 + rlen) * 4, ws[k + 1 + rlen]) == unlock_tgt):
                epi_hits.append(k)
        if len(epi_hits) != 1:
            continue
        unlock_epi_i = epi_hits[0]

        hits.append([
            (i * 4, _word_hex(ws[i]), _word_hex(B(i * 4, (i + 2) * 4)),
             'Keep mutex_A locked across queue2 length check'),
            (cut2_i * 4, _word_hex(ws[cut2_i]), _word_hex(B(cut2_i * 4, unlock_epi_i * 4)),
             'Unlock mutex_A before returning when queue2 < 8'),
            (cut3_i * 4, _word_hex(ws[cut3_i]), _word_hex(B(cut3_i * 4, (cut3_i + 2) * 4)),
             'Skip redundant Lock(mutex_A) while already holding it'),
        ])
    if len(hits) > 1:
        raise MatchError(f'ambiguous PoseManager::Enqueue lock sites in {fn_start:#x}')
    return hits[0] if hits else None


def _match_pose_worker_run(fn, unlock_targets, std_lock, std_unlock, std_notify):
    """Verify PoseManager::WorkerRun and return its 2 function-relative cuts, or None."""
    ws = fn.words
    fn_start = fn.start
    targets = fn.branch_targets()
    n = len(ws)
    hits = []

    for i, w in enumerate(ws):
        # Anchor on `stlr wzr, [xThis]` (state = 0) right after `cmp xR, #3; b.ne unlock_mu`
        # and `ldar wR, [...]; cbnz wR, unlock_mu`.
        if (w & 0xfffffc1f) != 0x889ffc1f or i < 5 or i + 8 >= n:
            continue
        cmp3, bne = ws[i - 2], ws[i - 1]
        if (cmp3 & 0xfffffc1f) != 0xf1000c1f or (bne & 0xff00001f) != 0x54000001:  # cmp xR, #3; b.ne
            continue
        br_bne = _relative(bne)
        if br_bne is None:
            continue
        unlock_mu_i = (i - 1) + br_bne[1] // 4
        if not (i + 6 < unlock_mu_i < n - 2):
            continue
        # Verify preceding `ldar wA, [...]; cbnz wA, unlock_mu` within 4 insns before cmp3.
        has_pending_check = False
        for k in range(max(0, i - 6), i - 2):
            if (ws[k] & 0xfffffc00) == 0x88dffc00 and (ws[k + 1] & 0xff00001f) == (0x35000000 | (ws[k] & 31)):
                br_cbnz = _relative(ws[k + 1])
                if br_cbnz is not None and (k + 1) + br_cbnz[1] // 4 == unlock_mu_i:
                    has_pending_check = True
                    break
        if not has_pending_check:
            continue

        # Cut 4 at i + 1: load mutex_A into x0 + `bl UnlockMutex` (matching unlock_mu_i!).
        cut4_i = i + 1
        unlock_tgt = _bl_target(fn_start + (cut4_i + 1) * 4, ws[cut4_i + 1])
        if unlock_tgt not in unlock_targets:
            continue
        if (fn_start + (cut4_i + 1) * 4) in targets or (fn_start + (cut4_i + 2) * 4) in targets:
            continue
        # Verify unlock_mu_i has the exact same mutex_A load into x0 and calls the same UnlockMutex target.
        if ws[unlock_mu_i] != ws[cut4_i]:
            continue
        if _bl_target(fn_start + (unlock_mu_i + 1) * 4, ws[unlock_mu_i + 1]) != unlock_tgt:
            continue
        if (fn_start + (unlock_mu_i + 1) * 4) in targets:
            continue

        # Cut 5 at unlock_mu_i - 1: `b (unlock_mu_i + 2)` right after `bl std::mutex::unlock`,
        # with `std::mutex::lock`, `ldarb`, `stlrb wzr`, and `notify_one` in between.
        cut5_i = unlock_mu_i - 1
        if _b_target(fn_start + cut5_i * 4, ws[cut5_i]) != fn_start + (unlock_mu_i + 2) * 4:
            continue
        if (fn_start + cut5_i * 4) in targets:
            continue
        mid = ws[cut4_i + 2:cut5_i]
        mid_calls = [
            _bl_target(fn_start + (cut4_i + 2 + k) * 4, u)
            for k, u in enumerate(mid)
            if (u & 0xfc000000) == 0x94000000
        ]
        saw_lock = any(t in std_lock for t in mid_calls)
        saw_notify = any(t in std_notify for t in mid_calls)
        saw_unlock_last = bool(mid_calls) and mid_calls[-1] in std_unlock and _bl_target(fn_start + (cut5_i - 1) * 4, ws[cut5_i - 1]) in std_unlock
        saw_ldarb = any((u & 0xfffffc00) == 0x08dffc00 for u in mid)
        saw_stlrb_z = any((u & 0xfffffc1f) == 0x089ffc1f for u in mid)
        if not (saw_lock and saw_notify and saw_unlock_last and saw_ldarb and saw_stlrb_z):
            continue

        hits.append([
            (cut4_i * 4, _word_hex(ws[cut4_i]), _word_hex(B(cut4_i * 4, (cut4_i + 2) * 4)),
             'Keep mutex_A locked while signalling main_cv_mu'),
            (cut5_i * 4, _word_hex(ws[cut5_i]), _word_hex(NOP),
             'Unlock mutex_A after releasing main_cv_mu'),
        ])
    if len(hits) > 1:
        raise MatchError(f'ambiguous PoseManager::WorkerRun lock sites in {fn_start:#x}')
    return hits[0] if hits else None


def _locate_pose_manager_locks(module):
    """Anchor on 'PoseWorker%02d' + nn::os::LockMutex/UnlockMutex and locate Enqueue + WorkerRun."""
    img = module.image
    # 1. Verify unique 'PoseWorker%02d\0' string referenced by an unwind function.
    str_hits = []
    pos = 0
    while True:
        h = img.find(_pose_worker_str, pos)
        if h < 0:
            break
        str_hits.append(h)
        pos = h + 1
    if len(str_hits) != 1:
        raise MatchError(f'expected 1 PoseWorker format string, found {len(str_hits)}')
    str_va = str_hits[0]
    pw_refs = [
        fn_start for fn_start, fn_end in module.functions.items()
        if any(adrp_add_target(img, at) == str_va for at in range(fn_start, fn_end - 4, 4))
    ]
    if len(pw_refs) != 1:
        raise MatchError(f'expected 1 PoseWorker thread-setup function, found {len(pw_refs)}')

    # 2. Resolve nn::os::LockMutex/UnlockMutex (direct PLT or 4-byte thunks) and std::mutex/cv imports.
    lock_targets = _import_targets(module, _sym_lock_mutex)
    unlock_targets = _import_targets(module, _sym_unlock_mutex)
    std_lock = _import_targets(module, _sym_std_lock)
    std_unlock = _import_targets(module, _sym_std_unlock)
    std_notify = _import_targets(module, _sym_std_notify)
    if not (lock_targets and unlock_targets and std_lock and std_unlock and std_notify):
        raise MatchError('missing required mutex/condition_variable imports for PoseManager')

    lock_callers = _direct_bl_callers(module, lock_targets)
    unlock_callers = _direct_bl_callers(module, unlock_targets)
    both = sorted(set(lock_callers) & set(unlock_callers))

    enqueue_hits = []
    worker_hits = []
    for fn_start in both:
        fn = Function(module, fn_start, [])
        enq = _match_pose_enqueue(fn, lock_targets, unlock_targets)
        if enq is not None:
            enqueue_hits.append((fn_start, enq))
        wrk = _match_pose_worker_run(fn, unlock_targets, std_lock, std_unlock, std_notify)
        if wrk is not None:
            worker_hits.append((fn_start, wrk))

    if len(enqueue_hits) != 1 or len(worker_hits) != 1:
        raise MatchError(
            f'expected 1 PoseManager::Enqueue and 1 WorkerRun, found {len(enqueue_hits)} and {len(worker_hits)}'
        )
    if enqueue_hits[0][0] == worker_hits[0][0]:
        raise MatchError('PoseManager::Enqueue and WorkerRun matched the same function')
    return [enqueue_hits[0], worker_hits[0]]


MATCH_CUTS = {'main': [
    {'name': rate, 'locate': _locate_rate_startup},
    {'name': pose, 'locate': _locate_pose_manager_locks},
]}

BINDING = [
    {'what': rate, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': 'structural locator verified with byte-identical rewrite parity on v0 (main+0x7ca94c/+0x7cae64) and 1.2.2 (main+0x7d3b7c/+0x7d40a4); clean fail-closed rejection on Cyber Sleuth 1.0.3',
     'why': "the game selects 30 fps through MVGL's engine setter. The host already respects its one-refresh present interval"},
    {'what': pose, 'now': 'game', 'goal': 'game', 'purpose': 'race',
     'checked': 'structural locator (PoseWorker%02d + nn::os::LockMutex/UnlockMutex + std::mutex/cv) verified with byte-identical rewrite parity on v0 and 1.2.2; clean fail-closed rejection on Cyber Sleuth 1.0.3',
     'why': 'game-level lock-scope races in MVGL PoseManager release mutex_A before signalling main_cv_mu and before checking queue2 / setting state = 1; Horizon mutex and condvar semantics are already satisfied'},
]
