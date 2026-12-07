# Valkyria Chronicles 4 (01005C600AC68000): Fenrir's simulation clock follows the host's frame step.
from nso_asm import ADRP, B, BL, LDRX


def frame_step(ctx):
    set_interval = ctx.others['interval setter']
    set_step = ctx.others['step setter']
    write_interval = ctx.others['interval storage']
    if None in (set_interval, set_step, write_interval):
        return

    # Fenrir requests interval 2 and advances simulation by two 60 Hz ticks. The interval setter
    # updates both the graphics request and the simulation's integer/float periods. The separate
    # step setter allows a script to change the base step and applies the game's speed multiplier.
    # Read the period and the base step's GOT slot from their writers, leaving the multiplier alone.
    interval = ctx.address(write_interval + 0x18, write_interval + 0x20) + 0x34
    base_step_slot = ctx.address(set_step, set_step + 8)
    end = ctx.base + 0x158   # the frame returns 0 after presenting and finishing its draw
    ctx.site(end, 'c0035fd6')   # ret
    ctx.step_max = 2   # Fenrir's present wrapper treats intervals of 3 or more as invalid

    start = ctx.here()
    ctx.emit(ADRP(16, ctx.here(), ctx.state))
    for word in (0xb9402211,   # ldr w17,[x16,#0x20]   host ticks for the next frame
                 0x35000051,   # cbnz w17,active
                 0xd65f03c0):  # ret                   no frame-step target or no present yet
        ctx.emit(word)
    ctx.emit(ADRP(8, ctx.here(), interval))
    for word in (0xb9400108 | (interval & 0xfff) // 4 << 10,  # ldr w8,[x8,#lo]   current interval
                 0x51000509,   # sub w9,w8,#1
                 0x7100053f,   # cmp w9,#1
                 0x54000049,   # b.ls count            only native intervals 1 and 2
                 0xd65f03c0,   # ret
                 0xf9401a09,   # count: ldr x9,[x16,#0x30]
                 0x8b314129,   # add x9,x9,w17,uxtw
                 0xf9001a09,   # str x9,[x16,#0x30]    timing diagnostics count the applied ticks
                 0x6b11011f,   # cmp w8,w17
                 0x54000041,   # b.ne change
                 0xd65f03c0):  # ret                   the game's timing is already correct
        ctx.emit(word)
    ctx.emit(ADRP(9, ctx.here(), base_step_slot))  # change:
    ctx.emit(LDRX(9, 9, (base_step_slot & 0xfff) // 8))
    for word in (0xbd400120,   # ldr s0,[x9]            the current base step may be scripted
                 0x1e230221,   # ucvtf s1,w17
                 0x1e230102,   # ucvtf s2,w8
                 0x1e221821,   # fdiv s1,s1,s2
                 0x1e210800,   # fmul s0,s0,s1         base step * new interval / old interval
                 0xa9be7bfd,   # stp x29,x30,[sp,#-0x20]!
                 0x910003fd,   # mov x29,sp
                 0xbd0013e0,   # str s0,[sp,#0x10]
                 0x2a1103e0):  # mov w0,w17
        ctx.emit(word)
    ctx.emit(BL(ctx.here(), set_interval))
    ctx.emit(0xbd4013e0)      # ldr s0,[sp,#0x10]
    ctx.emit(BL(ctx.here(), set_step))
    for word in (0xa8c27bfd,   # ldp x29,x30,[sp],#0x20
                 0x2a1f03e0,   # mov w0,wzr
                 0xd65f03c0):  # ret
        ctx.emit(word)
    ctx.put(end, [B(end, start)], 'Fenrir frame step: apply the next hold through its timing setters after presenting')


MATCH_FRAME_STEP = {'main': [{
    'name': 'Fenrir frame step through the game timing setters',
    'size': 0x15c,  # 1.0.0 main+0x5a1d80
    'fingerprints': ['e7085cfd8c6a80de4fb711a7621dae4f375ad5d2e0440dff3ed1d8d38cea7d06'],
    'stub': frame_step,
    'others': {
        'interval setter': {'size': 0x60, 'fingerprints': ['f039359d76c907d8b075639b01094781bbc5d4adc95952529b97c9e00ec4b72f']},
        'step setter': {'size': 0x2c, 'fingerprints': ['c15dcfb241e2cc9ad98e1f39af824f2f1e3df449a44480f4b4d71dcc3a216390']},
        'interval storage': {'size': 0x34, 'fingerprints': ['4a6b1bc4de0e0cd861980f46ff897063ebea8fc196f56cf07b2d4f7c2d428565']},
    },
}]}

BINDING = [{
    'what': 'Fenrir frame step through the game timing setters',
    'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
    'checked': 'all four functions match uniquely in Western 1.0.0, and a changed build ID produces the same rewrite',
    'why': "the game's frame routine and timing setters must agree on the simulation step. Function matches find those routines and the code gives the data addresses",
}]
