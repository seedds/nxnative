"""id Tech / Motor engine-wide rewriter patches (offline BLAS, adaptive present, tick scale)."""

import bisect
import struct

import nso_asm
from loader_census import adrp, ldr64
from nso_match import Function, MatchError, _relative, locator_searches

from .common import _is_branch_or_ret, _ktgl_reg_dead_at, _reg_num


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
