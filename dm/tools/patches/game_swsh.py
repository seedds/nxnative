"""Shared Pokémon Sword & Shield 60 Hz scheduler, UI/battle timing, and path-lifetime patches."""

import bisect
import struct

import nso_asm
from loader_census import adrp, got_values, ldr64
from nso_match import Function, MatchError, _pc_relative, _relative, _signed, adrp_add_target, locator_searches

from .common import (
    _bl_target,
    _dec_add_x_imm,
    _dec_ldr_x_pre,
    _dec_mov_x,
    _entry_x0_regs,
    _fn_written_regs,
    _is_branch_or_ret,
    _reg_num,
)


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
