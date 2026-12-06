# Paper Mario: The Origami King (0100A3900C3E2000), matching the game's own frame clock.
from nso_asm import ADDR, ADRP, B, LDRX, STRX


def frame_step(ctx):
    # The clock update measures elapsed active time, clamps it to at least two ticks, then supplies the result to the base clock.
    # Replace that result, so the native clock still owns scaling, pausing and advancing the three dependent clocks.
    # With the target off or before the host publishes a step, keep the native result and its two-tick floor.
    site = ctx.base + 0xd4
    ctx.site(site, '604600bd')  # str s0,[x19,#0x44]. The following call can clobber x16 and x17.
    entry = ctx.here()
    ctx.emit(ADRP(16, ctx.here(), ctx.state))
    ctx.emit(0xb9400211)  # ldr w17,[x16]          target fps
    ctx.emit(0x34000111)  # cbz w17,original (+8 instructions)
    ctx.emit(0xb9402211)  # ldr w17,[x16,#0x20]    step in vsyncs
    ctx.emit(0x340000d1)  # cbz w17,original (+6 instructions)
    ctx.emit(0x1e230220)  # ucvtf s0,w17           base clock step
    ctx.emit(LDRX(16, 16, 0x30 // 8))
    ctx.emit(ADDR(17, 16, 17))
    ctx.emit(ADRP(16, ctx.here(), ctx.state))
    ctx.emit(STRX(17, 16, 0x30 // 8))  # vsyncs stepped
    ctx.emit(0xbd004660)  # original: str s0,[x19,#0x44]
    ctx.emit(B(ctx.here(), site + 4))
    ctx.put(site, [B(site, entry)], 'frame step: advance the base clock by the host\'s vsyncs')


MATCH_FRAME_STEP = {'main': [{
    'name': 'Origami King base clock', 'size': 0xfc,
    'fingerprints': ['aa31746dcbaccb9f240fe25c27ef5609f0c2c6ae701764d0f5c99825493a0136'],
    'stub': frame_step,
}]}

BINDING = [
    {'what': 'base clock advances by presented vsyncs', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': 'the floor and clock live in the game. The Thousand-Year Door uses a different clock implementation',
     'checked': 'the clock and its callee match uniquely in both 1.0.0 and 1.0.1'},
]
