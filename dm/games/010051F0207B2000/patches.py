# Tomodachi Life: Living the Dream (010051F0207B2000)
from nso_asm import ADRP, B, LDRX, STRX


def frame_step(ctx):
    # The controller measures CPU time before present. Give its interval store the host's step
    # instead. The same store feeds the game's update clock and the rest of the NVN present path.
    # x16 is written before its first read in the function, and x17 is unused.
    site = ctx.base + 0x2c
    apply_interval = ctx.base + 0xa0
    ctx.site(site, '0001229e')            # scvtf s0, x8
    ctx.site(apply_interval, '88078052')  # mov w8, #60, followed by the interval store

    start = ctx.here()
    ctx.emit(ADRP(16, start, ctx.state))
    for word in (
        0xb9400211,           # ldr w17, [x16]          target fps
        0x340000f1,           # cbz w17, native        target is off
        0xb9402214,           # ldr w20, [x16, #0x20]   host step in 1/60 s units
        0x340000b4,           # cbz w20, native        no host step yet
        LDRX(17, 16, 0x30 // 8),
        0x8b344231,           # add x17, x17, w20, uxtw
        STRX(17, 16, 0x30 // 8),  # vsyncs stepped, for game-time diagnostics
    ):
        ctx.emit(word)
    ctx.emit(B(ctx.here(), apply_interval))
    ctx.emit(0x9e220100)       # native: scvtf s0, x8
    ctx.emit(B(ctx.here(), site + 4))
    ctx.put(site, [B(site, start)], 'frame interval: take the host step when active, otherwise use the native controller')


interval = 'frame interval from the host step'
MATCH_FRAME_STEP = {'main': [
    # The complete controller and its direct callees match in 1.0.0 and 1.0.2.
    {'name': interval, 'size': 0x28c, 'fingerprints': ['fcf540955b0dbc1b114d9891332a254cf4b15cd046fc94e7dd3638f43905ea0a'],
     'stub': frame_step},
]}

BINDING = [
    {'what': interval, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': "The game's own interval controller feeds its update clock. The shared NVN pacing needs to pass its step to that controller.",
     'checked': 'unique function match and rewritten stub on 1.0.0 and 1.0.2; island timing on 1.0.2 at 60 fps and with injected late presents'},
]
