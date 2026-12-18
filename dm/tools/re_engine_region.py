#!/usr/bin/env python3
"""Switch 2 RE Engine's 32 GiB virtual allocator and 16 GiB GPU pool budget clamps in main,
found structurally without build IDs or function hashes: patch_nso.py places observation gate
OBS_RE_ENGINE_REGION on all three size loads so the host (dm/host/hle_svc.c "RE Engine Switch 2
virtual allocator and GPU pool budget") adapts both reservations at run time to alias_room().

Switch 2 RE Engine titles (Resident Evil Village, Resident Evil Requiem, PRAGMATA, Resident Evil 7,
Devil May Cry 5, Monster Hunter Stories 3) make two large startup alias reservations totalling
~38.4-39.1 GiB:
1. Virtual-allocator initializer: allocates 0x610000 bytes of metadata via AllocateAddressRegion +
   AllocateMemoryPages, zeroes 0x2e8 bytes, then calls AllocateAddressRegion again with a 64 KiB-
   aligned size received from its unique direct caller/tail-call chain (mov xR, #0x800000000 = 32 GiB).
2. Two nn::os::QueryMemoryInfo GPU budget functions clamping min(avail, 16 GiB) & 0x7ffc00000:
   - startup precomputed budget writer (QMI fn 1): stores the aligned result beside mov wK, #0x10000000;
   - on-demand GPU pool sizer (QMI fn 2): returns the aligned result directly in x0.

All three sites are single-instruction immediate loads (movz or orr). Replacing them with
OBS_RE_ENGINE_REGION (without replaying the original instruction; param = reg | (is_gpu_cap << 5))
lets Mac keep the native 32 GiB / 16 GiB layout, entitled iOS (16 GiB probed alias) expand to
~8.34 GiB VA + ~7.32 GiB GPU cap instead of exhausting the 1.25 GiB compact VA cut (GitHub issue
#4212), and unentitled iOS (4.375 GiB alias) or DM_KEEP_ALIAS_CUTS=1 keep the compact 1.25 GiB /
2.75 GiB layout (+4.14 GiB reach).

Usage on its own: re_engine_region.py <module>... (what the search finds in each)"""
import bisect
import os
import sys

from nso_match import Image, MatchError, _relative, _signed

ALLOC_REGION = '_ZN2nn2os21AllocateAddressRegionEPmm'
ALLOC_PAGES = '_ZN2nn2os19AllocateMemoryPagesEmm'
QUERY_MEM = '_ZN2nn2os15QueryMemoryInfoEPNS0_10MemoryInfoE'
RETS = frozenset((0xD65F03C0, 0xD65F0BFF, 0xD65F0FFF))   # ret, retaa, retab


def _valid_gate_reg(r):
    return 0 <= r <= 28 and r != 18


def locate(module):
    """Locate the three RE Engine Switch 2 reservation/budget sites in an nso_match.Image.

    Returns (sites, why) where sites is:
      {'va': (off, reg), 'qmi_pre': (off, reg), 'qmi_ret': (off, reg)}
    or (None, why) when absent or invalid (why starts '[RED] ' when a Switch 2 RE Engine shape
    is partially present or ambiguous)."""
    ws = module.text
    starts = sorted(module.functions)

    def fn_of(addr):
        i = bisect.bisect_right(starts, addr) - 1
        if i >= 0 and starts[i] <= addr < module.functions[starts[i]]:
            return starts[i]
        return None

    def find_direct_branches(target):
        hits = []
        for idx, w in enumerate(ws):
            if (w & 0x7C000000) == 0x14000000:
                if idx * 4 + _signed(w & 0x3FFFFFF, 26) * 4 == target:
                    hits.append((idx * 4, bool(w >> 31)))   # (site, is_bl)
        return hits

    # 1. Unique virtual-allocator initializer: calls AllocateAddressRegion twice, AllocateMemoryPages
    #    right after the first with mov w1, #0x610000 (6.06 MiB metadata), zeroes 0x2e8 bytes, then
    #    reserves the 64 KiB-aligned virtual-allocator range.
    alloc_callers = module.callers(ALLOC_REGION)
    map_callers = module.callers(ALLOC_PAGES)
    if not alloc_callers or not map_callers:
        return None, 'no Switch 2 RE Engine virtual allocator imports'

    va_init_hits = []
    for fn, sites in alloc_callers.items():
        if len(sites) != 2:
            continue
        map_sites = map_callers.get(fn)
        if not map_sites:
            continue
        end = module.functions[fn]
        fws = ws[fn // 4:end // 4]
        s1, s2 = sites[0] // 4, sites[1] // 4
        if not any(s1 < ms // 4 <= s1 + 6 for ms in map_sites):
            continue
        ms1 = min(ms // 4 for ms in map_sites if s1 < ms // 4 <= s1 + 6)
        if not (any(fws[k] == 0x52A00C21 for k in range(max(0, s1 - 4), s1))
                and any(fws[k] == 0x52A00C21 for k in range(s1 + 1, ms1))):
            continue
        if not any(fws[k] == 0x52805D02 for k in range(ms1 + 1, s2)):   # mov w2, #0x2e8
            continue
        # Trace which parameter register (x0..x7) feeds the second AllocateAddressRegion's x1 argument:
        # mov x{saved}, x{arg} -> add x{tmp}, x{saved}, x{ffff} -> and x{al}, x{tmp}, #~0xffff -> mov x1, x{al}.
        al_regs = [(fws[k] >> 16) & 31 for k in range(max(ms1 + 1, s2 - 8), s2)
                   if (fws[k] & 0xFFE0FFFF) == 0xAA0003E1]
        if not al_regs:
            continue
        r_al = al_regs[-1]
        and_hits = [k for k in range(ms1 + 1, s2) if (fws[k] & 0xFFFFFC1F) == (0x9270BC00 | r_al)]
        if len(and_hits) != 1:
            continue
        r_tmp = (fws[and_hits[0]] >> 5) & 31
        ffff_regs = {fws[k] & 31 for k in range(ms1 + 1, and_hits[0]) if (fws[k] & ~0x1F) == 0x529FFFE0}
        add_hits = [k for k in range(ms1 + 1, and_hits[0]) if (fws[k] & 0xFFE0FC1F) == (0x8B000000 | r_tmp)]
        r_saved = None
        for k in reversed(add_hits):
            rn, rm = (fws[k] >> 5) & 31, (fws[k] >> 16) & 31
            if rm in ffff_regs and rn not in ffff_regs:
                r_saved = rn
                break
            if rn in ffff_regs and rm not in ffff_regs:
                r_saved = rm
                break
        if r_saved is None:
            continue
        arg_hits = [(fws[k] >> 16) & 31 for k in range(s1)
                    if (fws[k] & 0xFFE0FFFF) == (0xAA0003E0 | r_saved) and ((fws[k] >> 16) & 31) <= 7]
        if not arg_hits:
            continue
        va_init_hits.append((fn, arg_hits[0]))

    if not va_init_hits:
        return None, 'no Switch 2 RE Engine virtual allocator'
    if len(va_init_hits) != 1:
        return None, f'[RED] expected 1 RE Engine 0x610000 virtual-allocator initializer, found {len(va_init_hits)}'

    # Walk up the unique direct call/tail-call chain (up to 4 hops) to the caller loading #0x800000000 (32 GiB).
    cur_target, arg_reg = va_init_hits[0]
    va_site = None
    va_err = None
    for _ in range(4):
        callers = find_direct_branches(cur_target)
        if len(callers) != 1:
            va_err = f'expected 1 caller of RE Engine VA init {cur_target:#x}, found {len(callers)}'
            break
        csite, is_bl = callers[0]
        # Tail-call register-forwarding thunk (e.g. `mov x2, x3; b fn`) may sit outside FDEs.
        if not is_bl and csite >= 4:
            prev_w = ws[(csite - 4) // 4]
            if (prev_w & 0xFFE0FFE0) == 0xAA0003E0 and (prev_w & 31) == arg_reg and ((prev_w >> 16) & 31) <= 7:
                arg_reg = (prev_w >> 16) & 31
                cur_target = csite - 4
                continue
        cfn = fn_of(csite)
        if cfn is None:
            va_err = f'RE Engine VA caller at {csite:#x} is outside unwind functions'
            break
        cend = module.functions[cfn]
        cfws = ws[cfn // 4:cend // 4]
        ci = (csite - cfn) // 4
        win_lo = max(0, ci - 16)
        found_next = False
        for k in range(ci - 1, win_lo - 1, -1):
            w = cfws[k]
            if _relative(w) or w in RETS:
                break
            if (w & ~0x1F) in (0xD2C00100, 0xB25D03E0) and (w & 31) == arg_reg:
                va_site = (cfn + k * 4, arg_reg)
                break
            if (w & 0xFFE0FFE0) == 0xAA0003E0 and (w & 31) == arg_reg and ((w >> 16) & 31) <= 7:
                arg_reg = (w >> 16) & 31
                cur_target = cfn
                found_next = True
                break
        if va_site is not None:
            break
        if not found_next:
            va_err = f'RE Engine VA caller {cfn:#x} does not load 32 GiB or forward x{arg_reg}'
            break
    if va_site is None and va_err is None:
        va_err = 'RE Engine 32 GiB virtual-allocator caller not found within 4 hops'

    # 2. Both QueryMemoryInfo GPU budget functions clamping min(avail, 16 GiB) & 0x7ffc00000:
    #    - startup precomputed budget (QMI fn 1): stores aligned result beside mov wK, #0x10000000 (256 MiB);
    #    - on-demand pool sizer (QMI fn 2): returns aligned result directly in x0 followed by ret/retab.
    qmi_pre_hits, qmi_ret_hits = [], []
    for fn in module.callers(QUERY_MEM):
        end = module.functions[fn]
        fws = ws[fn // 4:end // 4]
        for k, w in enumerate(fws):
            if (w & 0xFFFFFC00) != 0x926A3000:   # and x{r_dst}, x{r_val}, #0x7ffc00000
                continue
            r_dst, r_val = w & 31, (w >> 5) & 31
            # Expect: mov x{r_cap}, #0x400000000; ... cmp x{r_val}, x{r_cap}; ... csel x{r_val}, x{r_val}, x{r_cap}, lo
            csel_hits = [j for j in range(max(0, k - 4), k)
                         if (fws[j] & 0xFFE0FC1F) == (0x9A803000 | r_val) and ((fws[j] >> 5) & 31) == r_val]
            if not csel_hits:
                continue
            j_csel = csel_hits[-1]
            r_cap = (fws[j_csel] >> 16) & 31
            if not _valid_gate_reg(r_cap):
                continue
            cmp_word = 0xEB00001F | (r_val << 5) | (r_cap << 16)
            cmp_hits = [j for j in range(max(0, j_csel - 4), j_csel) if fws[j] == cmp_word]
            if not cmp_hits:
                continue
            j_cmp = cmp_hits[-1]
            # Walk back across straight-line instructions (up to 16 insns: QMI fn 1 schedules adrp/str between mov and cmp).
            k16 = None
            for j in range(j_cmp - 1, max(-1, j_cmp - 17), -1):
                u = fws[j]
                if _relative(u) or u in RETS:
                    break
                if (u & ~0x1F) in (0xD2C00080, 0xB25E03E0) and (u & 31) == r_cap:
                    k16 = j
                    break
            if k16 is None:
                continue
            if r_dst == 0 and any(fws[j] in (0xD65F03C0, 0xD65F0FFF) for j in range(k + 1, min(len(fws), k + 4))):
                qmi_ret_hits.append((fn + k16 * 4, r_cap))
            elif (any((fws[j] & 0xFFC0001F) == (0xF9000000 | r_dst) or (fws[j] & 0xFFC0001F) == (0xA9000000 | r_dst)
                      for j in range(k + 1, min(len(fws), k + 3)))
                  and any((fws[j] & ~0x1F) == 0x52A20000 for j in range(max(0, k - 10), min(len(fws), k + 6)))):
                qmi_pre_hits.append((fn + k16 * 4, r_cap))

    # A binary with the 0x610000 initializer but none of the Switch 2 32 GiB / 16 GiB constants is not a Switch 2 RE Engine layout.
    if va_site is None and not qmi_pre_hits and not qmi_ret_hits:
        return None, 'no Switch 2 RE Engine 32 GiB / 16 GiB layout'
    if va_site is None:
        return None, f'[RED] {va_err}'
    if len(qmi_pre_hits) != 1 or len(qmi_ret_hits) != 1:
        return None, f'[RED] expected 1 RE Engine startup GPU budget and 1 GPU pool sizer, found {len(qmi_pre_hits)} and {len(qmi_ret_hits)}'

    va_off, va_reg = va_site
    pre_off, pre_reg = qmi_pre_hits[0]
    ret_off, ret_reg = qmi_ret_hits[0]
    if len({va_off, pre_off, ret_off}) != 3 or not (_valid_gate_reg(va_reg) and _valid_gate_reg(pre_reg) and _valid_gate_reg(ret_reg)):
        return None, f'[RED] RE Engine Switch 2 sites invalid: VA {va_off:#x} (x{va_reg}), QMI pre {pre_off:#x} (x{pre_reg}), QMI ret {ret_off:#x} (x{ret_reg})'

    sites = {'va': (va_off, va_reg), 'qmi_pre': (pre_off, pre_reg), 'qmi_ret': (ret_off, ret_reg)}
    why = (f'RE Engine Switch 2 allocator: VA 32 GiB at {va_off:#x} (x{va_reg}), '
           f'GPU budget 16 GiB at {pre_off:#x} (x{pre_reg}) and {ret_off:#x} (x{ret_reg})')
    return sites, why


def find(img_or_module, text_end):
    """(sites, why): locate the three RE Engine Switch 2 sites in raw image bytes or an nso_match.Image."""
    if isinstance(img_or_module, Image):
        mod = img_or_module
    else:
        try:
            mod = Image(img_or_module, text_end)
        except MatchError as e:
            return None, str(e)
    return locate(mod)


if __name__ == '__main__':
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import nso
    for path in sys.argv[1:]:
        m = nso.cli_read(path)
        sites, why = find(bytes(m.image), m.segments[0][0] + m.segments[0][1])
        print(f'{path}: {why}')
        if sites:
            va_off, va_reg = sites['va']
            pre_off, pre_reg = sites['qmi_pre']
            ret_off, ret_reg = sites['qmi_ret']
            print(f'  OBS_RE_ENGINE_REGION (VA)      at {va_off:#x} (x{va_reg})')
            print(f'  OBS_RE_ENGINE_REGION (GPU pre) at {pre_off:#x} (x{pre_reg})')
            print(f'  OBS_RE_ENGINE_REGION (GPU ret) at {ret_off:#x} (x{ret_reg})')
