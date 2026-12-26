# Echoes of Wisdom 1.1.0. The camera chooses the default aspect only if bit 4 of its override mask is clear.
# Keep the selection, vertical FOV and render targets. The Mac presenter displays the resulting anamorphic frame
# at the same aspect the camera used. See README.md for the traces and the ReTri reference.
from nso_asm import ADRP, B


def ultrawide(ctx):
    here, emit = ctx.here, ctx.emit

    def literal(at, original, reg, field, why):
        # A single mov (or the camera's mov/movk pair) materialises a float in a W register. Use its own
        # destination for the page address. Neither instruction changes NZCV (the camera's fcsel uses it).
        ctx.site(at, original)
        start = here()
        emit(ADRP(reg, here(), ctx.state))
        emit(0xb9400000 | (field // 4) << 10 | reg << 5 | reg)  # ldr wN,[xN,#field]
        emit(B(here(), at + len(original) // 2))
        ctx.put(at, [B(at, start)], why)

    literal(0x348084, '29c7915269fca772', 9, 0x48, 'camera default aspect (16:9 unless widened)')

    # Projected markers: each function maps clip x to (0.5 + 0.5*x/w)*1920 - 960 before rounding to
    # layout units. Use the matching wider span and origin so the reticle stays over its world position.
    for width, origin in ((0x24e35ec, 0x24e3670), (0x24ff390, 0x24ff410), (0x24ff660, 0x24ff6e0),
                          (0x251bc58, 0x251bcd4), (0x259bce4, 0x259bd68), (0x2639f10, 0x2639f94),
                          (0x263ad94, 0x263ae18)):
        literal(width, '089ea852', 8, 0x50, 'projected marker: layout width')
        literal(origin, '088eb852', 8, 0x54, 'projected marker: left edge relative to centre')

    # Ui2d panes copy the projection. Text has already multiplied it by the glyph transform, so check the
    # input at x2 instead. Scale the entire first row (including translations) only for the 1920-wide
    # projection. The minimap's 300-wide offscreen layout must keep its own coordinates. Both sites are
    # leaf functions with w8, w9, v4 and flags dead here. The next store writes rows 2 and 3 unchanged.
    for at, read, name in ((0x50b78, 0x1e260008, 'pane'), (0x868e0, 0xb9400048, 'text')):
        ctx.site(at, '200400ad')
        start = here()
        emit(read)         # fmov w8,s0 (pane) or ldr w8,[x2] (text)
        emit(0x52911129)   # mov w9,#0x8889
        emit(0x72a75109)   # movk w9,#0x3a88,lsl #16 (2/1920)
        emit(0x6b09011f)   # cmp w8,w9
        emit(0x54000081)   # b.ne store
        emit(ADRP(8, here(), ctx.state))
        emit(0xbd404d04)   # ldr s4,[x8,#0x4c]
        emit(0x4f849000)   # fmul v0.4s,v0.4s,v4.s[0]
        emit(0xad000420)   # store: stp q0,q1,[x1]
        emit(B(here(), at + 4))
        ctx.put(at, [B(at, start)], f'Ui2d {name}: preserve screen layout proportions')
    ctx.capabilities.add('ULTRAWIDE')


FRAME_STEP = {'9f221e1afa65ba5443e955158ab97da8': ultrawide}

BINDING = [
    {'what': 'ultrawide camera, Ui2d and projected markers', 'now': 'build', 'goal': 'game', 'purpose': 'rendering',
     'why': 'the game supplies its own camera aspect and screen-space conversions, independent of the VI layer size',
     'blocked': 'only one main verified, and 21 sites construct the same 16:9 literal. A match must distinguish the gameplay camera and all layout conversions'},
]
