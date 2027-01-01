# Super Smash Bros. Ultimate (01006A800016E000): the rewriter's patches of this game's own builds.
#
# The nu:: engine allocator reserves 62 GB of address space with nn::os::AllocateAddressRegion(0xf80000000) and hands it out in 64 KB units:
# first [0, 0xf7f20) units from the region's start, and the top 14 MB (region + 0xf7f200000) as the pool of its range nodes, committed 64 KB at a time up to the region's end.
# The Switch's 64 GB alias region holds it; an iPhone's single 6 GB reservation cannot and aborts on startup. Booted on Mac with a 64 GB alias region, the game commits from the
# region's start upward (1.73 GB contiguous at the title) and the node pool's first 64 KB at the top, so cutting the region to 4 GB (matching the 3.2 GB app pool bound) and every
# constant derived from its size (node pool at 4 GB - 14 MB = 0xff200000, first free range 0xff20 units, bound checks at 0x100000000) preserves behavior on both hosts.
import struct

from nso_match import MatchError


def _locate_nu_allocator_region(module):
    """Locate the nu:: allocator initializer and three bound-check functions structurally."""
    img = module.image
    aar_callers = module.callers('_ZN2nn2os21AllocateAddressRegionEPmm')
    amp_callers = module.callers('_ZN2nn2os19AllocateMemoryPagesEmm')

    init_cands = []
    for s in sorted(aar_callers):
        if s not in amp_callers:
            continue
        e = module.functions[s]
        for off in aar_callers[s]:
            if off >= 4 and struct.unpack_from('<I', img, s + off - 4)[0] == 0xb26113e1:
                init_cands.append(s)
                break
    if len(init_cands) != 1:
        raise MatchError(f'expected 1 nu:: AllocateAddressRegion initializer, found {len(init_cands)}')
    init = init_cands[0]
    init_end = module.functions[init]

    # Collect and verify the 8 constants inside the initializer.
    init_cuts = []
    size62_hits, top_lo_hits, top_hi_hits, start_lo_hits, start_hi_hits, free_lo_hits, free_hi_hits = ([] for _ in range(7))
    for p in range(init, init_end, 4):
        w = struct.unpack_from('<I', img, p)[0]
        r = w & 31
        hx = w.to_bytes(4, 'little').hex()
        if (w & 0xffffffe0) == 0xb26113e0:
            size62_hits.append((p - init, hx, (0xd2c00020 | r).to_bytes(4, 'little').hex(),
                                'AllocateAddressRegion/bound size 62 GB → 4 GB'))
        elif (w & 0xffffffe0) == 0xb27c7fe0:
            top_lo_hits.append((p - init, hx, (0xd29ffe00 | r).to_bytes(4, 'little').hex(),
                                'node pool top check low part → 0xfff0', r))
        elif (w & 0xffffffe0) == 0xf2afe400:
            top_hi_hits.append((p - init, hx, (0xf2bfe400 | r).to_bytes(4, 'little').hex(),
                                'node pool top check high part → 0xff20fff0', r))
        elif (w & 0xffffffe0) == 0xd2afe400:
            start_lo_hits.append((p - init, hx, (0xd2bfe400 | r).to_bytes(4, 'little').hex(),
                                  'node pool start low part → 0xff200000', r))
        elif (w & 0xffffffe0) == 0xf2c001e0:
            start_hi_hits.append((p - init, hx, (0xf2c00000 | r).to_bytes(4, 'little').hex(),
                                  'node pool start high part → 4 GB - 14 MB', r))
        elif (w & 0xffffffe0) == 0x528fe400:
            free_lo_hits.append((p - init, hx, (0x529fe400 | r).to_bytes(4, 'little').hex(),
                                 'first free range in 64 KB units → 0xff20', r))
        elif (w & 0xffffffe0) == 0x72a001e0:
            free_hi_hits.append((p - init, hx, (0x72a00000 | r).to_bytes(4, 'little').hex(),
                                 'first free range high part → 0xff20 units', r))
    if (len(size62_hits) != 2 or len(top_lo_hits) != 1 or len(top_hi_hits) != 1
            or len(start_lo_hits) != 1 or len(start_hi_hits) != 1
            or len(free_lo_hits) != 1 or len(free_hi_hits) != 1):
        raise MatchError('nu:: allocator initializer constant signature mismatch')
    if top_lo_hits[0][4] != top_hi_hits[0][4] or start_lo_hits[0][4] != start_hi_hits[0][4] or free_lo_hits[0][4] != free_hi_hits[0][4]:
        raise MatchError('nu:: allocator initializer paired mov/movk registers disagree')
    init_cuts = sorted(size62_hits + [x[:4] for x in top_lo_hits + top_hi_hits + start_lo_hits + start_hi_hits + free_lo_hits + free_hi_hits])

    # Three companion functions calling AllocateMemoryPages enforce the 62 GB region upper bound.
    companions = []
    for s in sorted(amp_callers):
        if s == init:
            continue
        e = module.functions[s]
        hits = []
        for p in range(s, e, 4):
            w = struct.unpack_from('<I', img, p)[0]
            if (w & 0xffffffe0) == 0xb26113e0:
                r = w & 31
                hits.append((p - s, w.to_bytes(4, 'little').hex(), (0xd2c00020 | r).to_bytes(4, 'little').hex(),
                             'node pool bound: region end 62 GB → 4 GB'))
        if hits:
            if len(hits) != 1:
                raise MatchError(f'nu:: bound function {s:#x} has {len(hits)} 62 GB bounds (expected 1)')
            companions.append((s, hits))
    if len(companions) != 3:
        raise MatchError(f'expected 3 nu:: region-end bound functions, found {len(companions)}')
    return sorted([(init, init_cuts)] + companions)


region = 'engine region 62 GB → 4 GB (11 instructions in four functions)'
MATCH_CUTS = {'main': [{'name': region, 'locate': _locate_nu_allocator_region}]}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open (cannot close yet, or left open on purpose); checked: what was checked on game files (else a judgement)
BINDING = [
    {'what': region, 'now': 'game', 'goal': 'game', 'purpose': 'address space',
     'checked': '1.0.0 (main fd471eb4…) and 13.0.5 (main 21450c64…) verified offline with full rewrite parity on 13.0.5',
     'why': "structurally located across updates from nn::os::AllocateAddressRegion / AllocateMemoryPages callers; the region and its node pool are the nu:: engine's own"},
]
