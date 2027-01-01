import bisect
from struct import pack, unpack, unpack_from

from nso_asm import ADRP, B
from nso_match import MatchError


rate = 'Romance XIV 60 fps startup'


def load_s1(address):
    return 0xbd400101 | (((address & 0xfff) // 4) << 10)  # ldr s1, [x8, #lo]


def _signed21(w):
    v = (((w >> 5) & 0x7ffff) << 2) | ((w >> 29) & 3)
    return v - (1 << 21) if v & (1 << 20) else v


def _adrp_page(w, pc):
    if (w & 0x9f000000) != 0x90000000:
        return None
    return (pc & ~0xfff) + (_signed21(w) << 12)


def _locate_romance_xiv_60fps(module):
    """Locate Romance XIV's startup mode, KTGL interval, 1/30 s clock, and map cursor structurally."""
    img, text_end = module.image, module.text_end
    starts = sorted(module.functions)

    def fn_of(addr):
        i = bisect.bisect_right(starts, addr) - 1
        return starts[i] if i >= 0 and addr < module.functions[starts[i]] else None

    # 1. Startup initializer calling nn::oe::SetCpuBoostMode and clearing timing mode `[x8, #8]`.
    boost_callers = sorted(module.callers('_ZN2nn2oe15SetCpuBoostModeENS0_12CpuBoostModeE'))
    if len(boost_callers) != 1:
        raise MatchError(f'expected 1 SetCpuBoostMode caller, found {len(boost_callers)}')
    startup = boost_callers[0]
    mode_hits = [
        p for p in range(startup, module.functions[startup], 4)
        if unpack_from('<I', img, p)[0] == 0xb900091f  # str wzr, [x8, #8]
    ]
    if len(mode_hits) != 1:
        raise MatchError(f'expected 1 timing mode write in {startup:#x}, found {len(mode_hits)}')
    mode_off = mode_hits[0] - startup

    # 2. KTGL display setup: `mov x9, #5; mov x8, #0x780; movk x9, #2, lsl #32; movk x8, #0x438, lsl #32`.
    pat_disp = bytes.fromhex('a90080d208f080d24900c0f20887c0f2')
    disp_hits, pos = [], 0
    while True:
        idx = img.find(pat_disp, pos, text_end)
        if idx < 0:
            break
        disp_hits.append(idx + 8)
        pos = idx + 4
    if len(disp_hits) != 1:
        raise MatchError(f'expected 1 KTGL interval setup, found {len(disp_hits)}')
    disp_fn = fn_of(disp_hits[0])
    if disp_fn is None:
        raise MatchError('KTGL interval setup outside unwind function')
    interval_off = disp_hits[0] - disp_fn

    # 3. Fixed-step 1/30 s clock leaf: `adrp x8; ldr s0, [x0, #0xa0]; ldr s1, [x8, #lo]; fadd s0, s0, s1; str s0, [x0, #0xa0]; ret`.
    clock_hits = []
    for s, e in module.functions.items():
        if e - s != 0x18:
            continue
        w0, w1, w2, w3, w4, w5 = unpack_from('<6I', img, s)
        page = _adrp_page(w0, s)
        if (page is not None and (w0 & 31) == 8 and w1 == 0xbd40a000 and (w2 & 0xffc003ff) == 0xbd400101
                and (w3, w4, w5) == (0x1e212800, 0xbd00a000, 0xd65f03c0)):
            lit = page + ((w2 >> 10) & 0xfff) * 4
            if text_end <= lit <= len(img) - 4 and unpack_from('<I', img, lit)[0] == 0x3d088889:  # 1/30 s
                clock_hits.append(s)
    if len(clock_hits) != 1:
        raise MatchError(f'expected 1 fixed 1/30 s clock leaf, found {len(clock_hits)}')
    clock_fn = clock_hits[0]

    # 4. Map cursor divisor (55000.0f) immediately after `fdiv s10, s1, s0; ldr d0, [x19, #0x90]`.
    f55 = pack('<f', 55000)
    lit_hits = [p for p in range(text_end, len(img) - 4, 4) if img[p:p + 4] == f55]
    if len(lit_hits) != 1:
        raise MatchError(f'expected 1 55000.0f literal, found {len(lit_hits)}')
    lit = lit_hits[0]
    lit_page, lit_lo = lit & ~0xfff, (lit & 0xfff) // 4
    cursor_hits = []
    pat_div = bytes.fromhex('2a18201e604a40fd')  # fdiv s10, s1, s0; ldr d0, [x19, #0x90]
    pos = 0
    while True:
        idx = img.find(pat_div, pos, text_end - 16)
        if idx < 0:
            break
        w0, w1 = unpack_from('<2I', img, idx + 8)
        if (_adrp_page(w0, idx + 8) == lit_page and (w0 & 31) == 8
                and (w1 & 0xffc003ff) == 0xbd400101 and ((w1 >> 10) & 0xfff) == lit_lo):
            cursor_hits.append(idx + 8)
        pos = idx + 4
    if len(cursor_hits) != 1:
        raise MatchError(f'expected 1 map cursor divisor load, found {len(cursor_hits)}')
    cursor_fn = fn_of(cursor_hits[0])
    if cursor_fn is None:
        raise MatchError('map cursor divisor outside unwind function')
    cursor_off = cursor_hits[0] - cursor_fn

    return startup, {
        'mode_off': mode_off,
        'interval_off': interval_off,
        'cursor_off': cursor_off,
    }, {
        'display setup': disp_fn,
        'fixed-step clock': clock_fn,
        'map cursor': cursor_fn,
    }


def enable_60_fps(ctx):
    if any(start is None for start in ctx.others.values()):
        return
    f = ctx.found
    mode = ctx.base + f['mode_off']
    interval = ctx.others['display setup'] + f['interval_off']
    clock = ctx.others['fixed-step clock']
    cursor_divide = ctx.others['map cursor'] + f['cursor_off']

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


MATCH_STUBS = {'main': [{
    'name': rate,
    'anchor': 'nn::oe::SetCpuBoostMode startup, KTGL display setup, 1/30 s clock leaf, and 55000.0f cursor divisor',
    'locate': _locate_romance_xiv_60fps,
    'stub': enable_60_fps,
    'others': ['display setup', 'fixed-step clock', 'map cursor'],
    'reviewed': [
        {'mode_off': 0x2d98, 'interval_off': 0x1908, 'cursor_off': 0x2014},  # Base 1.0.0
        {'mode_off': 0x2fa0, 'interval_off': 0x1908, 'cursor_off': 0x2014},  # 1.0.10
    ],
}]}

BINDING = [
    {'what': rate, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': '1.0.0 (main 65f167fe…) and 1.0.10 (main 1a971cc4…) structural match and full rewrite parity verified offline. Romance VIII Remake 1.1.3 has no matching startup',
     'why': 'the title sets its own timing mode and KTGL present interval and advances the clock and map cursor by fixed steps; structurally located across updates'},
]
