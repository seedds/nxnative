# Valkyria Chronicles 4 (01005C600AC68000): Fenrir's simulation clock follows the host's frame step.
import bisect
import struct

from nso_asm import ADRP, B, BL, LDRX
from nso_match import MatchError


def _locate_fenrir_frame_step(module):
    """Locate Fenrir's frame routine and its three timing helpers structurally."""
    img, text_end = module.image, module.text_end
    starts = sorted(module.functions)

    def fn_of(addr):
        i = bisect.bisect_right(starts, addr) - 1
        return starts[i] if i >= 0 and addr < module.functions[starts[i]] else None

    def bl_target(pc):
        w = struct.unpack_from('<I', img, pc)[0]
        if (w & 0xfc000000) != 0x94000000:
            return None
        imm = w & 0x3ffffff
        if imm & (1 << 25):
            imm -= 1 << 26
        return pc + imm * 4

    def signed21(w):
        v = (((w >> 5) & 0x7ffff) << 2) | ((w >> 29) & 3)
        return v - (1 << 21) if v & (1 << 20) else v

    def adrp_ldr64_got(pc_adrp, pc_ldr):
        w0, w1 = struct.unpack_from('<I', img, pc_adrp)[0], struct.unpack_from('<I', img, pc_ldr)[0]
        if (w0 & 0x9f000000) != 0x90000000 or (w1 & 0xffc00000) != 0xf9400000:
            return None
        rd = w0 & 31
        if ((w1 >> 5) & 31) != rd:
            return None
        return (pc_adrp & ~0xfff) + (signed21(w0) << 12) + ((w1 >> 10) & 0xfff) * 8

    # 1. `interval storage`: unique `str w19, [x8, #0x34]; str s0, [x8, #0x38]` inside a small leaf-setter.
    pat_store = bytes.fromhex('133500b9003900bd')
    st_hits, pos = [], 0
    while True:
        idx = img.find(pat_store, pos, text_end)
        if idx < 0:
            break
        st_hits.append(idx)
        pos = idx + 4
    if len(st_hits) != 1:
        raise MatchError(f'expected 1 Fenrir interval storage site, found {len(st_hits)}')
    write_interval = fn_of(st_hits[0])
    if write_interval is None or st_hits[0] - write_interval != 0x24:
        raise MatchError('Fenrir interval storage structure mismatch')
    if (struct.unpack_from('<I', img, write_interval + 0x18)[0] & 0x9f00001f) != 0x90000008:
        raise MatchError('Fenrir interval storage missing adrp x8 at +0x18')

    # 2. `interval setter`: unique caller of `interval storage` starting with `str x19...; bl write_interval; ucvtf s0, w19`.
    setter_cands = [
        s for s, e in module.functions.items()
        if 0x40 <= e - s <= 0x100 and (struct.unpack_from('<I', img, s + 0x10)[0] & 0xfc000000) == 0x94000000
        and bl_target(s + 0x10) == write_interval and struct.unpack_from('<I', img, s + 0x14)[0] == 0x1e230260
    ]
    if len(setter_cands) != 1:
        raise MatchError(f'expected 1 Fenrir interval setter, found {len(setter_cands)}')
    set_interval = setter_cands[0]
    got_mult = adrp_ldr64_got(set_interval + 0x18, set_interval + 0x1c)
    got_base = adrp_ldr64_got(set_interval + 0x20, set_interval + 0x24)
    got_scaled = adrp_ldr64_got(set_interval + 0x2c, set_interval + 0x30)
    if None in (got_mult, got_base, got_scaled):
        raise MatchError('Fenrir interval setter GOT layout mismatch')

    # 3. `step setter`: unique function writing both `got_base` (`str s0, [x8]`) and `s0 * *got_mult` (`str s0, [x8]`) to `got_scaled`.
    step_cands = [
        s for s, e in module.functions.items()
        if s != set_interval and 0x20 <= e - s <= 0x40
        and adrp_ldr64_got(s, s + 8) == got_base
        and adrp_ldr64_got(s + 4, s + 12) == got_mult
        and adrp_ldr64_got(s + 0x18, s + 0x1c) == got_scaled
        and struct.unpack_from('<2I', img, s + 0x20) == (0x1e200820, 0xbd000100)  # fmul s0, s1, s0; str s0, [x8]
    ]
    if len(step_cands) != 1:
        raise MatchError(f'expected 1 Fenrir step setter, found {len(step_cands)}')
    set_step = step_cands[0]

    # 4. Main frame loop: unique `cmp w20, #0; csinc w2, w20, wzr, ne` calling NVN present and returning 0.
    pat_frame = bytes.fromhex('9f02007182169f1a')
    frm_hits, pos = [], 0
    while True:
        idx = img.find(pat_frame, pos, text_end)
        if idx < 0:
            break
        frm_hits.append(idx)
        pos = idx + 4
    if len(frm_hits) != 1:
        raise MatchError(f'expected 1 Fenrir frame loop, found {len(frm_hits)}')
    frame_fn = fn_of(frm_hits[0])
    if frame_fn is None:
        raise MatchError('Fenrir frame loop outside unwind function')
    end = module.functions[frame_fn]
    if struct.unpack_from('<I', img, end - 4)[0] != 0xd65f03c0:  # ret
        raise MatchError('Fenrir frame loop epilogue ret missing')
    return frame_fn, {'end_off': end - 4 - frame_fn}, {
        'interval setter': set_interval,
        'step setter': set_step,
        'interval storage': write_interval,
    }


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
    end = ctx.base + ctx.found['end_off']   # the frame returns 0 after presenting and finishing its draw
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
    'anchor': 'Fenrir interval storage, timing setters, and main present loop',
    'locate': _locate_fenrir_frame_step,
    'stub': frame_step,
    'others': ['interval setter', 'step setter', 'interval storage'],
    'reviewed': [{'end_off': 0x158}],
}]}

BINDING = [{
    'what': 'Fenrir frame step through the game timing setters',
    'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
    'checked': 'Western 1.0.0 (main 3758602a…): structural match and full rewrite parity verified offline',
    'why': "the game's frame routine and timing setters must agree on the simulation step. Structural matching finds those routines and their code gives the data addresses",
}]
