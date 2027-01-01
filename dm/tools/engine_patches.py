# The rewriter's engine-wide function patches: fixes of middleware code (Unity, Unreal, ...) that hold for every game shipping that engine code, matched by function
# (dm/tools/nso_match.py) in every game's module of the named kind, whatever the profile and with no build ID. dm/tools/patch_nso.py applies them as it does
# sdk_patches.py's MATCH_CUTS (and engine-wide MATCH_STUBS): with a plain line (no red) where nothing matches, as most games ship other engines. A game's own
# patches.py holds what only that game needs; sdk_patches.py holds Nintendo's SDK. Profiles can also import a shared rule to opt in.

import bisect
import os
import struct
import sys

_tools_dir = os.path.dirname(os.path.abspath(__file__))
if _tools_dir not in sys.path:
    sys.path.insert(0, _tools_dir)

import nso_asm
from loader_census import adrp, got_values, ldr64
from monolith_fps import locate_interval_setter, setter_current_got_offsets
from nso_match import Function, MatchError, _pc_relative, _relative, _signed, adrp_add_target, locator_searches
from patches.common import (
    _bl_target,
    _dec_add_x_imm,
    _dec_ldr_w_imm,
    _dec_ldr_w_pre,
    _dec_ldr_x_imm,
    _dec_ldr_x_pre,
    _dec_ldrsw_imm,
    _dec_mov_w,
    _dec_mov_x,
    _dec_movz_w,
    _dec_smaddl,
    _dec_umaddl,
    _entry_x0_regs,
    _fn_written_regs,
    _is_branch_or_call,
    _is_branch_or_ret,
    _reg_num,
)
from patches.engine_hal_basil import (
    _hal_basil_add_hash as _hal_basil_add_hash,
    _hal_basil_create_master_hash as _hal_basil_create_master_hash,
    _hal_basil_exec_hash as _hal_basil_exec_hash,
    _hal_basil_onsetup_fmt as _hal_basil_onsetup_fmt,
    _locate_hal_basil_init,
    hal_basil_initialize_base_system,
)
from patches.engine_idtech import (
    _locate_idtech_adaptive_present,
    _locate_idtech_immediate_tick_scale,
    _locate_idtech_offline_blas,
    idtech_adaptive_present,
    idtech_immediate_tick_scale,
)
from patches.engine_ktgl import (
    _boot_sysload_hold,
    _ktgl_upload_retry_tries as _ktgl_upload_retry_tries,
    _locate_boot_sysload_hold,
    _locate_ktgl_batch_inflate_tasks,
    _locate_ktgl_kids_read_ahead,
    _locate_ktgl_upload_buffer,
    ktgl_batch_inflate_tasks,
    ktgl_kids_read_ahead_reserve,
    ktgl_upload_buffer_retry,
)
from patches.engine_misc import (
    _locate_anvil_indirect_count_barrier,
    _locate_gsys_model_cmd_pool,
    _locate_saber_visibility_barrier,
    _locate_unreal_movie_end_marker,
    anvil_indirect_count_barrier,
    gsys_model_cmd_pool_round,
    saber_visibility_barrier,
    trinity_refresh_rate as trinity_refresh_rate,
    unreal_movie_end_marker,
)
from patches.engine_monolith import (
    locate_monolith_region_lock,
    locate_monolith_region_lock_s2,
)
from patches.engine_redengine import (
    _locate_redengine_histogram_clear_barrier_3x,
    _locate_redengine_histogram_clear_barrier_404,
    _locate_redengine_va_reserve,
    redengine_histogram_clear_barrier_37,
    redengine_histogram_clear_barrier_404,
)
from patches.engine_snowdrop import (
    _locate_snowdrop_histogram_clear_barrier,
    _locate_snowdrop_unused_slot_pool,
    snowdrop_histogram_clear_barrier,
)
from patches.engine_unity import (
    _locate_unity_fmod_output_stream_double_start,
    _locate_unity_renderer_cleanup,
    _unity_fmod_double_start,
    _unity_srp_recursive_str as _unity_srp_recursive_str,
    locate_unity_2018_threaded_stream_buffer,
    unity_wait_before_renderer_release,
)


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


def _locate_sword_shield_scheduler(module):
    """Locate Pokémon Sword/Shield's 60 Hz scheduler, .bseq sequence clock and material float evaluator structurally."""
    image = module.image
    words = module.text
    pointers = got_values(image)

    def relocated_load(pc, register):
        if pc + 8 > module.text_end:
            return 0
        page_word, load_word = struct.unpack_from('<II', image, pc)
        page = adrp(page_word, pc)
        load = ldr64(load_word)
        if page is None or load is None or page[0] != register or load[:2] != (register, register):
            return 0
        return pointers.get(page[1] + load[2], 0)

    # 1. Scheduler constructor: initializes both period slots to 33,333,334 ns
    # (0x01fca056), installs the scheduler pointer at [xB, #sched_off], and
    # writes the scheduler vtable whose setter reads (16,666,667, 33,333,334) ns.
    ctor_hits = []
    for start, end in module.functions.items():
        if end - start < 0x160:
            continue
        lo, hi = start // 4, end // 4
        for idx in range(lo, hi - 16):
            w0 = words[idx]
            if (w0 & 0xffffffe0) != 0x52940ac0:  # movz wR, #0xa056
                continue
            r = w0 & 31
            if r == 31 or words[idx + 1] != (0x72a03f80 | r):  # movk wR, #0x1fc, lsl #16
                continue
            # Find two consecutive `stp xzr, xR, [xB, #slot0]` / `#slot0+0x10`,
            # followed by `add xR, xB, #(slot0-8)` and `str xR, [xB, #sched_off]`.
            sched_off = None
            vtable_scan = None
            for j in range(idx + 2, min(idx + 20, hi - 4)):
                wj = words[j]
                if (wj & 0xffc07c1f) != (0xa900001f | (r << 10)):
                    continue
                b = (wj >> 5) & 31
                imm7 = (wj >> 15) & 0x7f
                if b == 31 or imm7 < 2 or words[j + 1] != (0xa900001f | ((imm7 + 2) << 15) | (r << 10) | (b << 5)):
                    continue
                slot0 = imm7 * 8
                if words[j + 2] != (0x91000000 | ((slot0 - 8) << 10) | (b << 5) | r):
                    continue
                ws = words[j + 3]
                if (ws & 0xffc003ff) != (0xf9000000 | (b << 5) | r):
                    continue
                sched_off = ((ws >> 10) & 0xfff) * 8
                vtable_scan = j + 4
                break
            if sched_off is None or vtable_scan is None:
                continue
            vtable = 0
            for k in range(vtable_scan, min(vtable_scan + 8, hi - 2)):
                add_w = words[k + 2]
                vreg = add_w & 31
                if vreg < 31 and add_w == (0x91004000 | (vreg << 5) | vreg):  # add xV, xV, #0x10
                    vt = relocated_load(k * 4, vreg)
                    if vt:
                        vtable = vt
                        break
            setter = pointers.get(vtable + 0x18, 0)
            store = pointers.get(vtable + 0x20, 0)
            if (not module.text_end <= vtable <= len(image) - 0x28
                    or not 0 < setter <= module.text_end - 24
                    or not 0 < store <= module.text_end - 12
                    or image[setter + 8:setter + 24] != bytes.fromhex('02d962f8 080040f9 030940f9 60001fd6')
                    or image[store:store + 12] != bytes.fromhex('08d0218b 020900f9 c0035fd6')):
                continue
            table = relocated_load(setter, 8)
            periods = struct.pack('<QQ', 16_666_667, 33_333_334)
            if table < module.text_end or image[table:table + len(periods)] != periods:
                continue
            orig = struct.pack('<II', w0, words[idx + 1]).hex()
            patched = struct.pack('<II', 0x528a0560 | r, 0x72a01fc0 | r).hex()
            ctor_hits.append((start, (idx * 4 - start, orig, patched,
                                      'initialize both scheduler periods to 16,666,667 ns'), sched_off))
            break
    if len(ctor_hits) != 1:
        raise MatchError(f'expected 1 Sword/Shield scheduler constructor, found {len(ctor_hits)}')
    ctor_fn, ctor_cut, sched_off = ctor_hits[0]

    # 2. Both app period setters: 0x18-byte thunks in adjacent vtable slots
    # reading [x0, #sched_off] and tail-calling vtable[1] (the period setter).
    slots_by_target = {}
    for slot, target in pointers.items():
        if 0 < target < module.text_end:
            slots_by_target.setdefault(target, []).append(slot)
    ldr_sched = 0xf9400000 | ((sched_off // 8) << 10)
    pres_hits, upd_hits = [], []
    for start, end in module.functions.items():
        if end - start != 0x18 or start not in slots_by_target:
            continue
        fws = words[start // 4:end // 4]
        if fws[0] != ldr_sched or fws[1] != 0xf9400008 or fws[2] != 0xf9400503 or fws[5] != 0xd61f0060:
            continue
        pair = (fws[3], fws[4])
        if set(pair) == {0x320003e2, 0x2a1f03e1}:  # mov w2, #1; mov w1, wzr (slot 0: presentation)
            delta = 0xc if pair[0] == 0x320003e2 else 0x10
            pres_hits.append((start, (delta, 'e2030032', '02008052', 'select the 60 Hz period for presentation')))
        elif set(pair) == {0x320003e1, 0x320003e2}:  # mov w1, #1; mov w2, #1 (slot 1: updates)
            delta = 0xc if pair[0] == 0x320003e2 else 0x10
            upd_hits.append((start, (delta, 'e2030032', '02008052', 'select the 60 Hz period for updates')))
    if len(pres_hits) != 1 or len(upd_hits) != 1:
        raise MatchError(f'expected 1 presentation and 1 update period setter, found {len(pres_hits)} and {len(upd_hits)}')
    pres_fn, pres_cut = pres_hits[0]
    upd_fn, upd_cut = upd_hits[0]
    if not any(abs(a - b) == 8 for a in slots_by_target[pres_fn] for b in slots_by_target[upd_fn]):
        raise MatchError('presentation and update period setters are not adjacent vtable entries')

    # 3. .bseq sequence clock: checks 5 pause slots against FNV-1a offset basis
    # 0xcbf29ce484222645, resets a negative tick counter to 0, otherwise adds 2.
    # Counter offset moved from +0x7a0 (1.0.0) to +0x7a4 (1.3.2).
    clock_hits = []
    for start, end in module.functions.items():
        if not (0x58 <= end - start <= 0x80):
            continue
        fws = words[start // 4:end // 4]
        hreg = None
        for i in range(len(fws) - 3):
            if (fws[i] & 0xffffffe0) == 0xd284c8a0:  # movz xH, #0x2645
                h = fws[i] & 31
                if (h < 31 and fws[i + 1] == (0xf2b08440 | h)
                        and fws[i + 2] == (0xf2d39c80 | h)
                        and fws[i + 3] == (0xf2f97e40 | h)):
                    hreg = h
                    break
        if hreg is None:
            continue
        # Verify 5 consecutive 8-byte pause slot checks comparing against xH.
        pause_offs = []
        for i in range(len(fws) - 2):
            wi = fws[i]
            if (wi & 0xffc003e0) == 0xf9400000:  # ldr xR, [x0, #p]
                pr = wi & 31
                if pr < 31 and pr != hreg:
                    # cmp xR, xH follows immediately (or after the 4-word FNV load on slot 0)
                    for k in (i + 1, i + 5):
                        if (k + 1 < len(fws)
                                and fws[k] == (0xeb00001f | (hreg << 16) | (pr << 5))
                                and (fws[k + 1] & 0xff00001f) == 0x54000001):  # b.ne
                            pause_offs.append(((wi >> 10) & 0xfff) * 8)
                            break
        if len(pause_offs) != 5 or pause_offs != [pause_offs[0] + 8 * k for k in range(5)]:
            continue
        # Tail: ldr wC, [x0, #cnt]; tbnz wC, #31, reset; add wC, wC, #2; str wC, [x0, #cnt]; ret
        for i in range(len(fws) - 6):
            wl = fws[i]
            if (wl & 0xffc003e0) != 0xb9400000:
                continue
            c = wl & 31
            cnt_imm = (wl >> 10) & 0xfff
            cnt_off = cnt_imm * 4
            if c == 31 or cnt_off >= pause_offs[0]:
                continue
            wt = fws[i + 1]
            if (wt & 0xfff8001f) != (0x37f80000 | c):  # tbnz wC, #31, reset
                continue
            reset_idx = i + 1 + _signed((wt >> 5) & 0x3fff, 14)
            add_orig = 0x11000800 | (c << 5) | c
            add_new = 0x11000400 | (c << 5) | c
            if (fws[i + 2] == add_orig
                    and fws[i + 3] == (0xb9000000 | (cnt_imm << 10) | c)
                    and fws[i + 4] == 0xd65f03c0
                    and 0 <= reset_idx < len(fws) - 1
                    and fws[reset_idx] == (0xb900001f | (cnt_imm << 10))
                    and fws[reset_idx + 1] == 0xd65f03c0):
                clock_hits.append((start, ((i + 2) * 4, struct.pack('<I', add_orig).hex(),
                                           struct.pack('<I', add_new).hex(),
                                           'advance .bseq cutscenes by one 60 Hz tick per update at 60 fps')))
                break
    if len(clock_hits) != 1:
        raise MatchError(f'expected 1 Sword/Shield .bseq sequence clock, found {len(clock_hits)}')
    clock_fn, clock_cut = clock_hits[0]

    # 4. Material animation evaluator: computes frintz s9, s8 once, then selects
    # fractional vs whole frame via fcsel s0, s8, s9, eq for float and vector tracks.
    # At 60 fps, forcing whole-frame evaluation on float tracks keeps 30 Hz atlas
    # flipbooks (TranslateV0/TranslateU0) from sampling between texture rows.
    eval_hits = []
    for start, end in module.functions.items():
        if not (0x140 <= end - start <= 0x280):
            continue
        fws = words[start // 4:end // 4]
        if 0x1e25c109 not in fws:  # frintz s9, s8
            continue
        if not any((w & 0xff007fff) == 0x6d0023e9 for w in fws[:8]):  # stp d9, d8, [sp, ...] (s9 callee-saved)
            continue
        frint_idx = list(fws).index(0x1e25c109)
        fcsels = [
            i for i in range(frint_idx + 1, len(fws))
            if fws[i] == 0x1e290d00  # fcsel s0, s8, s9, eq
            and 0x39414288 in fws[max(frint_idx, i - 4):i]  # ldrb w8, [x20, #0x50]
            and 0x7100011f in fws[max(frint_idx, i - 4):i]  # cmp w8, #0
        ]
        if len(fcsels) != 2:
            continue
        flt_idx, vec_idx = fcsels
        flt_tail = fws[flt_idx + 1:min(flt_idx + 25, len(fws))]
        vec_tail = fws[vec_idx + 1:min(vec_idx + 25, len(fws))]
        if (0xd63f0100 in flt_tail and 0xbd005680 in flt_tail        # blr x8; str s0, [x20, #0x54]
                and 0xd63f0100 in vec_tail and 0x3d801a80 in vec_tail):  # blr x8; str q0, [x20, #0x60]
            eval_hits.append((start, (flt_idx * 4, '000d291e', '2041201e',
                                      'sample material float tracks on whole 30 Hz frames at 60 fps')))
    if len(eval_hits) != 1:
        raise MatchError(f'expected 1 Sword/Shield material evaluator, found {len(eval_hits)}')
    eval_fn, eval_cut = eval_hits[0]

    return [
        (ctor_fn, [ctor_cut]),
        (pres_fn, [pres_cut]),
        (upd_fn, [upd_cut]),
        (clock_fn, [clock_cut]),
        (eval_fn, [eval_cut]),
    ]


# Both profiles opt in. At DM_FPS_TARGET=60 (the profile default), select the
# native 60 Hz scheduler periods, step the .bseq cutscene clock by 1 tick per
# update instead of 2, and evaluate material float tracks on whole 30 Hz frames
# so texture-atlas flipbooks do not sample between rows. At 30 or 0, every site
# runs its original 30 Hz instruction unchanged.
sword_shield_scheduler = {
    'name': 'Pokémon Sword and Shield 60 Hz scheduler and cutscenes',
    'fps_60': True,
    'locate': _locate_sword_shield_scheduler,
}

sword_shield_scheduler_binding = [{
    'what': sword_shield_scheduler['name'], 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
    'checked': 'Sword and Shield 1.0.0 and 1.3.2 all match the scheduler constructor, period table, both app setters, .bseq sequence clock (+0x7a0 in 1.0.0 / +0x7a4 in 1.3.2) and material float evaluator structurally; Let’s Go, Pikachu! 1.0.2 uses different app selectors and presentation code',
    'why': 'Sword and Shield select both scheduler periods in app code, hardcode +2 ticks per update in the .bseq clock, and author 30 Hz material atlas tracks without whole-frame flags. All five runtime-selectable sites apply together across both titles and updates.',
}]


_swsh_half_tick = struct.pack(
    '<5I',
    0x6b08013f,  # cmp w9, w8          (elapsed < duration?)
    0x7a40b820,  # ccmp w1, #0, #0, lt (if elapsed < duration, test step == 0; else Z=0)
    0x0b090129,  # add w9, w9, w9      (2 * elapsed)
    0x1a891529,  # cinc w9, w9, eq     (+1 iff elapsed < duration && step == 0)
    0x1e02fd20,  # scvtf s0, w9, #1    (convert with 1 fractional bit; t stays <= 1.0)
).hex()

_swsh_autowait_60 = struct.pack(
    '<6I',
    0x12001c49,  # and w9, w2, #0xff
    0x0b090129,  # add w9, w9, w9
    0x7103f93f,  # cmp w9, #0xfe       (cap at 254 so u8 counter > limit cannot wrap)
    0x52801fca,  # mov w10, #0xfe
    0x1a898149,  # csel w9, w10, w9, hi
    0x39028809,  # strb w9, [x0, #0xa2]
).hex()

_swsh_text_speed_tables = {
    (2, 1, 0, 0),    # 60 fps wait frames (Slow, Normal, Fast, Instant)
    (1, 0, 0, 0),    # 30 fps wait frames
    (2, 2, 2, 255),  # 60 fps CJK chars/update
    (1, 1, 1, 255),  # 60 fps Latin chars/update
    (2, 2, 4, 255),  # 30 fps CJK chars/update
    (1, 1, 3, 255),  # 30 fps Latin chars/update
}


def _swsh_branch_target(words, off):
    w = words[off // 4]
    if (w & 0x7c000000) == 0x14000000:
        return off + _signed(w & 0x3ffffff, 26) * 4
    return None


def _find_sword_shield_tasks(module):
    """Locate Sword/Shield's Task constructor, KillTask, all 22 curve evaluators, and all 5 w1-ignoring counted battle tasks."""
    words = module.text
    pointers = got_values(module.image)
    starts = sorted(module.functions)

    def fn_of(addr):
        i = bisect.bisect_right(starts, addr) - 1
        if i >= 0 and starts[i] <= addr < module.functions[starts[i]]:
            return starts[i]
        return None

    # Task::Task (0x48 bytes): zeros [x19, #0x78], [x19, #0x6d..+0x74] via stur, and [x19, #0x60..+0x6f].
    tctor_hits = []
    for start, end in module.functions.items():
        if end - start != 0x48:
            continue
        fws = words[start // 4:end // 4]
        for i in range(len(fws) - 1):
            if fws[i] == 0xf806d27f and fws[i + 1] == 0xa9067e7f and 0xf9003e7f in fws:
                tctor_hits.append((start, i * 4))
                break
    if len(tctor_hits) != 1:
        raise MatchError(f'expected 1 Sword/Shield Task constructor, found {len(tctor_hits)}')
    tctor, tctor_stur_off = tctor_hits[0]

    # Collect every Task subclass's virtual Update(this, step) at vtable slot +0x38 (symbol + 0x48).
    upd_fns = set()
    for off in range(0, module.text_end, 4):
        if _swsh_branch_target(words, off) != tctor:
            continue
        fn = fn_of(off)
        if fn is None:
            continue
        fe = module.functions[fn]
        for p in range(fn, fe - 8, 4):
            pg = adrp(words[p // 4], p)
            ld = ldr64(words[(p + 4) // 4])
            if pg and ld and pg[0] == ld[1]:
                vt = pointers.get(pg[1] + ld[2], 0)
                if vt >= module.text_end:
                    u = pointers.get(vt + 0x48, 0)
                    if 0 < u < module.text_end and u in module.functions:
                        upd_fns.add(u)

    kill_cands = {
        s for s, e in module.functions.items()
        if e - s == 0xc
        and words[s // 4] in (0x52800028, 0x320003e8)  # mov w8, #1
        and words[s // 4 + 1] == 0x3901d008            # strb w8, [x0, #0x74]
        and words[s // 4 + 2] == 0xd65f03c0            # ret
    }

    # Curve tasks: clamp elapsed += step (w1) against duration (w8), store, then scvtf s0, w9; scvtf s1, w8.
    curves = []
    kill_counts = {}
    for u in sorted(upd_fns):
        ue = module.functions[u]
        fws = words[u // 4:ue // 4]
        for j in range(min(24, len(fws) - 6)):
            if (fws[j] == 0x6b09011f                         # cmp w8, w9
                    and fws[j + 1] == 0xaa0003f3             # mov x19, x0
                    and fws[j + 2] == 0x1a89b109             # csel w9, w8, w9, lt
                    and (fws[j + 3] & 0xffc003ff) == 0xb9000009  # str w9, [x0, #elapsed]
                    and (fws[j + 4] & 0xff00001f) == 0x34000008  # cbz w8, ...
                    and fws[j + 5] == 0x1e220120             # scvtf s0, w9
                    and fws[j + 6] == 0x1e220101             # scvtf s1, w8
                    and j > 0
                    and (fws[j - 1] in (0x0b010109, 0x0b010129)
                         or (j > 1 and fws[j - 2] in (0x0b010109, 0x0b010129)))):
                curves.append((u, (j + 5) * 4))
                for k in range(len(fws)):
                    t = _swsh_branch_target(words, u + k * 4)
                    if t in kill_cands:
                        kill_counts[t] = kill_counts.get(t, 0) + 1
                break
    if len(curves) < 20 or len(kill_counts) != 1:
        raise MatchError(f'expected Sword/Shield curve tasks and unique KillTask, found {len(curves)} curves and {len(kill_counts)} KillTask')
    kill_fn, = kill_counts
    curve_set = {u for u, _ in curves}

    def reads_w1_early(fws):
        for w in fws[:25]:
            if ((w & 0xfffffc00) in (0x0b010000, 0x4b010000)      # add/sub wD, wN, w1
                    or (w & 0xffe0ffe0) == 0x2a0103e0              # mov wD, w1
                    or (w & 0x7e00001f) == 0x34000001              # cbz/cbnz w1
                    or (w & 0xffc0001f) == 0xb9000001):            # str w1, [...]
                return True
        return False

    # w1-ignoring frame-counted tasks: call KillTask, ignore w1, and increment internal frame counters (+1).
    counted = []
    for u in sorted(upd_fns - curve_set):
        ue = module.functions[u]
        fws = words[u // 4:ue // 4]
        if not any(_swsh_branch_target(words, u + k * 4) == kill_fn for k in range(len(fws))):
            continue
        if reads_w1_early(fws):
            continue
        if not any((w & 0xfffffc00) == 0x11000400 for w in fws):  # add wD, wN, #1
            continue
        w0 = int(fws[0])
        if _relative(w0) or _pc_relative(w0):
            raise MatchError(f'w1-ignoring battle task {u:#x} starts with non-position-independent word {w0:#x}')
        counted.append((u, w0))
    if len(counted) != 5:
        raise MatchError(f'expected 5 w1-ignoring frame-counted Sword/Shield battle tasks, found {len(counted)}')
    return tctor, tctor_stur_off, curves, counted


def _locate_sword_shield_ui_and_curves(module):
    """Locate Sword/Shield's native 60 fps text speed selector, auto-wait setter, menu repeat timer and 22 Task curve evaluators."""
    image = module.image
    words = module.text

    # 1. Native 60 fps text speed selector (SetTextSpeed): tail-calls the 5-word SetSpeed leaf
    #    and selects between Game Freak's own 30 fps and 60 fps wait/char tables via w2.
    set_speed_hits = [
        s for s, e in module.functions.items()
        if e - s == 0x14 and list(words[s // 4:e // 4]) == [0x39027401, 0x39029401, 0x39029002, 0x39029802, 0xd65f03c0]
    ]
    if len(set_speed_hits) != 1:
        raise MatchError(f'expected 1 MsgPrint SetSpeed leaf, found {len(set_speed_hits)}')
    set_speed = set_speed_hits[0]

    sts_hits = []
    for s, e in module.functions.items():
        if e - s < 0x80 or _swsh_branch_target(words, e - 4) != set_speed:
            continue
        fws = words[s // 4:e // 4]
        # Verify `and w8, w2, #1; mov w20, w2` and `strh w8, [x0, #0x19c]` and all 6 rodata tables.
        pair_off = None
        for i in range(len(fws) - 1):
            if fws[i] == 0x12000048 and fws[i + 1] == 0x2a0203f4:
                pair_off = i * 4
                break
        if pair_off is None or 0x79033808 not in fws:  # strh w8, [x0, #0x19c]
            continue
        tables = set()
        for off in range(s, e - 4, 4):
            tgt = adrp_add_target(image, off)
            if tgt is not None and module.text_end <= tgt <= len(image) - 16:
                tables.add(struct.unpack_from('<4I', image, tgt))
        if not _swsh_text_speed_tables <= tables:
            continue
        sts_hits.append((s, (pair_off, '48000012f403022a', '2800805234008052',
                             'select the built-in 60 fps message speed tables and wait-timer rate')))
    if len(sts_hits) != 1:
        raise MatchError(f'expected 1 Sword/Shield SetTextSpeed, found {len(sts_hits)}')
    sts_fn, sts_cut = sts_hits[0]

    # 2. MsgPrint auto-advance wait setter (SetAutoWait): double the u8 wait limit at 60 fps, capped at 254.
    autowait_hits = [
        s for s, e in module.functions.items()
        if e - s == 0x18 and list(words[s // 4:e // 4]) == [0x71000c3f, 0x5400008c, 0xb9009001, 0x39028802, 0x39028c1f, 0xd65f03c0]
    ]
    if len(autowait_hits) != 1:
        raise MatchError(f'expected 1 MsgPrint SetAutoWait, found {len(autowait_hits)}')
    autowait_fn = autowait_hits[0]
    autowait_cut = (0xc, '02880239', _swsh_autowait_60, 'double auto-advance message wait frames at 60 fps (capped at 254)')

    # 3. Held-input repeat timer constructor (10-frame delay, 3-frame interval -> 20 / 6 at 60 fps).
    mr_hits = []
    for s, e in module.functions.items():
        if e - s != 0x24:
            continue
        fws = words[s // 4:e // 4]
        if (fws[2] == 0xd2800149 and fws[3] == 0xf2c00069 and fws[5] == 0xa9002408
                and fws[6] == 0x52800148 and fws[7] == 0xb9001008 and fws[8] == 0xd65f03c0):
            mr_hits.append((s, [
                (0x8, '490180d26900c0f2', '890280d2c900c0f2', 'repeat held input after 20 updates, then every 6 at 60 fps'),
                (0x18, '48018052', '88028052', 'initialize the live input repeat countdown to 20 at 60 fps'),
            ]))
    if len(mr_hits) != 1:
        raise MatchError(f'expected 1 Sword/Shield input repeat constructor, found {len(mr_hits)}')
    mr_fn, mr_cuts = mr_hits[0]

    # 4. All 22 Task curve evaluators: sample half a tick ahead on zero-step 60 Hz updates (clamped to <= 1.0).
    _, _, curves, _ = _find_sword_shield_tasks(module)

    return [
        (sts_fn, [sts_cut]),
        (autowait_fn, [autowait_cut]),
        (mr_fn, mr_cuts),
        *[(fn, [(delta, '2001221e', _swsh_half_tick, 'sample task motion curve at clamped half ticks on zero steps')])
          for fn, delta in curves],
    ]


sword_shield_ui_and_curves = {
    'name': 'Pokémon Sword and Shield 60 Hz text speed, input repeat and task curves',
    'fps_60': True,
    'locate': _locate_sword_shield_ui_and_curves,
}


def _locate_sword_shield_battle_timing(module):
    """Locate Sword/Shield's battle .bseq reader, battle update task-list dispatches, Task constructor and 5 w1-ignoring battle tasks."""
    words = module.text
    starts = sorted(module.functions)

    def fn_of(addr):
        i = bisect.bisect_right(starts, addr) - 1
        if i >= 0 and starts[i] <= addr < module.functions[starts[i]]:
            return starts[i]
        return None

    # 1. Battle .bseq reader: advances its sequence twice per 30 Hz update (`bl tick; ...; b tick`).
    reader_hits = []
    for s, e in module.functions.items():
        if not (0xb0 <= e - s <= 0x120):
            continue
        fws = words[s // 4:e // 4]
        for i in range(len(fws) - 5):
            if (fws[i] & 0xfc000000) != 0x94000000 or (fws[i + 4] & 0xfc000000) != 0x14000000:
                continue
            t1 = _swsh_branch_target(words, s + i * 4)
            t2 = _swsh_branch_target(words, s + (i + 4) * 4)
            if (t1 is not None and t1 == t2 and t1 in module.functions
                    and list(words[t1 // 4:t1 // 4 + 3]) == [0x39462008, 0x34000048, 0xd65f03c0]
                    and fws[i + 1] == 0xf9400e60 and fws[i + 2] == 0xa9417bfd and fws[i + 3] == 0xf84207f3):
                reader_hits.append((s, i * 4, t1))
    if len(reader_hits) != 1:
        raise MatchError(f'expected 1 Sword/Shield battle .bseq reader, found {len(reader_hits)}')
    reader, reader_bl_off, tick = reader_hits[0]

    # 2. Battle update: sole caller of reader, dispatching all three battle task lists with `mov w1, #1`.
    upd_hits = []
    for off in range(0, module.text_end, 4):
        if (words[off // 4] & 0xfc000000) == 0x94000000 and _swsh_branch_target(words, off) == reader:
            ufn = fn_of(off)
            if ufn is not None:
                upd_hits.append(ufn)
    if len(upd_hits) != 1:
        raise MatchError(f'expected 1 Sword/Shield battle update calling reader, found {len(upd_hits)}')
    update = upd_hits[0]
    ue = module.functions[update]
    ufws = words[update // 4:ue // 4]
    toggle_off = None
    for i in range(min(10, len(ufws) - 1)):
        if ufws[i] == 0xaa0003f3 and (ufws[i + 1] & 0xfc000000) == 0x94000000:  # mov x19, x0; bl ...
            toggle_off = i * 4
            break
    if toggle_off is None:
        raise MatchError('battle update prologue mov x19, x0 not found')
    utl_sites = []
    utl_targets = set()
    for i in range(len(ufws) - 2):
        if ufws[i] == 0x320003e1 and ufws[i + 1] == 0xaa1403e0 and (ufws[i + 2] & 0xfc000000) == 0x94000000:
            t = _swsh_branch_target(words, update + (i + 2) * 4)
            if t is not None:
                utl_sites.append(i * 4)
                utl_targets.add(t)
    if len(utl_sites) != 3 or len(utl_targets) != 1:
        raise MatchError(f'expected 3 battle UpdateTaskList dispatches to one target, found {len(utl_sites)} / {len(utl_targets)}')

    # 3. Task::Task and the 5 w1-ignoring frame-counted battle tasks.
    tctor, tctor_stur_off, _, counted = _find_sword_shield_tasks(module)

    found = {
        'toggle_off': toggle_off,
        'list_offs': tuple(utl_sites),
        'reader_bl_off': reader_bl_off,
        'task_ctor_off': tctor_stur_off,
        'counted_words': tuple(w0 for _, w0 in counted),
    }
    others = {'reader': reader, 'tick': tick, 'task_ctor': tctor}
    for i, (fn, _) in enumerate(counted):
        others[f'counted_{i}'] = fn
    return update, found, others


def _sword_shield_battle_timing_stub(ctx):
    fps_mode = getattr(ctx, 'fps_mode', 0)
    if not fps_mode:
        return
    f = ctx.found
    scratch = ctx.scratch
    fps_lo = fps_mode & 0xfff
    scr_lo = scratch & 0xfff

    # 1. Zero Task padding bytes +0x75..+0x77 in Task::Task (`stur xzr, [x19, #0x6d]` -> `str xzr, [x19, #0x70]`).
    tctor_site = ctx.others['task_ctor'] + f['task_ctor_off']
    ctx.site(tctor_site, '7fd206f8')
    ctx.put(tctor_site, [0xf9003a7f], 'zero Task padding (+0x75..+0x77) for first-tick tracking')

    # 2. Battle .bseq reader: skip the first `bl tick` at 60 fps so the tail `b tick` advances 1 tick per frame.
    reader_site = ctx.others['reader'] + f['reader_bl_off']
    tick = ctx.others['tick']
    ctx.site(reader_site, nso_asm.BL(reader_site, tick).to_bytes(4, 'little').hex())
    r_entry = ctx.here()
    ctx.emit(nso_asm.ADRP(16, ctx.here(), fps_mode))
    ctx.emit(0x39400210 | (fps_lo << 10))                   # ldrb w16, [x16, #fps_lo]
    ctx.emit(nso_asm.CBNZW(16, ctx.here(), ctx.here() + 8)) # 60 fps -> ret
    ctx.emit(nso_asm.B(ctx.here(), tick))                   # 30 fps -> tail-call tick
    ctx.emit(0xd65f03c0)                                    # ret
    ctx.put(reader_site, [nso_asm.BL(reader_site, r_entry)], 'advance battle .bseq sequence once per frame at 60 fps')

    # 3. Battle update: toggle 1-byte step parity in scratch at 60 fps (always 1 at 30 fps).
    tog_site = ctx.base + f['toggle_off']
    ctx.site(tog_site, 'f30300aa')
    tog_entry = ctx.here()
    ctx.emit(0xaa0003f3)                                    # mov x19, x0 (original)
    ctx.emit(nso_asm.ADRP(16, ctx.here(), fps_mode))
    ctx.emit(0x39400210 | (fps_lo << 10))                   # ldrb w16, [x16, #fps_lo]
    cbz_pc = ctx.here()
    ctx.emit(nso_asm.CBNZW(16, cbz_pc, cbz_pc + 24) ^ 0x01000000)  # cbz w16, mode_30
    ctx.emit(nso_asm.ADRP(17, ctx.here(), scratch))
    ctx.emit(0x39400230 | (scr_lo << 10))                   # ldrb w16, [x17, #scr_lo]
    ctx.emit(0x52000210)                                    # eor w16, w16, #1
    ctx.emit(0x39000230 | (scr_lo << 10))                   # strb w16, [x17, #scr_lo]
    ctx.emit(nso_asm.B(ctx.here(), tog_site + 4))
    # mode_30:
    ctx.emit(nso_asm.ADRP(17, ctx.here(), scratch))
    ctx.emit(0x52800030)                                    # mov w16, #1
    ctx.emit(0x39000230 | (scr_lo << 10))                   # strb w16, [x17, #scr_lo]
    ctx.emit(nso_asm.B(ctx.here(), tog_site + 4))
    ctx.put(tog_site, [nso_asm.B(tog_site, tog_entry)], 'toggle alternating 0/1 battle task step at 60 fps')

    # 4. Feed the frame's step parity (0/1 at 60 fps, always 1 at 30 fps) to all three battle task lists.
    for loff in f['list_offs']:
        lsite = ctx.base + loff
        ctx.site(lsite, 'e1030032')                         # mov w1, #1
        l_entry = ctx.here()
        ctx.emit(nso_asm.ADRP(16, ctx.here(), scratch))
        ctx.emit(0x39400201 | (scr_lo << 10))               # ldrb w1, [x16, #scr_lo]
        ctx.emit(nso_asm.B(ctx.here(), lsite + 4))
        ctx.put(lsite, [nso_asm.B(lsite, l_entry)], 'pass alternating 0/1 step to battle task list at 60 fps')

    # 5. Guard all 5 w1-ignoring frame-counted battle tasks: always run their first tick immediately on spawn
    #    (avoiding a 1-frame uninitialized pop), then run only on non-zero steps (30 Hz at 60 fps, every frame at 30 fps).
    for i, w0 in enumerate(f['counted_words']):
        fn = ctx.others[f'counted_{i}']
        ctx.site(fn, w0.to_bytes(4, 'little').hex())
        g_entry = ctx.here()
        run_pc = g_entry + 12
        skip_pc = g_entry + 28
        ctx.emit(nso_asm.CBNZW(1, ctx.here(), run_pc))      # cbnz w1, run
        ctx.emit(0x3941d410)                                # ldrb w16, [x0, #0x75]
        ctx.emit(nso_asm.CBNZW(16, ctx.here(), skip_pc))    # cbnz w16, skip
        # run:
        ctx.emit(0x52800030)                                # mov w16, #1
        ctx.emit(0x3901d410)                                # strb w16, [x0, #0x75]
        ctx.emit(w0)                                        # original first instruction
        ctx.emit(nso_asm.B(ctx.here(), fn + 4))
        # skip:
        ctx.emit(0xd65f03c0)                                # ret
        ctx.put(fn, [nso_asm.B(fn, g_entry)], 'pace w1-ignoring battle task to 30 Hz after its initial tick')


sword_shield_battle_timing = {
    'name': 'Pokémon Sword and Shield 60 Hz battle sequence and task pacing',
    'anchor': 'the battle .bseq reader, battle update task lists and Task hierarchy',
    'locate': _locate_sword_shield_battle_timing,
    'stub': _sword_shield_battle_timing_stub,
    'others': ('reader', 'tick', 'task_ctor', 'counted_0', 'counted_1', 'counted_2', 'counted_3', 'counted_4'),
    'scratch': 8,
    'reviewed': [{
        'toggle_off': 0x14,
        'list_offs': (0x7c, 0xd4, 0x1d4),
        'reader_bl_off': 0xb8,
        'task_ctor_off': 0x20,
        'counted_words': (0xd100c3ff, 0xd10183ff, 0xb9408008, 0x6db82beb, 0x6db82beb),
    }],
}

sword_shield_timing_binding = [
    *sword_shield_scheduler_binding,
    {
        'what': sword_shield_ui_and_curves['name'], 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
        'checked': 'Sword and Shield 1.0.0 and 1.3.2 all match SetTextSpeed (verifying all 6 native 30/60 fps tables), SetAutoWait, input repeat and all 22 Task curve evaluators structurally with zero false positives across unrelated titles',
        'why': 'Sword and Shield hardcode the 30 fps flag in SetTextSpeed callers (despite shipping native 60 fps text tables and wait-timer mode), count auto-wait and input repeat in 30 Hz updates, and convert integer Task ticks to float curves.',
    },
    {
        'what': sword_shield_battle_timing['name'], 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
        'checked': 'Sword and Shield 1.0.0 and 1.3.2 all match the battle .bseq reader, battle update (all 3 UpdateTaskList sites), Task constructor and all 5 w1-ignoring frame-counted battle tasks structurally',
        'why': 'The battle .bseq reader calls tick twice per update, all three battle task lists pass a hardcoded step of 1, and 5 battle tasks ignore w1 and count calls directly; gating via TIMING_PAGE keeps 30 fps unchanged.',
    },
]


def _swsh_path_counter(module, pointers, primary, secondary, subobject, retain_slot, release_slot):
    """Follow both virtual calls on the constructed path, including Release's final dispatch."""
    def body(address, size):
        if not address or module.functions.get(address) != address + size:
            raise MatchError('unexpected path reference method')
        return list(module.text[address // 4:(address + size) // 4])

    retain = pointers.get(secondary + retain_slot)
    release = pointers.get(secondary + release_slot)
    inc, dec = body(retain, 24), body(release, 48)
    counter = _dec_add_x_imm(inc[0])
    if not counter or counter[1] != 0:
        raise MatchError('path retain does not address a field of this')
    bias = counter[2]
    saved = dec[0] & 31
    if (bias < 8 or bias % 4 or subobject + bias >= 4096 or saved in (0, 31)
            or dec[:3] != [nso_asm.MOVX(saved, 0), nso_asm.SUBI(0, 0, subobject), nso_asm.ADDI(saved, saved, bias)]):
        raise MatchError('path retain and release disagree on the object or count')
    for address, loop, operation in ((counter[0], inc[1:5], 0x11000400), (saved, dec[3:7], 0x71000400)):
        value, status = loop[0] & 31, (loop[2] >> 16) & 31
        registers = {address, value, status}
        if (len(registers) != 3 or min(registers) == 0 or max(registers) >= 18
                or loop != [0x885ffc00 | address << 5 | value, operation | value << 5 | value,
                            0x8800fc00 | status << 16 | address << 5 | value, nso_asm.CBNZW(status, 12, 0)]):
            raise MatchError('expected an exclusive path reference increment or decrement')
    table, target = dec[8] & 31, ldr64(dec[9])
    if (inc[-1] != 0xd65f03c0 or dec[-1] != 0xd65f03c0 or dec[7] != 0x54000081  # b.ne ret
            or table in (0, 31) or dec[8] != nso_asm.LDRX(table, 0) or not target or target[1] != table
            or target[0] in (0, 31) or dec[10] != nso_asm.BR(target[0])):
        raise MatchError('missing path final release dispatch')
    return subobject + bias, pointers.get(primary + target[2])


def _swsh_path_tables(module, pointers, ctor, subobject):
    """Pair the two vptrs written from one relocated table with the zeroed count."""
    words, writes = _fn_written_regs(module, ctor, module.functions[ctor])

    def definition(register, before):
        return next((pos for pos in range(before - 1, -1, -1) if register in writes[pos]), None)

    def vptr(register, before):
        pos = definition(register, before)
        add = _dec_add_x_imm(words[pos]) if pos is not None else None
        if add:
            source = definition(add[1], pos)
            if source:
                page, load = adrp(words[source - 1], ctor + 4 * (source - 1)), ldr64(words[source])
                if page and load and load[:2] == (add[1], page[0]):
                    return pointers.get(page[1] + load[2]), add[2]
        return None, None

    tables = []
    for index, store in enumerate(words):
        owner = (store >> 5) & 31
        if store != nso_asm.STRX(store & 31, owner, subobject // 8):
            continue
        saved = definition(owner, index)
        if saved is None or words[saved] != nso_asm.MOVX(owner, 0):
            continue
        base, secondary = vptr(store & 31, index)
        if not base:
            continue
        for pos in range(saved + 1, index):
            zero, pair = words[pos], words[pos + 1]
            if (zero & 0xffc003ff != 0xb900001f | owner << 5
                    or pair != nso_asm.STP(pair & 31, (pair >> 10) & 31, owner, 0)):
                continue
            other, primary = vptr(pair & 31, pos + 1)
            if base == other and primary is not None:
                tables.append((base + primary, base + secondary, ((zero >> 10) & 0xfff) * 4))
    if len(tables) != 1:
        raise MatchError('expected a unique path constructor with two related vtables')
    primary, secondary, count = tables[0]
    if not (module.text_end <= primary < secondary - 16 < len(module.image) - 8) or struct.unpack_from('<q', module.image, secondary - 16)[0] != -subobject:
        raise MatchError('path secondary vtable has a different offset to top')
    return primary, secondary, count


def _swsh_path_lock(function, before, unlock):
    """Require the same manager lock around table lookup and erasure."""
    words, writes = _fn_written_regs(function.module, function.start, function.end)
    end = (unlock - function.start) // 4
    if not 0 < end <= len(words) - 3:
        raise MatchError('path unlock outside function')
    load, store, retry = words[end:end + 3]
    lock, status = (load >> 5) & 31, (store >> 16) & 31
    if (not 19 <= lock <= 28 or load != 0xc85f7c1f | lock << 5 or store != 0xc800fc1f | status << 16 | lock << 5
            or retry != nso_asm.CBNZW(status, 8, 0)):
        raise MatchError('missing path unlock loop')
    owners = _entry_x0_regs(words, writes)
    for index in range(before - 4):
        add = _dec_add_x_imm(words[index])
        if not add or add[0] != lock or add[1] not in owners[index]:
            continue
        test, busy, take, retry = words[index + 1:index + 5]
        if (test & ~31 == 0xc85ffc00 | lock << 5 and busy & 0xff00001f == 0xb5000000 | (test & 31)
                and take & 0xffe0ffe0 == 0xc8007c00 | lock << 5 and retry == nso_asm.CBNZW((take >> 16) & 31, 12, 0)
                and not any(lock in changed for changed in writes[index + 1:end])):
            return add[2], add[1], writes
    raise MatchError('missing path table lock')


def _swsh_path_lookup_flow(lookup, hit, miss, tail, output):
    """The miss must replace the same table entry and preserve the caller's result pointer."""
    words = lookup.words
    lock, manager, writes = _swsh_path_lock(lookup, hit - 4, lookup.start + tail * 4)

    def definition(register, before):
        for pos in range(before - 1, -1, -1):
            if register in writes[pos]:
                return pos
        raise MatchError('missing path argument')

    # Both find-or-insert calls pass the same manager member and stack key in x0/x1.
    first, second = hit - 4, tail - 2
    table = _dec_mov_x(words[definition(0, first)])
    key = _dec_add_x_imm(words[definition(1, first)])
    if (not table or not key or key[:2] != (1, 31) or not 19 <= table[1] <= 28
            or _dec_mov_x(words[definition(0, second)]) != table or _dec_add_x_imm(words[definition(1, second)]) != key):
        raise MatchError('path lookup and insertion do not use the same table and key')
    source = definition(table[1], first)
    member = _dec_add_x_imm(words[source])
    if not member or member[1] != manager or source != definition(table[1], second):
        raise MatchError('path table address changed before insertion')
    saved = definition(output, tail - 3)
    if words[saved] != nso_asm.MOVX(output, 8) or any(8 in changed for changed in writes[:saved]):
        raise MatchError('path lookup lost the indirect result pointer')

    # The expired path rejoins a null miss with a stale x0 and the stub's x8-x10.
    # Require fresh arguments before the first call, which kills the scratch registers.
    live = {0, 8, 9, 10}
    for pos, ins in enumerate(lookup._decoded()[miss:tail], miss):
        if words[pos] & 0xfc000000 == 0x94000000 and not live.intersection((0, 8)):
            return lock
        if _is_branch_or_ret(words[pos]):
            break
        reads, _ = ins.regs_access()
        if any(_reg_num(ins.reg_name(reg)) in live for reg in reads):
            break
        live -= writes[pos]
        if not live:
            return lock
    raise MatchError('path miss may consume registers changed by the hit stub')


def _swsh_path_erase(module, destroy, lock, find):
    if destroy not in module.functions:
        raise MatchError('missing path destructor')
    destructor, written = _fn_written_regs(module, destroy, module.functions[destroy])
    calls = [(pos, _bl_target(word, destroy + 4 * pos)) for pos, word in enumerate(destructor) if word & 0xfc000000 == 0x94000000]
    if len(calls) != 1 or calls[0][0] < 2 or calls[0][1] not in module.functions:
        raise MatchError('expected a single call to remove the path')
    call, erase = calls[0]
    if 1 not in _entry_x0_regs(destructor, written)[call]:
        raise MatchError('path destructor does not pass this to removal')

    # The two copies of the identity test must rejoin at the same unlink
    # and unlock blocks. Only the second copy has a branch back to the first.
    removal = Function(module, erase, [])
    words = removal.words
    checks = []
    for pos in range(1, len(words) - 3):
        load = ldr64(words[pos])
        if not load or words[pos - 1] != nso_asm.MOVX(load[1], 31):
            continue
        owner = (words[pos + 1] >> 16) & 31
        branch = _relative(words[pos + 2])
        if (words[pos + 1] == nso_asm.CMPR(load[0], owner) and nso_asm.MOVX(owner, 1) in words[:pos]
                and branch and words[pos + 2] & 0xff00001f == 0x54000001):
            checks.append((4 * pos, 4 * (pos + 2) + branch[1], load, owner))
    if len(checks) != 2 or checks[0][1:] != checks[1][1:]:
        raise MatchError('expected matching path identity tests')
    compare, unlock, load, owner = checks[0]
    second = checks[1][0]
    # The identity check must read the exact value field returned by the table's find-or-insert.
    result = [add for word in Function(module, find, []).words if (add := _dec_add_x_imm(word)) and add[0] == 0]
    if (len(result) != 1 or result[0][2] != load[2] or load[1] in (owner, 31)
            or words[second // 4 + 3] != nso_asm.B(second + 12, compare + 12)
            or _swsh_path_lock(removal, compare // 4, erase + unlock)[0] != lock
            or removal.branch_targets() & {erase + compare + 4, erase + compare + 8}
            or not compare + 16 < second
            or not second + 12 < unlock < compare + (1 << 20)):
        raise MatchError('inconsistent path removal control flow')
    return erase, (compare, second - 4, unlock, load[1], words[compare // 4], words[compare // 4 + 1])


def _locate_sword_shield_path_lifetime(module):
    """Recognize the intern table by its callers and the path type constructed on a miss."""
    text, pointers = module.text, got_values(module.image)
    fn_of, scan = locator_searches(module)
    matches = []
    for address in scan([nso_asm.LDRX(0, 0)]):
        index = address // 4
        # Return the slot value through the saved indirect-result register.
        if index + 7 >= len(text) or text[index + 1] & 0xfffffc1f != nso_asm.STRX(0, 0):
            continue
        output = (text[index + 1] >> 5) & 31
        bounds = fn_of(address)
        branch = _relative(text[index + 2])
        if not bounds or not 19 <= output <= 28 or not branch or text[index + 2] & 0xff00001f != 0xb4000000:  # cbz x0, miss
            continue
        start, end = bounds
        if address < start + 4 or address + 32 >= end:
            continue
        lookup = Function(module, start, [])
        words = lookup.words
        hit = (address - start) // 4 + 3
        find = _bl_target(words[hit - 4], address - 4)
        if (find not in module.functions or nso_asm.MOVX(output, 8) not in words[:hit - 4]
                or words[hit + 3] & 0xfc000000 != 0x14000000):
            continue
        # The path hash starts at 0xcbf29ce484222645, loaded into one register.
        if not any(words[pos:pos + 4] == [part | (word & 31) for part in (0xd284c8a0, 0xf2b08440, 0xf2d39c80, 0xf2f97e40)]
                   for pos, word in enumerate(words[:hit - 4]) if word & ~31 == 0xd284c8a0):
            continue
        miss = hit - 1 + branch[1] // 4
        unlock = _swsh_branch_target(text, address + 24)
        if unlock is None or not address + 28 <= start + miss * 4 < unlock < end:
            continue
        tail = (unlock - start) // 4
        path = words[tail - 1] & 31
        if (not 19 <= path <= 28 or path == output or words[tail - 1] != nso_asm.STRX(path, 0)
                or words[tail - 3] != nso_asm.STRX(path, output)
                or _bl_target(words[tail - 2], unlock - 8) != find):
            continue
        lock = _swsh_path_lookup_flow(lookup, hit, miss, tail, output)
        # The live hit and the newly constructed object use the same retain slot.
        # The original miss path releases the old result through that same vptr.
        calls = []
        for pos in range(hit, tail - 2):
            base = _dec_ldr_x_pre(words[pos])
            slot = ldr64(words[pos + 1])
            if (base and base[1] == 0 and slot and slot[1] == base[0] and words[pos + 2] == nso_asm.BLR(slot[0])):
                calls.append((pos, base[2], slot[2]))
        if len(calls) != 3:
            raise MatchError('incomplete path reference calls')
        (_, subobject, retain), (create, new_base, new_slot), (drop, old_base, release) = calls
        if (calls[0][0] != hit or not 0 < subobject < 256 or subobject % 8 or create <= miss
                or (new_base, new_slot) != (subobject, retain) or old_base != subobject or retain == release
                or words[create - 1] != nso_asm.MOVX(0, path) or words[drop - 2] != nso_asm.LDRX(0, output)
                or words[drop - 1] != 0xb40000a0  # cbz x0, skip the release and result clear
                or words[drop + 3] != nso_asm.STRX(31, output)
                or lookup.branch_targets() & {start + hit * 4 + 4, start + hit * 4 + 8}):
            raise MatchError('inconsistent path retain and release calls')
        ctors = [_bl_target(words[pos], start + pos * 4) for pos in range(miss + 2, create)
                 if words[pos - 2] == nso_asm.MOVX(0, path) and words[pos] & 0xfc000000 == 0x94000000]
        if len(ctors) != 1 or ctors[0] not in module.functions:
            raise MatchError('missing or ambiguous path constructor')
        primary, secondary, initialized = _swsh_path_tables(module, pointers, ctors[0], subobject)
        count, destroy = _swsh_path_counter(module, pointers, primary, secondary, subobject, retain, release)
        if count != initialized:
            raise MatchError('path reference count differs from its initializer')
        erase, removal = _swsh_path_erase(module, destroy, lock, find)
        found = {'hit': hit * 4, 'miss': miss * 4, 'load': words[hit], 'output': output, 'count': count, 'removal': removal}
        matches.append((start, found, {'erase': erase}))
    if len(matches) != 1:
        raise MatchError(f'expected one Sword/Shield intern table, got {len(matches)}')
    return matches[0]


def _sword_shield_path_lifetime_stub(ctx):
    # The last owner drops the count before taking the intern table lock.
    # A hit under that lock still points to allocated memory, but zero means
    # the destructor has committed to freeing it. Only retain a live entry.
    found = ctx.found
    hit = ctx.base + found['hit']
    compare, absent, unlock, node, load, check = found['removal']
    erase = ctx.others['erase']
    compare, absent, unlock = erase + compare, erase + absent, erase + unlock
    ctx.site(hit, struct.pack('<I', found['load']).hex())
    ctx.site(compare, struct.pack('<II', load, check).hex())
    ctx.site(absent, struct.pack('<I', nso_asm.MOVX(node, 31)).hex())

    entry = ctx.here()
    ctx.emit(nso_asm.ADDI(8, 0, found['count']))           # path reference count
    ctx.emit(0x885ffd09)                                    # ldaxr w9, [x8]
    ctx.emit(0x340000a9)                                    # cbz w9, expired
    ctx.emit(0x11000529)                                    # add w9, w9, #1
    ctx.emit(0x880afd09)                                    # stlxr w10, w9, [x8]
    ctx.emit(nso_asm.CBNZW(10, ctx.here(), entry + 4))
    ctx.emit(nso_asm.B(ctx.here(), hit + 12))              # original unlock branch
    ctx.emit(0xd5033f5f)                                    # expired: clrex
    ctx.emit(nso_asm.STRX(31, found['output']))            # clear the borrowed result before the miss path
    ctx.emit(nso_asm.B(ctx.here(), ctx.base + found['miss']))
    ctx.put(hit, [nso_asm.B(hit, entry)], 'retain an interned path only while its count is positive')

    # The old destructor checks pointer identity before erasing a replacement.
    # The replacement may itself have gone away. Both not-found paths must
    # unlock without dereferencing an end iterator. Reuse the second compare.
    ctx.put(compare, [0xb4000000 | node | ((unlock - compare) << 3), nso_asm.B(compare + 4, absent + 4)],
            'skip path removal for an empty chain and keep the identity check')
    ctx.put(absent, [nso_asm.B(absent, unlock)], 'unlock if the replacement path was already removed')


sword_shield_path_lifetime = {
    'name': 'Pokémon Sword and Shield interned path lifetime',
    'anchor': 'path constructor, virtual retain/release and table removal under the lookup lock',
    'locate': _locate_sword_shield_path_lifetime,
    'others': ('erase',),
    'stub': _sword_shield_path_lifetime_stub,
    'reviewed': [{'hit': 0xc8, 'miss': 0xd8, 'load': 0xf8448c08, 'output': 20, 'count': 0x50,
                  'removal': (0x120, 0x160, 0x26c, 1, 0xf9400c29, 0xeb14013f)}],
}

sword_shield_path_binding = {
    'what': sword_shield_path_lifetime['name'], 'now': 'game', 'goal': 'engine', 'purpose': 'race',
    'blocked': 'only Sword 1.3.2 verified so far; Shield, Sword 1.0.0 and other Game Freak titles remain unchecked',
    'checked': 'Sword 1.3.2 on Mac, including the path vtables, shared reference count, final release and both removal paths',
    'why': 'The file loader can acquire a path whose last owner has already started destruction. Treat an expired entry as a miss and preserve any replacement.',
}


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


def _bf2_camera_step(ctx):
    """Keep the 30 Hz stick sensitivity at the native 60 Hz interval."""
    setter = ctx.others['Monolith interval setter']
    if setter is None:
        return
    f = ctx.found
    interval = ctx.address(setter + f['interval_adrp'], setter + f['interval_ldr'])  # GOT slot for the live interval
    assert interval % 8 == 0
    angular_step = ctx.base + f['step_delta']
    ctx.site(angular_step, f['orig'])  # fmul s9, s9, s0

    # The camera still uses a 1/30 s step after applying its stick curve and gain.
    # x9, s2 and the condition flags are dead here. x8 must keep its page.
    step = ctx.here()
    ctx.emit(0x1e200929)  # fmul s9, s9, s0
    ctx.emit(nso_asm.ADRP(9, ctx.here(), interval))
    ctx.emit(nso_asm.LDRX(9, 9, (interval & 0xfff) // 8))
    ctx.emit(0xb9400129)  # ldr w9, [x9]
    ctx.emit(0x7100053f)  # cmp w9, #1
    ctx.emit(nso_asm.BEQ(ctx.here(), ctx.here() + 16) | 1)  # b.ne to the return branch
    ctx.emit(0x1e2c1002)  # fmov s2, #0.5
    ctx.emit(0x1e220908)  # fmul s8, s8, s2
    ctx.emit(0x1e220929)  # fmul s9, s9, s2
    ctx.emit(nso_asm.B(ctx.here(), angular_step + 4))
    ctx.put(angular_step, [nso_asm.B(angular_step, step)], 'player camera: scale yaw and pitch for a one-vsync interval')
    ctx.fps_ready = True


def _locate_bf2_camera_step(module):
    """Locate BF2's player camera orbit routine and Monolith interval setter structurally."""
    img, text_end = module.image, module.text_end
    starts = sorted(module.functions)
    ends = [module.functions[s] for s in starts]
    words = memoryview(img)[:text_end // 4 * 4].cast('I')

    def fn_of(addr):
        i = bisect.bisect_right(starts, addr) - 1
        if i >= 0 and starts[i] <= addr < ends[i]:
            return starts[i], ends[i]
        return None

    hits = []
    pos = img.find(struct.pack('<2I', 0x528a5c09, 0xbc696900), 0, text_end)
    while pos >= 0:
        if pos % 4 == 0 and pos + 40 <= text_end:
            w = struct.unpack_from('<10I', img, pos)
            if (w[5] == 0x1e200929 and w[6] == 0xbd40ba60 and w[7] == 0x1e202900
                    and w[8] == 0xbd00be60 and w[9] == 0x1e212000 and (fn := fn_of(pos))):
                hits.append((fn[0], pos + 20))
        pos = img.find(struct.pack('<2I', 0x528a5c09, 0xbc696900), pos + 1, text_end)
    if len(hits) != 1:
        raise MatchError(f'expected 1 BF2 camera orbit step, found {len(hits)}')
    orbit_s, step_at = hits[0]

    callers = set()
    for i, w in enumerate(words):
        if (w & 0xfc000000) == 0x94000000:
            imm = w & 0x3ffffff
            if imm & (1 << 25):
                imm -= 1 << 26
            if (i * 4) + (imm << 2) == orbit_s and (cfn := fn_of(i * 4)):
                callers.add(cfn[0])
    if len(callers) != 1:
        raise MatchError(f'expected 1 direct caller of BF2 camera orbit, found {len(callers)}')

    setter_s = locate_interval_setter(module)
    itv_adrp, itv_ldr = setter_current_got_offsets(module, setter_s)
    return orbit_s, {
        'step_delta': step_at - orbit_s,
        'orig': '2909201e',
        'interval_adrp': itv_adrp,
        'interval_ldr': itv_ldr,
    }, {'Monolith interval setter': setter_s}


# The orbit routine has one direct caller in each reviewed build. The camera is BF2 game code,
# so the Xenoblade Chronicles 2 and standalone Torna profiles opt in to this rule.
bf2_camera_step = {
    'name': 'player camera angular step follows the native interval',
    'anchor': 'BF2 camera orbit gain + single caller + Monolith interval setter',
    'locate': _locate_bf2_camera_step,
    'others': ('Monolith interval setter',),
    'stub': _bf2_camera_step,
    'fps_required': True,
    'reviewed': [{'step_delta': 0x8b4, 'orig': '2909201e', 'interval_adrp': 0, 'interval_ldr': 4}],
}
bf2_camera_binding = [
    {'what': 'player camera angular step follows the native interval', 'now': 'game', 'goal': 'game',
     'purpose': 'frame rate',
     'why': 'The BF2 player camera adds its stick turn once per update using a fixed 1/30 s step. Halve yaw and pitch at a one-vsync interval.',
     'checked': 'structural locator verified against Xenoblade Chronicles 2 1.0.0/2.1.0 and Torna 1.0.0/2.0.1'},
]


def _bf2_simulation_step(ctx):
    """Scale BF2 FieldManager/SceneView timing to the native interval, holding active events and Tiger! Tiger! at 30 Hz."""
    setter = ctx.others['Monolith interval setter']
    em_bind = ctx.others['BF2 EventManager binding']
    sv_set = ctx.others['BF2 SceneView setTimeScale']
    wait_fn = ctx.others['Monolith frame wait']
    tora_fn = ctx.others['BF2 Tiger! Tiger! update']
    scratch = getattr(ctx, 'scratch', 0x9000100)
    if None in (setter, em_bind, sv_set, wait_fn, tora_fn) or not scratch:
        return

    f = ctx.found
    interval_got = ctx.address(setter + f['interval_adrp'], setter + f['interval_ldr'])
    event_mgr_got = ctx.address(em_bind + f['em_adrp'], em_bind + f['em_ldr'])
    assert interval_got % 8 == 0 and event_mgr_got % 8 == 0

    pre = ctx.base
    scale_branch = pre + f['scale_branch_delta']
    wait_cbz = wait_fn + f['wait_cbz_delta']
    wait_reg = f['wait_reg']

    ctx.site(pre, '28004039')            # ldrb w8, [x1]
    ctx.site(scale_branch, '0d010054')   # b.le +0x20
    ctx.site(sv_set, '080840f9')         # ldr x8, [x0, #0x10]
    ctx.site(wait_cbz, f['wait_cbz_orig'])
    ctx.site(tora_fn, f['tora_orig'])

    def cbzx(rt, frm, to):
        off = to - frm
        assert -(1 << 20) <= off < (1 << 20) and off % 4 == 0
        return 0xb4000000 | (((off >> 2) & 0x7ffff) << 5) | rt

    def cbzw(rt, frm, to):
        off = to - frm
        assert -(1 << 20) <= off < (1 << 20) and off % 4 == 0
        return 0x34000000 | (((off >> 2) & 0x7ffff) << 5) | rt

    def tbnz(rt, bit, frm, to):
        off = to - frm
        assert -(1 << 15) <= off < (1 << 15) and off % 4 == 0
        return 0x37000000 | (bit << 19) | (((off >> 2) & 0x3fff) << 5) | rt

    # 1) FieldManager::preUpdate entry: write nominal fps (60.0f / 30.0f) to [x0, #0x14].
    #    Active EventManager scenes ([EventManager + 0x1c] & 1) stay at 30 Hz.
    #    Only x8 (overwritten by original ldrb), x9, x10 and flags are clobbered.
    pre_entry = ctx.here()
    ctx.emit(nso_asm.ADRP(9, ctx.here(), interval_got))
    ctx.emit(nso_asm.LDRX(9, 9, (interval_got & 0xfff) // 8))
    ctx.emit(0xb9400129)                              # ldr w9, [x9]
    ctx.emit(0x7100053f)                              # cmp w9, #1
    ctx.emit(nso_asm.BEQ(ctx.here(), ctx.here() + 9 * 4) | 1)  # b.ne mode_30
    ctx.emit(nso_asm.ADRP(9, ctx.here(), event_mgr_got))
    ctx.emit(nso_asm.LDRX(9, 9, (event_mgr_got & 0xfff) // 8))
    ctx.emit(nso_asm.LDRX(9, 9, 0))                   # x9 = g_eventManager
    ctx.emit(cbzx(9, ctx.here(), ctx.here() + 3 * 4)) # cbz x9, mode_60
    ctx.emit(0x3940712a)                              # ldrb w10, [x9, #0x1c]
    ctx.emit(tbnz(10, 0, ctx.here(), ctx.here() + 3 * 4))  # tbnz w10, #0, mode_30
    # mode_60:
    ctx.emit(0x52a84e09)                              # movz w9, #0x4270, lsl #16 (60.0f)
    ctx.emit(nso_asm.B(ctx.here(), ctx.here() + 2 * 4))  # b apply
    # mode_30:
    ctx.emit(0x52a83e09)                              # movz w9, #0x41f0, lsl #16 (30.0f)
    # apply:
    ctx.emit(0xb9001409)                              # str w9, [x0, #0x14]
    ctx.emit(0x39400028)                              # ldrb w8, [x1]
    ctx.emit(nso_asm.B(ctx.here(), pre + 4))
    ctx.put(pre, [nso_asm.B(pre, pre_entry)], 'FieldManager::preUpdate: update nominal fps from native interval')

    # 2) FieldManager::preUpdate unchanged-scale path: always refresh raw_dt (+0x78) and
    #    scaled_dt (+0x7c) from [x0, #0x14] while preserving s0 (current scale) and its 1e-6 deadband.
    scale_stub = ctx.here()
    ctx.emit(nso_asm.BEQ(ctx.here(), ctx.here() + 7 * 4) | 0xc)  # b.gt changed
    ctx.emit(0xbd401402)                              # ldr s2, [x0, #0x14]
    ctx.emit(0x1e2e1003)                              # fmov s3, #1.0
    ctx.emit(0x1e221862)                              # fdiv s2, s3, s2
    ctx.emit(0x1e220803)                              # fmul s3, s0, s2
    ctx.emit(0x2d0f0c02)                              # stp s2, s3, [x0, #0x78]
    ctx.emit(nso_asm.B(ctx.here(), scale_branch + 0x20))
    # changed:
    ctx.emit(nso_asm.B(ctx.here(), scale_branch + 4))
    ctx.put(scale_branch, [nso_asm.B(scale_branch, scale_stub)], 'FieldManager::preUpdate: recompute UpdateInfo dt every frame')

    # 3) SceneView::setTimeScale(x0, float s0): halve the caller's time scale at a one-vsync
    #    interval outside active EventManager scenes, preserving pause (0.0) and slow-motion.
    #    x8, x9, s1 and flags are caller-saved scratch at function entry.
    sv_stub = ctx.here()
    ctx.emit(nso_asm.ADRP(9, ctx.here(), interval_got))
    ctx.emit(nso_asm.LDRX(9, 9, (interval_got & 0xfff) // 8))
    ctx.emit(0xb9400129)                              # ldr w9, [x9]
    ctx.emit(0x7100053f)                              # cmp w9, #1
    ctx.emit(nso_asm.BEQ(ctx.here(), ctx.here() + 9 * 4) | 1)  # b.ne store_sv
    ctx.emit(nso_asm.ADRP(9, ctx.here(), event_mgr_got))
    ctx.emit(nso_asm.LDRX(9, 9, (event_mgr_got & 0xfff) // 8))
    ctx.emit(nso_asm.LDRX(9, 9, 0))                   # x9 = g_eventManager
    ctx.emit(cbzx(9, ctx.here(), ctx.here() + 3 * 4)) # cbz x9, half_sv
    ctx.emit(0x39407128)                              # ldrb w8, [x9, #0x1c]
    ctx.emit(tbnz(8, 0, ctx.here(), ctx.here() + 3 * 4))  # tbnz w8, #0, store_sv
    # half_sv:
    ctx.emit(0x1e2c1001)                              # fmov s1, #0.5
    ctx.emit(0x1e210800)                              # fmul s0, s0, s1
    # store_sv:
    ctx.emit(0xf9400808)                              # ldr x8, [x0, #0x10]
    ctx.emit(nso_asm.B(ctx.here(), sv_set + 4))
    ctx.put(sv_set, [nso_asm.B(sv_set, sv_stub)], 'SceneView::setTimeScale: halve renderer step at a one-vsync interval')

    # 4) ml::DevGraph::wait: hold active EventManager scenes at two vsyncs (30 fps)
    #    when the interval is 1, matching the 30 Hz evt:: cutscene player without host changes.
    #    x8, x9 and flags are dead immediately after context->period()'s blr x8.
    wait_stub = ctx.here()
    ctx.emit(cbzw(wait_reg, ctx.here(), ctx.here() + 10 * 4))  # cbz wR, wait_two
    ctx.emit(0x7100041f | (wait_reg << 5))                     # cmp wR, #1
    ctx.emit(nso_asm.BEQ(ctx.here(), ctx.here() + 7 * 4) | 1)  # b.ne wait_mul
    ctx.emit(nso_asm.ADRP(9, ctx.here(), event_mgr_got))
    ctx.emit(nso_asm.LDRX(9, 9, (event_mgr_got & 0xfff) // 8))
    ctx.emit(nso_asm.LDRX(9, 9, 0))                            # x9 = g_eventManager
    ctx.emit(cbzx(9, ctx.here(), ctx.here() + 3 * 4))          # cbz x9, wait_mul
    ctx.emit(0x39407128)                                       # ldrb w8, [x9, #0x1c]
    ctx.emit(tbnz(8, 0, ctx.here(), ctx.here() + 2 * 4))       # tbnz w8, #0, wait_two
    # wait_mul:
    ctx.emit(nso_asm.B(ctx.here(), wait_cbz + 4))
    # wait_two:
    ctx.emit(nso_asm.B(ctx.here(), wait_cbz + 0x14))
    ctx.put(wait_cbz, [nso_asm.B(wait_cbz, wait_stub)], 'ml::DevGraph::wait: hold active BF2 events at 30 fps')

    # 5) Tiger! Tiger! minigame: run every second frame at a one-vsync interval (matches Switch 2 3.0.1).
    tora_stub = ctx.here()
    ctx.emit(nso_asm.ADRP(9, ctx.here(), interval_got))
    ctx.emit(nso_asm.LDRX(9, 9, (interval_got & 0xfff) // 8))
    ctx.emit(0xb9400129)                              # ldr w9, [x9]
    ctx.emit(0x7100053f)                              # cmp w9, #1
    ctx.emit(nso_asm.BEQ(ctx.here(), ctx.here() + 6 * 4) | 1)  # b.ne run_orig
    ctx.emit(nso_asm.ADRP(9, ctx.here(), scratch))
    ctx.emit(0x3940012a | ((scratch & 0xfff) << 10))       # ldrb w10, [x9, #scratch_lo]
    ctx.emit(0x5200014a)                                       # eor w10, w10, #1
    ctx.emit(0x3900012a | ((scratch & 0xfff) << 10))       # strb w10, [x9, #scratch_lo]
    ctx.emit(cbzw(10, ctx.here(), ctx.here() + 3 * 4))         # cbz w10, skip_ret
    # run_orig:
    ctx.emit(struct.unpack('<I', bytes.fromhex(f['tora_orig']))[0])
    ctx.emit(nso_asm.B(ctx.here(), tora_fn + 4))
    # skip_ret:
    ctx.emit(0xd65f03c0)                                       # ret
    ctx.put(tora_fn, [nso_asm.B(tora_fn, tora_stub)], 'Tiger! Tiger!: throttle update to 30 Hz at a one-vsync interval')

    ctx.fps_ready = True


def _locate_bf2_simulation_step(module):
    """Locate BF2's FieldManager::preUpdate, SceneView, EventManager, DevGraph::wait and Tiger! Tiger! structurally."""
    img, text_end = module.image, module.text_end
    ws = module.text
    starts = sorted(module.functions)
    ends = [module.functions[s] for s in starts]

    def fn_of(addr):
        i = bisect.bisect_right(starts, addr) - 1
        if i >= 0 and starts[i] <= addr < ends[i]:
            return starts[i], ends[i]
        return None

    relocs = got_values(img)

    # 1) Monolith interval setter and live interval global.
    setter_s = locate_interval_setter(module)
    itv_adrp, itv_ldr = setter_current_got_offsets(module, setter_s)
    itv_page = adrp(ws[(setter_s + itv_adrp) // 4], setter_s + itv_adrp)
    itv_ld = ldr64(ws[(setter_s + itv_ldr) // 4])
    if itv_page is None or itv_ld is None or itv_ld[1] != itv_page[0]:
        raise MatchError('Monolith interval setter has no valid current GOT load')
    interval_va = relocs.get(itv_page[1] + itv_ld[2])
    if interval_va is None:
        raise MatchError('Monolith interval setter GOT slot has no relative relocation')

    # 2) FieldManager::preUpdate: entry + unchanged-scale UpdateInfo update block.
    pre_hits = []
    for s, e in zip(starts, ends):
        if e - s < 0xec:
            continue
        i = s // 4
        if (ws[i] == 0x39400028 and ws[i + 1] == 0x34000548 and ws[i + 2] == 0xbd401400
                and ws[i + 3] == 0x1e2e1001 and ws[i + 4] == 0x1e201820
                and ws[i + 0xac // 4] == 0xbd408c01 and ws[i + 0xb0 // 4] == 0xbd408000
                and ws[i + 0xb4 // 4] == 0x1e203822
                and adrp(ws[i + 0xb8 // 4], s + 0xb8) is not None
                and (ws[i + 0xbc // 4] & 0xffc003ff) == 0xbd400103
                and ws[i + 0xc0 // 4] == 0x1e20c042 and ws[i + 0xc4 // 4] == 0x1e232040
                and ws[i + 0xc8 // 4] == 0x5400010d and ws[i + 0xcc // 4] == 0xbd401400
                and ws[i + 0xd0 // 4] == 0x1e2e1002 and ws[i + 0xd4 // 4] == 0x1e201840
                and ws[i + 0xd8 // 4] == 0x1e200822 and ws[i + 0xdc // 4] == 0xbd007800
                and ws[i + 0xe0 // 4] == 0x4ea11c20 and ws[i + 0xe4 // 4] == 0x2d0f8402
                and ws[i + 0xe8 // 4] == 0xaa1f03e8):
            pre_hits.append(s)
    if len(pre_hits) != 1:
        raise MatchError(f'expected 1 BF2 FieldManager::preUpdate, found {len(pre_hits)}')
    pre_s = pre_hits[0]

    # Locate SceneView::setTimeScale (12-byte virtual setter writing [SceneView + 0x1c84])
    # and confirm its +0x1c84 * +0x1c88 -> +0x1c8c consumer.
    sv_set_pat = struct.pack('<3I', 0xf9400808, 0xbd1c8500, 0xd65f03c0)
    sv_set_hits = []
    pos = img.find(sv_set_pat, 0, text_end)
    while pos >= 0:
        if pos in module.functions and module.functions[pos] - pos == 12:
            sv_set_hits.append(pos)
        pos = img.find(sv_set_pat, pos + 4, text_end)
    if len(sv_set_hits) != 1:
        raise MatchError(f'expected 1 BF2 SceneView::setTimeScale, found {len(sv_set_hits)}')
    sv_set_s = sv_set_hits[0]

    sv_mul = struct.pack('<3I', 0xbd5c8660, 0xbd5c8a61, 0x1e210800)  # ldr s0,[x19,#0x1c84]; ldr s1,[x19,#0x1c88]; fmul s0,s0,s1
    if img.find(sv_mul, 0, text_end) < 0:
        raise MatchError('BF2 SceneView +0x1c84/+0x1c88 step multiplier not found')

    # 3) EventManager singleton via the "setupSceneEnd" script binding + +0x1c flag check.
    se_str = img.find(b'setupSceneEnd\x00', text_end)
    if se_str < 0 or img.find(b'setupSceneEnd\x00', se_str + 1) >= 0:
        raise MatchError('expected 1 BF2 setupSceneEnd script name')
    em_bind_hits = []
    for slot, tgt in relocs.items():
        if tgt != se_str:
            continue
        bfn = relocs.get(slot + 8)
        if bfn is not None and bfn in module.functions:
            em_bind_hits.append(bfn)
    if len(em_bind_hits) != 1:
        raise MatchError(f'expected 1 BF2 setupSceneEnd binding, found {len(em_bind_hits)}')
    em_bind_s = em_bind_hits[0]
    em_bind_e = module.functions[em_bind_s]

    em_loads = []
    pages = {}
    for at in range(em_bind_s, em_bind_e, 4):
        w = ws[at // 4]
        p = adrp(w, at)
        if p:
            pages[p[0]] = (at, p[1])
            continue
        ld = ldr64(w)
        if ld:
            if ld[1] in pages:
                adrp_at, page = pages[ld[1]]
                if (page + ld[2]) in relocs:
                    em_loads.append((adrp_at - em_bind_s, at - em_bind_s, ld[0]))
            pages.pop(ld[0], None)
    if len(em_loads) != 1:
        raise MatchError(f'expected 1 EventManager GOT load in setupSceneEnd binding, found {len(em_loads)}')
    em_adrp, em_ldr, _ = em_loads[0]

    # Verify the binding calls an EventManager method checking [x19, #0x1c] bit 1.
    em_verified = False
    for at in range(em_bind_s + em_ldr + 4, em_bind_e, 4):
        w = ws[at // 4]
        if (w & 0xfc000000) == 0x94000000:
            callee = at + (_signed(w & 0x3ffffff, 26) << 2)
            if callee in module.functions:
                ce = module.functions[callee]
                cws = ws[callee // 4:ce // 4]
                if any(cws[k] == 0xb9401e68 and k + 1 < len(cws) and (cws[k + 1] & 0xfff8001f) == 0x37080008
                       for k in range(len(cws))):
                    em_verified = True
                    break
    if not em_verified:
        raise MatchError('setupSceneEnd target does not test EventManager +0x1c flags')

    # 4) ml::DevGraph::wait: verify interval GOT reference and tail cbz wR, +0x14 -> fadd s0, s0, s0.
    wait_hits = []
    for s, e in zip(starts, ends):
        if e - s < 0x80:
            continue
        s_i, e_i = s // 4, e // 4
        for k in range(s_i + 1, e_i - 7):
            if (ws[k - 1] == 0xd63f0100
                    and (ws[k] & 0xffffffe0) == 0x340000a0
                    and (ws[k + 1] & 0xfffffc1f) == 0xbd400001
                    and ws[k + 2] == 0x5e21d821
                    and ws[k + 3] == 0x1e210800
                    and ws[k + 4] == 0x14000002
                    and ws[k + 5] == 0x1e202800
                    and (ws[k + 6] & 0xffe0fc1f) == 0x1e200800
                    and (ws[k + 7] & 0xffe0fc1f) == 0x1e202000):
                # Confirm this wait reads the same live interval global through GOT.
                wpages, refs_itv = {}, False
                for at in range(s, e, 4):
                    ww = ws[at // 4]
                    wp = adrp(ww, at)
                    if wp:
                        wpages[wp[0]] = wp[1]
                        continue
                    wld = ldr64(ww)
                    if wld and wld[1] in wpages and relocs.get(wpages[wld[1]] + wld[2]) == interval_va:
                        refs_itv = True
                        break
                if refs_itv:
                    cbz_w = ws[k]
                    wait_hits.append((s, k * 4 - s, cbz_w & 31, struct.pack('<I', cbz_w).hex()))
                    break
    if len(wait_hits) != 1:
        raise MatchError(f'expected 1 Monolith frame wait, found {len(wait_hits)}')
    wait_s, wait_cbz_delta, wait_reg, wait_cbz_orig = wait_hits[0]

    # 5) Tiger! Tiger! update (minigame/tora.bin): unique entry with stp x28, xR, [sp, #-imm]!.
    if img.find(b'minigame/tora.bin\x00', text_end) < 0:
        raise MatchError('BF2 minigame/tora.bin string not found')
    tora_pat = struct.pack('<2I', 0xb9464d08, 0x7100291f)  # ldr w8,[x8,#0x64c]; cmp w8,#0xa
    tora_hits = []
    pos = img.find(tora_pat, 0, text_end)
    while pos >= 0:
        if pos % 4 == 0 and (fn := fn_of(pos)):
            ts, _ = fn
            w0 = ws[ts // 4]
            if (w0 & 0xffc003ff) == 0xa98003fc and any(ws[k] == 0xf9407a60 for k in range(ts // 4, pos // 4)):
                tora_hits.append((ts, struct.pack('<I', w0).hex()))
        pos = img.find(tora_pat, pos + 1, text_end)
    if len(tora_hits) != 1:
        raise MatchError(f'expected 1 BF2 Tiger! Tiger! update, found {len(tora_hits)}')
    tora_s, tora_orig = tora_hits[0]

    found = {
        'interval_adrp': itv_adrp,
        'interval_ldr': itv_ldr,
        'scale_branch_delta': 0xc8,
        'em_adrp': em_adrp,
        'em_ldr': em_ldr,
        'wait_cbz_delta': wait_cbz_delta,
        'wait_reg': wait_reg,
        'wait_cbz_orig': wait_cbz_orig,
        'tora_orig': tora_orig,
    }
    others = {
        'Monolith interval setter': setter_s,
        'BF2 EventManager binding': em_bind_s,
        'BF2 SceneView setTimeScale': sv_set_s,
        'Monolith frame wait': wait_s,
        'BF2 Tiger! Tiger! update': tora_s,
    }
    return pre_s, found, others


bf2_simulation_step = {
    'name': 'BF2 simulation, SceneView, cutscene and minigame timing follows the native interval',
    'anchor': 'BF2 FieldManager::preUpdate + SceneView::setTimeScale + EventManager + Monolith frame wait + Tiger! Tiger!',
    'locate': _locate_bf2_simulation_step,
    'others': ('Monolith interval setter', 'BF2 EventManager binding', 'BF2 SceneView setTimeScale', 'Monolith frame wait', 'BF2 Tiger! Tiger! update'),
    'stub': _bf2_simulation_step,
    'scratch': 16,
    'fps_required': True,
    'reviewed': [
        {'interval_adrp': 0x0, 'interval_ldr': 0x4, 'scale_branch_delta': 0xc8,
         'em_adrp': 0xc, 'em_ldr': 0x10, 'wait_cbz_delta': 0x178, 'wait_reg': 22,
         'wait_cbz_orig': 'b6000034', 'tora_orig': 'fc5fbca9'},
        {'interval_adrp': 0x0, 'interval_ldr': 0x4, 'scale_branch_delta': 0xc8,
         'em_adrp': 0xc, 'em_ldr': 0x10, 'wait_cbz_delta': 0x178, 'wait_reg': 22,
         'wait_cbz_orig': 'b6000034', 'tora_orig': 'fc67bba9'},
    ],
}
bf2_simulation_binding = [
    {'what': 'BF2 simulation, SceneView, cutscene and minigame timing follows the native interval', 'now': 'game', 'goal': 'game',
     'purpose': 'frame rate',
     'why': 'BF2 hardcodes FieldManager nominal fps to 30.0f and SceneView step multiplier to 1.0f, while its evt:: cutscene player advances by integer 30 Hz frames and Tiger! Tiger! runs once per update. Scale FieldManager and SceneView at a one-vsync interval, hold active EventManager scenes at two vsyncs (30 fps), and throttle Tiger! Tiger! to every second frame.',
     'checked': 'structural locator verified against Xenoblade Chronicles 2 1.0.0/2.1.0 and Torna 1.0.0/2.0.1; cross-checked against Switch 2 Edition 3.0.1'},
]


_smo_opening_patch_name = 'serialize InitSystem before opening scene initialization'
_smo_dmb_ish = 0xd5033bbf
_smo_ret_words = (0xd65f03c0, 0xd65f0fff)  # ret / retab


def _smo_cbz_w(rt, frm, to):
    off = to - frm
    assert -(1 << 20) <= off < (1 << 20) and off % 4 == 0
    return 0x34000000 | (((off >> 2) & 0x7ffff) << 5) | rt


def _smo_cbz_x(rt, frm, to):
    off = to - frm
    assert -(1 << 20) <= off < (1 << 20) and off % 4 == 0
    return 0xb4000000 | (((off >> 2) & 0x7ffff) << 5) | rt


def _smo_ldrb(rt, rn, imm):
    assert 0 <= imm < 4096
    return 0x39400000 | (imm << 10) | (rn << 5) | rt


def _smo_unique_cstring(img, start, needle):
    pos = img.find(needle, start)
    if pos < 0:
        return None
    if img.find(needle, pos + 1) >= 0:
        return None
    return pos


def _smo_branch_target(at, w):
    if (w & 0x7c000000) == 0x14000000:
        return ('bl' if (w >> 31) else 'b'), at + _signed(w & 0x3ffffff, 26) * 4
    return None, None


def _smo_find_string_refs(module, str_addr):
    """Return [(fn_start, fn_end, add_pc, out_reg)] for `adrp`+`add` (up to 3 interleaved insns) referencing `str_addr`."""
    words = module.text
    fn_of, _ = locator_searches(module)
    want_page = str_addr & ~0xfff
    want_off = str_addr & 0xfff
    n = len(words)
    hits = []
    for i in range(n - 1):
        p = adrp(words[i], i * 4)
        if p is None or p[1] != want_page:
            continue
        rd = p[0]
        bounds = fn_of(i * 4)
        if bounds is None:
            continue
        max_j = min(n, bounds[1] // 4, i + 5)
        for j in range(i + 1, max_j):
            w2 = words[j]
            if (w2 & 0xffc003e0) == (0x91000000 | (rd << 5)) and ((w2 >> 10) & 0xfff) == want_off:
                hits.append((bounds[0], bounds[1], j * 4, w2 & 31))
                break
            if _relative(w2) or (w2 & 0xfe000000) == 0xd6000000:
                break
            if adrp(w2, j * 4) is not None and (w2 & 31) == rd:
                break
    return hits


def _smo_writes_zero(words, idx, rt):
    if rt == 31:
        return True
    if idx > 0:
        prev = words[idx - 1]
        if prev in (0x52800000 | rt, 0xd2800000 | rt, 0x2a1f03e0 | rt, 0xaa1f03e0 | rt):
            return True
    return False


def _smo_extract_init_system_done_off(module, tgt):
    """If `tgt` is HakoniwaSequence::initSystem guarded by a done byte, return its offset, else None."""
    if tgt not in module.functions:
        return None
    end = module.functions[tgt]
    if end - tgt < 12:
        return None
    words = module.text
    done_off = None
    body_start = None
    this_reg = 0
    # Form A (shrink-wrapped, e.g. 1.4.1): `ldrb wR, [x0, #done_off]; cbz wR, tgt+12; ret`.
    w0, w1, w2 = words[tgt // 4:tgt // 4 + 3]
    if (w0 & 0xffc003e0) == 0x39400000 and (w0 & 31) not in (0, 31) and w2 == 0xd65f03c0:
        r = w0 & 31
        cand = (w0 >> 10) & 0xfff
        if (w1 & 0xff00001f) == (0x34000000 | r) and (tgt + 4 + _signed((w1 >> 5) & 0x7ffff, 19) * 4) == tgt + 12:
            done_off = cand
            body_start = tgt + 12
    # Form B (non-shrink-wrapped prologue, e.g. 1.0.0): `mov xThis, x0; ldrb wR, [xThis, #done_off]; cbnz wR, epilogue`.
    if done_off is None:
        scan_hi = min(end - 4, tgt + 0x30)
        for a in range(tgt, scan_hi, 4):
            w = words[a // 4]
            if (w & 0xffffffe0) == 0xaa0003e0 and 19 <= (w & 31) <= 28:
                this_reg = w & 31
                continue
            if (w & 0xffc003e0) == (0x39400000 | (this_reg << 5)) and (w & 31) not in (this_reg, 31):
                r = w & 31
                cand = (w >> 10) & 0xfff
                wn = words[a // 4 + 1]
                if (wn & 0xff00001f) == (0x35000000 | r):
                    ep = (a + 4) + _signed((wn >> 5) & 0x7ffff, 19) * 4
                    if a + 4 < ep < end and any(
                        words[k] in _smo_ret_words for k in range(ep // 4, min(end // 4, ep // 4 + 6))
                    ):
                        done_off = cand
                        body_start = a + 8
                        break
            if _relative(w) or (w & 0xfe000000) == 0xd6000000:
                break
    if done_off is None or body_start is None:
        return None
    # In shrink-wrapped bodies (or if `ldrb` preceded `mov xThis, x0`), `this` is saved in the body prologue.
    if this_reg == 0:
        for a in range(body_start, min(end, body_start + 0x80), 4):
            w = words[a // 4]
            if (w & 0xffffffe0) == 0xaa0003e0 and 19 <= (w & 31) <= 28:
                this_reg = w & 31
                break
            if _relative(w) or (w & 0xfe000000) == 0xd6000000:
                break
    store_end = end
    if this_reg == 0:
        for a in range(body_start, end, 4):
            w = words[a // 4]
            if _relative(w) or (w & 0xfe000000) == 0xd6000000:
                store_end = a
                break
    done_stores = [
        (k, words[k] & 31)
        for k in range(body_start // 4, store_end // 4)
        if (words[k] & 0xffc003e0) == (0x39000000 | (this_reg << 5))
        and ((words[k] >> 10) & 0xfff) == done_off
    ]
    if not done_stores or any(_smo_writes_zero(words, k, rt) for k, rt in done_stores):
        return None
    return done_off


def _smo_locate_init_system_done_off(module):
    """Locate HakoniwaSequence::initSystem via StartOpeningDemo + InitSystem and read its done-byte offset."""
    img, text_end = module.image, module.text_end
    words = module.text

    demo_str = _smo_unique_cstring(img, text_end, b'StartOpeningDemo\0')
    init_str = _smo_unique_cstring(img, text_end, b'InitSystem\0')
    if demo_str is None or init_str is None:
        raise MatchError('StartOpeningDemo or InitSystem string not unique')

    demo_refs = _smo_find_string_refs(module, demo_str)
    demo_ctors = sorted({fs for fs, _, _, _ in demo_refs})
    if len(demo_ctors) != 1:
        raise MatchError(f'expected 1 HakoniwaStateDemoOpening constructor, found {len(demo_ctors)}')
    demo_ctor = demo_ctors[0]

    init_refs = _smo_find_string_refs(module, init_str)
    seq_inits = []
    for fs, fe, pc, _ in init_refs:
        calls_demo = any(
            _smo_branch_target(a, words[a // 4]) == ('bl', demo_ctor)
            for a in range(fs, fe, 4)
        )
        if calls_demo:
            seq_inits.append((fs, fe, pc))
    if len(seq_inits) != 1:
        raise MatchError(f'expected 1 HakoniwaSequence::init creating InitSystem + DemoOpening, found {len(seq_inits)}')
    fs, fe, init_pc = seq_inits[0]

    gots = got_values(img)
    win_lo = max(fs, init_pc - 0x40)
    win_hi = min(fe, init_pc + 0x50)
    adrp_pages = {}
    functor_hits = []
    for a in range(win_lo, win_hi, 4):
        w = words[a // 4]
        p = adrp(w, a)
        if p is not None:
            adrp_pages[p[0]] = p[1]
            continue
        ld = ldr64(w)
        if ld is not None and ld[1] in adrp_pages:
            slot = adrp_pages[ld[1]] + ld[2]
            tgt = gots.get(slot)
            if tgt is not None:
                done_off = _smo_extract_init_system_done_off(module, tgt)
                if done_off is not None:
                    functor_hits.append((tgt, done_off))
    if len(functor_hits) != 1:
        raise MatchError(f'expected 1 InitSystem functor with done-byte guard, found {len(functor_hits)}')
    return functor_hits[0]


def _smo_verify_async_functor_thread(module, start_fn):
    """Verify AsyncFunctorThread::start and its companion isDone, returning (is_done_fn, thr_done_off)."""
    if start_fn not in module.functions:
        return None
    start_end = module.functions[start_fn]
    if not (0x20 <= start_end - start_fn <= 0x60):
        return None
    words = module.text
    saw_blr = False
    thr_done_off = None
    for a in range(start_fn, start_end, 4):
        w = words[a // 4]
        if (w & 0xfffffc1f) == 0xd63f0000:
            saw_blr = True
        elif saw_blr and (w & 0xffc0001f) == 0x3900001f:  # strb wzr, [xRn, #imm]
            thr_done_off = (w >> 10) & 0xfff
            break
    if thr_done_off is None:
        return None

    # Companion `isDone`: `ldrb w0, [x0, #thr_done_off]; ret`, immediately after `start` or 16-byte aligned.
    want_w0 = 0x39400000 | (thr_done_off << 10)
    cands = [start_end]
    aligned = (start_end + 15) & ~15
    if aligned != start_end:
        cands.append(aligned)
    for cand in cands:
        if cand in module.functions and module.functions[cand] - cand == 8:
            if words[cand // 4] == want_w0 and words[cand // 4 + 1] == 0xd65f03c0:
                return cand, thr_done_off
    return None


def _locate_smo_opening_init_order(module):
    """Locate HakoniwaStateDemoOpening::exeStart where createSceneAsync and InitSystem->start overlap."""
    img, text_end = module.image, module.text_end
    words = module.text

    init_fn, done_off = _smo_locate_init_system_done_off(module)

    seq_str = _smo_unique_cstring(img, text_end, b'Sequence=ProductSequence\0')
    if seq_str is None:
        raise MatchError('Sequence=ProductSequence string not unique')

    matches = []
    for fs, fe, str_pc, str_reg in _smo_find_string_refs(module, seq_str):
        if str_reg != 5:  # x5 = "Sequence=ProductSequence" argument to createSceneAsync
            continue
        create_call = None
        for a in range(str_pc + 4, min(fe, str_pc + 56), 4):
            kind, _ = _smo_branch_target(a, words[a // 4])
            if kind == 'bl':
                create_call = a
                break
            if kind == 'b':
                break
        if create_call is None or create_call + 12 > fe:
            continue

        # Immediately after createSceneAsync: `ldr x0, [xThis, #init_thr_off]; bl start_fn`.
        w_ldr, w_bl = words[create_call // 4 + 1], words[create_call // 4 + 2]
        if (w_ldr & 0xffc0001f) != 0xf9400000:
            continue
        this_reg = (w_ldr >> 5) & 31
        if not (19 <= this_reg <= 28):
            continue
        init_thr_off = ((w_ldr >> 10) & 0xfff) * 8
        kind, start_fn = _smo_branch_target(create_call + 8, w_bl)
        if kind != 'bl':
            continue
        verified_thr = _smo_verify_async_functor_thread(module, start_fn)
        if verified_thr is None:
            continue
        is_done_fn, thr_done_off = verified_thr

        # Verify `mov xThis, x0; bl isFirstStep; tbz w0, #0, check_60f` near function entry.
        tbz_addr = check_60f = None
        saw_this_mov = False
        for a in range(fs, min(str_pc, fs + 0x30), 4):
            w = words[a // 4]
            if w == (0xaa0003e0 | this_reg):  # mov xThis, x0
                saw_this_mov = True
            elif saw_this_mov and (w & 0xfff8001f) == 0x36000000:  # tbz w0, #0, target
                prev_kind, _ = _smo_branch_target(a - 4, words[a // 4 - 1])
                if prev_kind == 'bl':
                    tgt = a + _signed((w >> 5) & 0x3fff, 14) * 4
                    if create_call + 12 < tgt < fe:
                        tbz_addr, check_60f = a, tgt
                        break
        if tbz_addr is None or check_60f is None:
            continue

        # Extract mSequence and mFirstScene offsets from `ldp xRt1, x1, [xThis, #seq_off]` before str_pc
        # and confirm `str x*, [xThis, #scene_off]` stores a non-null newly constructed scene.
        seq_off = scene_off = ldp_pc = None
        for a in range(str_pc - 4, tbz_addr, -4):
            w = words[a // 4]
            if (w & 0xffc07fe0) == (0xa9400400 | (this_reg << 5)) and (w & 31) != 31:
                imm = _signed((w >> 15) & 0x7f, 7) * 8
                if 0 <= imm < 0x200:
                    seq_off, scene_off, ldp_pc = imm, imm + 8, a
                    break
        if seq_off is None:
            continue
        scene_stores = []
        for a in range(tbz_addr + 4, create_call, 4):
            w = words[a // 4]
            if (w & 0xffc003e0) == (0xf9000000 | (this_reg << 5)) and ((w >> 10) & 0xfff) * 8 == scene_off:
                scene_stores.append((a, w & 31))
            elif (w & 0xffc003e0) == (0xa9000000 | (this_reg << 5)):
                imm = _signed((w >> 15) & 0x7f, 7) * 8
                if imm == scene_off:
                    scene_stores.append((a, w & 31))
                elif imm + 8 == scene_off:
                    scene_stores.append((a, (w >> 10) & 31))
        if not any(a < ldp_pc for a, _ in scene_stores) or any(
            _smo_writes_zero(words, a // 4, rt) for a, rt in scene_stores
        ):
            continue

        # Verify `mov w1, #0x3c; [mov x0, xThis;] bl isGreaterEqualStep; tbz w0, #0, epilogue` at check_60f.
        epilogue = None
        mov_x0_this = 0xaa0003e0 | (this_reg << 16)
        for a in range(check_60f, min(fe - 8, check_60f + 0x28), 4):
            if words[a // 4] not in (0x52800781, 0x321e0fe1):  # movz / orr w1, #0x3c
                continue
            bl_at = a + 8 if (a + 12 < fe and words[a // 4 + 1] == mov_x0_this) else a + 4
            if bl_at + 8 > fe:
                continue
            w1, w2 = words[bl_at // 4], words[bl_at // 4 + 1]
            if _smo_branch_target(bl_at, w1)[0] == 'bl' and (w2 & 0xfff8001f) == 0x36000000:
                ep = (bl_at + 4) + _signed((w2 >> 5) & 0x3fff, 14) * 4
                if bl_at + 4 < ep < fe and any(
                    words[k] in _smo_ret_words for k in range(ep // 4, min(fe // 4, ep // 4 + 8))
                ):
                    epilogue = ep
                    break
        if epilogue is None:
            continue

        found = {
            'tbz_delta': tbz_addr - fs,
            'tbz_orig': struct.pack('<I', words[tbz_addr // 4]).hex(),
            'start_call_delta': (create_call + 8) - fs,
            'start_call_orig': struct.pack('<I', w_bl).hex(),
            'check_60f_delta': check_60f - fs,
            'epilogue_delta': epilogue - fs,
            'this_reg': this_reg,
            'seq_off': seq_off,
            'scene_off': scene_off,
            'init_thr_off': init_thr_off,
            'done_off': done_off,
            'thr_done_off': thr_done_off,
        }
        matches.append((fs, found, {
            'InitSystem functor': init_fn,
            'AsyncFunctorThread::start': start_fn,
            'AsyncFunctorThread::isDone': is_done_fn,
        }))

    if len(matches) != 1:
        raise MatchError(f'expected 1 HakoniwaStateDemoOpening::exeStart site, found {len(matches)}')
    return matches[0]


def _smo_opening_init_order_stub(ctx):
    """Run InitSystem to completion before creating FirstSequenceScene and starting InitializeThread."""
    start_fn = ctx.others.get('AsyncFunctorThread::start')
    is_done_fn = ctx.others.get('AsyncFunctorThread::isDone')
    if start_fn is None or is_done_fn is None:
        return

    f = ctx.found
    base = ctx.base
    tbz_site = base + f['tbz_delta']
    body = tbz_site + 4
    start_call_site = base + f['start_call_delta']
    check_60f = base + f['check_60f_delta']
    epilogue = base + f['epilogue_delta']
    this_reg = f['this_reg']

    ctx.site(tbz_site, f['tbz_orig'])
    ctx.site(start_call_site, f['start_call_orig'])

    # Stub layout (17 words, 0x44 bytes):
    #   +0x00: cbz  w0, +0x20 (check_scene)
    #   +0x04: ldr  x8, [xThis, #seq_off]
    #   +0x08: ldrb w8, [x8, #done_off]
    #   +0x0c: cbz  w8, +0x14 (start_init)
    #   +0x10: b    body
    #   +0x14: ldr  x0, [xThis, #init_thr_off]
    #   +0x18: bl   AsyncFunctorThread::start
    #   +0x1c: b    epilogue
    #   +0x20: ldr  x8, [xThis, #scene_off]
    #   +0x24: cbz  x8, +0x2c (check_done)
    #   +0x28: b    check_60f
    #   +0x2c: ldr  x0, [xThis, #init_thr_off]
    #   +0x30: bl   AsyncFunctorThread::isDone
    #   +0x34: cbnz w0, +0x3c (go_body)
    #   +0x38: b    epilogue
    #   +0x3c: dmb  ish
    #   +0x40: b    body
    stub = ctx.here()
    ctx.emit(_smo_cbz_w(0, stub + 0x00, stub + 0x20))
    ctx.emit(nso_asm.LDRX(8, this_reg, f['seq_off'] // 8))
    ctx.emit(_smo_ldrb(8, 8, f['done_off']))
    ctx.emit(_smo_cbz_w(8, stub + 0x0c, stub + 0x14))
    ctx.emit(nso_asm.B(stub + 0x10, body))
    ctx.emit(nso_asm.LDRX(0, this_reg, f['init_thr_off'] // 8))
    ctx.emit(nso_asm.BL(stub + 0x18, start_fn))
    ctx.emit(nso_asm.B(stub + 0x1c, epilogue))
    ctx.emit(nso_asm.LDRX(8, this_reg, f['scene_off'] // 8))
    ctx.emit(_smo_cbz_x(8, stub + 0x24, stub + 0x2c))
    ctx.emit(nso_asm.B(stub + 0x28, check_60f))
    ctx.emit(nso_asm.LDRX(0, this_reg, f['init_thr_off'] // 8))
    ctx.emit(nso_asm.BL(stub + 0x30, is_done_fn))
    ctx.emit(nso_asm.CBNZW(0, stub + 0x34, stub + 0x3c))
    ctx.emit(nso_asm.B(stub + 0x38, epilogue))
    ctx.emit(_smo_dmb_ish)
    ctx.emit(nso_asm.B(stub + 0x40, body))

    ctx.put(tbz_site, [nso_asm.B(tbz_site, stub)], 'start InitSystem first and defer FirstSequenceScene until InitSystem completes')
    ctx.put(start_call_site, [nso_asm.NOP], 'InitSystem already started and completed before createSceneAsync')


smo_opening_init_order = {
    'name': _smo_opening_patch_name,
    'anchor': 'HakoniwaStateDemoOpening::exeStart (StartOpeningDemo + InitSystem + Sequence=ProductSequence)',
    'locate': _locate_smo_opening_init_order,
    'others': ['InitSystem functor', 'AsyncFunctorThread::start', 'AsyncFunctorThread::isDone'],
    'reviewed': [
        {   # Switch 2 1.4.1 (dfc5bb2d13bddab1)
            'tbz_delta': 0x1c, 'tbz_orig': 'a0040036',
            'start_call_delta': 0x90, 'start_call_orig': 'f51d1494',
            'check_60f_delta': 0xb0, 'epilogue_delta': 0xd8,
            'this_reg': 19, 'seq_off': 0x18, 'scene_off': 0x20,
            'init_thr_off': 0x68, 'done_off': 0x1f8, 'thr_done_off': 0x18,
        },
        {   # Switch 1 1.4.1 (b424be150a8e7d78)
            'tbz_delta': 0x18, 'tbz_orig': 'a0040036',
            'start_call_delta': 0x8c, 'start_call_orig': '29cf0b94',
            'check_60f_delta': 0xac, 'epilogue_delta': 0xd4,
            'this_reg': 19, 'seq_off': 0x18, 'scene_off': 0x20,
            'init_thr_off': 0x68, 'done_off': 0x1f8, 'thr_done_off': 0x18,
        },
        {   # Switch 1 1.0.0 (3ca12dfaaf9c82da)
            'tbz_delta': 0x18, 'tbz_orig': 'a0040036',
            'start_call_delta': 0x8c, 'start_call_orig': '01651494',
            'check_60f_delta': 0xac, 'epilogue_delta': 0xd4,
            'this_reg': 19, 'seq_off': 0x18, 'scene_off': 0x20,
            'init_thr_off': 0x68, 'done_off': 0x1e8, 'thr_done_off': 0x18,
        },
    ],
    'stub': _smo_opening_init_order_stub,
}

smo_opening_init_order_binding = [{
    'what': _smo_opening_patch_name,
    'now': 'game',
    'goal': 'game',
    'purpose': 'race',
    'checked': 'Switch 2 1.4.1 (dfc5bb2d…), Switch 1 1.4.1 (b424be15…), and Switch 1 1.0.0 (3ca12dfa…) mains: disassembled HakoniwaStateDemoOpening::exeStart, HakoniwaSequence::initSystem, AsyncFunctorThread::start/isDone, and unlocked StationedResourceHeap; structural locator verified offline with zero false positives across 40 unrelated mains and live Mac fresh-save boots on Switch 2 1.4.1',
    'why': 'on a fresh save, HakoniwaStateDemoOpening starts InitializeThread and InitSystem together (both priority 47, core 0); on the host they run in parallel and race unlocked StationedResourceHeap and al::ResourceSystem tables. Deferring createSceneAsync until InitSystem completes matches HakoniwaStateBootLoadData without a host per-core lock',
}]


# Ultrahand / Recall screen-pick use-after-free (issues #2155, #4232):
# Model(Analyze/Opa) writes each pickable actor's 8-byte GameModelController->0x20 pointer (holding Actor*) — or for LOD PreActors, &PreActorModelWrapper->0x40 (holding PreActor*|1) —
# into the transient "ptr" target, ScreenPicker::draw writes it to a circular-ring CPU-visible slot via a graphics-stage SSBO draw, ScreenPicker::update (running before draw in each
# frame) reads it back during render on frame F+2 into [Player+0x6b0] (leaving the slot non-zero), and BaseProcExecutor dereferences *[Player+0x6b0] on frame F+3 after
# BaseProcMgr::updateDeleteList has already run tryFinalize and enqueued the actor to BaseProcCreateAndDeleteThread (freeing both the 8-byte slot and the Actor on the same frame).
# Seven bugs compound: ModelComponent::tryFinalize, ModelUnit::isRenderFinished and GameModelController's bit-8 instanced-model check only wait 1 frame (last_drawn_frame < current_frame);
# ScreenPicker::read never zeroes [slot+0x10] after reading; ScreenPicker::registerCallback initializes cb->skip_frames = 2 instead of 3 and reuses unzeroed circular-ring slots
# (ScreenPicker #0 has 8 slots = 4 callback pairs), so calc(F0) decrements 2->1, draw(F0) writes only slot[1-p], calc(F1) decrements 1->0, and update(F1) reads the never-written
# slot[p] holding a freed pointer left behind by an earlier cancelled callback; GameModelController::tryFinalize only guards Camera/Compendium ([SceneRenderer+0xb70]), not
# ScreenPicker #0's active callbacks or readback_buf[]; and PreActorModelHandle::freeWrapper frees PreActorModelWrapper (0x50 bytes, +0x40) on map-cell teardown without scrubbing
# ScreenPicker #0.
# Root-cause fix across all seven sites (located structurally):
# 1-3. Require 3 extra frames (last_drawn_frame + 3 < current_frame when != 0, matching gsys's own 3-frame GPU drain) in ModelComponent::tryFinalize, ModelUnit::isRenderFinished,
#      and InstancedModel::isRenderFinished (GameModelController bit-8 path) so an actor and its 8-byte slot live through frame F+3 until frame F+3's ScreenPicker::update overwrites [Player+0x6b0].
# 4.   Consume-once ScreenPicker::read: zero [slot+0x10] right after reading it so skipped Analyze passes or late GPU writes never replay a stale, already-freed pointer.
# 5.   ScreenPicker::registerCallback: initialize cb->skip_frames to 3 instead of 2 so both ping-pong slots are drawn and GPU-completed 2 frames earlier before update() reads either.
# 6-7. Shared ScreenPicker #0 scrub helper called from GameModelController::tryFinalize (with this->0x20) and PreActorModelHandle::freeWrapper (with wrapper+0x40): zero *P and, under
#      ScreenPicker #0's mutex, clear any active ScreenPickCallback whose getPtr() equals P and zero any readback_buf[0..slot_count-1] entry whose [slot+0x10] equals P.
_pick_others = (
    'model unit render finished',
    'instanced model render finished',
    'screen picker read',
    'screen picker register callback',
    'game model controller try finalize',
    'pre actor model free wrapper',
)


def _verify_screen_picker_read(module, spr_start, spr_end, cb_abs_i, s_reg, c_reg):
    """Verify ScreenPicker::read's connected view/readback_buf/stride/align/member-table chain feeding [xS, #0x10]."""
    words, written = _fn_written_regs(module, spr_start, spr_end)
    n = len(words)
    cb_rel = cb_abs_i - spr_start // 4

    def preserved(lo, hi, reg):
        return all(reg not in written[k] for k in range(lo, hi))

    def last_write(before_i, reg, stop_branch=False):
        for k in range(before_i - 1, -1, -1):
            if reg in written[k]: return k
            if stop_branch and _is_branch_or_call(words[k]): return None
        return None

    def match_vcall(blr_i, obj_reg):
        w = words[blr_i]
        if w & 0xfffffc1f != 0xd63f0000: return None
        v_reg = (w >> 5) & 31
        # Verify mov x0, xObj (or xObj already x0) preserved into blr.
        has_this = False
        if obj_reg == 0 and preserved(max(0, blr_i - 8), blr_i, 0):
            has_this = True
        else:
            for k in range(blr_i - 1, max(-1, blr_i - 9), -1):
                mv = _dec_mov_x(words[k])
                if mv == (0, obj_reg) and preserved(k + 1, blr_i, 0) and preserved(k + 1, blr_i, obj_reg):
                    has_this = True
                    break
                if _is_branch_or_call(words[k]): break
        if not has_this: return None
        # Verify ldr xVt, [xObj, #0]; ldr xV, [xVt, #vt_off]; blr xV.
        vslot_i = last_write(blr_i, v_reg, stop_branch=True)
        if vslot_i is None or blr_i - vslot_i > 4: return None
        dec_slot = _dec_ldr_x_imm(words[vslot_i])
        if dec_slot is None or dec_slot[0] != v_reg: return None
        _, vt_reg, vt_off = dec_slot
        if vt_reg == 31 or not (0 < vt_off < 0x1000 and vt_off % 8 == 0): return None
        vt_i = last_write(vslot_i, vt_reg, stop_branch=True)
        if vt_i is None or vslot_i - vt_i > 4: return None
        dec_vt = _dec_ldr_x_imm(words[vt_i])
        if dec_vt != (vt_reg, obj_reg, 0): return None
        return vt_off

    def find_align_def(use_i, reg, obj_reg):
        cur_i, cur_reg = use_i, reg
        for _ in range(2):
            def_i = last_write(cur_i, cur_reg, stop_branch=False)
            if def_i is None: return None
            if words[def_i] & 0xfffffc1f == 0xd63f0000 and cur_reg == 0:
                vt_off = match_vcall(def_i, obj_reg)
                if vt_off is not None and preserved(def_i + 1, cur_i, 0):
                    return def_i, vt_off
                return None
            mv = _dec_mov_w(words[def_i])
            if mv is not None and mv[0] == cur_reg and mv[1] != 31 and preserved(def_i + 1, cur_i, cur_reg):
                cur_i, cur_reg = def_i, mv[1]
                continue
            return None
        return None

    # 1. Unique `ldrb wF, [xC, #8]; tbnz wF, #1, cb_rel` branching to the pointer-callback dispatch.
    tbnz_hits = []
    for k in range(1, n):
        wk = words[k]
        if wk & 0xfff80000 != 0x37080000: continue                         # tbnz wF, #1, target
        if k + _signed((wk >> 5) & 0x3fff, 14) != cb_rel: continue
        f_reg = wk & 31
        if words[k - 1] == (0x39402000 | (c_reg << 5) | f_reg):            # ldrb wF, [xC, #8]
            tbnz_hits.append(k)
    if len(tbnz_hits) != 1:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: expected 1 flag branch to pointer callback, got {len(tbnz_hits)}')
    tbnz_i, = tbnz_hits

    # 2. Connected member-table chain immediately before `ldrb wF, [xC, #8]` feeding xS (`spr_s`):
    #    ldr xT1, [xUb, #tbl_off] -> ldr xT2, [xT1] -> ldr wT3, [xT2, #field0_off] -> add xS, xT3, xRb
    add_i = last_write(tbnz_i - 1, s_reg, stop_branch=True)
    if add_i is None or tbnz_i - 1 - add_i > 4 or words[add_i] & 0xffe0fc00 != 0x8b000000 or (words[add_i] & 31) != s_reg:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: missing add xS, xField0, xRb feeding pointer callback')
    a_rn, a_rm = (words[add_i] >> 5) & 31, (words[add_i] >> 16) & 31
    if a_rn == 31 or a_rm == 31 or a_rn == a_rm:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: invalid slot-address add operands')

    f0_match = None
    for cand_t3, cand_rb in ((a_rn, a_rm), (a_rm, a_rn)):
        fi = last_write(add_i, cand_t3, stop_branch=True)
        if fi is None or add_i - fi > 6: continue
        dec_f0 = _dec_ldr_w_imm(words[fi])
        if dec_f0 is None or dec_f0[0] != cand_t3: continue
        if not preserved(fi, add_i, cand_rb): continue
        if f0_match is not None:
            raise MatchError(f'ScreenPicker::read at {spr_start:#x}: ambiguous field0 offset load')
        f0_match = (fi, cand_t3, cand_rb, dec_f0[1], dec_f0[2])
    if f0_match is None:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: missing field0 offset load before slot add')
    f0_i, _, rb_reg, t2_reg, field0_off = f0_match
    if t2_reg == 31 or not (0 <= field0_off < 0x1000 and field0_off % 4 == 0):
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: invalid field0 offset {field0_off:#x}')

    deref_i = last_write(f0_i, t2_reg, stop_branch=True)
    if deref_i is None or f0_i - deref_i > 6:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: missing member-table entry load')
    dec_deref = _dec_ldr_x_imm(words[deref_i])
    if dec_deref is None or dec_deref[0] != t2_reg or dec_deref[2] != 0 or dec_deref[1] == 31:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: unexpected member-table entry load')
    t1_reg = dec_deref[1]

    tbl_i = last_write(deref_i, t1_reg, stop_branch=True)
    if tbl_i is None or deref_i - tbl_i > 6 or tbl_i >= cb_rel:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: missing member-table pointer load')
    dec_tbl = _dec_ldr_x_imm(words[tbl_i])
    if dec_tbl is None or dec_tbl[0] != t1_reg or dec_tbl[1] == 31:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: unexpected member-table pointer load')
    _, ub_reg, tbl_off = dec_tbl
    if not (0 < tbl_off < 0x1000 and tbl_off % 8 == 0):
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: invalid member-table offset {tbl_off:#x}')

    # 3. Connected stride-alignment and readback_buf indexing chain feeding xRb (`umaddl`):
    #    aligned_stride = (stride + align - 1) & -align; xRb = readback_buf + slot_idx * aligned_stride
    um_i = last_write(add_i, rb_reg, stop_branch=False)
    if um_i is None or not preserved(um_i + 1, add_i, rb_reg):
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: missing umaddl feeding readback slot')
    # If an optional hook detour branches out between um_i and tbl_i and jumps back before add_i, ensure it preserves rb_reg and ub_reg.
    for bi in range(um_i + 1, tbl_i + 1):
        wb = words[bi]
        if wb & 0xff000010 == 0x54000000:
            tgt = bi + _signed((wb >> 5) & 0x7ffff, 19)
            if 0 <= tgt < n:
                for dk in range(tgt, min(n, tgt + 16)):
                    if rb_reg in written[dk] or ub_reg in written[dk]:
                        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: detour clobbers readback or ub register')
                    if words[dk] & 0xfc000000 == 0x14000000: break
    dec_um = _dec_umaddl(words[um_i])
    if dec_um is None or dec_um[0] != rb_reg or dec_um[3] == 31:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: readback slot is not computed by umaddl')
    _, um_rn, um_rm, rb_base_reg = dec_um

    and_match = None
    for cand_al in (um_rn, um_rm):
        ai = last_write(um_i, cand_al, stop_branch=True)
        if ai is None or um_i - ai > 6 or words[ai] & 0xffe0fc00 != 0x0a000000 or (words[ai] & 31) != cand_al:
            continue
        if and_match is not None:
            raise MatchError(f'ScreenPicker::read at {spr_start:#x}: ambiguous aligned-stride and')
        and_match = (ai, (words[ai] >> 5) & 31, (words[ai] >> 16) & 31)
    if and_match is None:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: missing aligned-stride mask (and)')
    and_i, and_rn, and_rm = and_match

    align_pair = None
    for cand_neg, cand_sub in ((and_rn, and_rm), (and_rm, and_rn)):
        ni = last_write(and_i, cand_neg, stop_branch=True)
        if ni is None or and_i - ni > 6: continue
        if words[ni] & 0xffe0ffe0 != 0x4b0003e0 or (words[ni] & 31) != cand_neg: continue  # neg wNeg, wAlign2
        align2_reg = (words[ni] >> 16) & 31
        si = last_write(and_i, cand_sub, stop_branch=False)
        if si is None or and_i - si > 14 or not preserved(si + 1, and_i, cand_sub): continue
        if words[si] & 0xffc00000 != 0x51000000 or (words[si] & 31) != cand_sub: continue  # sub wSub, wSum, #1
        if ((words[si] >> 10) & 0xfff) != 1: continue
        sum_reg = (words[si] >> 5) & 31
        if align_pair is not None:
            raise MatchError(f'ScreenPicker::read at {spr_start:#x}: ambiguous stride alignment operands')
        align_pair = (ni, align2_reg, si, sum_reg)
    if align_pair is None:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: missing (stride + align - 1) & -align sequence')
    neg_i, align2_reg, sub_i, sum_reg = align_pair

    sum_i = last_write(sub_i, sum_reg, stop_branch=True)
    if sum_i is None or sub_i - sum_i > 6 or words[sum_i] & 0xffe0fc00 != 0x0b000000 or (words[sum_i] & 31) != sum_reg:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: missing stride + align add')
    sum_rn, sum_rm = (words[sum_i] >> 5) & 31, (words[sum_i] >> 16) & 31

    align2 = find_align_def(neg_i, align2_reg, ub_reg)
    if align2 is None:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: align for neg does not come from ub vtable call')
    _, align_vt_off = align2

    stride_reg = None
    for cand_al, cand_st in ((sum_rn, sum_rm), (sum_rm, sum_rn)):
        a1 = find_align_def(sum_i, cand_al, ub_reg)
        if a1 is not None and a1[1] == align_vt_off:
            if stride_reg is not None:
                raise MatchError(f'ScreenPicker::read at {spr_start:#x}: ambiguous stride/align add operands')
            stride_reg = cand_st
    if stride_reg is None:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: align for add does not match ub vtable+{align_vt_off:#x}')

    # 4. Trace xUb, xView, readback_buf, and stride back to ScreenPicker* (`x0`) and view_stride.
    def trace_smaddl(view_reg, before_i):
        si = last_write(before_i, view_reg, stop_branch=False)
        if si is None or not preserved(si + 1, before_i, view_reg): return None
        dec = _dec_smaddl(words[si])
        if dec is None or dec[0] != view_reg: return None
        _, sm_rn, sm_rm, views_reg = dec
        vs = None
        for cand_vs in (sm_rn, sm_rm):
            mi = last_write(si, cand_vs, stop_branch=True)
            if mi is None or si - mi > 8: continue
            mz = _dec_movz_w(words[mi])
            if mz is not None and mz[0] == cand_vs and 0 < mz[1] < 0x1000:
                if vs is not None: return None
                vs = mz[1]
        if vs is None: return None
        return si, vs, views_reg

    # Trace xUb -> xView + ub_off.
    ub_i = last_write(tbl_i, ub_reg, stop_branch=False)
    if ub_i is None or not preserved(ub_i + 1, tbl_i, ub_reg):
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: cannot trace ub base register')
    dec_ub_pre = _dec_ldr_x_pre(words[ub_i])
    dec_ub_add = _dec_add_x_imm(words[ub_i])
    if dec_ub_pre is not None and dec_ub_pre[1] == ub_reg:
        ub_off = dec_ub_pre[2]
        mv_i = last_write(ub_i, ub_reg, stop_branch=True)
        mv = _dec_mov_x(words[mv_i]) if mv_i is not None else None
        if mv is None or mv[0] != ub_reg or mv[1] == 31:
            raise MatchError(f'ScreenPicker::read at {spr_start:#x}: ub pre-index not initialized from view')
        view_reg, view_use_i = mv[1], mv_i
    elif dec_ub_add is not None and dec_ub_add[0] == ub_reg and dec_ub_add[1] != 31:
        view_reg, ub_off, view_use_i = dec_ub_add[1], dec_ub_add[2], ub_i
    else:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: unexpected ub base setup')
    if not (0 < ub_off < 0x1000 and ub_off % 8 == 0):
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: invalid ub offset {ub_off:#x}')

    entry_sm = trace_smaddl(view_reg, view_use_i)
    if entry_sm is None:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: view pointer not computed by smaddl')
    view_sm_i, view_stride, views_reg = entry_sm

    # Verify views_reg and view_count come from x0 (ScreenPicker*) at entry.
    sp_at = _entry_x0_regs(words, written)
    views_i = last_write(view_sm_i, views_reg, stop_branch=True)
    dec_views = _dec_ldr_x_imm(words[views_i]) if views_i is not None else None
    if views_i is None or dec_views is None or dec_views[0] != views_reg or dec_views[1] not in sp_at[views_i]:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: views array not loaded from ScreenPicker*')
    views_off = dec_views[2]
    if not (0 < views_off < 0x1000 and views_off % 8 == 0):
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: invalid views offset {views_off:#x}')

    cnt_offs = set()
    for k in range(view_sm_i):
        dec_cnt = _dec_ldr_w_imm(words[k])
        if dec_cnt is not None and dec_cnt[1] in sp_at[k] and 0 < dec_cnt[2] < 0x1000 and dec_cnt[2] != views_off:
            cnt_offs.add(dec_cnt[2])
    if len(cnt_offs) != 1:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: expected 1 view_count load from ScreenPicker*, got {len(cnt_offs)}')
    view_cnt_off, = cnt_offs

    # Trace readback_buf load from view.
    rbbuf_i = last_write(um_i, rb_base_reg, stop_branch=False)
    dec_rb = _dec_ldr_x_imm(words[rbbuf_i]) if rbbuf_i is not None and preserved(rbbuf_i + 1, um_i, rb_base_reg) else None
    if dec_rb is None or dec_rb[0] != rb_base_reg:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: readback_buf not loaded by ldr x')
    _, rb_view_reg, rbbuf_off = dec_rb
    if not (0 < rbbuf_off < 0x1000 and rbbuf_off % 8 == 0):
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: invalid readback_buf offset {rbbuf_off:#x}')
    view2_sm_i = None
    if rb_view_reg == view_reg and preserved(view_sm_i + 1, rbbuf_i, view_reg):
        pass
    else:
        sm2 = trace_smaddl(rb_view_reg, rbbuf_i)
        if sm2 is None or sm2[1] != view_stride:
            raise MatchError(f'ScreenPicker::read at {spr_start:#x}: readback_buf base is not a view pointer')
        view2_sm_i = sm2[0]

    # Trace stride load from view (either via pre-indexed/add stride_ptr or direct [view, #stride_off]).
    st_ld_i = last_write(sum_i, stride_reg, stop_branch=False)
    dec_st = _dec_ldr_w_imm(words[st_ld_i]) if st_ld_i is not None and preserved(st_ld_i + 1, sum_i, stride_reg) else None
    if st_ld_i is None or dec_st is None or dec_st[0] != stride_reg:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: stride not loaded by ldr w')
    _, st_base_reg, st_imm = dec_st
    if st_imm == 0:
        st_def_i = last_write(st_ld_i, st_base_reg, stop_branch=False)
        if st_def_i is None or not preserved(st_def_i + 1, st_ld_i, st_base_reg):
            raise MatchError(f'ScreenPicker::read at {spr_start:#x}: cannot trace stride base register')
        dec_sp_pre = _dec_ldr_w_pre(words[st_def_i])
        dec_sp_add = _dec_add_x_imm(words[st_def_i])
        if dec_sp_pre is not None and dec_sp_pre[1] == st_base_reg:
            stride_off = dec_sp_pre[2]
            mv_i = last_write(st_def_i, st_base_reg, stop_branch=True)
            mv = _dec_mov_x(words[mv_i]) if mv_i is not None else None
            if mv is None or mv[0] != st_base_reg or mv[1] != view_reg or not preserved(view_sm_i + 1, mv_i, view_reg):
                raise MatchError(f'ScreenPicker::read at {spr_start:#x}: stride pre-index not initialized from view')
        elif dec_sp_add is not None and dec_sp_add[0] == st_base_reg and dec_sp_add[1] == view_reg and preserved(view_sm_i + 1, st_def_i, view_reg):
            stride_off = dec_sp_add[2]
        else:
            raise MatchError(f'ScreenPicker::read at {spr_start:#x}: unexpected stride base setup')
    else:
        same_v1 = st_base_reg == view_reg and preserved(view_sm_i + 1, st_ld_i, view_reg)
        same_v2 = view2_sm_i is not None and st_base_reg == rb_view_reg and st_ld_i > view2_sm_i and preserved(view2_sm_i + 1, st_ld_i, rb_view_reg)
        if not (same_v1 or same_v2):
            raise MatchError(f'ScreenPicker::read at {spr_start:#x}: stride base is not a view pointer')
        stride_off = st_imm
    if not (0 < stride_off < 0x1000 and stride_off % 4 == 0):
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: invalid stride offset {stride_off:#x}')

    member_tbl_off = ub_off + tbl_off
    if member_tbl_off >= 0x1000 or len({ub_off, member_tbl_off, rbbuf_off, stride_off}) != 4:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: conflicting view offsets ({ub_off:#x}, {member_tbl_off:#x}, {rbbuf_off:#x}, {stride_off:#x})')

    return view_stride, view_cnt_off, views_off, rbbuf_off, ub_off, stride_off, align_vt_off, tbl_off, field0_off, 0x10


def _verify_screen_picker_update(module, spu_start, spu_end):
    """Verify ScreenPicker::update's connected mutex, view-array, and intrusive-list layout."""
    words, written = _fn_written_regs(module, spu_start, spu_end)
    sp_at = _entry_x0_regs(words, written)
    n = len(words)

    def preserved(lo, hi, reg):
        return all(reg not in written[k] for k in range(lo, hi))

    def last_write(before_i, reg, stop_branch=False):
        for k in range(before_i - 1, -1, -1):
            if reg in written[k]: return k
            if stop_branch and _is_branch_or_call(words[k]): return None
        return None

    # 1. Mutex add xM, xSp, #mutex_off feeding bl lock_fn and tail-call b unlock_fn.
    lock_fn = unlock_fn = mutex_off = mutex_reg = lock_i = None
    for k, w in enumerate(words):
        if lock_fn is None and w & 0xfc000000 == 0x94000000:
            # Find add xM, xSp, #mutex_off before bl lock_fn feeding x0.
            arg0_i = last_write(k, 0, stop_branch=True)
            cand_m = None
            if arg0_i is not None:
                mv = _dec_mov_x(words[arg0_i])
                add0 = _dec_add_x_imm(words[arg0_i])
                if mv is not None and mv[0] == 0 and mv[1] != 31:
                    m_def = last_write(arg0_i, mv[1], stop_branch=True)
                    addm = _dec_add_x_imm(words[m_def]) if m_def is not None else None
                    if m_def is not None and addm is not None and addm[0] == mv[1] and addm[1] in sp_at[m_def] and 0 < addm[2] < 0x1000:
                        cand_m = (mv[1], addm[2], m_def)
                elif add0 is not None and add0[0] == 0 and add0[1] in sp_at[arg0_i] and 0 < add0[2] < 0x1000:
                    cand_m = (0, add0[2], arg0_i)
            if cand_m is not None:
                mutex_reg, mutex_off, _ = cand_m
                lock_fn = spu_start + k * 4 + _signed(w & 0x3ffffff, 26) * 4
                lock_i = k
        elif lock_fn is not None and lock_i is not None and unlock_fn is None and w & 0xfc000000 == 0x14000000:
            tgt = spu_start + k * 4 + _signed(w & 0x3ffffff, 26) * 4
            if not spu_start <= tgt < spu_end:
                # Verify tail call passes mutex_reg (or add x0, xSp, #mutex_off) in x0.
                u0_i = last_write(k, 0, stop_branch=True)
                ok_unlock = False
                if u0_i is not None:
                    mv = _dec_mov_x(words[u0_i])
                    addu = _dec_add_x_imm(words[u0_i])
                    if mv == (0, mutex_reg) and mutex_reg != 0 and preserved(lock_i + 1, u0_i, mutex_reg):
                        ok_unlock = True
                    elif addu is not None and addu[0] == 0 and addu[1] in sp_at[u0_i] and addu[2] == mutex_off:
                        ok_unlock = True
                if ok_unlock:
                    unlock_fn = tgt
    if not (lock_fn and unlock_fn and mutex_off and lock_i is not None):
        raise MatchError(f'ScreenPicker::update at {spu_start:#x}: missing mutex lock/unlock chain')

    # 2. Connected view lookup on ScreenPicker* -> smaddl xView -> intrusive list (list_off, head_off, noff_off, node->next).
    sm_hits = []
    for k in range(lock_i + 1, n):
        dec = _dec_smaddl(words[k])
        if dec is None: continue
        v_reg, sm_rn, sm_rm, views_reg = dec
        views_i = last_write(k, views_reg, stop_branch=True)
        dec_views = _dec_ldr_x_imm(words[views_i]) if views_i is not None else None
        if views_i is None or dec_views is None or dec_views[0] != views_reg or dec_views[1] not in sp_at[views_i]: continue
        views_off = dec_views[2]
        if not (0 < views_off < 0x1000 and views_off % 8 == 0): continue
        vs = None
        for cand_vs in (sm_rn, sm_rm):
            mi = last_write(k, cand_vs, stop_branch=True)
            if mi is None or k - mi > 8: continue
            mz = _dec_movz_w(words[mi])
            if mz is not None and mz[0] == cand_vs and 0 < mz[1] < 0x1000:
                if vs is not None: vs = None; break
                vs = mz[1]
        if vs is None: continue
        # Find view_count load from ScreenPicker* before smaddl.
        cnt_offs = set()
        for j in range(lock_i + 1, k):
            dc = _dec_ldr_w_imm(words[j])
            if dc is not None and dc[1] in sp_at[j] and 0 < dc[2] < 0x1000 and dc[2] != views_off:
                cnt_offs.add(dc[2])
        if len(cnt_offs) != 1: continue
        view_cnt_off, = cnt_offs
        # Verify head = [xView, #head_off], sentinel = xView + list_off (either order), cmp xHead, xSent, and noff = [xView, #noff_off].
        heads, sents, noff_match = [], [], None
        for j in range(k + 1, min(n, k + 28)):
            if v_reg in written[j]: break
            dh = _dec_ldr_x_imm(words[j])
            if dh is not None and dh[1] == v_reg and 0 < dh[2] < 0x1000 and dh[2] % 8 == 0:
                heads.append((j, dh[0], dh[2]))
            ds = _dec_add_x_imm(words[j])
            if ds is not None and ds[1] == v_reg and 0 < ds[2] < 0x1000 and ds[2] % 8 == 0:
                sents.append((j, ds[0], ds[2]))
            dn = _dec_ldrsw_imm(words[j])
            if dn is not None and dn[1] == v_reg and 0 < dn[2] < 0x1000 and dn[2] % 4 == 0:
                if noff_match is None: noff_match = (j, dn[0], dn[2])
        if noff_match is None: continue
        n_i, noff_reg, noff_off = noff_match
        list_pairs = []
        for h_i, head_reg, head_off in heads:
            for s_i, sent_reg, list_off in sents:
                if list_off + 8 != head_off or noff_off <= head_off: continue
                cmp_lo = max(h_i, s_i) + 1
                if any(words[j] & 0xffe0fc1f == 0xeb00001f and {(words[j] >> 5) & 31, (words[j] >> 16) & 31} == {head_reg, sent_reg}
                       for j in range(cmp_lo, min(n, cmp_lo + 4))):
                    list_pairs.append((head_reg, head_off, list_off))
        if len(list_pairs) != 1: continue
        head_reg, head_off, list_off = list_pairs[0]
        # Verify sub xCb, xHead, xNoff and node->next load at +8.
        sub_i = None
        for j in range(n_i + 1, min(n, n_i + 10)):
            wj = words[j]
            if wj & 0xffe0fc00 == 0xcb000000 and ((wj >> 5) & 31) == head_reg and ((wj >> 16) & 31) == noff_reg:
                sub_i = (j, wj & 31)
                break
        if sub_i is None: continue
        cb_sub_i, cb_reg = sub_i
        node_regs = {head_reg}
        has_next = False
        for j in range(cb_sub_i + 1, min(n, cb_sub_i + 10)):
            wj = words[j]
            if wj & 0xffe0fc00 == 0x8b000000 and {(wj >> 5) & 31, (wj >> 16) & 31} == {cb_reg, noff_reg}:
                node_regs.add(wj & 31)
            dl = _dec_ldr_x_imm(wj)
            if dl is not None and dl[1] in node_regs and dl[2] == 8:
                has_next = True
                break
        if not has_next: continue
        sm_hits.append((vs, view_cnt_off, views_off, list_off, head_off, noff_off))
    if len(sm_hits) != 1:
        raise MatchError(f'ScreenPicker::update at {spu_start:#x}: expected 1 intrusive-list view chain, got {len(sm_hits)}')
    view_stride, view_cnt_off, views_off, list_off, head_off, noff_off = sm_hits[0]
    return lock_fn, unlock_fn, mutex_off, view_stride, view_cnt_off, views_off, list_off, head_off, noff_off


def _adrp_global_target(img, text, idx, end_i):
    """Decode `adrp xF, page` at idx followed within 3 insns by `add xF, xF, #imm` or GOT `ldr xF, [xF, #imm]`, returning (f_reg, global_addr, next_i) or None."""
    w0 = text[idx]
    if w0 & 0x9f000000 != 0x90000000: return None
    f = w0 & 31
    if f == 31: return None
    imm = (((w0 >> 5) & 0x7ffff) << 2) | ((w0 >> 29) & 3)
    page = ((idx * 4) & ~0xfff) + (_signed(imm, 21) << 12)
    for j in range(idx + 1, min(end_i, idx + 4)):
        w1 = text[j]
        if w1 & 0xff8003ff == (0x91000000 | (f << 5) | f):   # add xF, xF, #imm
            off = (w1 >> 10) & 0xfff
            if w1 & (1 << 22): off <<= 12
            return f, page + off, j + 1
        if w1 & 0xffc003ff == (0xf9400000 | (f << 5) | f):   # ldr xF, [xF, #imm] (GOT slot)
            got = page + (((w1 >> 10) & 0xfff) << 3)
            if 0 <= got <= len(img) - 8:
                return f, struct.unpack_from('<Q', img, got)[0], j + 1
    return None


def _locate_screen_pick_finalization(module):
    """Locate all seven screen-pick finalization sites structurally across ModelComponent, ModelUnit, InstancedModel, ScreenPicker, GameModelController and PreActorModelHandle."""
    img, te, text = module.image, module.text_end, module.text
    fn_of, scan_words = locator_searches(module)

    mc_hits, mu_hits = [], []
    # The 6-instruction max(model->last_drawn_frame) loop, as (first word, word it leaves to): closed by b.ne -24, or on 1.5.0 by b.eq out; b -28.
    loops = [(at // 4 - 6, at // 4 + 1) for at in scan_words((0x54ffff41,))]
    for at in scan_words((0x17fffff9,)):
        j = at // 4 - 1
        if j >= 0 and text[j] & 0xff00001f == 0x54000000: loops.append((j - 6, j + _signed((text[j] >> 5) & 0x7ffff, 19)))
    for i, k in loops:
        if i < 0: continue
        w0, w1, w2, w3, w4, w5 = text[i], text[i + 1], text[i + 2], text[i + 3], text[i + 4], text[i + 5]
        if w0 & 0xfffffc00 != 0xf8408400: continue                        # ldr xA, [xB], #8
        a = w0 & 31
        if a == 31: continue
        if w1 != (0xf9400000 | (a << 5) | a): continue                    # ldr xA, [xA]
        if w2 != (0xb9401800 | (a << 5) | a): continue                    # ldr wA, [xA, #0x18] (last_drawn_frame)
        if w3 & 0xfffffc1f != (0x6b00001f | (a << 16)): continue          # cmp wM, wA
        m = (w3 >> 5) & 31
        if m in (31, a) or w4 != (0x1a808000 | (a << 16) | (m << 5) | m): continue   # csel wM, wM, wA, hi
        if w5 & 0xfffffc00 != 0xf1002000 or ((w5 >> 5) & 31) != (w5 & 31): continue  # subs xC, xC, #8
        bounds = fn_of(i * 4)
        if bounds is None: continue
        fn_start, fn_end = bounds
        # Advance to the frame-counter load where the loop leaves to (following one optional internal `b`).
        if not fn_start <= k * 4 < fn_end: continue
        if text[k] & 0xfc000000 == 0x14000000:
            tgt = k * 4 + _signed(text[k] & 0x3ffffff, 26) * 4
            if not fn_start <= tgt < fn_end: continue
            k = tgt // 4
        if (k + 7) * 4 > fn_end: continue
        g_addr = adrp_add_target(img, k * 4)
        if g_addr is None: continue
        f = text[k] & 31
        if f in (31, m): continue
        if text[k + 2] != (0xf9400000 | (f << 5) | f): continue           # ldr xF, [xF]
        if text[k + 3] != (0xb9400c00 | (f << 5) | f): continue           # ldr wF, [xF, #0xc] (current_frame)
        w_cmp = text[k + 4]
        if w_cmp != (0x6b00001f | (f << 16) | (m << 5)): continue         # cmp wM, wF
        w_next, w_after = text[k + 5], text[k + 6]
        targets = Function(module, fn_start, []).branch_targets()
        if w_next & 0xff00001f == 0x54000002 and w_after == 0x52800020:   # b.hs wait_bb; mov w0, #1
            wait_bb = (k + 5) * 4 + _signed((w_next >> 5) & 0x7ffff, 19) * 4
            if not fn_start <= wait_bb < fn_end: continue
            if text[wait_bb // 4] not in (0x2a1f03e0, 0x52800000): continue   # mov w0, wzr
            if (k + 5) * 4 in targets: continue
            mc_hits.append((fn_start, g_addr, ((k + 4) * 4 - fn_start, wait_bb - fn_start, m, f, int(w_cmp), int(w_next))))
        elif w_next == 0x1a9f27e0 and w_after == 0xd65f03c0:              # cset w0, lo; ret
            if (k + 5) * 4 in targets or (k + 6) * 4 in targets: continue
            mu_hits.append((fn_start, g_addr, ((k + 4) * 4 - fn_start, m, f, int(w_cmp), int(w_next))))

    if len(mc_hits) != 1:
        raise MatchError(f'{len(mc_hits)} ModelComponent::tryFinalize sites in main (need one)')
    if len(mu_hits) != 1:
        raise MatchError(f'{len(mu_hits)} ModelUnit::isRenderFinished sites in main (need one)')
    (mc_start, mc_global, mc_info), = mc_hits
    (mu_start, mu_global, mu_info), = mu_hits
    if mc_global != mu_global:
        raise MatchError(f'gsys frame counter global mismatch ({mc_global:#x} vs {mu_global:#x})')

    # Locate GameModelController::tryFinalize via its unique Camera/Compendium picker guard:
    #   ldr xA,[xG,#8]; cbz xA,skip; ldr xA,[xA]; tst xA,#1; ldr xB,[xS,#0x18]; csel xA,xA,xzr,eq; cmp xB,xA; b.ne skip; mov w0,wzr; strb wzr,[xG]
    gmc_hits, pos = [], 0
    while True:
        at = img.find(b'\x9f\x9a', pos, te)   # upper halfword of `csel xA, xA, xzr, eq` (0x9a9f0000)
        if at < 0: break
        pos = at + 1
        if at < 2 or (at - 2) % 4 != 0: continue
        i = (at - 2) // 4
        if i < 5 or i + 5 >= len(text): continue
        w_csel = text[i]
        a = w_csel & 31
        if a == 31 or w_csel != (0x9a9f0000 | (a << 5) | a): continue     # csel xA, xA, xzr, eq
        if text[i - 2] != (0xf240001f | (a << 5)): continue               # tst xA, #1
        if text[i - 3] != (0xf9400000 | (a << 5) | a): continue           # ldr xA, [xA]
        w_cbz, w_ldptr, w_ldact = text[i - 4], text[i - 5], text[i - 1]
        if w_cbz & 0xff00001f != (0xb4000000 | a): continue               # cbz xA, skip
        if w_ldptr & 0xfffffc1f != (0xf9400400 | a): continue             # ldr xA, [xG, #8]
        g = (w_ldptr >> 5) & 31
        if g in (31, a): continue
        if w_ldact & 0xfffffc00 != 0xf9400c00: continue                   # ldr xB, [xS, #0x18]
        s, b = (w_ldact >> 5) & 31, w_ldact & 31
        if s in (11, 12, 30, 31) or b in (31, a): continue
        w_cmp, w_bne = text[i + 1], text[i + 2]
        if w_cmp not in (0xeb00001f | (a << 16) | (b << 5), 0xeb00001f | (b << 16) | (a << 5)): continue
        if w_bne & 0xff00001f != 0x54000001: continue                     # b.ne skip
        skip_cbz = (i - 4) * 4 + _signed((w_cbz >> 5) & 0x7ffff, 19) * 4
        skip_bne = (i + 2) * 4 + _signed((w_bne >> 5) & 0x7ffff, 19) * 4
        if skip_cbz != skip_bne: continue
        if text[i + 3] not in (0x2a1f03e0, 0x52800000): continue          # mov w0, wzr
        if text[i + 4] != (0x3900001f | (g << 5)): continue               # strb wzr, [xG]
        bounds = fn_of(i * 4)
        if bounds is None: continue
        gmc_start, gmc_end = bounds
        if not gmc_start + 20 <= skip_bne < gmc_end - 4: continue
        si = skip_bne // 4
        w_site = text[si]
        if w_site & 0xffffffe0 != (0xf9400c00 | (s << 5)): continue       # ldr xD, [xS, #0x18]
        d = w_site & 31
        if d in (31, s): continue
        # Verify the Camera/Compendium dispatch right before skip_bne to extract SceneMgr reg and SceneRenderer offset:
        #   ldr xG, [xMgr]; ldr xG, [xG, #ren_off]; cbz xG, skip_bne; ldr xG, [xG, #cam_off]; cbnz xG, cam_guard
        w_m, w_ren, w_cz, w_cam, w_cnz = text[si - 5], text[si - 4], text[si - 3], text[si - 2], text[si - 1]
        if w_m & 0xfffffc00 != 0xf9400000 or (w_m & 31) != g: continue
        mgr_reg = (w_m >> 5) & 31
        if mgr_reg in (11, 12, 30, 31, s): continue
        if w_ren & 0xffc003ff != (0xf9400000 | (g << 5) | g): continue
        ren_off = ((w_ren >> 10) & 0xfff) << 3
        if ren_off == 0: continue
        if w_cz & 0xff00001f != (0xb4000000 | g): continue
        if (si - 3) * 4 + _signed((w_cz >> 5) & 0x7ffff, 19) * 4 != skip_bne: continue
        if w_cam & 0xffc003ff != (0xf9400000 | (g << 5) | g): continue
        if w_cnz & 0xff00001f != (0xb5000000 | g): continue
        guard_tgt = (si - 1) * 4 + _signed((w_cnz >> 5) & 0x7ffff, 19) * 4
        if not (i - 7) * 4 <= guard_tgt <= (i - 5) * 4: continue
        # Locate the SceneMgr global/GOT address loaded into mgr_reg earlier in GameModelController::tryFinalize so the shared scrub helper can address SceneMgr from any caller.
        mgr_addr = mgr_is_got = None
        for k in range(si - 6, gmc_start // 4 - 1, -1):
            wk = text[k]
            if wk & 0x9f00001f != (0x90000000 | mgr_reg): continue        # adrp xMgr, page
            imm = (((wk >> 5) & 0x7ffff) << 2) | ((wk >> 29) & 3)
            page = ((k * 4) & ~0xfff) + (_signed(imm, 21) << 12)
            for j in range(k + 1, min(si - 5, k + 4)):
                wj = text[j]
                if wj & 0xffc003ff == (0xf9400000 | (mgr_reg << 5) | mgr_reg):   # ldr xMgr, [xMgr, #got_off]
                    mgr_addr, mgr_is_got = page + (((wj >> 10) & 0xfff) << 3), True
                    break
                if wj & 0xff8003ff == (0x91000000 | (mgr_reg << 5) | mgr_reg):   # add xMgr, xMgr, #imm
                    off = (wj >> 10) & 0xfff
                    if wj & (1 << 22): off <<= 12
                    mgr_addr, mgr_is_got = page + off, False
                    break
            if mgr_addr is not None: break
        if mgr_addr is None: continue
        gmc_hits.append((gmc_start, gmc_end, (skip_bne - gmc_start, s, d, mgr_addr, mgr_is_got, ren_off, int(w_site))))

    if len(gmc_hits) != 1:
        raise MatchError(f'{len(gmc_hits)} GameModelController::tryFinalize sites in main (need one)')
    (gmc_start, gmc_end, gmc_raw), = gmc_hits

    # Locate InstancedModel::isRenderFinished (GameModelController bit-8 direct callee) checking last_drawn_frame < current_frame against mc_global.
    im_hits = []
    seen_callees = set()
    for ci in range(gmc_start // 4, gmc_end // 4):
        w = text[ci]
        if w & 0xfc000000 != 0x94000000: continue
        callee = ci * 4 + _signed(w & 0x3ffffff, 26) * 4
        if callee in seen_callees or callee not in module.functions: continue
        seen_callees.add(callee)
        ce = module.functions[callee]
        c_targets = None
        for k in range(callee // 4, ce // 4 - 5):
            dec = _adrp_global_target(img, text, k, ce // 4)
            if dec is None: continue
            f, g_addr, nxt = dec
            if g_addr != mc_global or nxt + 3 >= ce // 4: continue
            if text[nxt] != (0xf9400000 | (f << 5) | f): continue         # ldr xF, [xF]
            if text[nxt + 1] != (0xb9400c00 | (f << 5) | f): continue     # ldr wF, [xF, #0xc]
            w_cmp, w_cset = text[nxt + 2], text[nxt + 3]
            if w_cmp & 0xfffffc1f != (0x6b00001f | (f << 16)): continue   # cmp wM, wF
            m = (w_cmp >> 5) & 31
            if m in (31, f): continue
            if w_cset & 0xffffffe0 != 0x1a9f27e0: continue                # cset wR, lo
            r = w_cset & 31
            if r == 31: continue
            if c_targets is None: c_targets = Function(module, callee, []).branch_targets()
            if (nxt + 3) * 4 in c_targets: continue
            im_hits.append((callee, ((nxt + 2) * 4 - callee, m, f, r, int(w_cmp), int(w_cset))))
    if len(im_hits) != 1:
        raise MatchError(f'{len(im_hits)} InstancedModel::isRenderFinished sites called from GameModelController::tryFinalize (need one)')
    (im_start, im_info), = im_hits

    # Locate ScreenPicker::read's unique pointer-callback dispatch:
    #   ldr xA, [xC]; mov x0, xC; ldr x1, [xS, #0x10]; ldr xA, [xA, #0x18]; blr xA; ldrb wB, [xC, #8]; b ...
    spr_hits = []
    for i in range(2, len(text) - 5):
        w2 = text[i]
        if w2 & 0xfffffc1f != 0xf9400801: continue                        # ldr x1, [xS, #0x10]
        s = (w2 >> 5) & 31
        if s in (0, 1, 31): continue
        w0, w1, w3, w4, w5, w6 = text[i - 2], text[i - 1], text[i + 1], text[i + 2], text[i + 3], text[i + 4]
        if w1 & 0xffe0ffff != 0xaa0003e0: continue                        # mov x0, xC
        c = (w1 >> 16) & 31
        if c in (0, 1, 31, s): continue
        if w0 & 0xffffffe0 != (0xf9400000 | (c << 5)): continue           # ldr xA, [xC]
        a = w0 & 31
        if a in (0, 1, 31, c, s): continue
        if w3 != (0xf9400c00 | (a << 5) | a): continue                    # ldr xA, [xA, #0x18]
        if w4 != (0xd63f0000 | (a << 5)): continue                        # blr xA
        if w5 & 0xffffffe0 != (0x39402000 | (c << 5)): continue           # ldrb wB, [xC, #8]
        if w6 & 0xfc000000 != 0x14000000: continue                        # b ...
        bounds = fn_of(i * 4)
        if bounds is None: continue
        spr_hits.append((bounds[0], (i * 4 - bounds[0], s, int(w2)), i - 2, c))
    if len(spr_hits) != 1:
        raise MatchError(f'{len(spr_hits)} ScreenPicker::read pointer-callback sites in main (need one)')
    (spr_start, spr_info, spr_cb_i, spr_c), = spr_hits
    spr_end = module.functions[spr_start]
    spr_layout = _verify_screen_picker_read(module, spr_start, spr_end, spr_cb_i, spr_info[1], spr_c)
    spr_view_stride, spr_vcnt_off, spr_views_off, rbbuf_off, ub_off, stride_off, align_vt_off, tbl_off, field0_off, ptr_off = spr_layout

    # Locate ScreenPicker::registerCallback's `mov wR, #2; strb wR, [xC, #0x37]` (cb->skip_frames) right after storing slot[0] ([xC, #0x35]) and slot[1] ([xC, #0x36]) modulo [x0, #slot_cap_off].
    reg_hits = []
    for i in range(16, len(text) - 1):
        w = text[i]
        if w & 0xffffffe0 != 0x52800040: continue                          # mov wR, #2
        r = w & 31
        if r == 31: continue
        w1 = text[i + 1]
        if w1 & 0xfffffc1f != (0x3900dc00 | r): continue                   # strb wR, [xC, #0x37]
        c = (w1 >> 5) & 31
        if c == 31: continue
        bounds = fn_of(i * 4)
        if bounds is None: continue
        fn_start, fn_end = bounds
        win_lo = max(fn_start // 4, i - 18)
        win = text[win_lo:i]
        has_s0 = any(u & 0xffffffe0 == (0x3900d400 | (c << 5)) for u in win)    # strb w?, [xC, #0x35]
        s1_pos = [k for k, u in enumerate(win) if u & 0xffffffe0 == (0x3900d800 | (c << 5))]
        if not (has_s0 and s1_pos): continue
        # Verify slot[1] comes from `ldr wCap, [xSp, #slot_cap_off]; udiv wQ, wN, wCap; msub wS1, wQ, wCap, wN; strb wS1, [xC, #0x36]`.
        reg_words, reg_written = _fn_written_regs(module, fn_start, fn_end)
        sp_at = _entry_x0_regs(reg_words, reg_written)
        reg_targets = Function(module, fn_start, []).branch_targets()
        s1_idx = win_lo - fn_start // 4 + s1_pos[-1]
        s1_reg = reg_words[s1_idx] & 31
        slot_cap_off = None
        if s1_reg != 31:
            for mi in range(s1_idx - 1, max(-1, s1_idx - 6), -1):
                wm = reg_words[mi]
                if wm & 0xffe08000 != 0x1b008000 or (wm & 31) != s1_reg: continue   # msub wS1, wQ, wCap, wN
                if any(s1_reg in reg_written[k] or _is_branch_or_call(reg_words[k]) for k in range(mi + 1, s1_idx)): continue
                q_reg, cap_reg, n_reg = (wm >> 5) & 31, (wm >> 16) & 31, (wm >> 10) & 31
                if cap_reg == 31: continue
                for ui in range(mi - 1, max(-1, mi - 4), -1):
                    wu = reg_words[ui]
                    if wu & 0xffe0fc00 != 0x1ac00800: continue                      # udiv wQ, wN, wCap
                    if (wu & 31) != q_reg or ((wu >> 5) & 31) != n_reg or ((wu >> 16) & 31) != cap_reg: continue
                    if any(reg_written[k] & {q_reg, cap_reg, n_reg} or _is_branch_or_call(reg_words[k]) for k in range(ui + 1, mi)): continue
                    for ci in range(ui - 1, max(-1, ui - 6), -1):
                        if _is_branch_or_call(reg_words[ci]): break
                        dc = _dec_ldr_w_imm(reg_words[ci])
                        if dc is not None and dc[0] == cap_reg and dc[1] in sp_at[ci] and 0 < dc[2] < 0x1000:
                            if not any(fn_start + k * 4 in reg_targets for k in range(ci + 1, s1_idx + 1)):
                                slot_cap_off = dc[2]
                            break
                        if cap_reg in reg_written[ci]: break
                    if slot_cap_off is not None: break
                if slot_cap_off is not None: break
        if slot_cap_off is None: continue
        reg_hits.append((fn_start, (i * 4 - fn_start, r, int(w)), slot_cap_off))
    if len(reg_hits) != 1:
        raise MatchError(f'{len(reg_hits)} ScreenPicker::registerCallback skip_frames sites in main (need one)')
    (reg_start, reg_info, slot_cap_off), = reg_hits

    # Locate PreActorModelHandle::freeWrapper's `mov x0, xW; bl free; str xzr, [xH, #8]` right after destroying wrapper->0x30 and wrapper->8.
    fw_hits = []
    for i in range(10, len(text)):
        w = text[i]
        if w & 0xfffffc1f != 0xf900041f: continue                          # str xzr, [xH, #8]
        h = (w >> 5) & 31
        if h == 31: continue
        if text[i - 1] & 0xfc000000 != 0x94000000: continue                # bl free
        w_mov = text[i - 2]
        if w_mov & 0xffe0ffff != 0xaa0003e0: continue                      # mov x0, xW
        wr = (w_mov >> 16) & 31
        if wr in (0, 30, 31, h): continue
        if text[i - 3] & 0xfc000000 != 0x94000000: continue                # bl dtor_8
        if text[i - 4] != (0x91002000 | (wr << 5)): continue               # add x0, xW, #8
        if text[i - 5] & 0xfc000000 != 0x94000000: continue                # bl dtor_30
        if text[i - 6] != 0xaa1f03e1: continue                             # mov x1, xzr
        if text[i - 7] != (0x9100c000 | (wr << 5)): continue               # add x0, xW, #0x30
        if not any(text[k] == (0xf9400400 | (h << 5) | wr) for k in range(i - 10, i - 7)): continue   # ldr xW, [xH, #8]
        bounds = fn_of(i * 4)
        if bounds is None: continue
        fn_start, _ = bounds
        if (i - 2) * 4 in Function(module, fn_start, []).branch_targets(): continue
        fw_hits.append((fn_start, ((i - 2) * 4 - fn_start, wr, int(w_mov))))
    if len(fw_hits) != 1:
        raise MatchError(f'{len(fw_hits)} PreActorModelHandle::freeWrapper sites in main (need one)')
    (fw_start, fw_info), = fw_hits

    # Locate ScreenPicker::update (unique direct caller of ScreenPicker::read) to verify ScreenPicker layout and extract LockMutex / UnlockMutex and ScreenPickerMgr offset.
    spu_callers = []
    for i, w in enumerate(text):
        if w & 0xfc000000 != 0x94000000: continue
        if i * 4 + _signed(w & 0x3ffffff, 26) * 4 != spr_start: continue
        bounds = fn_of(i * 4)
        if bounds is not None and bounds[0] not in [b[0] for b in spu_callers]:
            spu_callers.append(bounds)
    if len(spu_callers) != 1:
        raise MatchError(f'{len(spu_callers)} ScreenPicker::update callers of ScreenPicker::read (need one)')
    (spu_start, spu_end), = spu_callers
    lock_fn, unlock_fn, mutex_off, spu_view_stride, spu_vcnt_off, spu_views_off, list_off, head_off, noff_off = _verify_screen_picker_update(module, spu_start, spu_end)
    if (spr_view_stride, spr_vcnt_off, spr_views_off) != (spu_view_stride, spu_vcnt_off, spu_views_off):
        raise MatchError(f'ScreenPicker::read/update view layout mismatch ({spr_view_stride:#x}/{spr_vcnt_off:#x}/{spr_views_off:#x} vs {spu_view_stride:#x}/{spu_vcnt_off:#x}/{spu_views_off:#x})')
    if len({spr_vcnt_off, spr_views_off, slot_cap_off, mutex_off}) != 4:
        raise MatchError(f'ScreenPicker field offset collision ({spr_vcnt_off:#x}, {spr_views_off:#x}, {slot_cap_off:#x}, {mutex_off:#x})')
    if len({ub_off, ub_off + tbl_off, rbbuf_off, stride_off, list_off, head_off, noff_off}) != 7:
        raise MatchError('ScreenPicker::View field offset collision')

    # Find ScreenPickerMgr::update (caller of ScreenPicker::update passing [x0, #8] for picker #0) and its caller loading [SceneRenderer, #spm_off].
    spm_updaters = set()
    for i, w in enumerate(text):
        if w & 0xfc000000 != 0x94000000: continue
        if i * 4 + _signed(w & 0x3ffffff, 26) * 4 != spu_start: continue
        if i >= 2 and any(u & 0xfffffc1f == 0xf9400400 for u in text[i - 2:i]):   # ldr x0, [x?, #8]
            bounds = fn_of(i * 4)
            if bounds is not None: spm_updaters.add(bounds[0])
    if len(spm_updaters) != 1:
        raise MatchError(f'{len(spm_updaters)} ScreenPickerMgr::update callers of ScreenPicker::update (need one)')
    spm_upd, = spm_updaters
    spm_offs = set()
    for i, w in enumerate(text):
        if w & 0xfc000000 != 0x94000000: continue
        if i * 4 + _signed(w & 0x3ffffff, 26) * 4 != spm_upd: continue
        for u in text[max(0, i - 3):i]:
            if u & 0xffc0001f == 0xf9400000:                              # ldr x0, [xR, #spm_off]
                off = ((u >> 10) & 0xfff) << 3
                if off > 0: spm_offs.add(off)
    if len(spm_offs) != 1:
        raise MatchError(f'{len(spm_offs)} ScreenPickerMgr offsets on SceneRenderer (need one)')
    spm_off, = spm_offs

    gmc_info = gmc_raw + (spm_off, lock_fn, unlock_fn)
    layout = (spr_view_stride, mutex_off, spr_vcnt_off, spr_views_off, list_off, head_off, noff_off,
              slot_cap_off, rbbuf_off, ub_off, stride_off, align_vt_off, tbl_off, field0_off, ptr_off)
    found = {'mc': mc_info, 'mu': mu_info, 'im': im_info, 'spr': spr_info, 'reg': reg_info, 'gmc': gmc_info, 'fw': fw_info, 'layout': layout}
    others = {
        'model unit render finished': mu_start,
        'instanced model render finished': im_start,
        'screen picker read': spr_start,
        'screen picker register callback': reg_start,
        'game model controller try finalize': gmc_start,
        'pre actor model free wrapper': fw_start,
    }
    return mc_start, found, others


def stub_screen_pick_finalization(ctx):
    """Hold model finalization 3 extra frames, consume-once ScreenPicker::read, bump skip_frames 2->3, and scrub ScreenPicker #0 callbacks and readback_buf on GameModelController and PreActorModelWrapper teardown."""
    from nso_asm import ADDI, ADRP, B, BL, BLR, CMPR, LDP, LDP_POST, LDRX, MOVX, NOP, STP, STP_PRE, STRX
    here, emit, st_site, st_put = ctx.here, ctx.emit, ctx.site, ctx.put
    mc_off, wait_off, mc_m, mc_f, mc_cmp_w, mc_bhs_w = ctx.found['mc']
    mu_off, mu_m, mu_f, mu_cmp_w, mu_cset_w = ctx.found['mu']
    im_off, im_m, im_f, im_r, im_cmp_w, im_cset_w = ctx.found['im']
    spr_off, spr_s, spr_site_w = ctx.found['spr']
    reg_off, reg_r, reg_site_w = ctx.found['reg']
    gmc_off, gmc_s, gmc_d, mgr_addr, mgr_is_got, ren_off, gmc_site_w, spm_off, lock_fn, unlock_fn = ctx.found['gmc']
    fw_off, fw_w, fw_site_w = ctx.found['fw']
    (view_stride, mutex_off, vcnt_off, views_off, list_off, head_off, noff_off,
     slot_cap_off, rbbuf_off, ub_off, stride_off, align_vt_off, tbl_off, field0_off, ptr_off) = ctx.found['layout']

    # 1. ModelComponent::tryFinalize: require max_drawn_frame + 3 < current_frame when max_drawn_frame != 0.
    mc_at, mc_wait, mc_allow = ctx.base + mc_off, ctx.base + wait_off, ctx.base + mc_off + 8
    st_site(mc_at, struct.pack('<II', mc_cmp_w, mc_bhs_w).hex())
    start = here()
    for w in (0x34000060 | mc_m,                                # cbz wM, +12 (never drawn: compare 0 vs wF)
              0x31000c00 | (mc_m << 5) | mc_m,                  # adds wM, wM, #3
              0x54000062,                                       # b.hs +12 (carry / overflow -> wait)
              0x6b00001f | (mc_f << 16) | (mc_m << 5),          # cmp wM, wF
              0x54000043):                                      # b.lo +8 (< current_frame -> allow)
        emit(w)
    emit(B(here(), mc_wait))
    emit(B(here(), mc_allow))
    st_put(mc_at, [B(mc_at, start), NOP], 'wait 3 extra frames for ScreenPicker readback before freeing model/actor')

    # 2. ModelUnit::isRenderFinished: same 3-frame margin for CrowdModel / ReplaceModel / SpecialFigure / Terrain.
    mu_base = ctx.others['model unit render finished']
    mu_at = mu_base + mu_off
    st_site(mu_at, struct.pack('<II', mu_cmp_w, mu_cset_w).hex())
    start = here()
    for w in (0x340000a0 | mu_m,                                # cbz wM, +20 (never drawn: compare 0 vs wF)
              0x31000c00 | (mu_m << 5) | mu_m,                  # adds wM, wM, #3
              0x54000063,                                       # b.lo +12 (no carry -> compare)
              0x2a1f03e0,                                       # mov w0, wzr
              0xd65f03c0,                                       # ret
              0x6b00001f | (mu_f << 16) | (mu_m << 5),          # cmp wM, wF
              0x1a9f27e0,                                       # cset w0, lo
              0xd65f03c0):                                      # ret
        emit(w)
    st_put(mu_at, [B(mu_at, start), NOP], 'wait 3 extra frames for ScreenPicker readback in ModelUnit::isRenderFinished')

    # 3. InstancedModel::isRenderFinished (GameModelController bit-8 path): same 3-frame margin.
    im_base = ctx.others['instanced model render finished']
    im_at = im_base + im_off
    st_site(im_at, struct.pack('<II', im_cmp_w, im_cset_w).hex())
    start = here()
    for w in (0x340000a0 | im_m,                                # cbz wM, +20
              0x31000c00 | (im_m << 5) | im_m,                  # adds wM, wM, #3
              0x54000063,                                       # b.lo +12
              0x2a1f03e0 | im_r):                               # mov wR, wzr
        emit(w)
    emit(B(here(), im_at + 8))
    emit(0x6b00001f | (im_f << 16) | (im_m << 5))               # cmp wM, wF
    emit(0x1a9f27e0 | im_r)                                     # cset wR, lo
    emit(B(here(), im_at + 8))
    st_put(im_at, [B(im_at, start), NOP], 'wait 3 extra frames for ScreenPicker readback in InstancedModel::isRenderFinished')

    # 4. ScreenPicker::read: zero [slot+0x10] right after loading ptr so skipped Analyze passes or late GPU writes never replay a stale pointer.
    spr_base = ctx.others['screen picker read']
    spr_at = spr_base + spr_off
    st_site(spr_at, struct.pack('<I', spr_site_w).hex())
    start = here()
    emit(LDRX(1, spr_s, 2))                                     # ldr x1, [xS, #0x10] (original)
    emit(STRX(31, spr_s, 2))                                    # str xzr, [xS, #0x10] (consume once)
    emit(B(here(), spr_at + 4))
    st_put(spr_at, [B(spr_at, start)], 'zero ScreenPicker readback pointer slot after reading so stale pointers cannot replay')

    # 5. ScreenPicker::registerCallback: initialize cb->skip_frames to 3 (not 2) so update(F1) does not read the unwritten circular-ring slot[p] before draw(F1) writes it.
    reg_base = ctx.others['screen picker register callback']
    reg_at = reg_base + reg_off
    st_site(reg_at, struct.pack('<I', reg_site_w).hex())
    st_put(reg_at, [0x52800060 | reg_r], 'initialize ScreenPicker callback skip_frames to 3 so unwritten ping-pong slot is not read on frame F1')

    # Shared AAPCS64 helper scrub_sp0(x0 = P): zero *P and, under ScreenPicker #0's mutex, clear any active callback holding P and any readback_buf slot holding P.
    scrub_sp0 = here()
    ops = [
        ('cbz64', 0, 'ret_early'),                              # cbz x0, ret_early
        STRX(31, 0, 0),                                         # str xzr, [x0] (*P = 0)
        ('adrp', 12, mgr_addr),                                 # adrp x12, page(mgr_addr)
        (LDRX(12, 12, (mgr_addr & 0xfff) // 8) if mgr_is_got else ADDI(12, 12, mgr_addr & 0xfff)),
        ('cbz64', 12, 'ret_early'),
        LDRX(12, 12, 0),                                        # ldr x12, [x12] (SceneMgr)
        ('cbz64', 12, 'ret_early'),
        LDRX(12, 12, ren_off // 8),                             # ldr x12, [x12, #ren_off] (SceneRenderer)
        ('cbz64', 12, 'ret_early'),
        LDRX(12, 12, spm_off // 8),                             # ldr x12, [x12, #spm_off] (ScreenPickerMgr)
        ('cbz64', 12, 'ret_early'),
        LDRX(12, 12, 1),                                        # ldr x12, [x12, #8] (ScreenPicker #0)
        ('cbz64', 12, 'ret_early'),
        STP_PRE(27, 30, 31, -80),
        STP(19, 20, 31, 16),
        STP(21, 22, 31, 32),
        STP(23, 24, 31, 48),
        STP(25, 26, 31, 64),
        MOVX(20, 0),                                            # x20 = P
        MOVX(21, 12),                                           # x21 = ScreenPicker #0
        ADDI(0, 21, mutex_off),                                 # &sp->mutex
        ('bl', lock_fn),
        0xb9400000 | ((vcnt_off // 4) << 10) | (21 << 5) | 27,  # ldr w27, [x21, #vcnt_off] (view_count)
        0x7100001f | (27 << 5),                                 # cmp w27, #0
        ('bcond', 0xd, 'unlock'),                               # b.le unlock
        LDRX(26, 21, views_off // 8),                           # ldr x26, [x21, #views_off] (views array)
        ('cbz64', 26, 'unlock'),
        ('label', 'view_loop'),
        # Scrub active ScreenPickCallbacks in view->list:
        ADDI(22, 26, list_off),                                 # sentinel = &view->list
        LDRX(23, 26, head_off // 8),                            # node = view->list.head
        ('cbz64', 23, 'scrub_rb'),
        CMPR(23, 22),
        ('bcond', 0x0, 'scrub_rb'),                             # b.eq scrub_rb
        0xb9800000 | ((noff_off // 4) << 10) | (26 << 5) | 24,  # ldrsw x24, [x26, #noff_off] (node_off)
        ('label', 'cb_loop'),
        0xcb000000 | (24 << 16) | (23 << 5) | 25,               # sub x25, x23, x24 (cb = node - node_off)
        LDRX(23, 23, 1),                                        # next = node->next
        0x39402000 | (25 << 5) | 8,                             # ldrb w8, [x25, #8] (cb->flags)
        ('tbz', 8, 1, 'next_cb'),                               # tbz w8, #1, next_cb
        MOVX(0, 25),
        LDRX(8, 25, 0),
        LDRX(8, 8, 2),                                          # cb->getPtr() (vtable + 0x10)
        BLR(8),
        CMPR(0, 20),                                            # getPtr() == P?
        ('bcond', 0x1, 'next_cb'),                              # b.ne next_cb
        MOVX(0, 25),
        MOVX(1, 31),                                            # NULL
        LDRX(8, 25, 0),
        LDRX(8, 8, 3),                                          # cb->setPtr(NULL) (vtable + 0x18)
        BLR(8),
        ('label', 'next_cb'),
        ('cbz64', 23, 'scrub_rb'),
        CMPR(23, 22),
        ('bcond', 0x1, 'cb_loop'),                              # b.ne cb_loop
        # Scrub all readback_buf[0..slot_count-1] slots in this view using the verified ub vtable getAlign() and member-table chain:
        ('label', 'scrub_rb'),
        0xb9400000 | ((slot_cap_off // 4) << 10) | (21 << 5) | 22,  # ldr w22, [x21, #slot_cap_off] (slot_count)
        0x7100001f | (22 << 5),                                 # cmp w22, #0
        ('bcond', 0xd, 'next_view'),                            # b.le next_view
        LDRX(23, 26, rbbuf_off // 8),                           # ldr x23, [x26, #rbbuf_off] (view->readback_buf)
        ('cbz64', 23, 'next_view'),
        0xb9400000 | ((stride_off // 4) << 10) | (26 << 5) | 24,  # ldr w24, [x26, #stride_off] (stride)
        ADDI(25, 26, ub_off),                                   # x25 = &view->ub
        LDRX(8, 25, 0),                                         # ub->vtable
        ('cbz64', 8, 'next_view'),
        LDRX(8, 8, align_vt_off // 8),                          # ub->vtable[+align_vt_off] (getAlign)
        ('cbz64', 8, 'next_view'),
        MOVX(0, 25),                                            # this = &view->ub
        BLR(8),                                                 # w0 = align
        ('cbz32', 0, 'next_view'),
        0x0b000000 | (0 << 16) | (24 << 5) | 10,                # add w10, w24, w0
        0x51000400 | (10 << 5) | 10,                            # sub w10, w10, #1
        0x4b0003e0 | (0 << 16) | 11,                            # neg w11, w0
        0x0a000000 | (11 << 16) | (10 << 5) | 10,               # and w10, w10, w11 (aligned_stride, zero-extended in x10)
        ('cbz32', 10, 'next_view'),
        LDRX(11, 25, tbl_off // 8),                             # ldr x11, [x25, #tbl_off] (member offset table)
        ('cbz64', 11, 'next_view'),
        LDRX(11, 11, 0),
        ('cbz64', 11, 'next_view'),
        0xb9400000 | ((field0_off // 4) << 10) | (11 << 5) | 11,  # ldr w11, [x11, #field0_off] (field0 offset)
        0x8b000000 | (11 << 16) | (23 << 5) | 23,               # add x23, x23, x11
        ('label', 'rb_loop'),
        LDRX(12, 23, ptr_off // 8),                             # ldr x12, [x23, #ptr_off] (slot->ptr)
        CMPR(12, 20),                                           # == P?
        ('bcond', 0x1, 'rb_next'),                              # b.ne rb_next
        STRX(31, 23, ptr_off // 8),                             # str xzr, [x23, #ptr_off]
        ('label', 'rb_next'),
        0x8b000000 | (10 << 16) | (23 << 5) | 23,               # add x23, x23, x10
        0x71000400 | (22 << 5) | 22,                            # subs w22, w22, #1
        ('bcond', 0x1, 'rb_loop'),                              # b.ne rb_loop
        ('label', 'next_view'),
        ADDI(26, 26, view_stride),                              # view += view_stride
        0x71000400 | (27 << 5) | 27,                            # subs w27, w27, #1
        ('bcond', 0x1, 'view_loop'),                            # b.ne view_loop
        ('label', 'unlock'),
        ADDI(0, 21, mutex_off),
        ('bl', unlock_fn),
        LDP(25, 26, 31, 64),
        LDP(23, 24, 31, 48),
        LDP(21, 22, 31, 32),
        LDP(19, 20, 31, 16),
        LDP_POST(27, 30, 31, 80),
        ('label', 'ret_early'),
        0xd65f03c0,                                             # ret
    ]
    labels, pc = {}, scrub_sp0
    for op in ops:
        if isinstance(op, tuple) and op[0] == 'label': labels[op[1]] = pc
        else: pc += 4
    for op in ops:
        if isinstance(op, tuple):
            kind = op[0]
            if kind == 'label': continue
            cur = here()
            if kind == 'cbz64':
                off = labels[op[2]] - cur; assert -(1 << 20) <= off < (1 << 20) and off % 4 == 0
                emit(0xb4000000 | (((off >> 2) & 0x7ffff) << 5) | op[1])
            elif kind == 'cbz32':
                off = labels[op[2]] - cur; assert -(1 << 20) <= off < (1 << 20) and off % 4 == 0
                emit(0x34000000 | (((off >> 2) & 0x7ffff) << 5) | op[1])
            elif kind == 'bcond':
                off = labels[op[2]] - cur; assert -(1 << 20) <= off < (1 << 20) and off % 4 == 0
                emit(0x54000000 | (((off >> 2) & 0x7ffff) << 5) | op[1])
            elif kind == 'tbz':
                off = labels[op[3]] - cur; assert -(1 << 15) <= off < (1 << 15) and off % 4 == 0
                emit(0x36000000 | ((op[2] & 0x1f) << 19) | (((off >> 2) & 0x3fff) << 5) | op[1])
            elif kind == 'adrp':
                emit(ADRP(op[1], cur, op[2]))
            elif kind == 'bl':
                emit(BL(cur, op[1]))
            elif kind == 'b':
                emit(B(cur, op[1]))
        else:
            emit(op)

    # 6. GameModelController::tryFinalize: scrub this->0x20 from ScreenPicker #0 callbacks and readback_buf.
    gmc_base = ctx.others['game model controller try finalize']
    gmc_at = gmc_base + gmc_off
    st_site(gmc_at, struct.pack('<I', gmc_site_w).hex())
    start = here()
    emit(LDRX(11, gmc_s, 4))                                    # ldr x11, [xS, #0x20]
    emit(0xb40000a0 | 11)                                       # cbz x11, +20 (skip call)
    emit(STP_PRE(gmc_s, 30, 31, -16))                           # stp xS, x30, [sp, #-16]!
    emit(MOVX(0, 11))                                           # mov x0, x11
    emit(BL(here(), scrub_sp0))                                 # bl scrub_sp0
    emit(LDP_POST(gmc_s, 30, 31, 16))                           # ldp xS, x30, [sp], #16
    emit(LDRX(gmc_d, gmc_s, 3))                                 # ldr xD, [xS, #0x18] (original)
    emit(B(here(), gmc_at + 4))
    st_put(gmc_at, [B(gmc_at, start)], 'clear *GameModelController->0x20 and scrub ScreenPicker #0 callbacks and readback_buf on tryFinalize')

    # 7. PreActorModelHandle::freeWrapper: scrub &wrapper->0x40 before freeing PreActorModelWrapper.
    fw_base = ctx.others['pre actor model free wrapper']
    fw_at = fw_base + fw_off
    st_site(fw_at, struct.pack('<I', fw_site_w).hex())
    start = here()
    emit(STP_PRE(fw_w, 30, 31, -16))                            # stp xW, x30, [sp, #-16]!
    emit(ADDI(0, fw_w, 0x40))                                   # add x0, xW, #0x40 (&wrapper->0x40)
    emit(BL(here(), scrub_sp0))                                 # bl scrub_sp0
    emit(LDP_POST(fw_w, 30, 31, 16))                            # ldp xW, x30, [sp], #16
    emit(MOVX(0, fw_w))                                         # mov x0, xW (original)
    emit(B(here(), fw_at + 4))
    st_put(fw_at, [B(fw_at, start)], 'clear wrapper->0x40 and scrub ScreenPicker #0 callbacks and readback_buf before freeing PreActorModelWrapper')


totk_screen_pick_finalization = {
    'name': 'screen-pick model finalization lifetime',
    'anchor': 'ModelComponent::tryFinalize max(last_drawn_frame) vs gsys frame counter',
    'others': _pick_others, 'locate': _locate_screen_pick_finalization, 'stub': stub_screen_pick_finalization,
    'reviewed': [
        {'mc': (0x84, 0x18c, 9, 8, 0x6b08013f, 0x54000822),
         'mu': (0x48, 8, 9, 0x6b09011f, 0x1a9f27e0),
         'im': (0xdc, 8, 9, 21, 0x6b09011f, 0x1a9f27f5),
         'spr': (0x1e8, 21, 0xf9400aa1),
         'reg': (0xe4, 8, 0x52800048),
         'gmc': (0x40, 0, 8, 0x395dc78, True, 0x128, 0xf9400c08, 0xb00, 0x2bb7a60, 0x2bb7a70),
         'fw': (0x40, 20, 0xaa1403e0),
         'layout': (0x158, 0x28, 0x8, 0x10, 0x120, 0x128, 0x134, 0x24, 0x98, 0x80, 0xc0, 0x28, 0x10, 0x4, 0x10)},   # Switch 1 1.4.3
        {'mc': (0x8c, 0x194, 9, 8, 0x6b08013f, 0x54000822),
         'mu': (0x48, 8, 9, 0x6b09011f, 0x1a9f27e0),
         'im': (0xdc, 8, 9, 21, 0x6b09011f, 0x1a9f27f5),
         'spr': (0x1e8, 21, 0xf9400aa1),
         'reg': (0xe4, 8, 0x52800048),
         'gmc': (0x40, 0, 8, 0x3ac0c58, True, 0x128, 0xf9400c08, 0xb00, 0x2cce540, 0x2cce550),
         'fw': (0x40, 20, 0xaa1403e0),
         'layout': (0x158, 0x28, 0x8, 0x10, 0x120, 0x128, 0x134, 0x24, 0x98, 0x80, 0xc0, 0x28, 0x10, 0x4, 0x10)},   # Switch 1 1.5.0
        {'mc': (0x88, 0x190, 9, 8, 0x6b08013f, 0x54000822),
         'mu': (0x48, 8, 9, 0x6b09011f, 0x1a9f27e0),
         'im': (0xe0, 8, 9, 21, 0x6b09011f, 0x1a9f27f5),
         'spr': (0x1ec, 21, 0xf9400aa1),
         'reg': (0xb4, 8, 0x52800048),
         'gmc': (0x44, 0, 8, 0x3aa2e30, True, 0x128, 0xf9400c08, 0xc50, 0x2c99110, 0x2c99120),
         'fw': (0x44, 20, 0xaa1403e0),
         'layout': (0x158, 0x28, 0x8, 0x10, 0x120, 0x128, 0x134, 0x24, 0x98, 0x80, 0xc0, 0x28, 0x10, 0x4, 0x10)},   # Switch 2 1.4.3
    ],
}

totk_screen_pick_finalization_binding = [{
    'what': 'screen-pick model finalization lifetime',
    'now': 'game',
    'goal': 'game',
    'purpose': 'race',
    'why': "fixes a guest use-after-free in TotK's Ultrahand/Recall ScreenPicker (issues #2155, #4232): ModelComponent::tryFinalize, ModelUnit::isRenderFinished and "
           'InstancedModel::isRenderFinished (GameModelController bit-8 path) only wait 1 frame while ScreenPicker reads GameModelController->0x20 back during frame F+2 render '
           '(consumed by BaseProcExecutor on frame F+3, and leaving the readback slot non-zero); ScreenPicker::registerCallback sets skip_frames=2 instead of 3 on unzeroed '
           'circular-ring slots so update(F1) reads the unwritten ping-pong slot; and neither GameModelController::tryFinalize nor PreActorModelHandle::freeWrapper scrubs '
           'ScreenPicker #0 callbacks and readback_buf[]; located structurally across all seven functions without fixed addresses or whole-function fingerprints; Ultrahand/Recall '
           'Analyze pick path is specific to TotK',
    'checked': 'Switch 1 1.4.3 main: all seven functions (ModelComponent::tryFinalize, ModelUnit::isRenderFinished, InstancedModel::isRenderFinished, ScreenPicker::read, '
               'ScreenPicker::registerCallback, GameModelController::tryFinalize, PreActorModelHandle::freeWrapper) located uniquely and verified by full patch_nso.py rewrite, '
               "stub disassembly, and synthetic image tests; Switch 1 1.5.0 main: the same seven, ModelComponent::tryFinalize's loop closed by b.eq out; b loop instead of b.ne loop, "
               'the other six at the same offsets in their functions and the same ScreenPicker layout, every rewritten site emulated; Switch 2 Edition 1.4.3 main (6fc84352…): '
               'all seven functions located uniquely (SceneRenderer+0xc50 for ScreenPickerMgr; GameModelController->0x20 and PreActorModelWrapper->0x40 verified by disassembly) '
               'and verified by full patch_nso.py rewrite and stub disassembly (patched Switch 2 gameplay and iOS remain untested)',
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


MATCH_CUTS = {'main': [
    # Unity 6000.0's Switch 2 FMOD backend (OutputAudioStream::init) calls GetOutputStreamState / StartOutputStream / OutputPolled::start before returning, and
    # FMOD::SystemI::init then calls OutputAudioStream::startCallback() which calls OutputPolled::start() a second time on the same OutputPolled object. Both
    # 'FMOD mixer thread's are pinned to Horizon core 1 at priority 30, so Horizon serializes them; on Darwin pthreads they race in OutputPolled::mixThread,
    # sharing one mix buffer and dropping ~50% of 1024-frame blocks in WriteOutputStream (constant 46.875 Hz static with 0 underruns; GitHub issue #4617).
    # NOPping those 7 instructions in OutputAudioStream::init matches Unity 6000.3.7f1's upstream fix (Harvest Moon: Echoes of Teradea).
    # Checked: Dave the Diver Switch 2 v1.0.5.1111 (Unity 6000.0.52f1, main+0x1e1a4ec) and Overcooked 2 Switch 2 1.0.19 (Unity 6000.0.46f1, main+0x234502c);
    # Harvest Moon: Echoes of Teradea 1.1.0 (Unity 6000.3.7f1) has no premature start in init and is cleanly skipped.
    {'name': _unity_fmod_double_start, 'locate': _locate_unity_fmod_output_stream_double_start},

    # Gust's Atelier Lydie & Suelle boot scene (original and DX) stalls in state 2 waiting on the 1.0 s "Loading System Data" banner timer when SaveLoadNX_ExecuteSystemLoad
    # finishes reading SYSTEM_DATA in under one 60 Hz frame on fast storage so the banner never opens. NOPping the timer-wait cbnz lets state 2 run dialog->Close() (a no-op
    # when unopened) and advance to state 3.
    # Checked: Atelier Lydie & Suelle DX 1.0.0 (main+0x132620) and 1.0.3 (main+0x1329b0; 5/5 Mac boots), original 1.0.0 (main+0x115fb0) and 1.0.7 (main+0x121840; 6/6 Mac boots);
    # no match on Atelier Ryza, Atelier Ryza 2, Atelier Lulua, or Layton's Mystery Journey.
    {'name': _boot_sysload_hold, 'locate': _locate_boot_sysload_hold},

    # Unity 2018's ThreadedStreamBuffer, the ring buffer every Unity worker thread is fed through (UnityGfxDeviceWorker, BatchDeleteObjects, ...), wakes a sleeping side with a Dekker
    # handshake on two words. The reader that finds nothing to read sets its "reader sleeping" flag (+0x118) with a store-release and loads the write position (+0x80) again before
    # sleeping on its semaphore; a writer stores the write position with a store-release and then checks that flag. The mirror pair: a writer short of space sets "writer sleeping"
    # (+0xd8) and loads the read position (+0x40) again, and the reader stores the read position and checks that flag. The second access of each side is a plain ldr, and AArch64
    # lets a plain load complete before an earlier store-release is visible (store → load order needs a load-acquire or a barrier), so both sides can read the old value and neither
    # wakes the other. The Switch's Cortex-A57 did not show it; on Apple cores it happened within seconds in 3 of 5 Mac runs of FINAL FANTASY CRYSTAL CHRONICLES Remastered Edition:
    # the main thread posts a command to UnityGfxDeviceWorker and waits on that command's semaphore while the worker sleeps on its own with the command in the buffer, every other
    # thread then waits on the main thread and the game never presents a frame. Each of those plain loads becomes a load-acquire (ldar), which a store-release before it orders after
    # the store: 14 of 14 runs booted and kept presenting (the game's note). The cause is in the engine's code, which the rewriter changes deliberately.
    # Checked 2026-11-09: FINAL FANTASY CRYSTAL CHRONICLES Remastered Edition 1.0.3 (Unity 2018.4.2f1) and 1.0.0, and Raging Loop 1.0.0 (Unity 2018.3.10f1).
    # Checked 2026-11-20: Untitled Goose Game 1.1.2 (Unity 2018.4.1f1) and Thronebreaker 1.0.2 (Unity 2018.4.2f1).
    # Checked 2026-12-23: Katamari Damacy REROLL 1.2 (Unity 2018.1.2f1): the same four functions with other registers, the two stack slots swapped and a spin limit of 1,000; without
    # the load-acquires it stopped before its first frame in 3 of 6 starts on an M2 Max, with them it started 4 of 4 times. The same rule finds all eight loads in R-Type Dimensions EX 1.2.0
    # (Unity 2018.1.9f1) and Bad North 2.00 (Unity 2018.4.0f1), which the earlier instruction words missed too; those two were not seen to stop.
    # Unity 2017.4 (Cuphead, AI: THE SOMNIUM FILES, RS3) and Ori 1.2.1 have other code there, cleanly skipped (MatchError).
    {'name': 'Unity 2018 ThreadedStreamBuffer: load-acquires after its store-releases',
     'locate': locate_unity_2018_threaded_stream_buffer},

    # REDengine 3 (The Witcher 3: Wild Hunt) reserves a 48 GiB address region in DT_INIT_ARRAY[0] without checking the result, then bumps four sub-ranges sequentially out of it:
    # 8 GiB for the small-block slab allocator (which pre-commits exactly 340 x 1 MiB slabs = 340 MiB once and recycles them), 32 GiB for the main TLSF heap (initial commit
    # 0x6e900000 = 1.7275 GiB, growing in 4 MiB steps, TLSF table sized dynamically from end - start), 33.7 MiB (0x21b0000) for a fixed TLSF pool, and 40 MiB for a 2 x 20 MiB pool.
    # Nothing places fixed offsets inside the 48 GiB region. On iOS without the extended-virtual-addressing entitlement, the 48 GiB reservation fails and the first 1 MiB commit
    # traps with 0xe03. Shrinking the reservation to 2.75 GiB (384 MiB small-block + 2.25 GiB TLSF + 73.7 MiB fixed pools = 2.697 GiB) leaves >530 MiB of TLSF growth headroom
    # (more than the Switch's 3.21 GiB app pool can physically commit beside the fixed and GPU pools) and ~615 MiB of room for separate regions inside the standard 4.375 GiB iPhone
    # alias region. Marked alias_only so the Mac loader restores the original 48 / 8 / 32 GiB instructions under its 64 GiB alias region (GitHub issue #3384).
    # Motor / id Tech 7+ on Switch 2 ("Kiwi") ships pre-baked compressed NVIDIA hardware BVH BLASes (r_accelerationStructureEnableOfflineKiwi=1),
    # decompressed on CPU and relocated via nvnCommandBufferRelocateAccelerationStructure. Opaque NVIDIA BVH blobs cannot run on Apple Silicon Metal GPUs;
    # forcing the CVar's GetBool() readers to 0 falls back to the engine's own runtime nvnCommandBufferBuildAccelerationStructures path from model geometry.
    {'name': 'Motor/id Tech offline NVIDIA BLAS disable (build Metal BLASes at runtime)',
     'locate': _locate_idtech_offline_blas},

    {'name': 'REDengine 3 virtual address reservation: 48 GiB → 2.75 GiB for iOS alias region',
     'alias_only': True,
     'locate': _locate_redengine_va_reserve},

    # Snowdrop's memory-system startup in Mario + Rabbids Sparks of Hope (main+0x94260 in 1.6.2225577, main+0x940b0 in 1.0.2011220) reserves a pool of
    # 4,194,304 272-byte slots (1.0625 GiB) before Snowdrop's three-pool page allocator runs. No code allocates from it (only startup and teardown reference
    # the pool, and gameplay commits none of it), yet inside an iPhone's 4.375 GiB alias region it pushes Snowdrop's 3.75 GiB three-pool reservation past the
    # end of the alias region (4.88 GiB total at static init, crashing at main+0x164990 before nnMain, GitHub issue #1635; and with a 3 GiB layout, starving
    # UI node contexts of address space, GitHub issue #483). Shrinking it to 65,536 slots (17 MiB) keeps the pool intact while leaving headroom for the three
    # page pools and UI contexts across updates and regional SKUs. Marked alias_only so 64 GiB Mac hosts restore the original instruction at load.
    {'name': 'Snowdrop unused 272-byte slot pool: 4,194,304 → 65,536 slots for iOS alias region',
     'alias_only': True,
     'locate': _locate_snowdrop_unused_slot_pool},

    # Monolith creates several ml::Memory::Region heaps (including CloudData and LayerData) through Region::create's wrapper with isThreadSafe=0 (w3=wzr) and immediately
    # queues concurrent async DevFileThread loads into them. On Switch all four DevFileThread workers share Core 1 at equal priority 46 so mspace_malloc never overlaps; on
    # nxnative they run on separate cores, corrupting CloudData's dlmalloc treebin at startup, shd_cloud.wishp for a delayed CLD_MDL_CALC null dereference, or LayerData's
    # shader/texture buffers for a FlushDataCache SIGBUS (GitHub issue #796; 9/25 unpatched XCDE 1.1.2 Mac boots crashed → 0/30 patched). Checked offline on Xenoblade
    # Chronicles: Definitive Edition 1.1.2 (main+0x6f6758) and Xenoblade Chronicles 2: Torna 1.0.0 (main+0x893c20) and 2.0.1 (main+0x6e8eec).
    # Switch 2 Monolith builds (Xenoblade Chronicles 2 – Nintendo Switch 2 Edition 3.0.1, main+0xbd8a6c and main+0xbd8470) strip all region debug names, expand Region::create
    # for the 60 GB virtual allocator, and have 15+ unlocked callers call Region::create_impl directly; implementation 2 anchors on /monolib/shader/cloud/shd_cloud.wishp and
    # enables bit 1 in both Region::create_impl and Region::register atomically.
    {'name': 'Monolith ml::Memory::Region: enable recursive mutex for concurrent DevFileThread loads',
     'locate': locate_monolith_region_lock},
    {'name': 'Monolith ml::Memory::Region: enable recursive mutex for concurrent DevFileThread loads',
     'locate': locate_monolith_region_lock_s2},
]}


MATCH_STUBS = {'main': [
    {'name': 'Unreal movie end marker timing',
     'anchor': 'UE4 Switch movie::Decoder::AcquireOutputBufferIndex handler with shared video interval and EOS check',
     'locate': _locate_unreal_movie_end_marker,
     'stub': unreal_movie_end_marker,
     'reviewed': [
         {'site_off': 0x78, 'raw_off': 0x70, 'flags_sp': 0xc, 'scratch_reg': 9, 'site_word': 0x3954daa9},  # Travis Strikes Again 0.1 & 1.2.1
     ]},
    {'name': 'Saber visibility barrier',
     'anchor': 'Saber visibility pass-6/0/2/3 dispatches and NVN command-buffer barrier GOT',
     'locate': _locate_saber_visibility_barrier,
     'stub': saber_visibility_barrier,
     'others': ['direct', 'indirect', 'barrier'],
     'reviewed': [
         {'clear_off': 0x40c, 'pass0_off': 0x44c, 'test_off': 0x4b8, 'renderer_off': 0x638, 'barrier_off': 0x70},  # WWZ 1.0.8
         {'clear_off': 0x40c, 'pass0_off': 0x44c, 'test_off': 0x4b8, 'renderer_off': 0xe68, 'barrier_off': 0x70},  # WWZ 1.0.0
     ]},
    {'name': 'id Tech adaptive gameplay present interval',
     'anchor': 'id Tech 6 CVar GOTs (r_swapInterval, com_fixedTic, com_adaptiveTick) and idSessionLocal::GetState',
     'locate': _locate_idtech_adaptive_present,
     'stub': idtech_adaptive_present,
     'others': ['clock', 'session getter'],
     'reviewed': [
         {
             'site_off': 0xf4, 'orig_word': 'e8031f32', 'tst_word': 0x7200029f,
             'r_floor': 8, 'r_req': 9, 'r_flag': 20, 'scratch': (10, 11, 12),
             'fixed_tic': 0x4882c78, 'adaptive_tick': 0x48817d8, 'session': 0x487c830, 'timing': 0x487cad0,
             'cvar_val_off': 0x30, 'timing_flag_off': 0x24, 'vtable_off': 0x60, 'state_off': 0xf0, 'live_play': 20,
         },  # DOOM (2016) 1.4.1
     ]},
    {'name': 'id Tech immediate adaptive tick scale',
     'anchor': 'id Tech 6 com_adaptiveTickMaxHz microsecond immediate ticker and 0.96f fmadd literal',
     'locate': _locate_idtech_immediate_tick_scale,
     'stub': idtech_immediate_tick_scale,
     'reviewed': [
         {'site_off': 0x78, 'orig_word': '013d4ebd', 's_reg': 1},  # DOOM (2016) 1.4.1
         {'site_off': 0xac, 'orig_word': '22194bbd', 's_reg': 2},  # DOOM (2016) 1.0
     ]},
    {'name': 'gsys ModelResource command pool request rounded to backing pool size',
     'anchor': 'gsys::ModelResource::create +0x203 align-4 command-pool alloc -> GPUMemBlockBase::allocImpl -> agl::GPUMemMgr::alloc',
     'locate': _locate_gsys_model_cmd_pool,
     'stub': gsys_model_cmd_pool_round,
     'others': ['GPUMemBlockBase::allocImpl', 'GPUMemMgr::alloc'],
     'reviewed': [
         {'site_off': 0xc1c, 'src_reg': 8, 'adrp_off': 0x2c, 'ldr_off': 0x34, 'flags_off': 0x80, 'min_pool_off': 0x78},  # BotW 1.9.0
     ]},
    {'name': 'KTGL compressed stream parallel inflate batching',
     'anchor': 'KTGL unbatched 16 KiB parallel compressed-stream inflate reader',
     'locate': _locate_ktgl_batch_inflate_tasks,
     'stub': ktgl_batch_inflate_tasks,
     'reviewed': [
         {'cap_off': 0x84, 'loop_off': 0x140, 'next_off': 0x2a0, 'r_chunks': 26, 'r_rem': 24, 'r_total': 23, 'r_done': 19, 'loop_word': '981a60f9'},  # Hyrule Warriors: Age of Imprisonment v0 / v196608
     ]},
    {'name': 'KIDS resource scheduler read-ahead heap reserve',
     'anchor': 'KIDSResourceScheduler async read-ahead atomic limit check and heap->Allocate(vtable +0x30)',
     'locate': _locate_ktgl_kids_read_ahead,
     'stub': ktgl_kids_read_ahead_reserve,
     'reviewed': [
         {'call_off': 0x26c, 'alloc_reg': 8},  # Hyrule Warriors: Age of Calamity 1.4.1 (v458752)
         {'call_off': 0x168, 'alloc_reg': 8},  # Atelier Yumia v0 / v327680
         {'call_off': 0x164, 'alloc_reg': 8},  # DYNASTY WARRIORS: ORIGINS v0
         {'call_off': 0x144, 'alloc_reg': 8},  # Wo Long: Fallen Dynasty Complete Edition v0
     ]},
    {'name': 'KTGL texture upload buffer OOM retry',
     'anchor': 'KTGL NVN upload buffer allocation (size + 0x1c8, pool flags 0x22) and nn::os::SleepThread PLT',
     'locate': _locate_ktgl_upload_buffer,
     'others': ('SleepThread',),
     'stub': ktgl_upload_buffer_retry,
     'reviewed': [
         {'call_off': 0x118, 'alloc_reg': 8},  # Hyrule Warriors: Age of Calamity 1.4.1 (v458752)
         {'call_off': 0xac, 'alloc_reg': 8},   # Atelier Lydie & Suelle DX v0 / v196608
         {'call_off': 0xb8, 'alloc_reg': 8},   # Atelier Yumia v0 / v327680
         {'call_off': 0xbc, 'alloc_reg': 8},   # DYNASTY WARRIORS: ORIGINS v0
         {'call_off': 0xc8, 'alloc_reg': 9},   # Wo Long: Fallen Dynasty Complete Edition v0
     ]},
    {'name': 'HAL Basil BaseSystem initialization precedes Info setup',
     'anchor': 'HAL Basil Parallel.Manager Add/ExecuteAndWait registration hashes, task runner, and UiSys.Master OnSetup',
     'locate': _locate_hal_basil_init,
     'stub': hal_basil_initialize_base_system,
     'others': ['execute and wait', 'task runner', 'create master', 'ui onsetup'],
     'scratch': 128,
     'reviewed': [
         {'args_offset': 0x80, 'add_prologue': 'ff0302d1', 'execute_prologue': 'f657bda9', 'runner_prologue': 'ff4307d1', 'onsetup_call_off': 0x98},  # Kirby and the Forgotten Land
         {'args_offset': 0x88, 'add_prologue': 'ff0302d1', 'execute_prologue': 'fd7bbda9', 'runner_prologue': 'ff4307d1', 'onsetup_call_off': 0x98},  # Kirby's Dream Buffet / RTDLD
     ]},
    {'name': 'Unity renderer cleanup after culling',
     'anchor': 'Unity 2019.3 SRP render-cameras wrapper, cleanup_frame cull-results array, and fence drain',
     'locate': _locate_unity_renderer_cleanup,
     'stub': unity_wait_before_renderer_release,
     'others': ['render cameras', 'release renderers', 'cleanup frame', 'free cull results', 'destroy cull state', 'wait for culling'],
     'reviewed': [
         {'render_call_off': 0x14, 'arr_off': 0x10138, 'cnt_off': 0x10148},  # Fitness Boxing 2 1.0.0 & 1.2.0 (2019.3.2f1), Cultist Simulator (2019.3.15f1)
     ]},
    {'name': 'Anvil indirect culling count barrier',
     'anchor': 'FillBatchInstanceBufferLayout clear binder and cull binder in Anvil culling pass',
     'locate': _locate_anvil_indirect_count_barrier,
     'stub': anvil_indirect_count_barrier,
     'others': ('clear', 'cull'),
     'reviewed': [
         {'clear_call': 0x4c, 'cull_call': 0x7c, 'ctx_reg': 19, 'cmd_off': 0x258, 'cbuf_off': 0x18, 'barrier': 0x8c53978},  # Immortals Fenyx Rising 1.3.4
     ]},
    {'name': 'REDengine 3 luminance histogram clear barrier',
     'anchor': 'REDengine 3 4.04 ClearBuffer helper and nvnCommandBufferBarrier(0x21) tail-call wrapper',
     'locate': _locate_redengine_histogram_clear_barrier_404,
     'stub': redengine_histogram_clear_barrier_404,
     'others': ('barrier',),
     'reviewed': [
         {'ret_off': 0xb8},  # The Witcher 3: Wild Hunt 4.04b (0100E67012924000 v262144)
     ]},
    {'name': 'REDengine 3 luminance histogram clear barrier',
     'anchor': 'REDengine 3.x inlined histogram fill dispatch and post-fill nvnCommandBufferBarrier(0x21)',
     'locate': _locate_redengine_histogram_clear_barrier_3x,
     'stub': redengine_histogram_clear_barrier_37,
     'reviewed': [
         {'fill_off': 0x6f4, 'dev_off': 0x708, 'lookup_off': 0x798, 'barrier_off': 0x7c0,
          'lookup': (0x5286e309, 0x72a00029, 0x52845e0a, 0xb8696909, 0x51000529, 0x9baa2128, 0x529e6c09, 0x72a00ec9, 0xf8696908)},
     ]},
    {'name': 'Snowdrop luminance histogram clear barrier',
     'anchor': 'Gfx_Histogram::Compute histogram_compute_clear -> histogram_compute dispatch pair and NVN barrier GOT',
     'locate': _locate_snowdrop_histogram_clear_barrier,
     'stub': snowdrop_histogram_clear_barrier,
     'reviewed': [
         {'clear_call': 0x1a4, 'fill_call': 0x1f4, 'ctx_reg': 20, 'disp_reg': 8, 'fill_disp_reg': 8,
          'cbuf_off': 0x2828, 'bar_got': 0x73b98ac},  # Mario + Rabbids Sparks of Hope 1.6.2225577 (v393216)
         {'clear_call': 0x1a4, 'fill_call': 0x1f4, 'ctx_reg': 20, 'disp_reg': 8, 'fill_disp_reg': 8,
          'cbuf_off': 0x2828, 'bar_got': 0x6af55e4},  # Mario + Rabbids Sparks of Hope 1.0.2011220 (v0)
     ]},
]}
