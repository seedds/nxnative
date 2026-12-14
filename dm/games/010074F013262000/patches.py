# Xenoblade Chronicles 3: rewriter changes to its own modules.
# Nintendo SDK module changes belong to dm/tools/sdk_patches.py.
import struct
from monolith_fps import REVIEWED as _monolith_implementations
from nso_asm import ADRP as _adrp, B as _b, BEQ as _beq, LDRX as _ldrx
from nso_match import MatchError


def _locate_malloc_region_and_arena(module):
    # Locate Monolith's 60 GB container setter and 4 GB / 512 MB first-arena bump setup
    # (alias-only cuts for iOS's 4.375 GB alias region; restored on Mac at load).
    img, text_end = module.image, module.text_end
    reg_sig = struct.pack('<3I', 0xd2c001e0, 0x52800021, 0x2a1f03e2)  # mov x0, #0xf00000000; mov w1, #1; mov w2, wzr
    regions = [
        s for s, e in module.functions.items()
        if e - s == 0x10 and s + 0x10 <= text_end and bytes(img[s:s + 12]) == reg_sig
    ]
    if len(regions) != 1:
        raise MatchError(f'expected 1 Monolith 60 GB region setter, found {len(regions)}')
    region_fn = regions[0]

    sub_sig = bytes.fromhex('e97b5fb2c9ffbff2')  # mov x9, #-0x200000000; movk x9, #0xfffe, lsl #16
    arenas = [s for s, e in module.functions.items() if img.find(sub_sig, s, e) >= 0]
    if len(arenas) != 1:
        raise MatchError(f'expected 1 Monolith first-arena bump allocator, found {len(arenas)}')
    arena_fn = arenas[0]
    arena_end = module.functions[arena_fn]

    arena_patterns = (
        ('e98340b2', 'e9ff9fd2', 'first arena bump size, low part: mov x9,#0xffff'),
        ('4900a0f2', '4900a4f2', 'first arena bump size: 512 MB + 128 KB + 64 KB - 1'),
        ('e97b5fb2', 'e98361b2', 'first arena subtraction, sign extension'),
        ('c9ffbff2', 'c9ffbbf2', 'first arena subtraction: -(512 MB + 128 KB)'),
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


def _event_completion_step(ctx):
    track = ctx.others['blocking event tracks']
    setter = ctx.others['Monolith interval setter']
    if track is None or setter is None:
        return

    # Both checks add 1/30 s to the authored end time. A clamped event
    # timeline can never reach that margin with a 60 Hz step. Use the shorter
    # nominal step in one-vsync mode and keep the original margin otherwise.
    interval_slot = ctx.address(setter)
    for site, original in ((track + 0x210, 'a102271e'), (ctx.base + 0x34, '0101271e')):
        ctx.site(site, original)
        stub = ctx.here()
        ctx.emit(int.from_bytes(bytes.fromhex(original), 'little'))  # fmov s1, w21 / w8 (1/30 s)
        # Both sites overwrite s2 before reading it, and x8 is dead here.
        ctx.emit(_adrp(8, ctx.here(), interval_slot))
        ctx.emit(_ldrx(8, 8, (interval_slot & 0xfff) // 8))
        ctx.emit(0xb9400108)  # ldr w8, [x8]
        ctx.emit(0x7100051f)  # cmp w8, #1
        ctx.emit(_beq(ctx.here(), ctx.here() + 12) | 1)  # b.ne to the return branch
        ctx.emit(0x1e2c1002)  # fmov s2, #0.5
        ctx.emit(0x1e220821)  # fmul s1, s1, s2
        ctx.emit(_b(ctx.here(), site + 4))
        ctx.put(site, [_b(site, stub)], 'event completion margin follows the native frame interval')
    ctx.fps_ready = True


_interval_setter = next(impl.setter for impl in _monolith_implementations if impl.name == 'Monolith 3')

MATCH_CUTS = {'main': [
    {'name': 'malloc region 60 GB → 4 GB and its first arena',
     'locate': _locate_malloc_region_and_arena, 'alias_only': True},
]}

MATCH_STUBS = {'main': [
    {'name': 'event completion follows the native frame interval', 'size': 0x1a8,
     'fingerprints': ['d580ffcdde3db10dc92ed33fefa0463c8868dea3b9108d8cd542ef7e78e0dbeb',
                      '0b7a4beb9a4cdb40fc8ede37c191208792d87894b7df046570c521e973903e73'],
     'others': {
         'blocking event tracks': {'size': 0x3a8,
                                   'fingerprints': ['30315c8047cfc027c685b89046031e7f32770a915ab1951ea7c9548b754ab133',
                                                    '2effb4698c2e032415a29f17f2a4da7689cbbdc54546bb6b08afcfcb7a885c38']},
         'Monolith interval setter': {'size': _interval_setter.size, 'fingerprints': [_interval_setter.fingerprint]},
     },
     'stub': _event_completion_step, 'fps_required': True},
]}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open (cannot close yet, or left open on purpose); checked: what was checked on game files (else a judgement)
BINDING = [
    {'what': 'malloc region 60 GB → 4 GB and its first arena', 'now': 'game', 'goal': 'game', 'purpose': 'address space',
     'why': "Monolith's own allocator; structural matching locates both functions and emits alias-only cuts for iOS's 4.375 GB alias region",
     'checked': '1.0.0 (main+0xfa188c, main+0xf55000) and 2.2.0/2.2.1 (main+0x128e58c, main+0x1241860) structural match and rewrite parity offline'},
    {'what': 'event completion follows the native frame interval', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': "XC3's event player adds a fixed 1/30 s margin in two completion checks. Both must use the shorter nominal margin at the engine's one-vsync interval.",
     'checked': 'both event checks and the Monolith interval setter in 1.0.0 and 2.2.1'},
]
