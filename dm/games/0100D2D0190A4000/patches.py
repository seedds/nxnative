import bisect
import struct

from nso_asm import ADDI, ADRP, B, BL, LDP_POST, LDRX, STP_PRE
from nso_match import MatchError, adrp_add_target


def _locate_storm_connections_60fps(module):
    """Locate Storm Connections' stage select, startup rate, boot logo clock, and rate setter structurally."""
    img, text_end = module.image, module.text_end
    starts = sorted(module.functions)

    def fn_of(addr):
        i = bisect.bisect_right(starts, addr) - 1
        return starts[i] if i >= 0 and addr < module.functions[starts[i]] else None

    def bl_target(pc):
        w = struct.unpack_from('<I', img, pc)[0]
        if (w & 0xfc000000) not in (0x94000000, 0x14000000):
            return None
        imm = w & 0x3ffffff
        if imm & (1 << 25):
            imm -= 1 << 26
        return pc + imm * 4

    def fns_with_string(needle):
        hits = set()
        for off in range(0, text_end - 4, 4):
            t = adrp_add_target(img, off)
            if t and text_end <= t < len(img) - 4:
                end = img.find(0, t, min(len(img), t + 256))
                if end > t and needle in img[t:end]:
                    fn = fn_of(off)
                    if fn is not None:
                        hits.add(fn)
        return sorted(hits)

    # 1. Stage-select enter (`base`) and vtable companion `stage update`.
    stage_fns = fns_with_string(b'ccSceneBattleStageSelect.cpp')
    if len(stage_fns) != 1:
        raise MatchError(f'expected 1 ccSceneBattleStageSelect.cpp function, found {len(stage_fns)}')
    enter = stage_fns[0]
    if struct.unpack_from('<I', img, enter)[0] != 0xf81e0ffe:  # str x30, [sp, #-0x20]!
        raise MatchError('Storm Connections stage enter prologue mismatch')

    ptr = struct.pack('<Q', enter)
    vt_hits = [p for p in range(text_end, len(img) - 32, 8) if img[p:p + 8] == ptr]
    if len(vt_hits) != 1:
        raise MatchError(f'expected 1 vtable slot for stage enter, found {len(vt_hits)}')
    stage_update = struct.unpack_from('<Q', img, vt_hits[0] + 24)[0]
    if stage_update not in module.functions:
        raise MatchError('Storm Connections stage update vtable target missing')
    su_end = module.functions[stage_update]
    # Epilogue sequence: `bl ...; mov x0, sp; bl ...; ldp x20, x19, [sp, #0x50]; ldr x30, [sp, #0x40]; add sp, sp, #0x60; ret`.
    tail = [
        p for p in range(max(stage_update + 8, su_end - 48), su_end - 20, 4)
        if struct.unpack_from('<6I', img, p) == (0x910003e0, struct.unpack_from('<I', img, p + 4)[0],
                                               0xa9454ff4, 0xf94023fe, 0x910183ff, 0xd65f03c0)
        and (struct.unpack_from('<I', img, p - 4)[0] & 0xfc000000) == 0x94000000
        and (struct.unpack_from('<I', img, p + 4)[0] & 0xfc000000) == 0x94000000
    ]
    if len(tail) != 1:
        raise MatchError(f'expected 1 stage update epilogue leave site, found {len(tail)}')
    transition_off = tail[0] - stage_update

    # 2. Startup rate setter call in ccFramework.cpp (`ldr w1, [x20, #0xc]; bl wrap -> setter`).
    fw_fns = [s for s in fns_with_string(b'ccFramework.cpp')
              if any(struct.unpack_from('<I', img, p)[0] == 0xb9400e81
                     for p in range(s, module.functions[s] - 4, 4))]
    if len(fw_fns) != 1:
        raise MatchError(f'expected 1 ccFramework startup rate setter caller, found {len(fw_fns)}')
    startup = fw_fns[0]
    fps_offs = [p for p in range(startup, module.functions[startup] - 4, 4)
                if struct.unpack_from('<I', img, p)[0] == 0xb9400e81]
    if len(fps_offs) != 1:
        raise MatchError(f'expected 1 startup fps load in {startup:#x}, found {len(fps_offs)}')
    startup_fps_off = fps_offs[0] - startup
    # Verify app pointer load (`adrp x23, page; ...; ldr x23, [x23, #lo]`) and `mov w0, #1; mov x20, x1; bl ...` near prologue.
    if struct.unpack_from('<2I', img, startup + 0x14) != (0x52800020, 0xaa0103f4):
        raise MatchError('Storm Connections startup preamble mismatch')
    app_hits = [p for p in range(startup + 0x18, startup + 0x40, 4)
                if (struct.unpack_from('<I', img, p)[0] & 0x9f00001f) == 0x90000017]
    if len(app_hits) != 1:
        raise MatchError(f'expected 1 Storm Connections startup app adrp, found {len(app_hits)}')
    app_off = app_hits[0] - startup
    wrap = bl_target(fps_offs[0] + 4)
    if wrap not in module.functions or struct.unpack_from('<I', img, wrap)[0] != 0x12001c21:  # and w1, w1, #0xff
        raise MatchError('Storm Connections startup rate wrapper mismatch')
    setter = bl_target(wrap + 4)
    if setter not in module.functions or struct.unpack_from('<2I', img, setter)[:1] != (0x7100f03f,):  # cmp w1, #0x3c
        raise MatchError('Storm Connections rate setter mismatch')
    if 0x39280801 not in struct.unpack_from('<' + 'I' * ((module.functions[setter] - setter) // 4), img, setter):  # strb w1, [x0, #0xa02]
        raise MatchError('Storm Connections rate setter missing +0xa02 flag store')

    # 3. Boot logo half-tick accumulator: unique `ldr b1, [x10, #0xa02]; ucvtf s1, s1; fdiv s0, s0, s1; fcvtzs w10, s0`.
    pat_logo = bytes.fromhex('4109683d21d8217e0018211e0a00381e')
    logo_hits, pos = [], 0
    while True:
        idx = img.find(pat_logo, pos, text_end)
        if idx < 0:
            break
        logo_hits.append(idx)
        pos = idx + 4
    if len(logo_hits) != 1:
        raise MatchError(f'expected 1 boot logo clock site, found {len(logo_hits)}')
    clock = logo_hits[0] + 12
    logo = fn_of(clock)
    if logo is None or clock + 0x48 > module.functions[logo]:
        raise MatchError('boot logo clock site outside unwind function')
    if (struct.unpack_from('<I', img, clock + 0x10)[0] != 0x6b09015f
            or struct.unpack_from('<I', img, clock + 0x44)[0] != 0x6b09011f):
        raise MatchError('boot logo duration/skip compare mismatch')
    logo_clock = clock - logo

    return enter, {
        'startup_fps_off': startup_fps_off,
        'app_off': app_off,
        'logo_clock': logo_clock,
        'transition_off': transition_off,
    }, {
        'startup': startup,
        'boot logo': logo,
        'stage update': stage_update,
        'rate setter': setter,
    }


def enable_60_fps(ctx):
    startup = ctx.others['startup']
    logo = ctx.others['boot logo']
    stage_update = ctx.others['stage update']
    setter = ctx.others['rate setter']
    if None in (startup, logo, stage_update, setter):
        return
    f = ctx.found
    logo_clock = f['logo_clock']
    transition_offset = f['transition_off']
    startup_fps = startup + f['startup_fps_off']

    # The splash scene rounds each elapsed half tick to zero at 60 fps. Keep half ticks
    # in its counter and scale both the logo duration and the skip delay to match.
    clock = logo + logo_clock
    cuts = [
        (startup_fps, '810e40b9', 0x52800781, 'Pass 60 fps to the startup rate setter'),
        (clock, '0a00381e', 0x1e18fc0a, 'Accumulate logo time in half ticks'),
        (clock + 0x10, '5f01096b', 0x6b09055f, 'Compare the logo duration in half ticks'),
        (clock + 0x44, '1f01096b', 0x6b09051f, 'Compare the logo skip delay in half ticks'),
    ]
    enter = ctx.base
    leave = stage_update + transition_offset
    ctx.site(enter, 'fe0f1ef8')  # str x30, [sp, #-0x20]!
    ctx.site(leave, 'e0030091')  # mov x0, sp, after submitting confirm or cancel
    for off, old, _, _ in cuts:
        ctx.site(off, old)

    # The shipped Scaleform stage selector can ignore every button with a 60 Hz update.
    # Use the original 30 fps mode for that screen, then restore 60 on confirm or cancel.
    app = ctx.address(startup + f['app_off'])

    def set_rate(fps):
        ctx.emit(STP_PRE(0, 30, 31, -16))
        ctx.emit(ADRP(0, ctx.here(), app))
        ctx.emit(LDRX(0, 0, (app & 0xfff) // 8))
        ctx.emit(LDRX(0, 0))
        ctx.emit(0x52800001 | (fps << 5))  # mov w1, #fps
        ctx.emit(BL(ctx.here(), setter))
        ctx.emit(LDP_POST(0, 30, 31, 16))

    entry = ctx.here()
    set_rate(30)
    ctx.emit(0xf81e0ffe)  # original entry stack adjustment and LR spill
    ctx.emit(B(ctx.here(), enter + 4))

    resume = ctx.here()
    set_rate(60)
    ctx.emit(ADDI(0, 31, 0))  # original mov x0, sp
    ctx.emit(0xd65f03c0)  # ret to the stage update

    for off, _, word, why in cuts:
        ctx.put(off, [word], why)
    ctx.put(enter, [B(enter, entry)], 'Use 30 fps while selecting a battle stage')
    ctx.put(leave, [BL(leave, resume)], 'Restore 60 fps after confirming or cancelling stage selection')


rate = 'Storm Connections native 60 fps, logo clock and stage selection'
MATCH_STUBS = {'main': [{
    'name': rate,
    'anchor': 'ccSceneBattleStageSelect.cpp enter, ccFramework.cpp rate setter, and boot logo half-tick clock',
    'locate': _locate_storm_connections_60fps,
    'stub': enable_60_fps,
    'others': ['startup', 'boot logo', 'stage update', 'rate setter'],
    'reviewed': [
        {'startup_fps_off': 0x108, 'app_off': 0x20, 'logo_clock': 0x144, 'transition_off': 0xd8},   # 1.0.0
        {'startup_fps_off': 0x108, 'app_off': 0x20, 'logo_clock': 0x164, 'transition_off': 0x120},  # 1.7.1
    ],
}]}

BINDING = [
    {'what': rate, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': '1.0.0 (main efff6bc1…) and 1.7.1 (main 1db3976b…) structural match and full rewrite parity verified offline',
     'why': 'the title selects its own rate and owns its logo clock and stage selector; structurally located across updates. The host already honors the one-refresh present interval.'},
]
