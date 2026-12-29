# Echoes of Wisdom 1.1.0. The camera chooses the default aspect only if bit 4 of its override mask is clear.
# Keep the selection, vertical FOV and render targets. The Mac presenter displays the resulting anamorphic frame
# at the same aspect the camera used. See README.md for the traces and the ReTri reference.
import struct

import ultrawide as wide
from nso_asm import ADRP, B, BEQ


def ultrawide(ctx):
    here, emit = ctx.here, ctx.emit

    ctx.ultrawide_width = 1920
    wide.literal(ctx, 0x348084, 9, wide.ASPECT)

    # Projected markers: each function maps clip x to (0.5 + 0.5*x/w)*1920 - 960 before rounding to
    # layout units. Use the matching wider span and origin so the reticle stays over its world position.
    for width, origin in ((0x24e35ec, 0x24e3670), (0x24ff390, 0x24ff410), (0x24ff660, 0x24ff6e0),
                          (0x251bc58, 0x251bcd4), (0x259bce4, 0x259bd68), (0x2639f10, 0x2639f94),
                          (0x263ad94, 0x263ae18)):
        wide.literal(ctx, width, 8, wide.WIDTH)
        wide.literal(ctx, origin, 8, wide.LEFT)

    # Ui2d panes copy the projection. Text has already multiplied it by the glyph transform, so check the
    # input at x2 instead. Scale content drawn on the screen and in its 1920x500 quick-select copy
    # (inverted Y). The copy itself must span the screen when composited. Leave other targets alone.
    # w8, w9, v4 and flags are dead here. The next store writes rows 2 and 3 unchanged.
    for at, read_x, read_y, name in ((0x50b78, 0x1e260008, 0x0e0c3c28, 'pane'),
                                     (0x868e0, 0xb9400048, 0xb9401448, 'text')):
        ctx.site(at, '200400ad')
        start = here()
        scale = start + 14 * 4
        store = scale + 3 * 4
        emit(read_x)       # fmov w8,s0 (pane) or ldr w8,[x2] (text)
        emit(0x52911129)   # mov w9,#0x8889
        emit(0x72a75109)   # movk w9,#0x3a88,lsl #16 (2/1920)
        emit(0x6b09011f)   # cmp w8,w9
        emit(BEQ(here(), store) | 1)   # b.ne store
        emit(read_y)       # umov w8,v1.s[1] (pane) or ldr w8,[x2,#0x14] (text)
        emit(0x52824de9)   # mov w9,#0x126f
        emit(0x72b77069)   # movk w9,#0xbb83,lsl #16 (-2/500)
        emit(0x6b09011f)
        emit(BEQ(here(), scale))
        emit(0x52973ac9)   # mov w9,#0xb9d6
        emit(0x72a75e49)   # movk w9,#0x3af2,lsl #16 (2/1080)
        emit(0x6b09011f)   # cmp w8,w9
        emit(BEQ(here(), store) | 1)
        emit(ADRP(8, here(), ctx.state))
        emit(0xbd400104 | (wide.SCALE_X // 4) << 10)   # ldr s4,[x8,#SCALE_X]
        emit(0x4f849000)   # fmul v0.4s,v0.4s,v4.s[0]
        emit(0xad000420)   # store: stp q0,q1,[x1]
        emit(B(here(), at + 4))
        ctx.put(at, [B(at, start)], f'Ui2d {name}: preserve screen layout proportions')

    # Both Ui2d paths set the pane rectangle before advancing x1 to its transform. Texture
    # reciprocals are written at +0x1c0 by 0x62130..0x62138 before these calls.
    for at in (0x505a0, 0x50784):
        _backdrop(ctx, at)


def _backdrop(ctx, at):
    ctx.site(at, '21000191')
    start = ctx.here()
    words, labels = [], {}
    emit = words.append

    def compare(offset, *values):
        # Load one float or an adjacent pair as bits. Materialize the expected bits in x9.
        assert len(values) in (1, 2)
        pair = len(values) == 2
        op, size = (0xf9400028, 8) if pair else (0xb9400028, 4)
        emit(op | (offset // size) << 10)   # ldr x8/w8,[x1,#offset]
        bits = int.from_bytes(struct.pack('<' + 'f' * len(values), *values), 'little')
        mov = 0xd2800009  # movz x9
        for i in range(size // 2):
            part = bits >> (16 * i) & 0xffff
            if part or (not bits and i == 0):
                emit(mov | i << 21 | part << 5)
                mov = 0xf2800009  # movk x9
        emit(0xeb09011f)   # cmp x8,x9

    def branch(name, condition=0):
        emit(lambda pc: BEQ(pc, labels[name]) | condition)

    ne, ls = 1, 9
    compare(0x14, 2 / 1080)
    branch('done', ne)
    compare(0x210, 1920)
    branch('edges', ne)
    compare(0x218, -960)
    branch('done', ne)
    compare(0x214, 173)
    branch('span', ls)    # full-width header, footer and separators (positive float bits)
    compare(0x214, 500)
    branch('row')
    compare(0x214, 392)   # quick-select backing strip
    branch('span')
    compare(0x214, 1080)
    branch('done', ne)
    compare(0x21c, 540)
    branch('done', ne)
    # The 480x270 blur already contains the wide camera. Other centered full-screen art,
    # including the title movie, needs a uniform zoom to cover the screen without distortion.
    compare(0x1c0, 1 / 480, 1 / 270)
    branch('span')
    emit(lambda pc: ADRP(8, pc, ctx.state))
    emit(0xbd400104 | (wide.SCALE_X // 4) << 10)
    emit(0x4e040484)   # dup v4.4s,v4.s[0]
    emit(0x3dc00421)   # ldr q1,[x1,#0x10]
    emit(0x6e24fc21)   # fdiv v1.4s,v1.4s,v4.4s
    emit(0x3d800421)   # str q1,[x1,#0x10]
    emit(lambda pc: B(pc, labels['span']))

    # The row starts with a copy of the framebuffer. Narrowing the final composite would
    # squeeze its icons a second time and break continuity with the backdrop at its edges.
    labels['row'] = start + 4 * len(words)
    compare(0x1c0, 1 / 1920, 1 / 500)
    branch('span')
    emit(lambda pc: B(pc, labels['done']))

    # The four vignette pieces have a 2x model transform and share a 240x136 texture.
    labels['edges'] = start + 4 * len(words)
    compare(0x210, 720, 136)
    branch('texture')
    compare(0x210, 240, 404)
    branch('done', ne)
    labels['texture'] = start + 4 * len(words)
    compare(0x1c0, 1 / 240, 1 / 136)
    branch('done', ne)
    # Restore the original X projection from DrawInfo, preserving the vertical scale.
    labels['span'] = start + 4 * len(words)
    emit(0x3dc00400)   # ldr q0,[x0,#0x10] (original projection row)
    emit(0x3d800020)   # str q0,[x1]
    labels['done'] = start + 4 * len(words)
    emit(0x91010021)   # add x1,x1,#0x40
    emit(B(start + 4 * len(words), at + 4))
    for i, word in enumerate(words):
        ctx.emit(word(start + 4 * i) if callable(word) else word)
    ctx.put(at, [B(at, start)], 'Ui2d: extend backgrounds and menu borders to the display edges')


build = '9f221e1afa65ba5443e955158ab97da8'
STUBS = {build: ultrawide}
CAPABILITIES = {build: ('ULTRAWIDE',)}

BINDING = [
    {'what': 'ultrawide camera, Ui2d and projected markers', 'now': 'build', 'goal': 'game', 'purpose': 'rendering',
     'why': 'the game supplies its own camera aspect and screen-space conversions, independent of the VI layer size',
     'blocked': 'only one main verified, and 21 sites construct the same 16:9 literal. A match must distinguish the gameplay camera and all layout conversions'},
]
