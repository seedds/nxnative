from functools import partial
from struct import pack, unpack

from nso_asm import ADRP, B


rate = 'Romance XIV 60 fps startup'


def load_s1(address):
    return 0xbd400101 | (((address & 0xfff) // 4) << 10)  # ldr s1, [x8, #lo]


def enable_60_fps(ctx, mode_offset):
    if any(start is None for start in ctx.others.values()):
        return
    mode = ctx.base + mode_offset
    interval = ctx.others['display setup'] + 0x1908
    clock = ctx.others['fixed-step clock']
    cursor_divide = ctx.others['map cursor'] + 0x2014

    ctx.site(mode, '1f0900b9')  # str wzr, [x8, #8]
    ctx.site(interval, '4900c0f2')  # movk x9, #2, lsl #32
    old_period = ctx.address(clock, clock + 8)
    ctx.site(clock, pack('<III', ADRP(8, clock, old_period), 0xbd40a000,
                         load_s1(old_period)).hex())
    cursor_divisor = ctx.address(cursor_divide)
    ctx.site(cursor_divide, pack('<II', ADRP(8, cursor_divide, cursor_divisor),
                                 load_s1(cursor_divisor)).hex())
    ctx.site(cursor_divisor, pack('<f', 55000).hex())

    # This guarded constructor runs on the startup thread before the first
    # scene update. The game's rate and delta tables already have a 60 Hz row.
    select_mode = ctx.here()
    ctx.emit(0x52800029)  # mov w9, #1
    ctx.emit(0xb9000909)  # str w9, [x8, #8]
    ctx.emit(B(ctx.here(), mode + 4))
    ctx.put(mode, [B(mode, select_mode)], 'initialize timing mode to the native 60 Hz row')

    ctx.put(interval, [0xf2c00029], 'initialize the KTGL window at one refresh per present')

    # This clock increments by a fixed 1/30 s and never reads the timing mode.
    # Keep the original load of its accumulator and change only the increment.
    period = ctx.here()
    ctx.emit(unpack('<I', pack('<f', 1 / 60))[0])
    ctx.put(clock, [ADRP(8, clock, period), 0xbd40a000, load_s1(period)],
            'advance the fixed clock by 1/60 s')

    # The free map cursor adds a zoom-scaled distance to X and Z each frame.
    # Use a private divisor to halve that distance when the update rate doubles.
    divisor_60_hz = ctx.here()
    ctx.emit(unpack('<I', pack('<f', 110000))[0])
    ctx.put(cursor_divide, [ADRP(8, cursor_divide, divisor_60_hz), load_s1(divisor_60_hz)],
            'halve the free map cursor step at 60 Hz')


fixed_clock = {
    'size': 0x18,
    'fingerprints': ['d112af09998cbe4a2095f1cf919d232442e6d0c269bf145eb5aa3181f005691f'],
}

MATCH_STUBS = {'main': [
    # Base game
    {'name': rate, 'size': 0x2dbc,
     'fingerprints': ['1db4b6435575f53584a70b1e97f0a904377011bcee611c30a0a26533cea56eab'],
     'stub': partial(enable_60_fps, mode_offset=0x2d98),
     'others': {
         'display setup': {'size': 0x374c,
                           'fingerprints': ['94624b340bce66c6736abd088d63f323c4a312bd8670927ca4ce276aa2e65b07']},
         'fixed-step clock': fixed_clock,
         'map cursor': {'size': 0x2910,
                        'fingerprints': ['ae486b86e0661564902da41dce77c41cbd0535d3e4adf2e2cea2728527b226b0']},
     }},
    # Update 1.0.10
    {'name': rate, 'size': 0x2fc4,
     'fingerprints': ['4c544ac71c7a7f07619124f83b28ada055db78feffee8e7001c004edbc4682ac'],
     'stub': partial(enable_60_fps, mode_offset=0x2fa0),
     'others': {
         'display setup': {'size': 0x374c,
                           'fingerprints': ['ff9f26bfeb3f487154d89aa71b5ec06e783d6e833f414a41bb027f144a0e1938']},
         'fixed-step clock': fixed_clock,
         'map cursor': {'size': 0x2910,
                        'fingerprints': ['1260c1e042f5ee33835b1c7ac7b52e590878e94a1e29d144d1751b7885df363e']},
     }},
]}

BINDING = [
    {'what': rate, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': 'base and 1.0.10 startup, display setup, clock and map cursor traced by disassembly. Romance VIII Remake 1.1.3 has no matching startup',
     'why': 'the title sets its own timing mode and KTGL present interval and advances the clock and map cursor by fixed steps'},
]
