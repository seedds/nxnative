#!/usr/bin/env python3
"""Snowdrop's three-pool page allocator in main, found by the engine's own code, without a build ID: patch_nso.py puts observation gates OBS_SNOWDROP_POOLS and OBS_SNOWDROP_PAGES
on its constructor so the host (dm/host/hle_svc.c "Snowdrop's three-pool allocator") decides the pool sizes at run time from the alias region's room.
The constructor reserves 12 GB in one address region, three adjacent 4 GB ranges: large allocations, then 512 KB pages, then 64 KB pages. Only committed pages use memory, and
both the Mac's 64 GB alias region and entitled iOS's 16 GB alias region hold the untouched 12 GB layout (where no pool can outgrow 4 GB against the 3.21 GB application pool).
An unentitled iPhone's 4.375 GB alias region cannot hold 12 GB, and the failed reservation is unchecked (the first 64 KB page writes to NULL + 0x20000ffff); there the host
shrinks the three size fields, the combined reservation/end registers and the large allocator's 64 KB page count together to the profile's snowdrop_pools (default 2048 512 1280 MB).

The structure, every part checked on each candidate or nothing is gated (Mario + Rabbids Kingdom Battle and Sparks of Hope build it with other encodings, field offsets and callees):
- mov xA, #4 GB, stored to three adjacent fields F, F+8, F+0x10 of the object (x0, or xS after mov xS, x0), the sizes of the 64 KB, 512 KB and large ranges;
- bl to the size of the metadata; then bl R, the reservation of the metadata, whose base goes to [xS, #F+0x28];
- mov xB, #12 GB; mov x0, #12 GB; bl R, the reservation of the ranges, whose base and end go to [xS, #F+0x18], the end being an add of xB;
- mov w5, #0x10000, the large allocator's maximum 64 KB page count, in the arguments of the next bl. It is independent of its range and must shrink with it: otherwise the large
  allocator crosses into the 512 KB pool, and free reads file data as a slab owner.

Gate 1 (OBS_SNOWDROP_POOLS) replaces the mov x0, #12 GB before the second bl R, encoding (xS, xB, F >> 3) in its parameter: all three 4 GB fields are already written in [xS, #F..+0x10],
xB already holds 12 GB, and the first bl R has already initialized VammManager and the host's alias region. Gate 2 (OBS_SNOWDROP_PAGES) replaces mov w5, #0x10000 before the large
allocator's init call. Neither original instruction is replayed; the callbacks write x0, xB and w5 directly.

A pool that outgrows its range does not fail cleanly: the slab allocator's fallback asks R for 4 GB more, which never runs on a Switch (4 GB > 3.21 GB pool). On an iPhone it fails
and leaks SDK nodes until the SDK aborts (GitHub issue #1010); on a larger alias region R discards any address hint and Horizon places the new 4 GB region past an alignment gap, so
committing the old range's end fails in VammManager and the unchecked write faults with SIGBUS (GitHub issue #3751).

Usage on its own: snowdrop_pools.py <module>... (what the search finds in each)"""
import struct, sys

G4, G12 = 0x100000000, 0x300000000
W5_64K = (0x52A00025, 0x321003E5)           # mov w5, #0x10000: movz, or orr w5, wzr, #0x10000
WINDOW = 48                                 # instructions from the first constant to the last call: 27 and 32 in the two builds


def load_imm(w):
    """(rd, value) of a 64-bit register loaded from zero by one instruction, for the two encodings of these constants, else None"""
    if w & 0xFFE00000 == 0xD2C00000: return w & 31, ((w >> 5) & 0xFFFF) << 32   # movz x, #imm, lsl #32
    if w & 0xFFC003E0 == 0xB24003E0:   # orr x, xzr, #bitmask with a 64-bit element
        immr, imms = (w >> 16) & 63, (w >> 10) & 63
        v = (1 << (imms + 1)) - 1 if imms < 63 else (1 << 64) - 1
        return w & 31, ((v >> immr) | (v << (64 - immr))) & ((1 << 64) - 1)
    return None
def loaded(w, value): return (load_imm(w) or (None, None))[1] == value
def is_bl(w): return w & 0xFC000000 == 0x94000000
def bl_target(w, pc):
    imm = w & 0x3FFFFFF
    return pc + (imm - (1 << 26) if imm & (1 << 25) else imm) * 4

def str_fields(w, rt):
    """(base register, [offsets]) of str xT, [xN, #o] or stp xT, xT, [xN, #o], for rt = T; else None"""
    if w & 0xFFC00000 == 0xF9000000 and w & 31 == rt: return (w >> 5) & 31, [((w >> 10) & 0xFFF) * 8]
    if w & 0xFFC00000 == 0xA9000000 and w & 31 == rt and (w >> 10) & 31 == rt:
        imm = (w >> 15) & 0x7F
        o = (imm - 0x80 if imm & 0x40 else imm) * 8
        return (w >> 5) & 31, [o, o + 8]
    return None

def stores_pair_at(w, rn, off):
    """stp x?, x?, [xN, #off]"""
    if w & 0xFFC00000 != 0xA9000000 or (w >> 5) & 31 != rn: return False
    imm = (w >> 15) & 0x7F
    return (imm - 0x80 if imm & 0x40 else imm) * 8 == off


def check(W, a, k):
    """The sites of the structure with its first constant at word a and the page count at word k; (None, why not) when a part differs"""
    calls = [j for j in range(a, min(k + 8, len(W))) if is_bl(W[j])]
    if len(calls) < 4 or not calls[2] < k < calls[3]: return None, 'not four calls with the page count before the last'
    b0, b1, b2, b3 = calls[:4]
    xa = W[a] & 31
    g12 = [j for j in range(b1, b2) if loaded(W[j], G12)]
    if len(g12) != 2 or W[g12[1]] & 31 != 0: return None, 'the second reservation is not 12 GB from x0'
    xb = W[g12[0]] & 31
    if not 19 <= xb <= 28: return None, 'the 12 GB end is not in a saved register'
    # the object's register: mov xS, x0, before the first call
    movs = [W[j] & 31 for j in range(max(0, a - 8), b0) if W[j] & 0xFFFFFFE0 == 0xAA0003E0 and 19 <= W[j] & 31 <= 28]
    if len(movs) != 1: return None, f'{len(movs)} moves of the object to a saved register'
    xs = movs[0]
    # the three size fields
    fields = set()
    for j in range(a + 1, b0):
        s = str_fields(W[j], xa)
        if s and s[0] in (0, xs): fields.update(s[1])
    f = min(fields, default=0)
    if fields != {f, f + 8, f + 0x10} or not (0 <= f < 0x8000 and f % 8 == 0):
        return None, f'the 4 GB goes to fields {sorted(hex(x) for x in fields)}'
    # the two reservations call the same wrapper and store both [base, end] pairs beside the fields
    targets = {bl_target(W[b1], b1 * 4), bl_target(W[b2], b2 * 4)}
    if len(targets) != 1: return None, 'the two reservations call different functions'
    if not any(stores_pair_at(W[j], xs, f + 0x28) for j in range(b1, b2)): return None, "the metadata's base does not go beside the fields"
    if not any(stores_pair_at(W[j], xs, f + 0x18) for j in range(b2, b3)): return None, "the region's base does not go beside the fields"
    if not any(W[j] & 0xFFE0FC00 == 0x8B000000 and (W[j] >> 16) & 31 == xb for j in range(b2, b3)): return None, "the region's end is not an add of the 12 GB register"
    return {'sizes': a, 'end': g12[0], 'total': g12[1], 'pages': k, 'field': f, 'xs': xs, 'xb': xb}, ''


def find(img, text_end):
    """(sites, why): the instruction offsets and registers of the one constructor in the text and a line for the log; (None, why) otherwise, with why starting '[RED] ' when the shape is there
    but something differs, or is there twice"""
    n = text_end // 4
    W = struct.unpack_from(f'<{n}I', img)
    cands = []
    for pat in W5_64K:
        needle, at = struct.pack('<I', pat), -1
        while (at := img.find(needle, at + 1, text_end)) >= 0:
            if at % 4: continue
            k = at // 4
            for a in range(k - 1, max(-1, k - WINDOW), -1):
                if loaded(W[a], G4):
                    if sum(loaded(W[j], G12) for j in range(a, k)) >= 2: cands.append((a, k))
                    break
    if not cands: return None, 'no Snowdrop three-pool allocator'
    good, bad = [], []
    for a, k in cands:
        site, why = check(W, a, k)
        (good if site else bad).append(site if site else (a * 4, why))
    if len(good) > 1: return None, f'[RED] {len(good)} Snowdrop three-pool allocators: ' + ', '.join(f'{s["sizes"] * 4:#x}' for s in good)
    if not good: return None, '[RED] Snowdrop three-pool allocator shape, but ' + '; '.join(f'{o:#x}: {w}' for o, w in bad)
    g = good[0]
    return ({k: v * 4 if k not in ('field', 'xs', 'xb') else v for k, v in g.items()},
            f'Snowdrop three-pool allocator at {g["sizes"] * 4:#x}, size fields at +{g["field"]:#x} (x{g["xs"]}, end x{g["xb"]})')


if __name__ == '__main__':
    import os
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import nso
    for path in sys.argv[1:]:
        m = nso.cli_read(path)
        sites, why = find(bytes(m.image), m.segments[0][0] + m.segments[0][1])
        print(f'{path}: {why}')
        if sites:
            print(f'  OBS_SNOWDROP_POOLS at {sites["total"]:#x} (x{sites["xs"]}+0x{sites["field"]:x}, x{sites["xb"]})')
            print(f'  OBS_SNOWDROP_PAGES at {sites["pages"]:#x} (w5)')
