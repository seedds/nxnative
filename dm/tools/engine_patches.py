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
import snowdrop_pools
from loader_census import adrp, got_values, ldr64
from monolith_fps import locate_interval_setter, setter_current_got_offsets
from nso_match import Function, MatchError, _pc_relative, _relative, _signed, adrp_add_target, locator_searches


def _locate_idtech_offline_blas(module):
    """Disable Switch 2 pre-baked NVIDIA BVH BLASes (r_accelerationStructureEnableOfflineKiwi) so Motor / id Tech builds Metal BLASes at runtime."""
    marker = b'r_accelerationStructureEnableOfflineKiwi\x00'
    pos = module.image.find(marker)
    if pos < 0:
        raise MatchError('not a Motor/id Tech Switch 2 binary (no r_accelerationStructureEnableOfflineKiwi)')
    if module.image.find(marker, pos + 1) >= 0:
        raise MatchError('multiple r_accelerationStructureEnableOfflineKiwi strings')

    ws = module.text
    fn_of, _ = locator_searches(module)
    targets_cache = {}

    def fn_targets(fn_start):
        got = targets_cache.get(fn_start)
        if got is None:
            got = Function(module, fn_start, []).branch_targets()
            targets_cache[fn_start] = got
        return got

    def writes_or_breaks(word_idx, reg):
        """True if ws[word_idx] cannot preserve `reg` on fall-through (clobbers `reg`, calls, jumps unconditionally, or is undecodable)."""
        w = ws[word_idx]
        if _is_branch_or_ret(w):
            if (w & 0xff000010) != 0x54000000 and (w & 0x7e000000) not in (0x34000000, 0x36000000):
                return True
        insns = list(module.md.disasm(struct.pack('<I', w), word_idx * 4))
        if len(insns) != 1:
            return True
        op = insns[0]
        if op.mnemonic in (
            'b', 'bl', 'br', 'blr', 'braa', 'brab', 'braaz', 'brabz',
            'blraa', 'blrab', 'blraaz', 'blrabz', 'ret', 'retaa', 'retab',
            'svc', 'hvc', 'smc', 'brk', 'hlt', 'udf',
        ):
            return True
        try:
            _, w_ids = op.regs_access()
        except Exception:
            return True
        return any(_reg_num(op.reg_name(r)) == reg for r in w_ids)

    # Find idCVar::Init(x0=&cvar, x1="r_accelerationStructureEnableOfflineKiwi", ...) to recover the CVar's global address.
    cvar_addrs = set()
    str_page, str_off = pos & ~0xfff, pos & 0xfff
    for idx, w in enumerate(ws):
        page = adrp(w, idx * 4)
        if page is None or page[1] != str_page or page[0] == 31 or idx + 1 >= len(ws):
            continue
        r_str = page[0]
        w1 = ws[idx + 1]
        if (w1 & 0xffc003ff) != (0x91000000 | (r_str << 5) | 1) or ((w1 >> 10) & 0xfff) != str_off:
            continue
        bounds = fn_of(idx * 4)
        fn_lo, fn_hi = (bounds[0] // 4, bounds[1] // 4) if bounds is not None else (0, len(ws))
        targets = fn_targets(bounds[0]) if bounds is not None else ()
        if idx + 1 >= fn_hi or (idx + 1) * 4 in targets:
            continue
        # Look nearby (within 8 instructions before/after, same call setup) for adrp xR + add x0, xR, #imm computing &cvar.
        lo = max(fn_lo, idx - 8)
        hi = min(fn_hi - 1, idx + 8)
        for j in range(lo, hi):
            p0 = adrp(ws[j], j * 4)
            if p0 is None or p0[0] == 31:
                continue
            r0, pg0 = p0
            for k in range(j + 1, min(fn_hi, j + 5)):
                if k * 4 in targets:
                    break
                wk = ws[k]
                if (wk & 0xffc003ff) == (0x91000000 | (r0 << 5) | 0):
                    span_lo, span_hi = min(j, idx), max(k, idx + 1)
                    if not any(
                        (m > span_lo and m * 4 in targets)
                        or (m > k and writes_or_breaks(m, 0))
                        or (m > idx + 1 and writes_or_breaks(m, 1))
                        for m in range(span_lo, span_hi + 1)
                    ):
                        cvar_addrs.add(pg0 + ((wk >> 10) & 0xfff))
                    break
                if writes_or_breaks(k, r0):
                    break

    if len(cvar_addrs) != 1:
        raise MatchError(f'expected 1 r_accelerationStructureEnableOfflineKiwi CVar address, found {len(cvar_addrs)}')
    cvar_addr = next(iter(cvar_addrs))
    cvar_page, cvar_off = cvar_addr & ~0xfff, cvar_addr & 0xfff

    # Locate every CVar::GetBool() site: adrp xR, #cvar_page ... ldr xR, [xR, #cvar_off] ... ldr wR, [xR, #8] ; cbz/cbnz wR
    by_fn = {}
    for idx, w in enumerate(ws):
        p = adrp(w, idx * 4)
        if p is None or p[1] != cvar_page or p[0] == 31:
            continue
        reg = p[0]
        bounds = fn_of(idx * 4)
        fn_end_i = bounds[1] // 4 if bounds is not None else len(ws)
        targets = fn_targets(bounds[0]) if bounds is not None else ()
        ldr_idx = None
        for k in range(idx + 1, min(fn_end_i, idx + 6)):
            if k * 4 in targets:
                break
            ld = ldr64(ws[k])
            if ld is not None and ld[0] == reg and ld[1] == reg and ld[2] == cvar_off:
                ldr_idx = k
                break
            if writes_or_breaks(k, reg):
                break
        if ldr_idx is None:
            continue
        # Match ldr wR, [xR, #8] (0xb9400800 | (reg << 5) | reg) followed by cbz/cbnz wR.
        want_ldr32 = 0xb9400800 | (reg << 5) | reg
        val_idx = None
        for k in range(ldr_idx + 1, min(fn_end_i, ldr_idx + 5)):
            if k * 4 in targets:
                break
            if ws[k] == want_ldr32:
                val_idx = k
                break
            if writes_or_breaks(k, reg):
                break
        if val_idx is None or val_idx + 1 >= fn_end_i:
            continue
        br = ws[val_idx + 1]
        if (br & 0xfe00001f) != (0x34000000 | reg):  # cbz / cbnz wR
            continue
        if bounds is None:
            if fn_of(val_idx * 4) is not None:
                continue
            raise MatchError(f'r_accelerationStructureEnableOfflineKiwi read at {val_idx * 4:#x} outside any function')
        fn = bounds[0]
        mov0 = 0x52800000 | reg  # mov wR, #0
        by_fn.setdefault(fn, []).append((
            val_idx * 4 - fn,
            struct.pack('<I', want_ldr32).hex(),
            struct.pack('<I', mov0).hex(),
            f'Motor/id Tech offline BLAS disable (r_accelerationStructureEnableOfflineKiwi): ldr w{reg},[x{reg},#8] → mov w{reg},#0',
        ))

    if not by_fn:
        raise MatchError('found r_accelerationStructureEnableOfflineKiwi CVar but 0 GetBool() readers')
    return sorted(by_fn.items())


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


def _reg_num(name):
    if name in ('fp', 'x29', 'w29'): return 29
    if name in ('lr', 'x30', 'w30'): return 30
    if len(name) >= 2 and name[0] in ('x', 'w') and name[1:].isdigit():
        n = int(name[1:])
        if 0 <= n <= 30: return n
    return None


def _fn_written_regs(module, start, end):
    """Return (words, written_sets) for [start:end], treating bl/blr as clobbering x0..x18 and x30."""
    code = bytes(module.image[start:end])
    words = list(struct.unpack('<' + 'I' * (len(code) // 4), code))
    insns = list(module.md.disasm(code, start))
    if len(insns) * 4 != len(code):
        raise MatchError(f'undecodable instruction in function at {start:#x}')
    written = []
    for ins in insns:
        out = set()
        if ins.mnemonic in ('bl', 'blr'):
            out.update(range(19))
            out.add(30)
        _, ws = ins.regs_access()
        for r in ws:
            n = _reg_num(ins.reg_name(r))
            if n is not None: out.add(n)
        written.append(out)
    return words, written


def _dec_ldr_x_imm(w):
    if w & 0xffc00000 == 0xf9400000: return w & 31, (w >> 5) & 31, ((w >> 10) & 0xfff) * 8
    return None


def _dec_ldr_w_imm(w):
    if w & 0xffc00000 == 0xb9400000: return w & 31, (w >> 5) & 31, ((w >> 10) & 0xfff) * 4
    return None


def _dec_ldrsw_imm(w):
    if w & 0xffc00000 == 0xb9800000: return w & 31, (w >> 5) & 31, ((w >> 10) & 0xfff) * 4
    return None


def _dec_ldr_x_pre(w):
    if w & 0xffe00c00 == 0xf8400c00: return w & 31, (w >> 5) & 31, _signed((w >> 12) & 0x1ff, 9)
    return None


def _dec_ldr_w_pre(w):
    if w & 0xffe00c00 == 0xb8400c00: return w & 31, (w >> 5) & 31, _signed((w >> 12) & 0x1ff, 9)
    return None


def _dec_add_x_imm(w):
    if w & 0xff800000 == 0x91000000:
        imm = (w >> 10) & 0xfff
        if w & (1 << 22): imm <<= 12
        return w & 31, (w >> 5) & 31, imm
    return None


def _dec_mov_x(w):
    if w & 0xffe0ffe0 == 0xaa0003e0 and (w & 31) != 31: return w & 31, (w >> 16) & 31
    return None


def _dec_mov_w(w):
    if w & 0xffe0ffe0 == 0x2a0003e0: return w & 31, (w >> 16) & 31
    return None


def _dec_movz_w(w):
    if w & 0xffe00000 == 0x52800000: return w & 31, (w >> 5) & 0xffff
    return None


def _dec_smaddl(w):
    if w & 0xffe08000 == 0x9b200000: return w & 31, (w >> 5) & 31, (w >> 16) & 31, (w >> 10) & 31
    return None


def _dec_umaddl(w):
    if w & 0xffe08000 == 0x9ba00000: return w & 31, (w >> 5) & 31, (w >> 16) & 31, (w >> 10) & 31
    return None


def _is_branch_or_call(w):
    return (w & 0x7c000000 == 0x14000000           # b / bl
            or w & 0xff000010 == 0x54000000        # b.cond
            or w & 0x7e000000 == 0x34000000        # cbz / cbnz
            or w & 0x7e000000 == 0x36000000        # tbz / tbnz
            or w & 0xfffffc1f == 0xd63f0000        # blr
            or w & 0xfffffc1f == 0xd61f0000        # br
            or w & 0xfffffc1f == 0xd65f0000)       # ret


def _entry_x0_regs(words, written):
    """Return per-instruction sets of GP registers guaranteed to hold entry x0 before each instruction executes."""
    n = len(words)
    if n == 0: return []
    in_sets: list[frozenset[int] | None] = [None] * n
    in_sets[0] = frozenset((0,))
    work = [0]
    has_ind_br = False

    def run():
        nonlocal has_ind_br
        while work:
            k = work.pop()
            cur = in_sets[k]
            assert cur is not None
            w = words[k]
            mv = _dec_mov_x(w)
            if mv is not None and mv[0] != 31 and mv[1] in cur:
                out = cur | {mv[0]}
            else:
                out = cur - written[k]
            if w & 0xfc000000 == 0x14000000:                         # b target
                tgt = k + _signed(w & 0x3ffffff, 26)
                succs = (tgt,) if 0 <= tgt < n else ()
            elif w & 0xfffffc1f == 0xd61f0000:                       # br xN (jump table or tail call)
                has_ind_br = True
                succs = ()
            elif w & 0xfffffc1f == 0xd65f0000 or w & 0xffe0001f == 0xd4200000:   # ret / brk
                succs = ()
            elif w & 0xff000010 == 0x54000000 or w & 0x7e000000 == 0x34000000:   # b.cond / cbz / cbnz
                tgt = k + _signed((w >> 5) & 0x7ffff, 19)
                succs = tuple(s for s in (k + 1, tgt) if 0 <= s < n)
            elif w & 0x7e000000 == 0x36000000:                       # tbz / tbnz
                tgt = k + _signed((w >> 5) & 0x3fff, 14)
                succs = tuple(s for s in (k + 1, tgt) if 0 <= s < n)
            else:
                succs = (k + 1,) if k + 1 < n else ()
            for s in succs:
                prev = in_sets[s]
                nxt = out if prev is None else (prev & out)
                if nxt != prev:
                    in_sets[s] = nxt
                    work.append(s)

    run()
    if has_ind_br:
        # Any otherwise-unreachable block could be a jump-table target; propagate empty entry state from it.
        for k in range(n):
            if in_sets[k] is None:
                in_sets[k] = frozenset()
                work.append(k)
        run()
    return [s if s is not None else frozenset() for s in in_sets]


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


def _find_cstring(image, text_end, text):
    """Unique offset of NUL-terminated ASCII string `text` at or after text_end."""
    needle = text + b'\0'
    hits = []
    pos = text_end
    while True:
        idx = image.find(needle, pos)
        if idx < 0:
            break
        if idx == text_end or image[idx - 1] == 0:
            hits.append(idx)
        pos = idx + 1
    if len(hits) != 1:
        raise MatchError(f'{len(hits)} {text.decode("ascii")!r} strings (need exactly one)')
    return hits[0]


def _bl_target(w, pc):
    if (w & 0xfc000000) != 0x94000000:
        return None
    imm = w & 0x3ffffff
    if imm & (1 << 25):
        imm -= 1 << 26
    return pc + imm * 4


def _is_branch_or_ret(w):
    if (w & 0x7c000000) == 0x14000000:  # b / bl
        return True
    if (w & 0xff000010) == 0x54000000:  # b.cond
        return True
    if (w & 0x7e000000) in (0x34000000, 0x36000000):  # cbz/cbnz/tbz/tbnz
        return True
    if w in (0xd65f03c0, 0xd65f0bff, 0xd65f0fff):  # ret / retaa / retab
        return True
    return (w & 0xfffffc1f) in (0xd61f0000, 0xd63f0000)  # br / blr


def _find_string_refs(words, start_word, end_word, target_va, dst_reg=None):
    """[(start_pc, end_pc), ...] loading target_va via adrp+add or adr (optionally constrained to dst_reg)."""
    page, lo = target_va & ~0xfff, target_va & 0xfff
    refs = []
    for i in range(start_word, end_word):
        w = words[i]
        pc = i * 4
        if (w & 0x9f000000) == 0x10000000:  # adr xD, imm
            immlo = (w >> 29) & 3
            immhi = (w >> 5) & 0x7ffff
            imm = (immhi << 2) | immlo
            if imm & (1 << 20):
                imm -= 1 << 21
            if pc + imm == target_va and (dst_reg is None or (w & 31) == dst_reg):
                refs.append((pc, pc))
            continue
        p = adrp(w, pc)
        if p is None or p[1] != page:
            continue
        rd = p[0]
        for j in range(i + 1, min(i + 9, end_word)):
            u = words[j]
            if ((u & 0xffc00000) == 0x91000000 and ((u >> 5) & 31) == rd
                    and ((u >> 10) & 0xfff) == lo and (dst_reg is None or (u & 31) == dst_reg)):
                refs.append((pc, j * 4))
                break
            # Stop at direct branches / calls or overwrites of the base register.
            if _is_branch_or_ret(u):
                break
            if adrp(u, j * 4) is not None and (u & 31) == rd:
                break
    return refs


def _find_x2_string_refs(words, start_word, end_word, target_va):
    """[(adrp_pc, add_pc), ...] for adrp xR, page; ... add x2, xR, #lo loading target_va into x2."""
    return _find_string_refs(words, start_word, end_word, target_va, dst_reg=2)


def locate_monolith_region_lock(module):
    """Enable the recursive mutex on Monolith's ml::Memory::Region heaps.

    Monolith creates several regions (including CloudData and LayerData) through its
    Region::create wrapper with isThreadSafe=0 (w3=wzr), then immediately queues multiple
    concurrent async DevFileThread loads into them (five cloud assets into CloudData;
    shd_layout.wishp, layer_lut.witx and lay_noise.witx into LayerData). On Horizon OS
    all four DevFileThread workers share Core 1 at equal priority 46 and never preempt
    each other during mspace_malloc; on nxnative they run on separate cores and corrupt
    dlmalloc's treebin or loaded buffers (GitHub issue #796; 9/25 unpatched XCDE 1.1.2
    Mac boots crashed: 2/25 in CloudData mspace_malloc, 7/25 in LayerData FlushDataCache).
    Every ml::Memory::Region slot already initializes its recursive nn::os::MutexType, so
    rewriting `and w3, w3, #1` to `mov w3, #1` in Region::create's wrapper serializes
    Region::allocate and Region::free across all regions created through it (0/30 crashes).
    """
    img, text_end = module.image, module.text_end
    data_va = _find_cstring(img, text_end, b'CloudData')
    top_va = _find_cstring(img, text_end, b'CloudTop')
    work_va = _find_cstring(img, text_end, b'CloudWork')

    words = module.text
    data_refs = _find_x2_string_refs(words, 0, len(words), data_va)
    if len(data_refs) != 1:
        raise MatchError(f'{len(data_refs)} x2 references to CloudData (need exactly one)')
    data_adrp, data_add = data_refs[0]
    owners = [(s, e) for s, e in module.functions.items() if s <= data_adrp and data_add < e]
    if len(owners) != 1:
        raise MatchError(f'{len(owners)} unwind functions own CloudData reference at {data_adrp:#x}')
    start, end = owners[0]

    top_refs = _find_x2_string_refs(words, start // 4, end // 4, top_va)
    work_refs = _find_x2_string_refs(words, start // 4, end // 4, work_va)
    if len(top_refs) != 1 or len(work_refs) != 1:
        raise MatchError(f'expected unique CloudTop/CloudWork refs in {start:#x} (got {len(top_refs)}/{len(work_refs)})')
    if not (top_refs[0][1] < data_adrp and data_add < work_refs[0][0]):
        raise MatchError(f'CloudTop/CloudData/CloudWork order mismatch in {start:#x}')

    def next_bl_after(add_pc):
        for pc in range(add_pc + 4, min(add_pc + 68, end), 4):
            w = words[pc // 4]
            target = _bl_target(w, pc)
            if target is not None:
                return pc, target
            if (w & 0xfc000000) == 0x14000000 or (w & 0xff000010) == 0x54000000 or (w & 0x7e000000) in (0x34000000, 0x36000000) or w == 0xd65f03c0:
                break
        raise MatchError(f'no straight-line bl after string load at {add_pc:#x}')

    _, top_callee = next_bl_after(top_refs[0][1])
    _, wrap = next_bl_after(data_add)
    _, work_callee = next_bl_after(work_refs[0][1])
    if not (top_callee == wrap == work_callee):
        raise MatchError(f'CloudTop/CloudData/CloudWork call different functions ({top_callee:#x}, {wrap:#x}, {work_callee:#x})')
    if wrap not in module.functions:
        raise MatchError(f'Region::create wrapper at {wrap:#x} has no unwind entry')

    wrap_end = module.functions[wrap]
    wrap_size = wrap_end - wrap
    if not (0x20 <= wrap_size <= 0x80):
        raise MatchError(f'Region::create wrapper at {wrap:#x} has unexpected size {wrap_size:#x}')
    wrap_pcs = list(range(wrap, wrap_end, 4))
    wrap_words = [words[pc // 4] for pc in wrap_pcs]
    and_pcs = [pc for pc, w in zip(wrap_pcs, wrap_words) if w == 0x12000063]  # and w3, w3, #1
    if len(and_pcs) != 1:
        raise MatchError(f'Region::create wrapper at {wrap:#x} has {len(and_pcs)} `and w3, w3, #1` instructions (need 1)')
    if not any(w in (0x320003e4, 0x52800024) for w in wrap_words):  # mov w4, #1
        raise MatchError(f'Region::create wrapper at {wrap:#x} does not set w4=#1')
    if not any(w in (0x321c03e5, 0x52800205) for w in wrap_words):  # mov w5, #0x10
        raise MatchError(f'Region::create wrapper at {wrap:#x} does not set w5=#0x10')
    wrap_bls = [(pc, t) for pc, w in zip(wrap_pcs, wrap_words) if (t := _bl_target(w, pc)) is not None]
    if len(wrap_bls) != 1 or wrap_bls[0][1] not in module.functions:
        raise MatchError(f'Region::create wrapper at {wrap:#x} does not call a single unwind function')
    and_pc, bl_pc = and_pcs[0], wrap_bls[0][0]
    if not (and_pc < bl_pc):
        raise MatchError(f'Region::create wrapper `and w3, w3, #1` at {and_pc:#x} is not before bl at {bl_pc:#x}')

    # Confirm no branch or later write to w3/x3 occurs between `and w3, w3, #1` and `bl`.
    between = bytes(img[and_pc + 4:bl_pc])
    ins = list(module.md.disasm(between, and_pc + 4))
    if len(ins) * 4 != len(between):
        raise MatchError(f'undecodable instruction in Region::create wrapper at {wrap:#x}')
    for op in ins:
        if op.mnemonic in ('b', 'bl', 'br', 'blr', 'ret', 'cbz', 'cbnz', 'tbz', 'tbnz') or op.mnemonic.startswith('b.'):
            raise MatchError(f'branch {op.mnemonic} inside Region::create wrapper at {op.address:#x}')
        _, written = op.regs_access()
        if {'x3', 'w3'} & {op.reg_name(r) for r in written}:
            raise MatchError(f'w3 overwritten at {op.address:#x} before Region::create bl')

    return wrap, [(
        and_pc - wrap,
        '63000012',  # and w3, w3, #1
        '23008052',  # mov w3, #1
        'Monolith ml::Memory::Region: enable recursive mutex (and w3, w3, #1 → mov w3, #1) for concurrent DevFileThread loads',
    )]


def _find_monolith_region_flag_cut(module, words, start, label):
    """Locate the unique `tst w*, #1; mov wF, #0x38; mov wT, #0x3a; ... csel; ... ldr/and #~2/orr/str [x*, #0xc8]` site.

    Returns (slot_alloc_target, pc_38, r_false). Fails closed unless exactly one verified
    straight-line sequence immediately follows a region-slot allocation call.
    """
    end = module.functions[start]
    img = module.image
    targets = Function(module, start, []).branch_targets()
    matches = []

    def reg_names(op, regs):
        return {op.reg_name(r) for r in regs}

    def touches_reg(names, num):
        return bool({f'w{num}', f'x{num}'} & names)

    def writes_flags(op, written):
        return 'nzcv' in written or op.mnemonic in (
            'cmp', 'cmn', 'tst', 'fcmp', 'fcmpe', 'ccmp', 'ccmn', 'msr',
            'adds', 'subs', 'ands', 'bics', 'adcs', 'sbcs',
        )

    for pc_38 in range(start, end, 4):
        w_38 = words[pc_38 // 4]
        if (w_38 & 0xffffffe0) != 0x52800700:  # mov wD, #0x38
            continue
        r_false = w_38 & 31

        # Find the immediately preceding straight-line bl (region slot allocator).
        slot_bl_pc = slot_alloc = None
        for back in range(pc_38 - 4, max(start - 4, pc_38 - 48), -4):
            bw = words[back // 4]
            target = _bl_target(bw, back)
            if target is not None:
                slot_bl_pc, slot_alloc = back, target
                break
            if _is_branch_or_ret(bw):
                break
        if slot_bl_pc is None or slot_alloc is None or slot_alloc not in module.functions:
            continue

        # Collect the straight-line block after bl slot_alloc (up to 24 instructions).
        blk_start = slot_bl_pc + 4
        blk_end = min(end, blk_start + 96)
        for cur in range(blk_start, blk_end, 4):
            if _is_branch_or_ret(words[cur // 4]):
                blk_end = cur
                break
        if pc_38 >= blk_end:
            continue

        blk_pcs = list(range(blk_start, blk_end, 4))
        blk_words = [words[p // 4] for p in blk_pcs]
        # Locate tst w*, #1, mov wT, #0x3a, and csel selecting between wT and wF.
        tst_pcs = [p for p, w in zip(blk_pcs, blk_words) if (w & 0xfffffc1f) == 0x7200001f]
        t3a_hits = [(p, w & 31) for p, w in zip(blk_pcs, blk_words) if (w & 0xffffffe0) == 0x52800740]
        if len(tst_pcs) != 1 or len(t3a_hits) != 1:
            continue
        tst_pc = tst_pcs[0]
        pc_3a, r_true = t3a_hits[0]
        if r_true == r_false:
            continue

        csel_hit = None
        for p, w in zip(blk_pcs, blk_words):
            if p <= max(tst_pc, pc_38, pc_3a) or (w & 0xffe00c00) != 0x1a800000:
                continue
            rm, cond, rn, rd = (w >> 16) & 31, (w >> 12) & 15, (w >> 5) & 31, w & 31
            if (cond == 1 and rn == r_true and rm == r_false) or (cond == 0 and rn == r_false and rm == r_true):
                csel_hit = (p, rd)
                break
        if csel_hit is None:
            continue
        csel_pc, r_out = csel_hit

        # Locate ldr w*, [xS, #0xc8]; ... and w*, w*, #~2; ... orr w*, w*, w_out; ... str w*, [xS, #0xc8].
        flag_tail = None
        for idx, (p, w) in enumerate(zip(blk_pcs, blk_words)):
            if p <= csel_pc or (w & 0xfffffc00) != 0xb940c800:  # ldr wT, [xN, #0xc8]
                continue
            r_slot, r_ldr = (w >> 5) & 31, w & 31
            and_hit = orr_hit = str_hit = None
            for p2, w2 in zip(blk_pcs[idx + 1:], blk_words[idx + 1:]):
                if and_hit is None:
                    if (w2 & 0xfffffc00) == 0x121e7800 and ((w2 >> 5) & 31) == r_ldr:
                        and_hit = (p2, w2 & 31)
                elif orr_hit is None:
                    if (w2 & 0xffe0fc00) == 0x2a000000 and {(w2 >> 5) & 31, (w2 >> 16) & 31} == {and_hit[1], r_out}:
                        orr_hit = (p2, w2 & 31)
                else:
                    if (w2 & 0xfffffc00) == 0xb900c800 and ((w2 >> 5) & 31) == r_slot and (w2 & 31) == orr_hit[1]:
                        str_hit = p2
                        break
            if and_hit is not None and orr_hit is not None and str_hit is not None:
                flag_tail = (p, r_slot, r_ldr, and_hit[0], and_hit[1], orr_hit[0], orr_hit[1], str_hit)
                break
        if flag_tail is None:
            continue
        ldr_pc, r_slot, r_ldr, and_pc, r_and, orr_pc, r_orr, str_pc = flag_tail
        if targets & set(range(blk_start + 4, str_pc + 4, 4)):
            continue

        # Disassemble blk_start..str_pc+4 and check dataflow / flag preservation.
        raw = bytes(img[blk_start:str_pc + 4])
        ins = list(module.md.disasm(raw, blk_start))
        if len(ins) * 4 != len(raw):
            continue
        ok = True
        for op in ins:
            addr = op.address
            r_set, w_set = op.regs_access()
            reads, writes = reg_names(op, r_set), reg_names(op, w_set)
            if tst_pc < addr < csel_pc and writes_flags(op, writes):
                ok = False; break
            if pc_38 < addr < csel_pc and (touches_reg(reads, r_false) or touches_reg(writes, r_false)):
                ok = False; break
            if pc_3a < addr < csel_pc and touches_reg(writes, r_true):
                ok = False; break
            if csel_pc < addr < orr_pc and touches_reg(writes, r_out):
                ok = False; break
            if ldr_pc < addr < str_pc and touches_reg(writes, r_slot):
                ok = False; break
            if ldr_pc < addr < and_pc and touches_reg(writes, r_ldr):
                ok = False; break
            if and_pc < addr < orr_pc and touches_reg(writes, r_and):
                ok = False; break
            if orr_pc < addr < str_pc and touches_reg(writes, r_orr):
                ok = False; break
        if not ok:
            continue
        if r_out != r_false:
            # Ensure r_false is dead after csel (written before any read in straight-line code).
            dead = False
            for check_pc in range(csel_pc + 4, blk_end, 4):
                op_list = list(module.md.disasm(bytes(img[check_pc:check_pc + 4]), check_pc))
                if len(op_list) != 1:
                    break
                r_set, w_set = op_list[0].regs_access()
                if touches_reg(reg_names(op_list[0], r_set), r_false):
                    break
                if touches_reg(reg_names(op_list[0], w_set), r_false):
                    dead = True
                    break
            if not dead:
                continue
        matches.append((slot_alloc, pc_38, r_false))

    if len(matches) != 1:
        raise MatchError(f'{label} at {start:#x}: {len(matches)} verified region-flag sequences (need 1)')
    return matches[0]


def locate_monolith_region_lock_s2(module):
    """Enable the recursive mutex on Monolith's Switch 2 / stripped-name ml::Memory::Region heaps.

    Switch 2 Monolith builds (e.g. Xenoblade Chronicles 2 – Nintendo Switch 2 Edition 3.0.1)
    strip all region debug names (`""` / `"no name"`), expand Region::create for the 60 GB
    virtual allocator (`vtable+0x20 == 3`, size > 0x80), and have 15+ unlocked callers invoke
    Region::create_impl directly. Anchoring on the non-stripped RomFS cloud shader path
    `/monolib/shader/cloud/shd_cloud.wishp` → CloudShaderHolder → CloudSystem → Region::create →
    Region::create_impl → Region::register locates both functions that write bit 1 (`isThreadSafe`)
    of `[region + 0xc8]` and rewrites `mov w*, #0x38` → `mov w*, #0x3a` in both atomically.
    """
    img, text_end = module.image, module.text_end
    shd_va = _find_cstring(img, text_end, b'/monolib/shader/cloud/shd_cloud.wishp')

    words = module.text
    shd_refs = _find_string_refs(words, 0, len(words), shd_va)
    if len(shd_refs) != 1:
        raise MatchError(f'{len(shd_refs)} references to shd_cloud.wishp (need exactly one)')
    ref_lo, ref_hi = shd_refs[0]
    holder_owners = [(s, e) for s, e in module.functions.items() if s <= ref_lo and ref_hi < e]
    if len(holder_owners) != 1:
        raise MatchError(f'{len(holder_owners)} unwind functions own shd_cloud.wishp reference at {ref_lo:#x}')
    holder_start, _ = holder_owners[0]

    # CloudSystem::CloudSystem is the sole direct caller of CloudShaderHolder.
    holder_callers = [i * 4 for i, w in enumerate(words) if _bl_target(w, i * 4) == holder_start]
    if len(holder_callers) != 1:
        raise MatchError(f'{len(holder_callers)} direct callers of CloudShaderHolder at {holder_start:#x} (need 1)')
    holder_call_pc = holder_callers[0]
    cloud_owners = [(s, e) for s, e in module.functions.items() if s <= holder_call_pc < e]
    if len(cloud_owners) != 1:
        raise MatchError(f'{len(cloud_owners)} unwind functions own CloudShaderHolder call at {holder_call_pc:#x}')
    cloud_start, _ = cloud_owners[0]

    # CloudSystem creates CloudTop, CloudData, and CloudWork via three consecutive Region::create calls.
    prior_bls = [t for pc in range(cloud_start, holder_call_pc, 4) if (t := _bl_target(words[pc // 4], pc)) is not None]
    triples = {prior_bls[i] for i in range(len(prior_bls) - 2) if prior_bls[i] == prior_bls[i + 1] == prior_bls[i + 2]}
    if len(triples) != 1:
        raise MatchError(f'expected 1 callee called 3 times consecutively in CloudSystem at {cloud_start:#x} (got {len(triples)})')
    wrap, = triples
    if wrap not in module.functions:
        raise MatchError(f'Region::create wrapper at {wrap:#x} has no unwind entry')

    # Strictly disjoint from the Switch 1 wrapper (0x20..0x80): Switch 2 branches between w4=#3 and w4=#1.
    wrap_end = module.functions[wrap]
    wrap_size = wrap_end - wrap
    if not (0x80 < wrap_size <= 0x180):
        raise MatchError(f'Switch 2 Region::create wrapper at {wrap:#x} has unexpected size {wrap_size:#x}')
    wrap_pcs = list(range(wrap, wrap_end, 4))
    wrap_words = [words[pc // 4] for pc in wrap_pcs]
    if not any(w in (0x52800064, 0x320007e4) for w in wrap_words):  # mov w4, #3
        raise MatchError(f'Switch 2 Region::create wrapper at {wrap:#x} does not set w4=#3')
    if not any(w in (0x52800024, 0x320003e4) for w in wrap_words):  # mov w4, #1
        raise MatchError(f'Switch 2 Region::create wrapper at {wrap:#x} does not set w4=#1')
    if not any(w in (0x321c03e5, 0x52800205) for w in wrap_words):  # mov w5, #0x10
        raise MatchError(f'Switch 2 Region::create wrapper at {wrap:#x} does not set w5=#0x10')
    wrap_bls = [t for pc, w in zip(wrap_pcs, wrap_words) if (t := _bl_target(w, pc)) is not None]
    if len(wrap_bls) != 1 or wrap_bls[0] not in module.functions:
        raise MatchError(f'Switch 2 Region::create wrapper at {wrap:#x} does not call a single unwind function')
    impl = wrap_bls[0]

    # Region::create_impl delegates non-virtual subregions to Region::register with `and w3, w*, #1`.
    impl_end = module.functions[impl]
    reg_targets = set()
    for pc in range(impl, impl_end, 4):
        if (words[pc // 4] & 0xfffffc1f) != 0x12000003:  # and w3, wR, #1
            continue
        for nxt in range(pc + 4, min(pc + 36, impl_end), 4):
            nw = words[nxt // 4]
            target = _bl_target(nw, nxt)
            if target is not None:
                if target in module.functions and target != impl:
                    reg_targets.add(target)
                break
            if _is_branch_or_ret(nw):
                break
    if len(reg_targets) != 1:
        raise MatchError(f'Region::create_impl at {impl:#x}: {len(reg_targets)} Region::register callees after `and w3, w*, #1` (need 1)')
    reg, = reg_targets

    impl_alloc, impl_pc, impl_rd = _find_monolith_region_flag_cut(module, words, impl, 'Region::create_impl')
    reg_alloc, reg_pc, reg_rd = _find_monolith_region_flag_cut(module, words, reg, 'Region::register')
    if impl_alloc != reg_alloc:
        raise MatchError(f'Region::create_impl ({impl_alloc:#x}) and Region::register ({reg_alloc:#x}) use different slot allocators')

    def cut_for(fn_start, cut_pc, rd, fn_label):
        old_hex = struct.pack('<I', 0x52800700 | rd).hex()
        new_hex = struct.pack('<I', 0x52800740 | rd).hex()
        return (fn_start, [(
            cut_pc - fn_start,
            old_hex,
            new_hex,
            f'Monolith ml::Memory::{fn_label}: enable recursive mutex (mov w{rd}, #0x38 → #0x3a)',
        )])

    return [
        cut_for(impl, impl_pc, impl_rd, 'Region::create_impl'),
        cut_for(reg, reg_pc, reg_rd, 'Region::register'),
    ]


def locate_unity_2018_threaded_stream_buffer(module):
    """Locate Unity 2018 ThreadedStreamBuffer's four handshake functions structurally across Unity 2018.1/2018.3/2018.4 variants, whatever registers and stack slots the compiler chose."""
    img = module.image
    fn_of, _ = locator_searches(module)

    def words(at, n):
        return struct.unpack_from(f'<{n}I', img, at) if at + 4 * n <= module.text_end else (0,) * n

    def store_release(at):
        """add xA, xB, #off; stlr wV, [xA] at `at` → (xB, off)"""
        add, stlr = words(at, 2)
        if add & 0xffc00000 == 0x91000000 and stlr & 0xfffffc00 == 0x889ffc00 and stlr >> 5 & 31 == add & 31:
            return add >> 5 & 31, add >> 10 & 0xfff
        return None

    # Each site by (word stored, word loaded): "add; stlr" followed at once by "add xC, xB, #off; ldr wD, [xC]" (direct), or by "cmp wN, #1; b.eq; ldr xC, [sp, #slot]; ldr wD, [xC]; cbz wD"
    # (tail: the flag's address comes from the stack).
    direct, tail = {}, {}
    pos = img.find(b'\x9f\x88', 0, module.text_end)
    while pos >= 0:
        p = pos - 6
        pos = img.find(b'\x9f\x88', pos + 1, module.text_end)
        if p < 0 or p % 4 or (stored := store_release(p)) is None or stored[1] not in (0x40, 0x80, 0xd8, 0x118):
            continue
        base, off = stored
        w2, w3, w4, w5, w6 = words(p + 8, 5)
        if w2 & 0xffc003e0 == 0x91000000 | base << 5 and w3 & 0xfffffc00 == 0xb9400000 and w3 >> 5 & 31 == w2 & 31:
            direct.setdefault((off, w2 >> 10 & 0xfff), []).append(p + 12)
        elif (w2 & 0xfffffc1f == 0x7100041f and w3 & 0xff00001f == 0x54000000 and w4 & 0xffc003e0 == 0xf94003e0
              and w5 & 0xfffffc00 == 0xb9400000 and w5 >> 5 & 31 == w4 & 31 and w6 & 0xff00001f == 0x34000000 | w5 & 31):
            tail.setdefault(off, []).append(p + 20)

    def sleep(name, stored, loaded):
        # A side going to sleep spins about 1,000 times first (cmp #999 or #1000), then sets its flag and loads the other side's position again.
        hits = direct.get((stored, loaded), [])
        fn = fn_of(hits[0]) if len(hits) == 1 else None
        if fn is None:
            raise MatchError(f'expected 1 Unity 2018 ThreadedStreamBuffer {name} sleep site, found {len(hits)}')
        if not any(words(q, 1)[0] & 0xfffffc1f in (0x710f9c1f, 0x710fa01f) for q in range(fn[0], hits[0], 4)):
            raise MatchError(f'ThreadedStreamBuffer {name} sleep missing spin limit check')
        return fn[0], hits

    def wake(name, stored, loaded):
        # A side that moved its position checks the other side's flag: two inline checks and one tail check in one function.
        by_fn = {}
        for at in direct.get((stored, loaded), []):
            if (fn := fn_of(at)) is not None:
                by_fn.setdefault(fn, []).append(at)
        cands = [(fn[0], sorted(sites + tails)) for fn, sites in by_fn.items()
                 for tails in [[at for at in tail.get(stored, []) if fn[0] <= at < fn[1]]] if len(sites) == 2 and len(tails) == 1]
        if len(cands) != 1:
            raise MatchError(f'expected 1 Unity 2018 ThreadedStreamBuffer {name}, found {len(cands)}')
        return cands[0]

    def cuts(found, why):
        start, sites = found
        out = []
        for at in sites:
            ldr = words(at, 1)[0]
            ldar = 0x88dffc00 | ldr & 0x3ff
            out.append((at - start, struct.pack('<I', ldr).hex(), struct.pack('<I', ldar).hex(), f'{why[0]}: ldr w{ldr & 31},[x{ldr >> 5 & 31}] → ldar ({why[1]})'))
        return start, out

    return [
        cuts(sleep('reader', 0x118, 0x80), ('stream reader going to sleep', 'write position after the store-release of "reader sleeping"')),
        cuts(wake('reader', 0x40, 0xd8), ('stream reader', '"writer sleeping" after the store-release of the read position')),
        cuts(wake('writer', 0x80, 0x118), ('stream writer', '"reader sleeping" after the store-release of the write position')),
        cuts(sleep('writer', 0xd8, 0x40), ('stream writer going to sleep', 'read position after the store-release of "writer sleeping"')),
    ]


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


_unity_fmod_double_start = 'Unity 6000.0 FMOD OutputAudioStream::init: drop duplicate OutputPolled::start'


def _is_x0_reg_setup(w):
    """True for `mov x0, xR` or `add/sub x0, xR, #imm` with a non-SP source register."""
    if (w & 0xffe0ffff) == 0xaa0003e0:
        return ((w >> 16) & 31) != 31
    if (w & 0xff80001f) in (0x91000000, 0xd1000000):
        return ((w >> 5) & 31) != 31
    return False


def _locate_unity_fmod_output_stream_double_start(module):
    """Locate Unity 6000.0's FMOD Switch 2 OutputAudioStream::init premature start sequence.

    Unity 6000.0's built-in FMOD Switch 2 backend calls GetOutputStreamState / StartOutputStream /
    OutputPolled::start inside OutputAudioStream::init() even though FMOD::SystemI::init() calls
    OutputAudioStream::startCallback() (which runs the same sequence) right afterward. That spawns
    two 'FMOD mixer thread's on the same OutputPolled object and shared mix buffer; Horizon masks
    the race by pinning both equal-priority threads to core 1, whereas concurrent Darwin pthreads
    race in OutputPolled::mixThread and drop ~50% of 1024-frame blocks in WriteOutputStream.
    Unity 6000.3 (Harvest Moon: Echoes of Teradea 6000.3.7f1) fixed this upstream by removing the
    7-instruction premature start block from OutputAudioStream::init().
    """
    open_sym = '_ZN2nn5audio16OpenOutputStreamEPNS0_16OutputStreamTypeEPvmRKNS0_15AudioDeviceNameERKNS0_12StreamFormatEi'
    state_sym = '_ZN2nn5audio20GetOutputStreamStateEPKNS0_16OutputStreamTypeE'
    start_sym = '_ZN2nn5audio17StartOutputStreamEPNS0_16OutputStreamTypeE'

    imports = set(module._import_slots().values())
    if not {open_sym, state_sym, start_sym}.issubset(imports):
        raise MatchError('not a polling OutputStream binary')

    start_callers = module.callers(start_sym)
    if len(start_callers) < 2:
        raise MatchError(f'expected at least 2 StartOutputStream callers, found {len(start_callers)}')

    ws = module.text
    plt_cache = {}

    def plt_name(target):
        if target not in plt_cache:
            plt_cache[target] = module._plt_import(target)
        return plt_cache[target]

    init_candidates = []
    cb_targets = set()

    for fn_start, start_offs in start_callers.items():
        fn_end = module.functions[fn_start]
        fn_size = fn_end - fn_start
        fn_i0 = fn_start // 4
        fn_n = fn_size // 4

        open_offs = []
        for idx in range(fn_n):
            w = ws[fn_i0 + idx]
            if (w & 0xfc000000) == 0x94000000:
                target = fn_start + idx * 4 + _signed(w & 0x3ffffff, 26) * 4
                if plt_name(target) == open_sym:
                    open_offs.append(idx * 4)

        for start_off in start_offs:
            if start_off < 16:
                continue
            k = start_off // 4
            w_state = ws[fn_i0 + k - 4]
            if (w_state & 0xfc000000) != 0x94000000:
                continue
            state_addr = fn_start + start_off - 16
            if plt_name(state_addr + _signed(w_state & 0x3ffffff, 26) * 4) != state_sym:
                continue
            if ws[fn_i0 + k - 3] != 0x7100041f:  # cmp w0, #1 (Stopped)
                continue
            if ws[fn_i0 + k - 2] != 0x54000061:  # b.ne +0xc
                continue
            if not _is_x0_reg_setup(ws[fn_i0 + k - 1]):
                continue

            if any(o < start_off - 16 for o in open_offs):
                if start_off + 12 >= fn_size:
                    continue
                if not _is_x0_reg_setup(ws[fn_i0 + k + 1]):
                    continue
                w_poll = ws[fn_i0 + k + 2]
                if (w_poll & 0xfc000000) != 0x94000000:
                    continue
                poll_addr = fn_start + start_off + 8
                poll_target = poll_addr + _signed(w_poll & 0x3ffffff, 26) * 4
                if poll_target not in module.functions or plt_name(poll_target) is not None:
                    continue
                if ws[fn_i0 + k + 3] != 0x2a1f03e0:  # mov w0, wzr (FMOD_OK)
                    continue
                # Reject if any branch outside [state_addr, poll_addr] targets the interior of the 7-word cut.
                interior = range(state_addr + 4, poll_addr + 4, 4)
                has_external_entry = False
                for idx in range(fn_n):
                    addr = fn_start + idx * 4
                    if state_addr <= addr <= poll_addr:
                        continue
                    rel = _relative(ws[fn_i0 + idx])
                    if rel is not None and (addr + rel[1]) in interior:
                        has_external_entry = True
                        break
                if has_external_entry:
                    continue
                init_candidates.append((fn_start, start_off - 16, poll_target))
            elif not open_offs:
                for step in range(1, min(13, fn_n - k)):
                    w = ws[fn_i0 + k + step]
                    if (w & 0x7c000000) == 0x14000000:  # b or bl
                        cb_target = fn_start + (k + step) * 4 + _signed(w & 0x3ffffff, 26) * 4
                        if cb_target in module.functions and plt_name(cb_target) is None:
                            cb_targets.add(cb_target)
                        break
                    if _relative(w) is not None or w in (0xd65f03c0, 0xd65f0bff, 0xd65f0fff) or (w & 0xfffffc1f) in (0xd61f0000, 0xd63f0000):
                        break

    matched = [(fn_start, state_off) for fn_start, state_off, poll_target in init_candidates if poll_target in cb_targets]
    if len(matched) != 1:
        raise MatchError(f'expected 1 Unity 6000.0 FMOD OutputAudioStream::init double start, found {len(matched)}')

    fn_start, state_off = matched[0]
    cut_addr = fn_start + state_off
    # Split at +20 (where the internal `b.ne +0xc` lands) so neither cut has an interior branch target.
    orig_stream = bytes(module.image[cut_addr:cut_addr + 20]).hex()
    orig_poll = bytes(module.image[cut_addr + 20:cut_addr + 28]).hex()
    return fn_start, [
        (state_off, orig_stream, '1f2003d5' * 5, _unity_fmod_double_start),
        (state_off + 20, orig_poll, '1f2003d5' * 2, _unity_fmod_double_start),
    ]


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


_unity_srp_recursive_str = b'Recursive rendering is not supported in SRP'


def _unity_direct_calls(module, start):
    """Return [(addr, target, kind)] for all direct b/bl instructions in unwind function `start`."""
    end = module.functions[start]
    words = module.text
    out = []
    for idx in range(start // 4, end // 4):
        w = words[idx]
        if (w & 0x7c000000) == 0x14000000:
            addr = idx * 4
            out.append((addr, addr + _signed(w & 0x3ffffff, 26) * 4, 'bl' if (w >> 31) else 'b'))
    return out


def _unity_direct_callers(module, target):
    """Return [(fn_start, call_addr, kind)] for every direct b/bl to `target`."""
    words = module.text
    out = []
    for fs, fe in module.functions.items():
        for idx in range(fs // 4, fe // 4):
            w = words[idx]
            if (w & 0x7c000000) == 0x14000000:
                addr = idx * 4
                if addr + _signed(w & 0x3ffffff, 26) * 4 == target:
                    out.append((fs, addr, 'bl' if (w >> 31) else 'b'))
    return out


def _unity_parse_base_wrapper(module, base, render_cameras):
    """Verify the Unity 2019.3 render-cameras wrapper and return (render_call_off, get_manager, release_renderers)."""
    end = module.functions[base]
    if not (0x20 <= end - base <= 0xc0):
        raise MatchError(f'Unity SRP wrapper {base:#x} has unexpected size {end - base:#x}')
    bls = [(addr, tgt) for addr, tgt, kind in _unity_direct_calls(module, base) if kind == 'bl']
    if len(bls) != 3 or bls[0][1] != render_cameras:
        raise MatchError(f'Unity SRP wrapper {base:#x} does not have the 3 expected bl calls')
    render_call, get_mgr_call, release_call = bls
    words = module.text
    # Before `bl render_cameras`, x0 must remain the caller's frame context and x1 must be saved to a callee-saved reg.
    saved_x1 = None
    for idx in range(base // 4, render_call[0] // 4):
        w = words[idx]
        if (w & 0xffe0ffe0) == 0xaa0003e0:  # mov xRd, xRm
            rd, rm = w & 31, (w >> 16) & 31
            if rd == 0 and rm != 0:
                raise MatchError(f'Unity SRP wrapper {base:#x} overwrites x0 before render_cameras')
            if rm == 1 and 19 <= rd <= 28:
                saved_x1 = rd
        elif (w & 0x1f) == 0 and (w & 0xffc003e0) not in (0xa90003e0, 0xa98003e0, 0xf90003e0) and (w & 0xffe00fe0) != 0xf8000fe0:
            raise MatchError(f'Unity SRP wrapper {base:#x} clobbers x0 before render_cameras')
    if saved_x1 is None:
        raise MatchError(f'Unity SRP wrapper {base:#x} does not save camera-list pointer x1')
    # Between get_manager and release_renderers: check count load `[xSavedX1, #0x10]` and `mov x2, xzr` before `bl release`.
    lo, hi = get_mgr_call[0] // 4 + 1, release_call[0] // 4
    has_cnt_load = any((words[i] & 0xffffffe0) == (0xf9400800 | (saved_x1 << 5)) for i in range(lo, hi))
    has_x2_zero = any(words[i] in (0xaa1f03e2, 0xd2800002, 0x2a1f03e2, 0x52800002) for i in range(max(lo, hi - 4), hi))
    if not (has_cnt_load and has_x2_zero):
        raise MatchError(f'Unity SRP wrapper {base:#x} missing camera-trim loop before release_renderers')
    return render_call[0] - base, get_mgr_call[1], release_call[1]


def _unity_parse_cleanup_frame(module, cleanup, release_renderers):
    """Derive (arr_off, cnt_off, free_cull_results) from Unity's cleanup_frame function."""
    end = module.functions[cleanup]
    words = module.text
    lo, hi = cleanup // 4, end // 4
    ctx_regs = {0: 0}
    imm_vals = {}
    loaded_ctx_offs = set()
    hits = []
    for idx in range(lo, hi):
        w = words[idx]
        if (w & 0xfffffc00) == 0xf9400000:  # ldr xRt, [xRn]
            rt, rn = w & 31, (w >> 5) & 31
            if rn in ctx_regs:
                loaded_ctx_offs.add(ctx_regs[rn])
            ctx_regs.pop(rt, None)
            imm_vals.pop(rt, None)
            continue
        if (w & 0x9f000000) == 0x90000000:  # adrp xRd, page
            rd = w & 31
            ctx_regs.pop(rd, None)
            imm_vals.pop(rd, None)
            continue
        if (w & 0xffe0ffe0) == 0xaa0003e0:  # mov xRd, xRm
            rd, rm = w & 31, (w >> 16) & 31
            if rd != 31:
                if rm in ctx_regs:
                    ctx_regs[rd] = ctx_regs[rm]
                else:
                    ctx_regs.pop(rd, None)
                imm_vals.pop(rd, None)
        elif (w & 0xff800000) == 0x52800000:  # movz wRd, #imm16{, lsl #16}
            rd = w & 31
            shift = ((w >> 21) & 3) * 16
            if rd != 31:
                imm_vals[rd] = ((w >> 5) & 0xffff) << shift
                ctx_regs.pop(rd, None)
        elif (w & 0xff800000) == 0x72800000:  # movk wRd, #imm16, lsl #shift
            rd = w & 31
            shift = ((w >> 21) & 3) * 16
            if rd in imm_vals:
                imm_vals[rd] = (imm_vals[rd] & ~(0xffff << shift)) | (((w >> 5) & 0xffff) << shift)
        elif (w & 0xff20fc00) == 0x8b000000:  # add xRd, xRn, xRm (unshifted)
            rd, rn, rm = w & 31, (w >> 5) & 31, (w >> 16) & 31
            if rd != 31:
                if rn in ctx_regs and rm in imm_vals:
                    ctx_regs[rd] = ctx_regs[rn] + imm_vals[rm]
                elif rm in ctx_regs and rn in imm_vals:
                    ctx_regs[rd] = ctx_regs[rm] + imm_vals[rn]
                else:
                    ctx_regs.pop(rd, None)
                imm_vals.pop(rd, None)
        elif (w & 0xff800000) == 0x91000000:  # add xRd, xRn, #imm12{, lsl #12}
            rd, rn = w & 31, (w >> 5) & 31
            if rd != 31:
                if rn != 31 and rn in ctx_regs:
                    imm = ((w >> 10) & 0xfff) << (12 if (w >> 22) & 1 else 0)
                    ctx_regs[rd] = ctx_regs[rn] + imm
                else:
                    ctx_regs.pop(rd, None)
                imm_vals.pop(rd, None)
        elif (w & 0xfc000000) == 0x94000000:  # bl
            tgt = idx * 4 + _signed(w & 0x3ffffff, 26) * 4
            if tgt == release_renderers:
                for j in range(idx + 1, min(hi, idx + 8)):
                    wj = words[j]
                    if (wj & 0xfc000000) == 0x94000000:
                        fcr = j * 4 + _signed(wj & 0x3ffffff, 26) * 4
                        if fcr in module.functions and j >= lo + 2:
                            w_arr, w_elem = words[j - 2], words[j - 1]
                            if (w_arr & 0xfffffc00) == 0xf9400000 and (w_elem & 0xffe04c1f) == 0xf8604800:
                                arr_ptr_reg, arr_reg = w_arr & 31, (w_arr >> 5) & 31
                                if ((w_elem >> 5) & 31) == arr_ptr_reg and arr_reg in ctx_regs:
                                    hits.append((ctx_regs[arr_reg], fcr))
                        break
                    if (wj & 0x7c000000) == 0x14000000 or (wj & 0xfe000000) == 0x54000000 or (wj & 0x7e000000) == 0x34000000:
                        break
            ctx_regs = {r: off for r, off in ctx_regs.items() if 19 <= r <= 28}
            imm_vals.clear()

    if len(hits) != 1:
        raise MatchError(f'Unity cleanup_frame {cleanup:#x}: expected 1 cull-results free site, found {len(hits)}')
    arr_off, free_cull_results = hits[0]
    cnt_off = arr_off + 0x10
    if cnt_off not in loaded_ctx_offs:
        raise MatchError(f'Unity cleanup_frame {cleanup:#x}: missing results-count load at +{cnt_off:#x}')
    page = arr_off & ~0xfff
    if arr_off <= 0 or arr_off % 8 != 0 or page > 0xfff000 or cnt_off - page > 0x7ff8:
        raise MatchError(f'Unity cleanup_frame {cleanup:#x}: unencodable results offsets {arr_off:#x}/{cnt_off:#x}')
    return arr_off, cnt_off, free_cull_results


def _unity_verify_cull_wait_chain(module, free_cull_results):
    """Walk free_cull_results -> destroy_cull_state -> wait_for_culling and verify the fence-drain pairs."""
    f_end = module.functions[free_cull_results]
    if not (0x20 <= f_end - free_cull_results <= 0x100):
        raise MatchError(f'Unity free_cull_results {free_cull_results:#x} has unexpected size {f_end - free_cull_results:#x}')
    words = module.text
    f_lo, f_hi = free_cull_results // 4, f_end // 4
    if (words[f_lo] & 0xff00001f) != 0xb4000000:  # cbz x0, ret
        raise MatchError(f'Unity free_cull_results {free_cull_results:#x} missing null guard')
    saved = None
    for idx in range(f_lo + 1, min(f_hi, f_lo + 8)):
        w = words[idx]
        if (w & 0xffe0ffe0) == 0xaa0003e0 and ((w >> 16) & 31) == 0 and 19 <= (w & 31) <= 28:
            saved = w & 31
            break
    if saved is None:
        raise MatchError(f'Unity free_cull_results {free_cull_results:#x} does not save x0')
    mov_x0_saved = 0xaa0003e0 | (saved << 16)
    destroy_hits = []
    for idx in range(f_lo + 1, f_hi):
        w = words[idx]
        if (w & 0xfc000000) == 0x94000000 and any(words[k] == mov_x0_saved for k in range(max(f_lo, idx - 2), idx)):
            tgt = idx * 4 + _signed(w & 0x3ffffff, 26) * 4
            if tgt in module.functions:
                destroy_hits.append(tgt)
    if len(destroy_hits) != 1:
        raise MatchError(f'Unity free_cull_results {free_cull_results:#x}: expected 1 destroy_cull_state call, found {len(destroy_hits)}')
    destroy = destroy_hits[0]

    # Inside destroy_cull_state, the first bl receives unmodified x0 and is wait_for_culling.
    d_end = module.functions[destroy]
    d_lo, d_hi = destroy // 4, d_end // 4
    wait = None
    for idx in range(d_lo, min(d_hi, d_lo + 16)):
        w = words[idx]
        if (w & 0xfc000000) == 0x94000000:
            tgt = idx * 4 + _signed(w & 0x3ffffff, 26) * 4
            if tgt in module.functions:
                wait = tgt
            break
        if (w & 0xffe0ffe0) == 0xaa0003e0 and (w & 31) == 0 and ((w >> 16) & 31) != 0:
            break
    if wait is None:
        raise MatchError(f'Unity destroy_cull_state {destroy:#x}: missing initial wait_for_culling call')

    # Verify wait_for_culling drains >= 3 alternating (SyncFence(fence, 0), ClearFence(fence)) pairs.
    w_bls = [(addr, tgt) for addr, tgt, kind in _unity_direct_calls(module, wait) if kind == 'bl']
    if len(w_bls) < 6 or len(w_bls) % 2 != 0:
        raise MatchError(f'Unity wait_for_culling {wait:#x}: expected >=3 fence-drain pairs, found {len(w_bls)} calls')
    sync_fn, clear_fn = w_bls[0][1], w_bls[1][1]
    if sync_fn == clear_fn:
        raise MatchError(f'Unity wait_for_culling {wait:#x}: sync and clear callees are identical')
    for k, (addr, tgt) in enumerate(w_bls):
        if tgt != (sync_fn if k % 2 == 0 else clear_fn):
            raise MatchError(f'Unity wait_for_culling {wait:#x}: call {k} breaks alternating sync/clear pattern')
        if k % 2 == 0:
            cidx = addr // 4
            if not any(words[j] in (0x2a1f03e1, 0x52800001) for j in range(max(wait // 4, cidx - 3), cidx)):
                raise MatchError(f'Unity wait_for_culling {wait:#x}: sync call at {addr:#x} missing w1 = 0')
    return destroy, wait


def _locate_unity_renderer_cleanup(module):
    """Locate Unity 2019.3 SRP render-cameras wrapper, cleanup_frame layout, and cull-fence drain structurally."""
    pos = module.image.find(_unity_srp_recursive_str)
    if pos == -1 or module.image.find(_unity_srp_recursive_str, pos + 1) != -1:
        raise MatchError('Unity SRP recursive-rendering diagnostic string not found uniquely')
    rc_hits = []
    for s, e in module.functions.items():
        for a in range(s, e - 4, 4):
            if adrp_add_target(module.image, a) == pos:
                rc_hits.append(s)
                break
    if len(rc_hits) != 1:
        raise MatchError(f'expected 1 Unity SRP render_cameras function, found {len(rc_hits)}')
    render_cameras = rc_hits[0]

    rc_callers = _unity_direct_callers(module, render_cameras)
    if len(rc_callers) != 1 or rc_callers[0][2] != 'bl':
        raise MatchError(f'expected 1 Unity SRP render_cameras wrapper caller, found {len(rc_callers)}')
    base = rc_callers[0][0]
    render_call_off, get_manager, release_renderers = _unity_parse_base_wrapper(module, base, render_cameras)

    base_callers = _unity_direct_callers(module, base)
    if not base_callers:
        raise MatchError(f'Unity SRP wrapper {base:#x} has no callers')
    post_callees = set()
    for fs, call_addr, _ in base_callers:
        for addr, tgt, kind in _unity_direct_calls(module, fs):
            if kind == 'bl' and addr > call_addr and tgt in module.functions:
                post_callees.add(tgt)
    cleanup_cands = []
    for cand in sorted(post_callees):
        targets = {tgt for _, tgt, kind in _unity_direct_calls(module, cand) if kind == 'bl'}
        if get_manager in targets and release_renderers in targets:
            cleanup_cands.append(cand)
    if len(cleanup_cands) != 1:
        raise MatchError(f'expected 1 Unity SRP cleanup_frame callee, found {len(cleanup_cands)}')
    cleanup_frame = cleanup_cands[0]

    arr_off, cnt_off, free_cull_results = _unity_parse_cleanup_frame(module, cleanup_frame, release_renderers)
    destroy_cull_state, wait_for_culling = _unity_verify_cull_wait_chain(module, free_cull_results)
    return (
        base,
        {'render_call_off': render_call_off, 'arr_off': arr_off, 'cnt_off': cnt_off},
        {
            'render cameras': render_cameras,
            'release renderers': release_renderers,
            'cleanup frame': cleanup_frame,
            'free cull results': free_cull_results,
            'destroy cull state': destroy_cull_state,
            'wait for culling': wait_for_culling,
        },
    )


def unity_wait_before_renderer_release(ctx):
    render = ctx.others['render cameras']
    release = ctx.others['release renderers']
    cleanup = ctx.others['cleanup frame']
    free_results = ctx.others['free cull results']
    destroy = ctx.others['destroy cull state']
    wait = ctx.others['wait for culling']
    if None in (render, release, cleanup, free_results, destroy, wait):
        return

    f = getattr(ctx, 'found', None) or {'render_call_off': 0x14, 'arr_off': 0x10138, 'cnt_off': 0x10148}
    site = ctx.base + f['render_call_off']
    arr_off, cnt_off = f['arr_off'], f['cnt_off']
    page = arr_off & ~0xfff
    arr_lo, cnt_lo = arr_off - page, cnt_off - page
    ctx.site(site, nso_asm.BL(site, render).to_bytes(4, 'little').hex())

    # Rendering queues culling jobs in this frame context. Drain the whole
    # results array before the first camera trim can release their renderers.
    entry = ctx.here()
    ctx.emit(nso_asm.STP_PRE(21, 30, 31, -32))
    ctx.emit(nso_asm.STP(22, 23, 31, 16))
    ctx.emit(nso_asm.ADDI(21, 0, page >> 12, sh=1))  # frame context + page
    ctx.emit(nso_asm.BL(ctx.here(), render))
    ctx.emit(nso_asm.LDRX(22, 21, arr_lo // 8))      # results array
    ctx.emit(nso_asm.LDRX(23, 21, cnt_lo // 8))      # results count
    ctx.emit(nso_asm.MOVX(21, 0))                    # preserve render call's return value
    loop = ctx.here()
    ctx.emit(nso_asm.CMPR(23, 31))
    ctx.emit(nso_asm.BEQ(ctx.here(), ctx.here() + 0x18))  # skip the five loop-body instructions
    ctx.emit(nso_asm.LDRX(0, 22))
    ctx.emit(nso_asm.BL(ctx.here(), wait))
    ctx.emit(nso_asm.ADDI(22, 22, 8))
    ctx.emit(nso_asm.SUBI(23, 23, 1))
    ctx.emit(nso_asm.B(ctx.here(), loop))
    ctx.emit(nso_asm.MOVX(0, 21))
    ctx.emit(nso_asm.LDP(22, 23, 31, 16))
    ctx.emit(nso_asm.LDP_POST(21, 30, 31, 32))
    ctx.emit(0xD65F03C0)  # ret
    ctx.put(site, [nso_asm.BL(site, entry)], 'Unity: join camera culling jobs before releasing renderer caches')


# HAL Laboratory's Basil engine (Kirby and the Forgotten Land, Kirby's Dream
# Buffet, Kirby's Return to Dream Land Deluxe): Scn.Step.Modules.Initialize
# queues InitializeBaseSystem, InitializeInfo and InitializeDecor in one
# parallel batch. InitializeInfo dereferences managers that InitializeBaseSystem
# creates (_sfxManager, GamePauseManager, etc.), while InitializeBaseSystem's
# Advice.Manager constructor creates AdviceWindow.MasterImpl whose OnSetup reads
# Scn.Step.Info.Manager.__bf_ReplaceTextureMaster (created at the start of
# InitializeInfo). Wrap Parallel.Manager.Add so adding
# Scn.Step.Modules.InitializeBaseSystem drains it immediately via ExecuteAndWait,
# wrap the task runner and CreateMaster's OnSetup call so any UiSys.Master
# created on the InitializeBaseSystem worker defers OnSetup, and wrap
# Parallel.Manager.ExecuteAndWait to flush those deferred OnSetup calls right
# after the subsequent InitializeInfo/InitializeDecor batch completes.
#
# Structural anchor: locate Parallel.Manager.Add (hash 0x8d9bcd82) and
# ExecuteAndWait (hash 0x0b8ea035) in Basil's native-method registration
# function, derive args_offset (0x80 / 0x88 / ...) and prologues directly from
# Add, ExecuteAndWait and the task runner, verify the runner's
# [instance - 8] -> [type + 8] class-name layout, and locate UiSys.Master's
# "%s.OnSetup(UiSys.Master)" helper and its single call site inside
# UiSys.Manager.CreateMaster (hash 0xf5f9771c).
_hal_basil_add_hash = 0x8d9bcd82
_hal_basil_exec_hash = 0x0b8ea035
_hal_basil_create_master_hash = 0xf5f9771c
_hal_basil_onsetup_fmt = b'%s.OnSetup(UiSys.Master)\0'
_hal_basil_defer_cap = 12


def _hal_basil_hash_refs(module, hash_val):
    """Return [(reg_fn, ins_addr, target_fn)] for movz/movk(hash_val) followed by adrp+add -> unwind function."""
    lo16, hi16 = hash_val & 0xffff, (hash_val >> 16) & 0xffff
    w_lo = 0x52800000 | (lo16 << 5)
    w_hi = 0x72a00000 | (hi16 << 5)
    words = module.text
    starts = sorted(module.functions)
    ends = [module.functions[s] for s in starts]
    hits = []
    for i in range(len(words) - 5):
        if (words[i] & 0xffffffe0) != w_lo or (words[i + 1] & 0xffffffe0) != w_hi or (words[i] & 31) != (words[i + 1] & 31):
            continue
        pos = bisect.bisect_right(starts, i * 4) - 1
        if pos < 0 or not (starts[pos] <= i * 4 < ends[pos]):
            continue
        reg_fn = starts[pos]
        for j in range(i + 2, min(ends[pos] // 4 - 1, i + 6)):
            tgt = adrp_add_target(module.image, j * 4)
            if tgt is not None and tgt in module.functions:
                hits.append((reg_fn, i * 4, tgt))
                break
    return hits


def _hal_basil_parse_add(module, add_fn, relocs):
    """Verify Parallel.Manager.Add and return (add_prologue, args_offset, task_runner)."""
    end = module.functions[add_fn]
    if not (0x40 <= end - add_fn <= 0x200):
        raise MatchError(f'HAL Basil Add {add_fn:#x} has unexpected size {end - add_fn:#x}')
    words = module.text
    lo, hi = add_fn // 4, min(end // 4, add_fn // 4 + 24)
    add_prologue = words[lo]
    if (add_prologue & 0xff8003ff) != 0xd10003ff:  # sub sp, sp, #imm
        raise MatchError(f'HAL Basil Add {add_fn:#x} prologue is not sub sp, sp, #imm')
    # Track xA = [x0] -> xB = [xA, #args_offset] -> ldp [xB] + ldr [xB, #0x10].
    ctx_reg = args_reg = args_offset = None
    has_ldp = has_ldr10 = False
    vtable_runners = []
    for idx in range(lo + 1, hi):
        w = words[idx]
        if ctx_reg is None and (w & 0xffffffe0) == 0xf9400000:
            ctx_reg = w & 31
        elif ctx_reg is not None and args_reg is None and (w & 0xffc003e0) == (0xf9400000 | (ctx_reg << 5)):
            off = ((w >> 10) & 0xfff) * 8
            if 0 < off <= 0x7ff8:
                args_reg, args_offset = w & 31, off
        elif args_reg is not None:
            if (w & 0xffff83e0) == (0xa9400000 | (args_reg << 5)):  # ldp xOwner, xInst, [xArgs]
                has_ldp = True
            elif (w & 0xffffffe0) == (0xf9400800 | (args_reg << 5)):  # ldr xMethod, [xArgs, #0x10]
                has_ldr10 = True
        if idx + 1 < hi:
            vt = adrp_add_target(module.image, idx * 4)
            if vt is not None:
                runner = relocs.get(vt + 0x18)
                if runner is not None and runner in module.functions:
                    vtable_runners.append(runner)
    if args_offset is None or not (has_ldp and has_ldr10):
        raise MatchError(f'HAL Basil Add {add_fn:#x} missing expected VM argument-slot layout')
    if len(set(vtable_runners)) != 1:
        raise MatchError(f'HAL Basil Add {add_fn:#x}: expected 1 task-vtable runner, found {len(set(vtable_runners))}')
    return add_prologue, args_offset, vtable_runners[0]


def _hal_basil_parse_execute(module, exec_fn, expected_args_offset):
    """Verify Parallel.Manager.ExecuteAndWait uses the same args_offset and return its first instruction."""
    end = module.functions[exec_fn]
    if not (0x40 <= end - exec_fn <= 0x200):
        raise MatchError(f'HAL Basil ExecuteAndWait {exec_fn:#x} has unexpected size {end - exec_fn:#x}')
    words = module.text
    lo, hi = exec_fn // 4, min(end // 4, exec_fn // 4 + 16)
    exec_prologue = words[lo]
    if (exec_prologue & 0xffc003e0) != 0xa98003e0 and (exec_prologue & 0xff8003ff) != 0xd10003ff:
        raise MatchError(f'HAL Basil ExecuteAndWait {exec_fn:#x} has unexpected prologue {exec_prologue:#x}')
    ctx_reg = args_reg = None
    has_queue_load = False
    for idx in range(lo + 1, hi):
        w = words[idx]
        if ctx_reg is None and (w & 0xffffffe0) == 0xf9400000:
            ctx_reg = w & 31
        elif ctx_reg is not None and args_reg is None and (w & 0xffc003e0) == (0xf9400000 | (ctx_reg << 5)):
            if ((w >> 10) & 0xfff) * 8 != expected_args_offset:
                raise MatchError(f'HAL Basil ExecuteAndWait {exec_fn:#x} args_offset mismatch')
            args_reg = w & 31
        elif args_reg is not None and (w & 0xffffffe0) == (0xf9400000 | (args_reg << 5)):  # ldr xMgr, [xArgs]
            has_queue_load = True
            break
    if not has_queue_load:
        raise MatchError(f'HAL Basil ExecuteAndWait {exec_fn:#x} missing VM queue argument load')
    return exec_prologue


def _hal_basil_verify_runner(module, runner_fn):
    """Verify task runner prologue and [xSelf, #0x10] -> [xInst, #-8] -> [xType, #8] class-name load."""
    end = module.functions[runner_fn]
    words = module.text
    lo, hi = runner_fn // 4, end // 4
    runner_prologue = words[lo]
    if (runner_prologue & 0xff8003ff) != 0xd10003ff:  # sub sp, sp, #imm
        raise MatchError(f'HAL Basil task runner {runner_fn:#x} prologue is not sub sp, sp, #imm')
    self_reg = None
    for idx in range(lo, min(hi, lo + 16)):
        w = words[idx]
        if (w & 0xffe0ffe0) == 0xaa0003e0 and ((w >> 16) & 31) == 0 and 19 <= (w & 31) <= 28:
            self_reg = w & 31
            break
    if self_reg is None:
        raise MatchError(f'HAL Basil task runner {runner_fn:#x} does not save task pointer x0')
    for idx in range(lo, hi - 2):
        w0, w1, w2 = words[idx], words[idx + 1], words[idx + 2]
        # ldp xInst, xMethod, [xSelf, #0x10] OR ldr xInst, [xSelf, #0x10]
        inst_reg = None
        if (w0 & 0xffff83e0) == (0xa9410000 | (self_reg << 5)):
            inst_reg = w0 & 31
        elif (w0 & 0xffffffe0) == (0xf9400800 | (self_reg << 5)):
            inst_reg = w0 & 31
        if inst_reg is None or inst_reg == 31:
            continue
        if (w1 & 0xffffffe0) == (0xf85f8000 | (inst_reg << 5)):  # ldur xType, [xInst, #-8]
            type_reg = w1 & 31
            if type_reg != 31 and (w2 & 0xffffffe0) == (0xf9400400 | (type_reg << 5)):  # ldr xCls, [xType, #8]
                return runner_prologue
    raise MatchError(f'HAL Basil task runner {runner_fn:#x} missing [instance - 8] -> [type + 8] class-name load')


def _hal_basil_locate_ui_onsetup(module):
    """Locate UiSys.Master's OnSetup dispatcher and its single call site inside UiSys.Manager.CreateMaster."""
    str_va = module.image.find(_hal_basil_onsetup_fmt)
    if str_va < 0 or module.image.find(_hal_basil_onsetup_fmt, str_va + 1) >= 0:
        raise MatchError('HAL Basil "%s.OnSetup(UiSys.Master)" string not found uniquely')
    starts = sorted(module.functions)
    ends = [module.functions[s] for s in starts]

    def fn_of(addr):
        pos = bisect.bisect_right(starts, addr) - 1
        return starts[pos] if pos >= 0 and starts[pos] <= addr < ends[pos] else None

    words = module.text
    onsetup_fns = set()
    for i in range(len(words) - 1):
        if adrp_add_target(module.image, i * 4) == str_va:
            fn = fn_of(i * 4)
            if fn is not None:
                onsetup_fns.add(fn)
    if len(onsetup_fns) != 1:
        raise MatchError(f'expected 1 HAL Basil UiSys.Master OnSetup function, found {len(onsetup_fns)}')
    onsetup_fn, = onsetup_fns

    call_sites = []
    for i, w in enumerate(words):
        if (w & 0xfc000000) == 0x94000000:
            tgt = i * 4 + (_signed(w & 0x3ffffff, 26) << 2)
            if tgt == onsetup_fn:
                cfn = fn_of(i * 4)
                if cfn is not None:
                    call_sites.append((cfn, i * 4))
    if len(call_sites) != 1:
        raise MatchError(f'expected 1 HAL Basil OnSetup call site, found {len(call_sites)}')
    create_master_fn, call_site = call_sites[0]

    cm_targets = sorted({tgt for _, _, tgt in _hal_basil_hash_refs(module, _hal_basil_create_master_hash)})
    if cm_targets != [create_master_fn]:
        raise MatchError(f'HAL Basil CreateMaster hash (0xf5f9771c) does not match OnSetup caller {create_master_fn:#x}')
    return create_master_fn, onsetup_fn, call_site - create_master_fn


def _locate_hal_basil_init(module):
    """Locate HAL Basil's Parallel.Manager Add/ExecuteAndWait, task runner, and UiSys OnSetup structurally."""
    add_hits = _hal_basil_hash_refs(module, _hal_basil_add_hash)
    if not add_hits:
        raise MatchError('HAL Basil Parallel.Manager.Add hash (0x8d9bcd82) not found')
    exec_hits = _hal_basil_hash_refs(module, _hal_basil_exec_hash)
    if not exec_hits:
        raise MatchError('HAL Basil Parallel.Manager.ExecuteAndWait hash (0x0b8ea035) not found')
    pairs = []
    for reg_a, _, add_fn in add_hits:
        for reg_e, _, exec_fn in exec_hits:
            if reg_a == reg_e and add_fn != exec_fn:
                pairs.append((add_fn, exec_fn))
    pairs = sorted(set(pairs))
    if len(pairs) != 1:
        raise MatchError(f'expected 1 HAL Basil Add/ExecuteAndWait pair, found {len(pairs)}')
    add_fn, exec_fn = pairs[0]
    relocs = got_values(module.image)
    add_prologue, args_offset, runner_fn = _hal_basil_parse_add(module, add_fn, relocs)
    exec_prologue = _hal_basil_parse_execute(module, exec_fn, args_offset)
    runner_prologue = _hal_basil_verify_runner(module, runner_fn)
    create_master_fn, onsetup_fn, onsetup_call_off = _hal_basil_locate_ui_onsetup(module)
    return (
        add_fn,
        {
            'args_offset': args_offset,
            'add_prologue': struct.pack('<I', add_prologue).hex(),
            'execute_prologue': struct.pack('<I', exec_prologue).hex(),
            'runner_prologue': struct.pack('<I', runner_prologue).hex(),
            'onsetup_call_off': onsetup_call_off,
        },
        {
            'execute and wait': exec_fn,
            'task runner': runner_fn,
            'create master': create_master_fn,
            'ui onsetup': onsetup_fn,
        },
    )


def _hal_basil_initialize_base_system(ctx, args_offset, execute_prologue, add_prologue, runner_prologue, onsetup_call_off):
    """Complete BaseSystem before Info/Decor, deferring BaseSystem's UiSys.Master::OnSetup until Info finishes."""
    execute = ctx.others.get('execute and wait')
    runner = ctx.others.get('task runner')
    create_master = ctx.others.get('create master')
    onsetup = ctx.others.get('ui onsetup')
    scratch = getattr(ctx, 'scratch', 0)
    if None in (execute, runner, create_master, onsetup) or not scratch:
        return  # Missing companion or scratch slot; install nothing.
    add = ctx.base
    onsetup_call = create_master + onsetup_call_off
    ctx.site(add, add_prologue)
    ctx.site(execute, execute_prologue)
    ctx.site(runner, runner_prologue)
    ctx.site(onsetup_call, struct.pack('<I', nso_asm.BL(onsetup_call, onsetup)).hex())
    start, words, labels = ctx.here(), [], {}

    def label(name):
        labels[name] = start + 4 * len(words)

    def addr_label(reg, name):
        words.append(lambda pc, r=reg, n=name: nso_asm.ADRP(r, pc, labels[n]))
        words.append(lambda pc, r=reg, n=name: nso_asm.ADDI(r, r, labels[n] & 0xfff))

    def addr_abs(reg, target):
        words.append(lambda pc, r=reg, t=target: nso_asm.ADRP(r, pc, t))
        words.append(lambda pc, r=reg, t=target: nso_asm.ADDI(r, r, t & 0xfff))

    def cbz_x(reg, target_label):
        words.append(lambda pc, r=reg, n=target_label: nso_asm.CBNZW(r, pc, labels[n]) ^ 0x81000000)

    def cbnz_x(reg, target_label):
        words.append(lambda pc, r=reg, n=target_label: nso_asm.CBNZW(r, pc, labels[n]) ^ 0x80000000)

    def match_string(str_name, fail_label, loop_name):
        addr_label(10, str_name)
        label(loop_name)
        words.extend((0x3840152b, 0x3840154c, 0x6b0c017f))  # ldrb w11,[x9],#1; ldrb w12,[x10],#1; cmp w11,w12
        words.append(lambda pc, fl=fail_label: nso_asm.BEQ(pc, labels[fl]) | 1)  # b.ne fail_label
        words.append(lambda pc, ln=loop_name: nso_asm.CBNZW(11, pc, labels[ln]))

    # Scratch layout at `scratch` (128 bytes, zero-initialized on TIMING_PAGE):
    #   +0x00 defer_active  (1 while InitializeBaseSystem drains inside Add)
    #   +0x08 worker_sp     (sp of the InitializeBaseSystem worker inside task runner)
    #   +0x10 pending_queue (Parallel.Manager* awaiting deferred OnSetup flush)
    #   +0x18 count         (number of deferred UiSys.Master* in slots[0..11])
    #   +0x20 slots[12]     (deferred UiSys.Master* pointers)
    dmb_ish = 0xd5033bbf

    # 1) Parallel.Manager.Add wrapper: drain InitializeBaseSystem before Info/Decor are added.
    label('add_wrapper')
    words.extend((nso_asm.STP_PRE(29, 30, 31, -0x20), 0x910003fd, nso_asm.STRX(0, 31, 2)))
    words.append(lambda pc: nso_asm.BL(pc, labels['add_original']))
    words.extend((nso_asm.LDRX(0, 31, 2), nso_asm.LDRX(8, 0), nso_asm.LDRX(8, 8, args_offset // 8), nso_asm.LDRX(9, 8, 2)))
    cbz_x(9, 'add_return')
    match_string('method', 'add_return', 'add_method_loop')
    words.append(nso_asm.LDRX(9, 8, 1))
    cbz_x(9, 'add_return')
    words.extend((nso_asm.LDUR(9, 9, -8), nso_asm.LDRX(9, 9, 1)))
    cbz_x(9, 'add_return')
    match_string('class', 'add_return', 'add_class_loop')
    addr_abs(10, scratch)
    words.extend((
        nso_asm.STRX(31, 10, 1),  # worker_sp = 0
        nso_asm.STRX(31, 10, 2),  # pending_queue = 0
        nso_asm.STRX(31, 10, 3),  # count = 0
        0x5280002b,               # mov w11, #1
        dmb_ish,
        nso_asm.STRX(11, 10, 0),  # defer_active = 1
        dmb_ish,
        nso_asm.LDRX(0, 31, 2),
    ))
    words.append(lambda pc: nso_asm.BL(pc, labels['exec_original']))
    addr_abs(10, scratch)
    words.extend((
        nso_asm.STRX(31, 10, 0),  # defer_active = 0
        nso_asm.STRX(31, 10, 1),  # worker_sp = 0
        dmb_ish,
        nso_asm.LDRX(11, 10, 3),  # count
    ))
    cbz_x(11, 'add_return')
    words.extend((
        nso_asm.LDRX(0, 31, 2),
        nso_asm.LDRX(8, 0),
        nso_asm.LDRX(8, 8, args_offset // 8),
        nso_asm.LDRX(8, 8, 0),    # Parallel.Manager* queue
        nso_asm.STRX(8, 10, 2),   # pending_queue = queue
    ))
    label('add_return')
    words.extend((nso_asm.LDP_POST(29, 30, 31, 0x20), 0xd65f03c0))
    label('add_original')
    words.append(int.from_bytes(bytes.fromhex(add_prologue), 'little'))
    words.append(lambda pc: nso_asm.B(pc, add + 4))

    # 2) Task runner wrapper: record worker_sp while Scn.Step.Modules runs under defer_active.
    label('runner_wrapper')
    addr_abs(16, scratch)
    words.append(nso_asm.LDRX(17, 16, 0))  # defer_active
    cbnz_x(17, 'runner_defer')
    label('runner_original')
    words.append(int.from_bytes(bytes.fromhex(runner_prologue), 'little'))
    words.append(lambda pc: nso_asm.B(pc, runner + 4))
    label('runner_defer')
    words.append(nso_asm.LDRX(9, 0, 2))    # [task + 0x10] = instance
    cbz_x(9, 'runner_original')
    words.extend((nso_asm.LDUR(9, 9, -8), nso_asm.LDRX(9, 9, 1)))
    cbz_x(9, 'runner_original')
    match_string('class', 'runner_original', 'runner_class_loop')
    words.extend((
        nso_asm.STP_PRE(29, 30, 31, -0x10),
        0x910003fd,
        nso_asm.ADDI(17, 31, 0),  # mov x17, sp
        nso_asm.STRX(17, 16, 1),  # worker_sp = sp
        dmb_ish,
    ))
    words.append(lambda pc: nso_asm.BL(pc, labels['runner_original']))
    addr_abs(16, scratch)
    words.extend((
        nso_asm.STRX(31, 16, 1),  # worker_sp = 0
        dmb_ish,
        nso_asm.LDP_POST(29, 30, 31, 0x10),
        0xd65f03c0,
    ))

    # 3) CreateMaster -> UiSys.Master::OnSetup call wrapper: defer only on the BaseSystem worker stack.
    label('onsetup_wrapper')
    addr_abs(16, scratch)
    words.append(nso_asm.LDRX(17, 16, 1))  # worker_sp
    cbz_x(17, 'onsetup_run')
    words.extend((
        nso_asm.ADDI(9, 31, 0),            # mov x9, sp
        0xcb090229,                        # sub x9, x17, x9
        0xf140213f,                        # cmp x9, #0x8000 (32 KiB)
    ))
    words.append(lambda pc: nso_asm.BEQ(pc, labels['onsetup_run']) | 2)  # b.hs onsetup_run
    cbz_x(9, 'onsetup_run')
    words.extend((
        nso_asm.LDRX(10, 16, 3),           # count
        0xf100001f | (_hal_basil_defer_cap << 10) | (10 << 5),  # cmp x10, #12
    ))
    words.append(lambda pc: nso_asm.BEQ(pc, labels['onsetup_run']) | 2)  # b.hs onsetup_run
    words.extend((
        nso_asm.ADDI(11, 16, 0x20),        # &slots[0]
        0xf82a7960,                        # str x0, [x11, x10, lsl #3]
        nso_asm.ADDI(10, 10, 1),
        nso_asm.STRX(10, 16, 3),           # count = count + 1
        0xd65f03c0,                        # ret (deferred)
    ))
    label('onsetup_run')
    addr_abs(16, onsetup)
    words.append(nso_asm.BR(16))

    # 4) Parallel.Manager.ExecuteAndWait wrapper: flush deferred OnSetup calls after Info/Decor finish.
    label('exec_wrapper')
    addr_abs(16, scratch)
    words.append(nso_asm.LDRX(17, 16, 2))  # pending_queue
    cbnz_x(17, 'exec_check')
    label('exec_original')
    words.append(int.from_bytes(bytes.fromhex(execute_prologue), 'little'))
    words.append(lambda pc: nso_asm.B(pc, execute + 4))
    label('exec_check')
    words.extend((
        nso_asm.LDRX(8, 0),
        nso_asm.LDRX(8, 8, args_offset // 8),
        nso_asm.LDRX(8, 8, 0),             # queue
        nso_asm.CMPR(8, 17),
    ))
    words.append(lambda pc: nso_asm.BEQ(pc, labels['exec_original']) | 1)  # b.ne exec_original
    words.extend((
        nso_asm.STP_PRE(29, 30, 31, -0x30),
        0x910003fd,
        nso_asm.STP(19, 20, 31, 0x10),
        nso_asm.STRX(21, 31, 4),
    ))
    words.append(lambda pc: nso_asm.BL(pc, labels['exec_original']))
    addr_abs(19, scratch)
    words.extend((
        nso_asm.STRX(31, 19, 2),           # pending_queue = 0
        nso_asm.LDRX(20, 19, 3),           # total = count
        nso_asm.STRX(31, 19, 3),           # count = 0
        nso_asm.MOVX(21, 31),              # i = 0
    ))
    label('flush_loop')
    words.append(nso_asm.CMPR(21, 20))
    words.append(lambda pc: nso_asm.BEQ(pc, labels['flush_done']) | 2)  # b.hs flush_done
    words.extend((
        nso_asm.ADDI(8, 19, 0x20),
        0xf8757900,                        # ldr x0, [x8, x21, lsl #3]
        nso_asm.ADDI(21, 21, 1),
    ))
    addr_abs(16, onsetup)
    words.append(nso_asm.BLR(16))
    words.append(lambda pc: nso_asm.B(pc, labels['flush_loop']))
    label('flush_done')
    words.extend((
        nso_asm.LDRX(21, 31, 4),
        nso_asm.LDP(19, 20, 31, 0x10),
        nso_asm.LDP_POST(29, 30, 31, 0x30),
        0xd65f03c0,
    ))

    for name, value in [('method', b'InitializeBaseSystem\0'), ('class', b'Scn.Step.Modules\0')]:
        label(name)
        value += b'\0' * (-len(value) % 4)
        words.extend(struct.unpack('<' + 'I' * (len(value) // 4), value))
    for word in words:
        ctx.emit(word(ctx.here()) if callable(word) else word)
    ctx.put(add, [nso_asm.B(add, labels['add_wrapper'])],
            'HAL Basil: complete Modules.InitializeBaseSystem before Info/Decor are added')
    ctx.put(runner, [nso_asm.B(runner, labels['runner_wrapper'])],
            'HAL Basil: track InitializeBaseSystem worker stack for deferred UiSys OnSetup')
    ctx.put(onsetup_call, [nso_asm.BL(onsetup_call, labels['onsetup_wrapper'])],
            'HAL Basil: defer UiSys.Master::OnSetup during InitializeBaseSystem until Info completes')
    ctx.put(execute, [nso_asm.B(execute, labels['exec_wrapper'])],
            'HAL Basil: flush deferred UiSys.Master::OnSetup after Info/Decor complete')


def hal_basil_initialize_base_system(ctx):
    f = ctx.found
    _hal_basil_initialize_base_system(
        ctx, f['args_offset'], f['execute_prologue'], f['add_prologue'], f['runner_prologue'], f['onsetup_call_off'],
    )


_ktgl_flag_only_ops = frozenset(('cmp', 'cmn', 'tst', 'fcmp', 'fcmpe', 'ccmp', 'ccmn'))
_ktgl_flag_readers = frozenset((
    'b.eq', 'b.ne', 'b.cs', 'b.hs', 'b.cc', 'b.lo', 'b.mi', 'b.pl',
    'b.vs', 'b.vc', 'b.hi', 'b.ls', 'b.ge', 'b.lt', 'b.gt', 'b.le',
    'csel', 'csinc', 'csinv', 'csneg', 'cset', 'csetm', 'cinc', 'cinv', 'cneg',
    'ccmp', 'ccmn', 'fcsel', 'fccmp', 'fccmpe', 'adc', 'adcs', 'sbc', 'sbcs',
    'ngc', 'ngcs', 'mrs',
))


def _ktgl_gpr_num(name):
    if len(name) >= 2 and name[0] in ('x', 'w') and name[1:].isdigit():
        return int(name[1:])
    return None


def _ktgl_op_gprs(op):
    rd, wr = op.regs_access()
    rset = {n for r in rd if (n := _ktgl_gpr_num(op.reg_name(r))) is not None}
    if op.mnemonic in _ktgl_flag_only_ops:
        wset = set()
    else:
        wset = {n for r in wr if (n := _ktgl_gpr_num(op.reg_name(r))) is not None}
    return rset, wset


def _ktgl_reg_dead_at(fn, ops, start_idx, reg_num):
    """True when no intra-function path from start_idx reads x/w<reg_num> before overwriting it or returning."""
    n = len(ops)
    seen, stack = set(), [start_idx]
    while stack:
        i = stack.pop()
        if i in seen or not 0 <= i < n:
            continue
        seen.add(i)
        op = ops[i]
        rset, wset = _ktgl_op_gprs(op)
        if reg_num in rset:
            return False
        if reg_num in wset:
            continue
        mn = op.mnemonic
        if mn in ('ret', 'retaa', 'retab'):
            continue
        if mn == 'br':
            return False
        if mn in ('bl', 'blr') and reg_num < 19:
            continue
        br = _relative(fn.words[i])
        if br:
            tgt = (op.address + br[1] - fn.start) // 4
            if mn == 'b':
                if not 0 <= tgt < n:
                    return False
                stack.append(tgt)
            else:
                if 0 <= tgt < n:
                    stack.append(tgt)
                stack.append(i + 1)
        else:
            stack.append(i + 1)
    return True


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


def _idtech_find_all_cstrs(img, text_end, text):
    needle = b'\0' + text + b'\0'
    out, pos = [], text_end
    while True:
        i = img.find(needle, pos)
        if i < 0:
            return out
        out.append(i + 1)
        pos = i + 1


def _idtech_find_adrp_add_refs(ws, target_vas):
    """[(adrp_idx, add_idx, dst_reg, target_va)] for every adrp+add pair in ws resolving to any VA in target_vas."""
    pages = {}
    for va in target_vas:
        pages.setdefault(va & ~0xfff, set()).add(va & 0xfff)
    hits = []
    n = len(ws)
    for i, w in enumerate(ws):
        if (w & 0x9f000000) != 0x90000000:
            continue
        p = adrp(w, i * 4)
        if p is None or p[1] not in pages:
            continue
        rd = w & 31
        los = pages[p[1]]
        for j in range(i + 1, min(i + 10, n)):
            u = ws[j]
            if (u & 0xffc00000) == 0x91000000 and ((u >> 5) & 31) == rd:
                lo = (u >> 10) & 0xfff
                if lo in los:
                    hits.append((i, j, u & 31, p[1] + lo))
                break
            if _relative(u) or u in (0xd65f03c0, 0xd65f0bff, 0xd65f0fff):
                break
    return hits


def _idtech_find_cvar_got(module, cvar_name):
    """Resolve an id Tech 6 CVar's GOT slot VA from its idCVar(this, name, ...) constructor call."""
    vas = _idtech_find_all_cstrs(module.image, module.text_end, cvar_name)
    if not vas:
        raise MatchError(f'id Tech CVar string {cvar_name.decode("ascii")!r} not found')
    ws = module.text
    n = len(ws)
    gots = set()
    for adrp_i, add_i, name_reg, _ in _idtech_find_adrp_add_refs(ws, vas):
        if name_reg != 1:  # idCVar::idCVar(x0=this, x1=name, ...)
            continue
        # Find the constructor's `this` register (direct x0 or `mov x0, xObj` before the constructor bl).
        lo_i = max(0, adrp_i - 8)
        for k in range(adrp_i - 1, lo_i - 1, -1):
            if (ws[k] & 0xfc000000) == 0x94000000:
                lo_i = k + 1
                break
        hi_i = min(n, add_i + 14)
        for k in range(add_i + 1, hi_i):
            if (ws[k] & 0xfc000000) == 0x94000000:
                hi_i = k
                break
        obj_reg = 0
        for k in range(add_i + 1, hi_i):
            u = ws[k]
            if (u & 0xffe0ffe0) == 0xaa0003e0 and (u & 31) == 0:  # mov x0, xObj
                obj_reg = (u >> 16) & 31
                break
        # Locate the GOT load `adrp xP, page; ... ldr xObj, [xP, #lo]` in [lo_i, hi_i).
        for k in range(lo_i, hi_i):
            wk = ws[k]
            if (wk & 0x9f000000) != 0x90000000:
                continue
            p = adrp(wk, k * 4)
            if p is None:
                continue
            rp = wk & 31
            for m in range(k + 1, min(k + 8, hi_i)):
                um = ws[m]
                if (um & 0xffc003ff) == (0xf9400000 | (rp << 5) | obj_reg):
                    gots.add(p[1] + ((um >> 10) & 0xfff) * 8)
                    break
    if len(gots) != 1:
        raise MatchError(f'expected 1 GOT slot for id Tech CVar {cvar_name.decode("ascii")!r}, found {len(gots)}')
    return gots.pop()


def _idtech_got_load_sites(ws, starts, functions, got_va):
    """{fn_start: [(adrp_idx, ldr_idx, dst_reg), ...]} for every adrp+ldr loading got_va inside an unwind function."""
    page, lo = got_va & ~0xfff, got_va & 0xfff
    if lo & 7:
        return {}
    imm_bits = (lo // 8) << 10
    out = {}
    n = len(ws)
    for i, w in enumerate(ws):
        if (w & 0x9f000000) != 0x90000000:
            continue
        p = adrp(w, i * 4)
        if p is None or p[1] != page:
            continue
        rp = w & 31
        for j in range(i + 1, min(i + 8, n)):
            u = ws[j]
            if (u & 0xffffffe0) == (0xf9400000 | imm_bits | (rp << 5)):
                pos = bisect.bisect_right(starts, i * 4) - 1
                if pos >= 0 and starts[pos] <= i * 4 < functions[starts[pos]]:
                    out.setdefault(starts[pos], []).append((i, j, u & 31))
                break
            if _relative(u) or u in (0xd65f03c0, 0xd65f0bff, 0xd65f0fff):
                break
    return out


def _idtech_parse_got_load(ws, base_idx, start_k, end_k):
    """Find the first adrp+ldr 64-bit GOT load in [start_k, end_k) (fn-relative), returning (adrp_k, ldr_k, dst_reg, got_va) or None."""
    for k in range(start_k, end_k):
        wk = ws[k]
        if (wk & 0x9f000000) != 0x90000000:
            continue
        p = adrp(wk, (base_idx + k) * 4)
        if p is None:
            continue
        rp = wk & 31
        for m in range(k + 1, min(k + 6, end_k)):
            um = ws[m]
            if (um & 0xffc003e0) == (0xf9400000 | (rp << 5)):
                return k, m, um & 31, p[1] + ((um >> 10) & 0xfff) * 8
    return None


def _locate_idtech_session_getter(module, starts):
    """Locate idSessionLocal::GetState via its diagnostic string and parse its state-translation table."""
    vas = _idtech_find_all_cstrs(module.image, module.text_end, b'GetState: Unknown state in idSessionLocal')
    if len(vas) != 1:
        raise MatchError(f'expected 1 idSessionLocal::GetState diagnostic string, found {len(vas)}')
    refs = _idtech_find_adrp_add_refs(module.text, vas)
    if len(refs) != 1:
        raise MatchError(f'expected 1 idSessionLocal::GetState reference, found {len(refs)}')
    err_adrp_abs = refs[0][0]
    pos = bisect.bisect_right(starts, err_adrp_abs * 4) - 1
    if pos < 0 or not (starts[pos] <= err_adrp_abs * 4 < module.functions[starts[pos]]):
        raise MatchError('idSessionLocal::GetState reference is outside unwind functions')
    fn_start = starts[pos]
    fn_end = module.functions[fn_start]
    fws = module.text[fn_start // 4:fn_end // 4]
    if len(fws) < 7 or len(fws) > 32:
        raise MatchError(f'unexpected idSessionLocal::GetState size {fn_end - fn_start:#x}')
    w0, w1, w2 = fws[0], fws[1], fws[2]
    # ldrsw xIdx, [x0, #state_off] (0xb9800000) or ldr wIdx, [x0, #state_off] (0xb9400000)
    if (w0 & 0xff8003e0) != 0xb9400000 and (w0 & 0xffc003e0) != 0xb9800000:
        raise MatchError('idSessionLocal::GetState lacks raw-state load from [x0, #off]')
    r_idx = w0 & 31
    state_off = ((w0 >> 10) & 0xfff) * 4
    if (w1 & 0xffc003ff) != (0x7100001f | (r_idx << 5)):  # cmp wIdx, #table_len
        raise MatchError('idSessionLocal::GetState lacks table bounds cmp')
    table_len = (w1 >> 10) & 0xfff
    if table_len < 7 or (w2 & 0xff00001f) != 0x54000002:  # b.hs err_path
        raise MatchError('idSessionLocal::GetState lacks b.hs bounds branch')
    p = adrp(fws[3], fn_start + 12)
    if p is None or (fws[4] & 0xffc003e0) != (0x91000000 | (p[0] << 5)):
        raise MatchError('idSessionLocal::GetState table address load does not match')
    r_tbl = fws[4] & 31
    table = p[1] + ((fws[4] >> 10) & 0xfff)
    # ldr w0, [xTbl, xIdx, lsl #2]; ret
    if fws[5] != (0xb8607800 | (r_idx << 16) | (r_tbl << 5)) or fws[6] != 0xd65f03c0:
        raise MatchError('idSessionLocal::GetState table lookup / ret does not match')
    if not module.text_end <= table <= len(module.image) - table_len * 4:
        raise MatchError('id Tech session-state table is outside the data segments')
    states = struct.unpack_from(f'<{table_len}I', module.image, table)
    if states.count(6) != 1:
        raise MatchError('id Tech session-state table has no unique live-play state')
    return fn_start, state_off, states.index(6)


def _locate_idtech_adaptive_present(module):
    """Locate DOOM (2016) / id Tech 6 presenter, clock guard contract, and session getter structurally."""
    starts = sorted(module.functions)
    ws = module.text

    getter, state_off, live_play = _locate_idtech_session_getter(module, starts)
    swap_got = _idtech_find_cvar_got(module, b'r_swapInterval')
    fixed_tic_got = _idtech_find_cvar_got(module, b'com_fixedTic')
    adaptive_tick_got = _idtech_find_cvar_got(module, b'com_adaptiveTick')
    immediate_got = _idtech_find_cvar_got(module, b'com_adaptiveTickImmediateMode')

    # 1. Derive (session_got, timing_got, vtable_off, timing_flag_off, cvar_val_off) from the clock guard chain.
    fixed_users = _idtech_got_load_sites(ws, starts, module.functions, fixed_tic_got)
    adapt_users = _idtech_got_load_sites(ws, starts, module.functions, adaptive_tick_got)
    imm_users = _idtech_got_load_sites(ws, starts, module.functions, immediate_got)
    clock_cands = sorted(set(fixed_users) & set(adapt_users) & set(imm_users))
    clock_contracts = {}
    for fn_start in clock_cands:
        fn_end = module.functions[fn_start]
        base_i = fn_start // 4
        fws = ws[base_i:fn_end // 4]
        for adrp_abs, ldr_abs, r_fix in fixed_users[fn_start]:
            k0 = ldr_abs - base_i
            # Find ldr w*, [xFix, #cvar_val_off]; cbz w*, ...
            cvar_val_off = cbz1_k = None
            for k in range(k0 + 1, min(len(fws) - 1, k0 + 5)):
                u = fws[k]
                if (u & 0xffc003e0) == (0xb9400000 | (r_fix << 5)):
                    r_val = u & 31
                    if (fws[k + 1] & 0xff00001f) == (0x34000000 | r_val):
                        cvar_val_off, cbz1_k = ((u >> 10) & 0xfff) * 4, k + 1
                        break
            if cvar_val_off is None or cbz1_k is None:
                continue
            # Next: load adaptive_tick_got -> ldr w*, [xAd, #cvar_val_off]; cbz w*, ...
            ad_load = _idtech_parse_got_load(fws, base_i, cbz1_k + 1, min(len(fws), cbz1_k + 6))
            if ad_load is None or ad_load[3] != adaptive_tick_got:
                continue
            _, ad_ldr_k, r_ad, _ = ad_load
            if ad_ldr_k + 2 >= len(fws):
                continue
            u_ad = fws[ad_ldr_k + 1]
            if (u_ad & 0xffffffe0) != (0xb9400000 | ((cvar_val_off // 4) << 10) | (r_ad << 5)):
                continue
            r_adval = u_ad & 31
            if (fws[ad_ldr_k + 2] & 0xff00001f) != (0x34000000 | r_adval):
                continue
            cbz2_k = ad_ldr_k + 2
            # Next: load session_got -> ldr x0, [xS]; ldr xVt, [x0]; ldr xFn, [xVt, #vtable_off]; blr xFn; cmp w0, #6; b.ne
            sess_load = _idtech_parse_got_load(fws, base_i, cbz2_k + 1, min(len(fws), cbz2_k + 6))
            if sess_load is None or sess_load[1] + 6 >= len(fws):
                continue
            _, s_k, r_s, session_got = sess_load
            if fws[s_k + 1] != (0xf9400000 | (r_s << 5)):  # ldr x0, [xS]
                continue
            w_vt, w_fn, w_blr, w_cmp, w_bne = fws[s_k + 2:s_k + 7]
            if (w_vt & 0xffffffe0) != 0xf9400000:  # ldr xVt, [x0]
                continue
            r_vt = w_vt & 31
            if (w_fn & 0xffc003e0) != (0xf9400000 | (r_vt << 5)):  # ldr xFn, [xVt, #vtable_off]
                continue
            r_fn = w_fn & 31
            vtable_off = ((w_fn >> 10) & 0xfff) * 8
            if w_blr != (0xd63f0000 | (r_fn << 5)) or w_cmp != 0x7100181f or (w_bne & 0xff00001f) != 0x54000001:
                continue
            # Next: load timing_got -> ldr xT, [xTm]; ldrb w*, [xT, #timing_flag_off]; cbz w*, ...
            tm_load = _idtech_parse_got_load(fws, base_i, s_k + 7, min(len(fws), s_k + 12))
            if tm_load is None or tm_load[1] + 3 >= len(fws):
                continue
            _, t_k, r_tm, timing_got = tm_load
            w_tptr, w_tflg, w_tcbz = fws[t_k + 1:t_k + 4]
            if (w_tptr & 0xffffffe0) != (0xf9400000 | (r_tm << 5)):  # ldr xT, [xTm]
                continue
            r_tptr = w_tptr & 31
            if (w_tflg & 0xffc003e0) != (0x39400000 | (r_tptr << 5)):  # ldrb w*, [xT, #timing_flag_off]
                continue
            r_tflg = w_tflg & 31
            timing_flag_off = (w_tflg >> 10) & 0xfff
            if (w_tcbz & 0xff00001f) != (0x34000000 | r_tflg):
                continue
            contract = (session_got, timing_got, vtable_off, timing_flag_off, cvar_val_off)
            clock_contracts.setdefault(contract, []).append((fn_end - fn_start, fn_start))
    if len(clock_contracts) != 1:
        raise MatchError(f'expected 1 unique id Tech adaptive clock contract, found {len(clock_contracts)}')
    (session_got, timing_got, vtable_off, timing_flag_off, cvar_val_off), clocks = next(iter(clock_contracts.items()))
    clock_start = max(clocks)[1]

    # 2. Locate the unique presenter reading r_swapInterval and applying the two-refresh floor before NVN present interval.
    swap_users = _idtech_got_load_sites(ws, starts, module.functions, swap_got)
    pres_hits = []
    for fn_start, sites in swap_users.items():
        fn_end = module.functions[fn_start]
        base_i = fn_start // 4
        fws = ws[base_i:fn_end // 4]
        fn = Function(module, fn_start, [])
        targets = fn.branch_targets()
        ops = None
        for _, ldr_abs, r_cvar in sites:
            k = ldr_abs - base_i
            if k + 6 >= len(fws):
                continue
            w_req = fws[k + 1]
            if (w_req & 0xffffffe0) != (0xb9400000 | ((cvar_val_off // 4) << 10) | (r_cvar << 5)):
                continue
            r_req = w_req & 31
            w_tst, w_mov2, w_csel1, w_cmp, w_csel2 = fws[k + 2:k + 7]
            if (w_tst & 0xfffffc1f) != 0x7200001f:  # tst wFlag, #1
                continue
            r_flag = (w_tst >> 5) & 31
            if r_flag == r_req or r_flag == 31:
                continue
            if (w_mov2 & 0xffffffe0) not in (0x321f03e0, 0x52800040):  # mov wFloor, #2
                continue
            r_floor = w_mov2 & 31
            if r_floor in (r_req, r_flag, 31):
                continue
            if w_csel1 != (0x1a9f1000 | (r_floor << 5) | r_floor):  # csel wFloor, wFloor, wzr, ne
                continue
            if w_cmp != (0x6b00001f | (r_req << 16) | (r_floor << 5)):  # cmp wFloor, wReq
                continue
            if (w_csel2 & 0xffffffe0) != (0x1a80c000 | (r_req << 16) | (r_floor << 5)):  # csel wOut, wFloor, wReq, gt
                continue
            r_out = w_csel2 & 31
            site_k = k + 3
            if any(fn_start + j * 4 in targets for j in range(k + 2, k + 7)):
                continue
            # Confirm GetPresentInterval (blr) -> cmp w0, wOut -> b.eq -> SetPresentInterval (mov w1, wOut; blr).
            tail = fws[k + 7:min(len(fws), k + 26)]
            cmp_out = 0x6b00001f | (r_out << 16)
            mov_w1 = 0x2a0003e1 | (r_out << 16)
            blr_idxs = [j for j, u in enumerate(tail) if (u & 0xfffffc1f) == 0xd63f0000]
            if len(blr_idxs) < 2:
                continue
            b1, b2 = blr_idxs[0], blr_idxs[1]
            if b1 + 2 >= b2 or tail[b1 + 1] != cmp_out or (tail[b1 + 2] & 0xff00001f) != 0x54000000:
                continue
            if mov_w1 not in tail[b1 + 3:b2]:
                continue
            if ops is None:
                ops = fn._decoded()
            # Choose 3 caller-saved scratch registers verified dead at site_k (prefer x10, x11, x12 for DOOM 1.4.1 parity).
            scratch = [
                r for r in (10, 11, 12, 13, 14, 15, 16, 17, 8, 9)
                if r not in (r_floor, r_req, r_flag) and _ktgl_reg_dead_at(fn, ops, site_k, r)
            ][:3]
            if len(scratch) < 3:
                continue
            pres_hits.append((fn_start, {
                'site_off': site_k * 4,
                'orig_word': struct.pack('<I', w_mov2).hex(),
                'tst_word': int(w_tst),
                'r_floor': r_floor,
                'r_req': r_req,
                'r_flag': r_flag,
                'scratch': tuple(scratch),
                'fixed_tic': fixed_tic_got,
                'adaptive_tick': adaptive_tick_got,
                'session': session_got,
                'timing': timing_got,
                'cvar_val_off': cvar_val_off,
                'timing_flag_off': timing_flag_off,
                'vtable_off': vtable_off,
                'state_off': state_off,
                'live_play': live_play,
            }))
    if len(pres_hits) != 1:
        raise MatchError(f'expected 1 id Tech adaptive present site, found {len(pres_hits)}')
    pres_start, found = pres_hits[0]
    return pres_start, found, {'clock': clock_start, 'session getter': getter}


def idtech_adaptive_present(ctx):
    clock, getter = ctx.others['clock'], ctx.others['session getter']
    f = ctx.found
    if isinstance(f, dict):
        fixed_tic = f['fixed_tic']
        adaptive_tick = f['adaptive_tick']
        session = f['session']
        timing = f['timing']
        site = ctx.base + f['site_off']
        orig_word = f['orig_word']
        tst_word = f['tst_word']
        r_floor, r_req = f['r_floor'], f['r_req']
        s0, s1, s2 = f['scratch']
        cvar_val_off = f['cvar_val_off']
        timing_flag_off = f['timing_flag_off']
        vtable_off = f['vtable_off']
        state_off = f['state_off']
        live_play = f['live_play']
    else:
        fixed_tic = ctx.address(clock + 0x11c)
        adaptive_tick = ctx.address(clock + 0x130)
        session = ctx.address(clock + 0x140)
        timing = ctx.address(clock + 0x160)
        site = ctx.base + 0xf4
        orig_word = 'e8031f32'  # mov w8, #2, the present floor after tst w20, #1
        tst_word = 0x7200029f
        r_floor, r_req = 8, 9
        s0, s1, s2 = 10, 11, 12
        cvar_val_off, timing_flag_off, vtable_off, state_off = 0x30, 0x24, 0x60, 0xf0
        live_play = f

    ctx.site(site, orig_word)
    start = ctx.here()
    words, branches = [], []

    def keep_floor_if(condition):
        branches.append((len(words), condition))
        words.append(0)

    def load_got(address):
        words.append(nso_asm.ADRP(s0, start + 4 * len(words), address))
        words.append(nso_asm.LDRX(s0, s0, (address & 0xfff) // 8))

    words.append(0x52800040 | r_floor)  # mov wFloor, #2, the original floor
    keep_floor_if(0)  # EQ from the original tst: the floor is already off
    words.append(0x7100041f | (r_req << 5))  # cmp wReq, #1, the requested r_swapInterval
    keep_floor_if(1)  # NE
    for setting in (fixed_tic, adaptive_tick):
        load_got(setting)
        words.extend((
            0xb9400000 | ((cvar_val_off // 4) << 10) | (s0 << 5) | s0,  # ldr wS0, [xS0, #cvar_val_off]
            0x7100001f | (s0 << 5),                                     # cmp wS0, #0
        ))
        keep_floor_if(0)
    load_got(timing)
    words.extend((
        nso_asm.LDRX(s0, s0),
        0x39400000 | (timing_flag_off << 10) | (s0 << 5) | s0,          # ldrb wS0, [xS0, #timing_flag_off]
        0x7100001f | (s0 << 5),                                         # cmp wS0, #0
    ))
    keep_floor_if(0)
    load_got(session)
    words.extend((nso_asm.LDRX(s0, s0), 0xf100001f | (s0 << 5)))        # cmp xS0, #0
    keep_floor_if(0)
    words.extend((nso_asm.LDRX(s1, s0), nso_asm.LDRX(s1, s1, vtable_off // 8)))
    words.append(nso_asm.ADRP(s2, start + 4 * len(words), getter))
    words.extend((nso_asm.ADDI(s2, s2, getter & 0xfff), nso_asm.CMPR(s1, s2)))
    keep_floor_if(1)  # only the verified getter uses this field and table
    words.append(0xb9400000 | ((state_off // 4) << 10) | (s0 << 5) | s0)  # ldr wS0, [xS0, #state_off]
    words.append(0x7100001f | (live_play << 10) | (s0 << 5))              # cmp wS0, #live_play
    keep_floor_if(1)
    words.append(0x52800000 | r_floor)  # mov wFloor, #0: let the native one-refresh request through
    done = start + 4 * len(words)
    words.extend((tst_word, nso_asm.B(done + 4, site + 4)))  # restore tst wFlag, #1 and resume at csel
    for index, condition in branches:
        words[index] = nso_asm.BEQ(start + 4 * index, done) | condition
    for word in words:
        ctx.emit(word)
    ctx.put(site, [nso_asm.B(site, start)], 'id Tech: honor one refresh only while the gameplay clock is adaptive')


def _locate_idtech_immediate_tick_scale(module):
    """Locate id Tech 6's immediate adaptive ticker and its hardcoded 0.96f scale load structurally."""
    starts = sorted(module.functions)
    ws = module.text
    max_hz_got = _idtech_find_cvar_got(module, b'com_adaptiveTickMaxHz')
    users = _idtech_got_load_sites(ws, starts, module.functions, max_hz_got)
    hits = []
    for fn_start in users:
        fn_end = module.functions[fn_start]
        if fn_end - fn_start > 0x400:
            continue
        base_i = fn_start // 4
        fws = ws[base_i:fn_end // 4]
        # Confirm 1,000,000 us constant (0x000f4240) built via mov/movk + udiv (microsecond immediate ticker).
        us_regs = set()
        for k, u in enumerate(fws):
            if (u & 0xffffffe0) == 0x52884800:  # mov wR, #0x4240
                r = u & 31
                if any(v == (0x72a001e0 | r) for v in fws[k + 1:min(len(fws), k + 6)]):  # movk wR, #0xf, lsl #16
                    us_regs.add(r)
            elif (u & 0xffffffe0) == 0x52a001e0:  # mov wR, #0xf0000
                r = u & 31
                if any(v == (0x72884800 | r) for v in fws[k + 1:min(len(fws), k + 6)]):  # movk wR, #0x4240
                    us_regs.add(r)
        if not any((u & 0xffe0fc00) == 0x9ac00800 and ((u >> 5) & 31) in us_regs for u in fws):  # udiv x*, xUs, x*
            continue
        # Locate adrp xP, page; ... ldr sScale, [xP, #lo] loading 0.96f (0x3f75c290) into fmadd sOut, sA, sScale, sB -> fcvtzu.
        fn = Function(module, fn_start, [])
        targets = fn.branch_targets()
        fn_hits = []
        adrp_pages = {}
        for k, u in enumerate(fws):
            if fn_start + k * 4 in targets:
                adrp_pages.clear()
            if (u & 0x9f000000) == 0x90000000:
                p = adrp(u, (base_i + k) * 4)
                if p is not None:
                    adrp_pages[p[0]] = p[1]
                continue
            if (u & 0xffc00000) == 0xbd400000:  # ldr sScale, [xP, #lo]
                rn = (u >> 5) & 31
                if rn in adrp_pages:
                    literal = adrp_pages[rn] + ((u >> 10) & 0xfff) * 4
                    if (module.text_end <= literal <= len(module.image) - 4
                            and struct.unpack_from('<I', module.image, literal)[0] == 0x3f75c290):
                        s_reg = u & 31
                        # Verify ucvtf s*, x* precedes and fmadd sOut, ..., s_reg, ... -> fcvtzu x*, sOut follows.
                        has_ucvtf = any((v & 0xfffffc00) == 0x9e230000 for v in fws[max(0, k - 8):k])
                        fmadd_k = next((
                            m for m in range(k + 1, min(len(fws), k + 8))
                            if (fws[m] & 0xffe08000) == 0x1f000000
                            and (((fws[m] >> 5) & 31) == s_reg or ((fws[m] >> 16) & 31) == s_reg)
                        ), None)
                        if has_ucvtf and fmadd_k is not None:
                            s_out = fws[fmadd_k] & 31
                            has_fcvtzu = any(
                                (v & 0xfffffce0) == (0x9e390000 | (s_out << 5))
                                for v in fws[fmadd_k + 1:min(len(fws), fmadd_k + 6)]
                            )
                            if has_fcvtzu and fn_start + k * 4 not in targets:
                                fn_hits.append((k * 4, struct.pack('<I', u).hex(), s_reg))
            # Clear adrp tracking on non-adrp GPR writes to tracked page registers.
            if (u & 0x1f) in adrp_pages and (u & 0xffc00000) != 0xbd400000:
                adrp_pages.pop(u & 0x1f, None)
        if len(fn_hits) == 1:
            site_off, orig_word, s_reg = fn_hits[0]
            hits.append((fn_start, {'site_off': site_off, 'orig_word': orig_word, 's_reg': s_reg}))
    if len(hits) != 1:
        raise MatchError(f'expected 1 id Tech immediate adaptive tick scale site, found {len(hits)}')
    return hits[0]


def idtech_immediate_tick_scale(ctx):
    f = ctx.found
    if isinstance(f, dict):
        site = ctx.base + f['site_off']
        orig_word = f['orig_word']
        fmov_one = 0x1e2e1000 | f['s_reg']
    else:
        site = ctx.base + 0x78
        orig_word = f
        fmov_one = 0x1e2e1001
    ctx.site(site, orig_word)
    ctx.put(site, [fmov_one], 'id Tech: replace 0.96f scale with 1.0f in immediate adaptive tick')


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
