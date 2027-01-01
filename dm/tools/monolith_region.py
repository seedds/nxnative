#!/usr/bin/env python3
"""Monolith's 60 GB allocator wrapper in main, found by its structure without a build ID:
patch_nso.py places observation gate OBS_MONOLITH_REGION on its 60 GB load (mov x0, #0xf00000000)
so the host (dm/host/hle_svc.c "Monolith's 60 GB allocator") decides the container size at run
time from the alias region's room.

The wrapper (seen across Xenoblade Chronicles 2, 3 and X Switch 2 Editions) is four instructions:
  mov x0, #0xf00000000   ; 0xD2C001E0 (60 GiB)
  mov w1, #1             ; 0x52800021
  mov w2, wzr            ; 0x2A1F03E2
  b   <callee>           ; allocator init -> AllocateAddressRegion
The size in x0 flows straight into nn::os::AllocateAddressRegion, the 1 MiB startup physical
memory probe, and the container's stored capacity. On Mac (128 GiB Switch 2 alias), the host
keeps the untouched 60 GiB. On entitled iOS (16 GiB probed alias for single-container games, or
34 GiB alias for XC2 Switch 2 Edition's two containers), the host sizes each container from
alias_room() divided across the remaining static call sites, leaving Monolith's 4 GiB first arena
untouched and preserving 256 MiB headroom for the separate 64 MiB region.

Switch 1 profiles with existing 4 GB / 512 MB compact cuts (010074F013262000, 0100453019AA8000)
replace 0xD2C001E0 before this pass runs, so their unentitled 4.375 GiB layouts stay untouched.

Usage on its own: monolith_region.py <module>... (what the search finds in each)"""
from collections import deque
import os, struct, sys

ALLOCATE = '_ZN2nn2os21AllocateAddressRegionEPmm'
MOV_X0_60G = 0xD2C001E0   # mov x0, #0xf00000000
MOV_W1_1   = 0x52800021   # mov w1, #1
MOV_W2_WZR = 0x2A1F03E2   # mov w2, wzr
RETS = frozenset((0xD65F03C0, 0xD65F0BFF, 0xD65F0FFF))   # ret, retaa, retab
MAX_FALLBACK_INSNS = 256
MAX_DEPTH = 3
MAX_CALLS = 16


def _branch_target(w, pc):
    imm = w & 0x3FFFFFF
    return pc + (imm - (1 << 26) if imm & (1 << 25) else imm) * 4


def _is_b(w): return (w & 0xFC000000) == 0x14000000
def _is_bl(w): return (w & 0xFC000000) == 0x94000000


def _fde_map(img, text_end):
    try:
        from nso_code import fde_ranges
        return {s: min(e, text_end) for s, e in fde_ranges(img) if 0 <= s < e <= text_end and s % 4 == 0 and e % 4 == 0}
    except Exception:
        return {}


def _callees(W, fn_start, text_end, fdes):
    """Direct b/bl targets outside fn_start's body."""
    n = len(W)
    start_i = fn_start // 4
    if fn_start in fdes:
        end_i = min(fdes[fn_start] // 4, n)
        out = []
        for i in range(start_i, end_i):
            w = W[i]
            if _is_bl(w) or _is_b(w):
                t = _branch_target(w, i * 4)
                if 0 <= t < text_end and not (fn_start <= t < end_i * 4):
                    out.append(t)
        return out
    end_i = min(start_i + MAX_FALLBACK_INSNS, n)
    out = []
    for i in range(start_i, end_i):
        w = W[i]
        if w in RETS:
            break
        if _is_bl(w):
            t = _branch_target(w, i * 4)
            if 0 <= t < text_end:
                out.append(t)
        elif _is_b(w):
            t = _branch_target(w, i * 4)
            if 0 <= t < text_end and not (fn_start <= t < (i + 1) * 4 + 0x100):
                out.append(t)
                break
    return out


def _reaches_allocate(W, callee, text_end, alloc_stubs, fdes):
    seen = {callee}
    q = deque([(callee, 1)])
    while q:
        fn, depth = q.popleft()
        for t in _callees(W, fn, text_end, fdes):
            if t in alloc_stubs:
                return True
            if depth < MAX_DEPTH and t not in seen:
                seen.add(t)
                q.append((t, depth + 1))
    return False


def _callers_of(W, target):
    out = []
    for i, w in enumerate(W):
        if _is_bl(w) or _is_b(w):
            if _branch_target(w, i * 4) == target:
                out.append((i * 4, _is_bl(w)))
    return out


def _count_call_sites(W, wrapper):
    """Count distinct static call sites to wrapper, expanding 1-instruction b thunks."""
    sites = set()
    visited_thunks = {wrapper}
    queue = deque(_callers_of(W, wrapper))
    while queue:
        pc, is_bl = queue.popleft()
        if not is_bl and pc not in visited_thunks:
            up = _callers_of(W, pc)
            if up:
                visited_thunks.add(pc)
                queue.extend(up)
                continue
        sites.add(pc)
    return max(1, min(MAX_CALLS, len(sites)))


def find(img, text_end):
    """(wrapper_off, call_count, why): wrapper offset and static call-site count when Monolith's
    60 GB allocator wrapper is uniquely found; (None, 0, why) otherwise, with why starting '[RED] '
    when the 4-instruction wrapper shape is present but verification fails or matches twice."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import ue_region
    alloc_stubs = ue_region.plt_stubs(img, text_end, ALLOCATE)
    if not alloc_stubs:
        return None, 0, 'no nn::os::AllocateAddressRegion import'
    needle = struct.pack('<3I', MOV_X0_60G, MOV_W1_1, MOV_W2_WZR)
    cands = []
    at = -1
    while (at := img.find(needle, at + 1, text_end)) >= 0:
        if at % 4 or at + 16 > text_end:
            continue
        w3 = struct.unpack_from('<I', img, at + 12)[0]
        if not _is_b(w3):
            continue
        callee = _branch_target(w3, at + 12)
        if 0 <= callee < text_end:
            cands.append((at, callee))
    if not cands:
        return None, 0, 'no Monolith 60 GB allocator wrapper'
    W = struct.unpack_from(f'<{text_end // 4}I', img)
    fdes = _fde_map(img, text_end)
    good, bad = [], []
    for off, callee in cands:
        if _reaches_allocate(W, callee, text_end, alloc_stubs, fdes):
            good.append((off, callee))
        else:
            bad.append((off, callee))
    if len(good) > 1:
        return None, 0, '[RED] ' + f'{len(good)} Monolith 60 GB allocator wrappers: ' + ', '.join(f'{o:#x}' for o, _ in good)
    if not good:
        return None, 0, '[RED] Monolith 60 GB allocator wrapper shape, but callee does not reach AllocateAddressRegion: ' + ', '.join(f'{o:#x}->{c:#x}' for o, c in bad)
    off, callee = good[0]
    count = _count_call_sites(W, off)
    return off, count, f'Monolith 60 GB allocator wrapper at {off:#x} (callee {callee:#x}, {count} call site{"s" if count != 1 else ""})'


def locate_compact_region_and_arena(module):
    """Locate Monolith's 60 GB container setter and 4 GB / 512 MB first-arena bump setup
    (alias-only cuts for iOS's compact 4.375 GB alias region; restored on Mac at load)."""
    from nso_match import MatchError

    img, text_end = module.image, module.text_end
    reg_sig = struct.pack('<3I', MOV_X0_60G, MOV_W1_1, MOV_W2_WZR)
    regions = [
        s for s, e in module.functions.items()
        if e - s == 0x10 and s + 0x10 <= text_end and bytes(img[s:s + 12]) == reg_sig
    ]
    if len(regions) != 1:
        raise MatchError(f'expected 1 Monolith 60 GB region setter, found {len(regions)}')
    region_fn = regions[0]

    sub_hits = []
    for s, e in module.functions.items():
        if e - s < 8:
            continue
        words = struct.unpack_from(f'<{(e - s) // 4}I', img, s)
        for i in range(len(words) - 1):
            w0 = words[i]
            if (w0 & 0xffffffe0) != 0xb25f7be0:
                continue
            reg = w0 & 0x1f
            if any(words[j] == (0xf2bfffc0 | reg) for j in range(i + 1, min(i + 4, len(words)))):
                sub_hits.append((s, e, reg))
                break
    if len(sub_hits) != 1:
        raise MatchError(f'expected 1 Monolith first-arena bump allocator, found {len(sub_hits)}')
    arena_fn, arena_end, sub_reg = sub_hits[0]

    sub_lo_old = (0xb25f7be0 | sub_reg).to_bytes(4, 'little').hex()
    sub_lo_new = (0xb26183e0 | sub_reg).to_bytes(4, 'little').hex()
    sub_hi_old = (0xf2bfffc0 | sub_reg).to_bytes(4, 'little').hex()
    sub_hi_new = (0xf2bbffc0 | sub_reg).to_bytes(4, 'little').hex()
    arena_patterns = (
        ('e98340b2', 'e9ff9fd2', 'first arena bump size, low part: mov x9,#0xffff'),
        ('4900a0f2', '4900a4f2', 'first arena bump size: 512 MB + 128 KB + 64 KB - 1'),
        (sub_lo_old, sub_lo_new, 'first arena subtraction, sign extension'),
        (sub_hi_old, sub_hi_new, 'first arena subtraction: -(512 MB + 128 KB)'),
        ('2800c0f2', '4800a4f2', 'first arena stored capacity: 512 MB + 128 KB'),
    )
    arena_cuts = []
    for old_hex, new_hex, reason in arena_patterns:
        old_w = int.from_bytes(bytes.fromhex(old_hex), 'little')
        hits = [p for p in range(arena_fn, arena_end, 4) if struct.unpack_from('<I', img, p)[0] == old_w]
        if len(hits) != 1:
            raise MatchError(f'expected 1 {old_hex} inside arena {arena_fn:#x}, found {len(hits)}')
        arena_cuts.append((hits[0] - arena_fn, old_hex, new_hex, reason))

    return [
        (region_fn, [(0, 'e001c0d2', '2000c0d2', 'malloc address region: 60 GB to 4 GB')]),
        (arena_fn, arena_cuts),
    ]


if __name__ == '__main__':
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import nso
    for path in sys.argv[1:]:
        m = nso.cli_read(path)
        off, count, why = find(bytes(m.image), m.segments[0][0] + m.segments[0][1])
        print(f'{path}: {why}')
        if off is not None:
            print(f'  OBS_MONOLITH_REGION at {off:#x} (count={count})')
