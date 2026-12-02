from nso_asm import B


def frame_timing(ctx):
    # The wait uses whole milliseconds. Leave 2/3 ms of headroom for the
    # one-vblank present and retain a wait for calls that do not present.
    ctx.site(ctx.base + 0x74, '1f810071')  # cmp w8, #32
    ctx.put(ctx.base + 0x74, [0x71003D1F], 'compare elapsed time against 15 ms')
    ctx.site(ctx.base + 0x7C, '29048052')  # mov w9, #33
    ctx.put(ctx.base + 0x7C, [0x52800209], 'sleep only to the 16 ms threshold')

    # The original clock adds 33 ms per update. Its remainder mod 3 alternates
    # 0 → 1 → 0 when adding 16 then 17. A remainder of 2 joins that cycle
    # after one update. The clock stays in milliseconds with no extra state.
    # w9, w10 and NZCV are dead before the next imported tick call.
    site = ctx.base + 0x98
    ctx.site(site, '08850011')  # add w8, w8, #33
    start = ctx.here()
    for word in (
        0x52800069,  # mov w9, #3
        0x1AC9090A,  # udiv w10, w8, w9
        0x1B09A14A,  # msub w10, w10, w9, w8
        0x7100015F,  # cmp w10, #0
        0x1A880508,  # cinc w8, w8, ne
        0x11004108,  # add w8, w8, #16
    ):
        ctx.emit(word)
    ctx.emit(B(ctx.here(), site + 4))
    ctx.put(site, [B(site, start)], 'advance the game clock by 33 ms per two updates')


MATCH_STUBS = {'main': [
    # The same function and direct callees in 1.0.0 (+0x171330) and 1.0.2 (+0x171a00).
    {'name': '60 fps frame wait and game clock', 'size': 0x168,
     'fingerprints': ['8521101cf958fe40f34ad2532a47dfdc84482e09ee630a15c20911514eba6db8'],
     'stub': frame_timing},
]}

BINDING = [
    {'what': '60 fps frame wait and game clock', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': 'The frame update advances this title’s game clock. The NVN present already uses interval 1.',
     'checked': 'one complete function and its direct callees match in base 1.0.0 and update 1.0.2'},
]
