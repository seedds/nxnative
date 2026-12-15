# Xenoblade Chronicles 3: rewriter changes to its own modules.
# Nintendo SDK module changes belong to dm/tools/sdk_patches.py.
from monolith_fps import REVIEWED as _monolith_implementations
from monolith_region import locate_compact_region_and_arena
from nso_asm import ADRP as _adrp, B as _b, BEQ as _beq, LDRX as _ldrx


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
     'locate': locate_compact_region_and_arena, 'alias_only': True},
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
