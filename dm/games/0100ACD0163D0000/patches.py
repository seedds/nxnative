# Batman: Arkham Knight (0100ACD0163D0000): the rewriter's patches of this game's own builds.
import struct
from nso_asm import B
from nso_match import MatchError, adrp_add_target


def _locate_gmalloc_setup(module):
    # Skip UE3's inlined binned-allocator setup (37 GB + 1 GB reservations) between
    # __cxa_guard_acquire and __cxa_guard_release; the host already provides hle_uemalloc (layout UE3).
    img = module.image
    acq = module.callers('__cxa_guard_acquire')
    rel = module.callers('__cxa_guard_release')
    pool_37gb = bytes.fromhex('0100a8d22101c0f2')  # mov x1, #0x40000000; movk x1, #0x9, lsl #32
    hits = [s for s in acq if s in rel and img.find(pool_37gb, s, module.functions[s]) >= 0]
    if len(hits) != 1:
        raise MatchError(f'expected 1 UE3 GMalloc setup function, found {len(hits)}')
    start = hits[0]
    acq_offs = acq[start]
    rel_offs = rel[start]
    if len(acq_offs) != 1 or len(rel_offs) != 1:
        raise MatchError(f'expected 1 __cxa_guard acquire/release pair inside {start:#x}')

    acq_bl = start + acq_offs[0]
    rel_bl = start + rel_offs[0]
    if acq_bl < start + 8 or rel_bl < start + 8:
        raise MatchError('unexpected __cxa_guard setup sequence')
    guard_ptr = adrp_add_target(img, acq_bl - 8)
    rel_setup = rel_bl - 8
    if guard_ptr is None or adrp_add_target(img, rel_setup) != guard_ptr:
        raise MatchError(f'__cxa_guard address mismatch in {start:#x}')

    site = next(
        (p + 4 for p in range(acq_bl + 4, min(acq_bl + 20, module.functions[start]), 4)
         if (struct.unpack_from('<I', img, p)[0] & 0xff00001f) == 0x34000000),  # cbz w0, fast_ret
        None,
    )
    if site is None or (struct.unpack_from('<I', img, site)[0] & 0x9f000000) != 0x90000000:
        raise MatchError(f'expected adrp at UE3 GMalloc constructor start after {acq_bl:#x}')
    orig_hex = bytes(img[site:site + 4]).hex()
    branch_hex = (B(site, rel_setup) & 0xffffffff).to_bytes(4, 'little').hex()
    return start, [(
        site - start, orig_hex, branch_hex,
        'GMalloc setup: adrp x8 (first instruction of the inlined allocator constructor, 1 GB + 37 GB of address space) → b __cxa_guard_release; the host allocator is in the object already (hle_uemalloc.c)',
    )]


def _locate_task_ring_barriers(module):
    # Order task queue push (dmb ishst between item store and new tail) and pop
    # (dmb ishld between tail load and item load).
    img, text_end = module.image, module.text_end
    trylock = module.callers('_ZN2nn2os12TryLockMutexEPNS0_9MutexTypeE')

    pop_sig = bytes.fromhex('680240f935008052691e40b9293d4092')  # ldr x8,[x19]; mov w21,#1; ldr w9,[x19,#0x1c]; and x9,x9,#0xffff
    pop_hits = []
    at = img.find(pop_sig, 0, text_end)
    while at >= 0:
        if at % 4 == 0 and struct.unpack_from('<I', img, at + 16)[0] == 0xf8697908:
            fn = next((s for s, e in module.functions.items() if s <= at < e), None)
            if fn is not None and fn in trylock:
                pop_hits.append((fn, at))
        at = img.find(pop_sig, at + (4 if at % 4 == 0 else 1), text_end)
    if len(pop_hits) != 1:
        raise MatchError(f'expected 1 task ring pop site, found {len(pop_hits)}')
    pop_fn, pop_at = pop_hits[0]

    push_sig = bytes.fromhex('4a3d409228792af8681a40b908050011')  # and x10,x10,#0xffff; str x8,[x9,x10,lsl #3]; ldr w8,[x19,#0x18]; add w8,w8,#1
    push_hits = []
    at = img.find(push_sig, max(0, pop_fn - 0x1000), min(text_end, pop_fn + 0x1000))
    while at >= 0:
        if at % 4 == 0:
            fn = next((s for s, e in module.functions.items() if s <= at < e), None)
            if fn is not None and fn in trylock:
                push_hits.append((fn, at))
        at = img.find(push_sig, at + (4 if at % 4 == 0 else 1), min(text_end, pop_fn + 0x1000))
    if len(push_hits) != 1:
        raise MatchError(f'expected 1 task ring push beside pop {pop_fn:#x}, found {len(push_hits)}')
    push_fn, push_at = push_hits[0]

    pd = push_at - push_fn
    qd = pop_at - pop_fn
    return [
        (push_fn, [
            (pd + 0, '4a3d4092', '4b3d4092', 'queue push: and x10, x10, #0xffff → and x11, x10, #0xffff (w10 keeps the tail)'),
            (pd + 4, '28792af8', '28792bf8', 'queue push: str x8, [x9, x10, lsl #3] → str x8, [x9, x11, lsl #3] (the item)'),
            (pd + 8, '681a40b9', 'bf3a03d5', 'queue push: ldr w8, [x19, #0x18] (the tail again) → dmb ishst'),
            (pd + 12, '08050011', '48050011', 'queue push: add w8, w8, #1 → add w8, w10, #1 (then str w8, [x19, #0x18]: the new tail)'),
        ]),
        (pop_fn, [
            (qd + 0, '680240f9', 'bf3903d5', 'queue pop: ldr x8, [x19] → dmb ishld (after the tail load; w8 = head)'),
            (qd + 8, '691e40b9', '093d4092', 'queue pop: ldr w9, [x19, #0x1c] (the head again) → and x9, x8, #0xffff'),
            (qd + 12, '293d4092', '680240f9', 'queue pop: and x9, x9, #0xffff → ldr x8, [x19] (the ring; then ldr x8, [x8, x9, lsl #3]: the item)'),
        ]),
    ]


MATCH_CUTS = {'main': [
    {'name': "UE3's GMalloc setup skipped", 'locate': _locate_gmalloc_setup},
    {'name': 'task ring push and pop barriers', 'locate': _locate_task_ring_barriers},
]}

BINDING = [
    {'what': 'task ring push and pop barriers', 'now': 'game', 'goal': 'game', 'purpose': 'race',
     'why': "a data race in the game's own task ring",
     'checked': '1.0.5 (main+0xc5adbc, main+0xc5ab30) structural match and rewrite parity offline'},
    {'what': "UE3's GMalloc setup skipped, the host allocator in (hle_uemalloc.c)", 'now': 'game', 'goal': 'game', 'purpose': 'address space',
     'why': "UE3 inlines the allocator's constructor into the GMalloc setup and has its own vtable layout (25 slots, 32-bit sizes), so the Unreal 4/5 discovery does not apply",
     'checked': '1.0.5 (main+0x192eb30) structural match and rewrite parity offline'},
]
