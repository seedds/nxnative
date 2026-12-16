# The Legend of Zelda: Ocarina of Time (0400486024DEC000): the rewriter's patches of this game's own code. dm/tools/patch_nso.py loads every profile's patches.py;
# MATCH_FRAME_STEP as described there ("Registered patches"). Patches of Nintendo SDK module builds are in dm/tools/sdk_patches.py
import bisect
import struct
from nso_asm import ADRP, B, LDRX, STRX
from nso_match import Function, MatchError, _relative, _signed

# The game's frame ratio. Once a frame the function at main+0x6e6be0 (v131072) divides its base rate (60.0, or 30.0 while bit 0 of [x21+0x24f] is set) by the int frame rate at
# [x21+0x2c8] (fdiv s8,s1,s0 at +0xe4) and hands the result to the time object (main+0x3b4e300: ratio at +0x10, 1 / ratio at +0x14, round(60 / ratio) at +0x1c), which the game
# steps by; the frame's own time never enters it, so a frame that takes two vsyncs at rate 60 plays at half speed. The stub gives the ratio the host's step instead: step × base / unit,
# the unit the ticks a second the host counts the step in (state +0x38: 120, written by the loader for this stub, so 2 / 3 / 4 ticks are 60 / 40 / 30 fps; 0, a page nothing wrote
# there, divides by 60: the division's value when the host keeps frames 60 / rate vsyncs), and counts the units stepped (+0x30). The ratio is a float, so 3 ticks (25 ms, 40 fps on a
# 120 Hz screen) are a ratio of 1.5 at base 60 and 0.75 at base 30. Until the host has decided a step, and at fps_target 0, the division runs.
# s0 and x16 / x17 are free there (s0 is written again on every path before it is read; the function uses neither x16 nor x17); s1 keeps the base rate.
# Lichii (a GPL emulator; only the fact was taken) found the division (its notes: main+0x6E6CC4, 60 / [x21+0x2C8])
frame_ratio = (   # after the ADRP of the state page into x16; the ADRP into x17 after the first 7 words (the add has read x17 then), a B back to the site + 4 after words 14 and 15
    0xb9400211,   # ldr w17,[x16]          target fps (0 = off)
    0x340001f1,   # cbz w17,orig (+15)
    0xb9402211,   # ldr w17,[x16,#0x20]    step
    0x340001b1,   # cbz w17,orig (+13)     not decided yet
    0x1e230220,   # ucvtf s0,w17
    0xf9401a10,   # ldr x16,[x16,#0x30]
    0x8b110210,   # add x16,x16,x17
    0xf9001a30,   # str x16,[x17,#0x30]    units stepped
    0x1e210808,   # fmul s8,s0,s1          step × base rate
    0xb9403a30,   # ldr w16,[x17,#0x38]    the step's ticks a second (0 = 60)
    0x35000050,   # cbnz w16,+2
    0x52800790,   # mov w16,#60
    0x1e230200,   # ucvtf s0,w16
    0x1e201908,   # fdiv s8,s8,s0          / the unit
    0x1e201828)   # orig: fdiv s8,s1,s0
def frame_step_at(ctx, at, rs=None):   # rs: optional render-scale override (frame_step reads ctx.found when anchored)
    here, emit, fs_site, fs_put, FS_STATE_OFF, base = ctx.here, ctx.emit, ctx.site, ctx.put, ctx.state, ctx.base
    site = base + at
    fs_site(site, '2818201e')   # fdiv s8,s1,s0
    start = here(); emit(ADRP(16, here(), FS_STATE_OFF))
    for w in frame_ratio[:7]: emit(w)
    emit(ADRP(17, here(), FS_STATE_OFF))
    for w in frame_ratio[7:14]: emit(w)
    emit(B(here(), site + 4))
    emit(frame_ratio[14]); emit(B(here(), site + 4))   # orig: fdiv s8,s1,s0; back
    fs_put(site, [B(site, start)], 'frame ratio: the host\'s step × base rate / its unit (state +0x38: 120 = ticks of 1/120 s, else 60) instead of base rate / the game\'s frame rate (state page target fps; 0 = the game\'s ratio)')
    ctx.capabilities.add('FRAME_STEP_120')   # takes its step in ticks of 1/120 s: the loader writes 120 at +0x38, and 40 fps (3 ticks) is offered
    dynamic_resolution(ctx)
    (rs or render_scale)(ctx)
    sites = (getattr(ctx, 'found', None) or {}).get('canvas')
    if sites:
        canvas_layout(ctx, ctx.base + sites[0])
        for offset in sites[1:]:
            canvas_capacity(ctx, ctx.base + offset)
        ctx.capabilities.add('NATIVE_CANVAS')


def frame_step(ctx):
    found = getattr(ctx, 'found', None) or {}
    frame_step_at(ctx, found.get('frame_off', 0xe4))

# The game's dynamic resolution (game__gfx__DynamicResolutionParam: LoadThreshold, ReduceCounterMax, IncreaseCounterMax and a list of levels, each a ResolutionReduceScale and a
# Priority; on v131072 levels 0..9 at 0.75..0.333 of 2048x1152, 1536x864 to 683x384). Its update (main+0x805aa0) reads the frame's GPU load (about 0.2 ms a unit) into +0x8, subtracts
# its small model of the fixed costs and divides the rest by the square of the current scale: it takes the rest of the frame's cost to grow with the pixel count, as on the Switch 2
# its constants were tuned for. The level function (main+0x8065e0) adds that back times each level's scale squared and returns the best level under the threshold (+0x10, 83 = about
# 16.4 ms). On Apple GPUs this game's cost hardly depends on the resolution (mesh, compute and the upscaler's fixed 2048x1152 dominate): 683x384 cost 14.3 ms and 1536x864 14.7 ms on
# an M4 Pro, yet at 683x384 the extrapolation put 1536x864 at about 300 units against the 83 it allows, so the controller sat at its floor for good (game note, Dynamic resolution).
# The stub replaces the level function. With DM_DYNAMIC_RESOLUTION 0 (the default; state +0x40 0) it returns 0: full resolution. With 1 it climbs on what was measured at each
# level, with no model of how the cost grows. The threshold is the game's at 60 fps; under a host frame rate target below 60 (state +0, DM_FPS_TARGET 30) it is scaled by
# 60 / target, the GPU time a frame of that rate has (83 → 166, about 32.8 ms at 30 fps), so the resolution only drops when the frame would miss the target the player chose.
# One level down when the load (+0x8) has been over the threshold for 8 calls in a row, and that level is marked as not fitting; one level
# up when the load fits and the level above was never measured, fitted when it was last measured, or was measured more than 600 calls (about 10 s at 60 fps, 20 s at 30) ago; else the current level
# (+0x174). Nothing is decided or recorded until a level has held 8 calls: the load is read a few frames late, so before that it may be the previous level's. The 8 calls over in a
# row keep a single slow frame, or the first frames at a new size (its render targets), from marking a level that fits (on the full library at level 1: one burst to 90 against loads
# of 77-80 at levels 2 and 1). The game's counters still pace the steps (down after ReduceCounterMax frames, up after IncreaseCounterMax); its level count (+0x1a0) is the floor.
# The memory is in the state page: +0x200 calls, +0x204 the last call's level, +0x208 calls at it, +0x20c calls over in a row, +0x210 the load measured at each level (16 floats),
# +0x250 the call it was measured at (0 = never). Run against a model of the update (a level moves after the stub asked 5 times up or 2 times down; the load two frames late): a load
# of 70 at every level climbs from the floor to full size in 9 steps, as does Ocarina's measured 72-80 with a spike every 37 frames and a burst after each change; a load that grows
# with the pixel count settles at the highest level that fits and tries the one above once per 600 calls; a scene that gets lighter climbs again, a heavier one steps down.
# The function is a leaf: x2..x11, x16, x17 and s0..s2 are free, w0 its only result (the original also stores its predicted cost at +0x18, which only it and the update's own
# decision read). The update's fingerprint is required too: +0x8 and +0x174 are its fields
drs_controller = (   # drs_stub.s, assembled with clang; x0 the controller, x16 the state page (the ADRP before it)
    0xb9404211, 0x35000071, 0x2a1f03e0, 0xd65f03c0,                                                   # off (state +0x40 0): level 0
    0xbd401001, 0xbd400202, 0x1e202048, 0x540000ed, 0x52a84e0a, 0x1e270140, 0x1e202040, 0x5400006a,   # threshold, × 60 / the target fps (state +0, a float) under 60
    0x1e200821, 0x1e221821,
    0xbd400800, 0xb9417402, 0xb941a003, 0x7100005f, 0x1a9fa042, 0x528001e9, 0x6b09005f, 0x1a89d042,   # load, level (0..15), count
    0xb9420204, 0x11000484, 0xb9020204, 0xb9420605, 0xb9420a06, 0x6b0200bf, 0x1a8617e6, 0xb9020602,   # calls + 1; calls at this level
    0xb9020a06,
    0x35000046, 0xb9020e1f, 0x91084207, 0x91094208, 0x710020df, 0x540003cb,                           # a new level: none over; under 8 calls: stay
    0x1e212000, 0x540001ad, 0xb9420e0b, 0x1100056b, 0xb9020e0b, 0x7100217f, 0x540002eb,               # over: under 8 in a row, stay
    0xbc2258e0, 0xb8225904, 0x51000469, 0x1100044a, 0x6b09015f, 0x1a89d140, 0xd65f03c0,               # 8 in a row: record it, down one (to the floor)
    0xb9020e1f, 0xbc2258e0, 0xb8225904, 0x34000182, 0x51000449, 0xb869590a, 0x340000ea, 0x4b0a008a,   # fits: record it; at 0 stay; the level above's record
    0x7109615f, 0x54000088, 0xbc6958e2, 0x1e212040, 0x5400006a, 0x2a0903e0, 0xd65f03c0,               # never, stale or fitting: up one
    0x2a0203e0, 0xd65f03c0)                                                                           # or stay


# Under a host render scale below 1.0 (state +0x10, float bits in 1..0x3f7fffff), return level 0 (the game's full size, which render_scale then multiplies) so
# DM_DYNAMIC_RESOLUTION=1 does not fight DM_RENDER_SCALE. Self-contained (no jump into drs_controller), emitted only when render_scale also matches
drs_render_scale_guard = (   # x16 the state page; w17, w2 free (same leaf contract as drs_controller)
    0xb9401211,   # ldr w17, [x16, #0x10]   the host render scale's bits (1.0 = the game's own size)
    0x340000d1,   # cbz w17, +6             unset (0): fall through to drs_controller
    0x52a7f002,   # mov w2, #0x3f800000     1.0
    0x6b02023f,   # cmp w17, w2
    0x54000062,   # b.hs +3                 1.0 or more, negative, or NaN: fall through to drs_controller
    0x2a1f03e0,   # mov w0, wzr             level 0
    0xd65f03c0)   # ret


def dynamic_resolution(ctx):
    here, emit, fs_site, fs_put, FS_STATE_OFF = ctx.here, ctx.emit, ctx.site, ctx.put, ctx.state
    site = ctx.others.get('dynamic resolution')
    if site is None or ctx.others.get('dynamic resolution update') is None: return   # not both found in this build (a red line from the locator): the game's own dynamic resolution
    fs_site(site, '017c40bd')   # ldr s1,[x0,#0x7c]
    has_render_scale = ctx.others.get('render scale') is not None
    start = here(); emit(ADRP(16, here(), FS_STATE_OFF))
    if has_render_scale:
        for w in drs_render_scale_guard: emit(w)
    for w in drs_controller: emit(w)
    why = ('dynamic resolution level: 0 (full resolution) also under a render scale below 1.0, or with state +0x40 (DM_DYNAMIC_RESOLUTION) a climb on the load measured at each level'
           if has_render_scale else
           'dynamic resolution level: 0 (full resolution), or with state +0x40 (DM_DYNAMIC_RESOLUTION) a climb on the load measured at each level')
    fs_put(site, [B(site, start)], why)
    ctx.capabilities.add('DYNAMIC_RESOLUTION')


# Render scale (DM_RENDER_SCALE, state +0x10, dm/host/loader.c): the 3D views at that fraction of the game's own size, the dynamic resolution held at its top level (as Tears of the
# Kingdom's and Breath of the Wild's). The views' sizes come from the scale the engine stores at +0xd48 of its view-size update (str s0,[x20,#0xe5c]; v131072 main+0x31d3200, found by
# its fingerprint; the only float store to #0xe5c in main): the level's ResolutionReduceScale (0.75 at the top level) normalized by [x20+0xe58]/[x20+0xe50]. That store and the size
# loop after it (+0xdd8, which clears the "scale changed" bit 3 of [x20+0xe2c]) run only in a frame where the dynamic-resolution update (main+0x805aa0, which always returns the
# level's float scale in w0) answers status 0, a new scale: at a steady frame rate it answers status 2, so a stub at the store alone changes nothing until the game comes under load.
# Two stubs: at the update's answer (+0xce4, ubfx of its status byte) a host scale in (0.0, 1.0) whose last stored value (state +0x290, private area after drs_controller) does not
# match [x20+0xe5c] makes any non-1 status 0 so that frame recomputes the sizes (and re-applies if [x20+0xe5c] is ever reset); at the store (+0xd48) the freshly computed s0 is
# multiplied by the host's scale and recorded at state +0x290. The level stub above returns level 0 under such a scale, so the size is fixed; 1.0 (the loader's default) runs the
# game's own code. Registers and flags are preserved except x8 (the status read next) and s0 (stored, dead after +0xd48: reloaded at +0xd84).
# 1.1.3 (main+0x31a72a0, 0xfc4 bytes) has the same function with its argument kept on the stack instead of in w22, and x22 where x23 was: eight bytes less before
# these sites, the same words at +0xcdc and +0xd40 there (render_scale_113)
def _bcond(frm, to, cond): return 0x54000000 | (((to - frm) >> 2) & 0x7ffff) << 5 | cond
def _cbz_w(frm, to, rt): return 0x34000000 | (((to - frm) >> 2) & 0x7ffff) << 5 | rt


def render_scale_status_body(state_adrp, reg=20, field=0xe5c):   # 19 words; state_adrp is word 4 (ADRP x16, state) or MOV x16, x1 in unit tests
    at = lambda k: 4 * k
    return (
        0xd3609c08,                       # ubfx x8,x0,#32,#8      the original
        0xa9be47f0,                       # stp x16,x17,[sp,#-32]!
        0xd53b4210,                       # mrs x16,nzcv
        0xf9000bf0,                       # str x16,[sp,#16]
        state_adrp,                       # x16 = state page
        0xb9401211,                       # ldr w17,[x16,#0x10]    the host scale's bits
        _cbz_w(at(6), at(16), 17),        # cbz w17,done           unset
        0x53177e31,                       # lsr w17,w17,#23        sign + exponent (< 0x7f iff positive finite < 1.0)
        0x7101fe3f,                       # cmp w17,#0x7f
        _bcond(at(9), at(16), 0x2),       # b.hs done              1.0 or more, negative or NaN: the game's own
        0xb9429210,                       # ldr w16,[x16,#0x290]   last scaled value stored to [x<reg>,#<field>]
        0xb9400011 | ((field // 4) << 10) | (reg << 5),   # ldr w17,[x<reg>,#<field>]  current view scale
        0x6b11021f,                       # cmp w16,w17
        _bcond(at(13), at(16), 0x0),      # b.eq done              already applied and intact
        0x7100051f,                       # cmp w8,#1
        0x1a9f0108,                       # csel w8,w8,wzr,eq      keep status 1; any other status -> 0 (recompute sizes)
        0xf9400bf0,                       # done: ldr x16,[sp,#16]
        0xd51b4210,                       # msr nzcv,x16
        0xa8c247f0)                       # ldp x16,x17,[sp],#32


def render_scale_store_body(state_adrp, reg=20, field=0xe5c):   # 16 words; state_adrp is word 2 (ADRP x16, state) or MOV x16, x1 in unit tests
    at = lambda k: 4 * k
    return (
        0xadbf7ffe,                       # stp q30,q31,[sp,#-32]!
        0xa9bf47f0,                       # stp x16,x17,[sp,#-16]!
        state_adrp,                       # x16 = state page
        0xd53b4211,                       # mrs x17,nzcv
        0xbd40121e,                       # ldr s30,[x16,#0x10]    the host scale
        0x1e2023c8,                       # fcmp s30,#0.0
        _bcond(at(6), at(12), 0xd),       # b.le original          unset, negative or NaN
        0x1e2e101f,                       # fmov s31,#1.0
        0x1e3f23c0,                       # fcmp s30,s31
        _bcond(at(9), at(12), 0xa),       # b.ge original          1.0 or more
        0x1e3e0800,                       # fmul s0,s0,s30         the game's scale x the host's
        0xbd029200,                       # str s0,[x16,#0x290]    applied value (checked by the status stub)
        0xbd000000 | ((field // 4) << 10) | (reg << 5),   # original: str s0,[x<reg>,#<field>]
        0xd51b4211,                       # msr nzcv,x17
        0xa8c147f0,                       # ldp x16,x17,[sp],#16
        0xacc17ffe)                       # ldp q30,q31,[sp],#32


# Display update on 1.1.1. The host publishes a packed width and height at
# +0x2c8. Latch it once per display update (+0x2d0). The game's own dirty bit
# 17 takes the layout path, which calls the size setter and notifies consumers.
# x16/x17 are scratch in both blocks. No flags or operation mode change.
def canvas_layout(ctx, fn):
    site = fn + 0x6c
    ctx.site(site, '090800b9')  # str w9,[x0,#8]
    start = ctx.here()
    ctx.emit(ADRP(16, start, ctx.state))
    for w in (LDRX(17, 16, 0x2c8 // 8), LDRX(16, 16, 0x2d0 // 8),
              0xca110210,       # eor x16,x16,x17
              0xb4000090):      # cbz x16, unchanged
        ctx.emit(w)
    ctx.emit(ADRP(16, ctx.here(), ctx.state))
    ctx.emit(STRX(17, 16, 0x2d0 // 8))
    ctx.emit(0x320f0129)        # orr w9,w9,#0x20000
    ctx.emit(0xb9000809)        # unchanged: original store
    ctx.emit(B(ctx.here(), site + 4))
    ctx.put(site, [B(site, start)], 'display update: relayout on a new canvas request')

    site = fn + 0x31c
    ctx.site(site, 'e8270229')  # stp w8,w9,[sp,#16]
    start = ctx.here()
    ctx.emit(ADRP(16, start, ctx.state))
    ctx.emit(LDRX(17, 16, 0x2d0 // 8))
    ctx.emit(0xb4000071)        # cbz x17, original
    ctx.emit(0x2a1103e8)        # mov w8,w17
    ctx.emit(0xd360fe29)        # lsr x9,x17,#32
    ctx.emit(0x290227e8)        # original
    ctx.emit(B(ctx.here(), site + 4))
    ctx.put(site, [B(site, start)], 'display update: active canvas within the window textures')


def canvas_capacity(ctx, site):
    # Both boot sites finish a packed 2560x1440 size with MOVK. The preceding
    # MOV supplies the low word. Keep the original pair when the page is zero.
    ctx.site(site, '08b4c0f2')
    start = ctx.here()
    ctx.emit(0xf2c0b408)  # movk x8,#1440,lsl #32
    ctx.emit(ADRP(17, ctx.here(), ctx.state))
    ctx.emit(LDRX(17, 17, 0x2c0 // 8))
    ctx.emit(0xb4000051)  # cbz x17, return
    ctx.emit(0xaa1103e8)  # mov x8,x17
    ctx.emit(B(ctx.here(), site + 4))
    ctx.put(site, [B(site, start)], 'reserve native fullscreen window texture capacity at boot')


def render_scale(ctx):
    here, emit = ctx.here, ctx.emit
    fn = ctx.others.get('render scale')
    if fn is None: return   # not found in this build: the game's own sizes
    found = getattr(ctx, 'found', None) or {}
    status_off, store_off, reg, field = found.get('render_scale', (0xce4, 0xd48, 20, 0xe5c))
    status, store = fn + status_off, fn + store_off
    store_word = 0xbd000000 | ((field // 4) << 10) | (reg << 5)
    ctx.site(status, '089c60d3')   # ubfx x8,x0,#32,#8: the update's status byte
    s = here()
    words = render_scale_status_body(ADRP(16, s + 4 * 4, ctx.state), reg, field)
    for w in words[:5]: emit(w)
    if found.get('canvas'):
        # Recompute even at Render Scale 100% if the display has changed
        # since the last scale store. Preserve the game's special status 1.
        emit(LDRX(17, 16, 0x2d0 // 8))
        emit(LDRX(16, 16, 0x2d8 // 8))
        emit(0xca110210)        # eor x16,x16,x17
        emit(0xb5000190)        # cbnz x16, compare status (12 instructions forward)
        emit(ADRP(16, here(), ctx.state))
        # A newly loaded scene may have reset the field even at 100%.
        # A nonzero active canvas still needs the applied-scale check.
        emit(0xb50000d1)        # cbnz x17, compare stored scale (6 instructions forward)
    for w in words[5:]: emit(w)
    emit(B(here(), status + 4))
    ctx.put(status, [B(status, s)], 'dynamic-resolution status: a host render scale not yet stored asks for new 3D sizes (state +0x10)')
    ctx.site(store, struct.pack('<I', store_word).hex())   # str s0,[x<reg>,#<field>]
    s = here()
    words = render_scale_store_body(ADRP(16, s + 4 * 2, ctx.state), reg, field)
    for w in words[:3]: emit(w)
    if found.get('canvas'):
        # Rebase the game's scale on the current canvas before the existing
        # player scale multiplier. The stock docked scene is 1920 pixels wide.
        emit(LDRX(17, 16, 0x2d0 // 8))
        emit(STRX(17, 16, 0x2d8 // 8))
        emit(0x340000d1)        # cbz w17, original
        emit(0x1e23023e)        # ucvtf s30,w17
        emit(0x5280f011)        # mov w17,#1920
        emit(0x1e230220)        # ucvtf s0,w17
        emit(0x1e3e1800)        # fdiv s0,s0,s30
        emit(0xbd029200)        # str s0,[x16,#0x290], overwritten again below at reduced player scale
    for w in words[3:]: emit(w)
    emit(B(here(), store + 4))
    ctx.put(store, [B(store, s)], 'final 3D view scale x the host render scale below 1.0 (1.0 = the game\'s own)')
    ctx.render_scale = 1


# ---------- Structural locators (survive updates that move code, spill registers or change callees) ----------
_s0_regs = {'s0', 'd0', 'q0', 'v0', 'b0', 'h0'}


def _find_word(img, te, word):
    pat = struct.pack('<I', word)
    out, pos = [], 0
    while True:
        i = img.find(pat, pos, te)
        if i < 0: return out
        if i % 4 == 0: out.append(i)
        pos = i + 4


def _enclosing_fn(starts, functions, addr):
    i = bisect.bisect_right(starts, addr) - 1
    if i < 0: return None
    s = starts[i]
    return s if addr < functions[s] else None


def _reg_dead_after(fn, start_off, regs, *, kill_on_bl=True):
    """True when no intra-function path from start_off reads any register in regs before overwriting it, calling bl (if caller-saved), or returning."""
    ops = fn._decoded()
    n = len(ops)
    seen, stack = set(), [start_off // 4]
    while stack:
        i = stack.pop()
        if i in seen or not 0 <= i < n: continue
        seen.add(i)
        op = ops[i]
        try: rd, wr = op.regs_access()
        except Exception as e: raise MatchError(f'cannot read registers at {op.address:#x}: {e}') from e
        if {op.reg_name(r) for r in rd} & regs: return False
        if {op.reg_name(r) for r in wr} & regs: continue
        mn = op.mnemonic
        if mn in ('ret', 'retaa', 'retab') or (kill_on_bl and mn == 'bl'): continue
        if mn in ('br', 'blr'): return False
        br = _relative(fn.words[i])
        if br:
            tgt = (op.address + br[1] - fn.start) // 4
            if mn == 'b':
                if not 0 <= tgt < n: return False
                stack.append(tgt)
            else:
                if 0 <= tgt < n: stack.append(tgt)
                stack.append(i + 1)
        else:
            stack.append(i + 1)
    return True


def _s0_dead_after(fn, start_off):
    """True when no intra-function path from start_off reads s0/d0/q0/v0 before overwriting it, calling bl, or returning."""
    return _reg_dead_after(fn, start_off, _s0_regs)


def _callers_of(module, target):
    """{fn_start: [bl_offset_in_fn, ...]} for every verified unwind function that directly calls target."""
    words = module.text
    out = {}
    for start, end in module.functions.items():
        for i in range(start // 4, end // 4):
            w = words[i]
            if w & 0xfc000000 != 0x94000000: continue
            if 4 * i + _signed(w & 0x3ffffff, 26) * 4 == target:
                out.setdefault(start, []).append(4 * i - start)
    return out


def _locate_frame_ratio(module, starts):
    """Locate the game's frame-ratio division (fcsel s1,s1,s2,eq; fdiv s8,s1,s0) and check constants and free registers."""
    hits = []
    for addr in _find_word(module.image, module.text_end, 0x1e201828):   # fdiv s8, s1, s0
        start = _enclosing_fn(starts, module.functions, addr)
        if start is None: continue
        fn = Function(module, start, [])
        idx = (addr - start) // 4
        if idx < 8: continue
        words = fn.words
        if 0x1e220c21 not in words[max(0, idx - 4):idx]: continue   # fcsel s1, s1, s2, eq
        win = words[max(0, idx - 24):idx]
        if 0x1e27d002 not in win or 0x5e21d800 not in win: continue   # fmov s2, #30.0; scvtf s0, s0
        # 60.0f loaded into s1 via mov wR, #0x42700000; fmov s1, wR
        has_60 = any(
            (w & 0xffffffe0) == 0x52a84e00
            and any(u == (0x1e270001 | ((w & 31) << 5)) for u in win[k + 1:k + 5])
            for k, w in enumerate(win)
        )
        if not has_60: continue
        # ldr s0, [xB, #0x2c8] and ldrb wF, [xB, #0x24f]; tst wF, #1 on the same base register xB
        bases = {(w >> 5) & 31 for w in win if (w & 0xfffffc1f) == 0xbd42c800}
        has_flag = any(
            (w & 0xfffffc00) == 0x39493c00 and ((w >> 5) & 31) in bases
            and any(u == (0x7200001f | ((w & 31) << 5)) for u in win[k + 1:])
            for k, w in enumerate(win)
        )
        if not has_flag: continue
        if fn.uses({'x16', 'x17'}):
            raise MatchError(f'frame ratio at {start:#x} uses x16/x17')
        if not _s0_dead_after(fn, (idx + 1) * 4):
            raise MatchError(f'frame ratio at {start:#x}+{idx * 4:#x} reads s0 after fdiv')
        hits.append((start, idx * 4))
    if len(hits) != 1:
        raise MatchError(f'{len(hits)} frame-ratio functions match (need exactly one)')
    return hits[0]


def _locate_drs(module):
    """Locate the dynamic-resolution leaf level function and its unique twice-calling update function."""
    hits = []
    for start, end in module.functions.items():
        if end - start < 0x100 or end - start > 0x600: continue
        if struct.unpack_from('<I', module.image, start)[0] != 0xbd407c01: continue   # ldr s1, [x0, #0x7c]
        fn = Function(module, start, [])
        ws = fn.words
        if any((w & 0xfc000000) == 0x94000000 for w in ws) or 0xd65f03c0 not in ws: continue   # must be a leaf returning via ret
        if not (any((w & 0xffffffe0) == 0xbd401000 for w in ws)      # ldr s?, [x0, #0x10] (threshold)
                and any((w & 0xffffffe0) == 0xb941a000 for w in ws)  # ldr w?, [x0, #0x1a0] (level count)
                and any((w & 0xffffffe0) == 0xbd40a800 for w in ws)):
            continue
        callers = _callers_of(module, start)
        if len(callers) != 1: continue
        (du_start, call_offs), = callers.items()
        if len(call_offs) != 2: continue
        du = Function(module, du_start, [])
        du_ws = du.words
        # Controller this saved from x0 into a callee-saved register xR (mov xR, x0)
        this_regs = [w & 31 for w in du_ws[:24] if (w & 0xffffffe0) == 0xaa0003e0 and 19 <= (w & 31) <= 28]
        ok = any(
            any((w & 0xffffffe0) == (0xbd000800 | (r << 5)) for w in du_ws)       # str s?, [xR, #0x8] (load)
            and any((w & 0xffffffe0) == (0xbd001000 | (r << 5)) for w in du_ws)   # str s?, [xR, #0x10] (threshold)
            and any((w & 0xffffffe0) == (0xb9417400 | (r << 5)) for w in du_ws)   # ldr w?, [xR, #0x174] (level)
            and any((w & 0xffffffe0) == (0xb9017400 | (r << 5)) for w in du_ws)   # str w?, [xR, #0x174]
            for r in this_regs
        )
        if ok: hits.append((start, du_start))
    if len(hits) != 1:
        raise MatchError(f'{len(hits)} dynamic-resolution pairs match (need exactly one)')
    return hits[0]


def _locate_render_scale(module, du_start):
    """Locate the view-size update calling drs_update, its status ubfx and its final scale store [xR, #field]."""
    callers = _callers_of(module, du_start)
    if len(callers) != 1:
        raise MatchError(f'{len(callers)} callers of dynamic-resolution update {du_start:#x} (need exactly one)')
    (rs_start, call_offs), = callers.items()
    if len(call_offs) != 1:
        raise MatchError(f'render-scale function {rs_start:#x} calls dynamic-resolution update {len(call_offs)} times (need 1)')
    fn = Function(module, rs_start, [])
    ws = fn.words
    status_idx = call_offs[0] // 4 + 1
    if status_idx >= len(ws) or ws[status_idx] != 0xd3609c08:   # ubfx x8, x0, #32, #8
        raise MatchError(f'render-scale function {rs_start:#x} lacks ubfx x8,x0,#32,#8 after update call')
    hi = min(len(ws), status_idx + 0x28)
    win = ws[status_idx + 1:hi]
    if 0x1e2c1000 not in win or 0x1e2d1001 not in win or 0x1e270000 not in win:   # 0.5f, 0.75f, fmov s0, w0
        raise MatchError(f'render-scale function {rs_start:#x} lacks expected scale constants after status')
    stores = []
    for i in range(status_idx + 5, hi):
        w0, w1, w2, w3, w4 = ws[i - 4], ws[i - 3], ws[i - 2], ws[i - 1], ws[i]
        if w1 != 0x1e200820 or w3 != 0x1e211800: continue               # fmul s0, s1, s0; fdiv s0, s0, s1
        if (w0 & 0xffc0001f) != 0xbd400001 or (w2 & 0xffc0001f) != 0xbd400001: continue   # ldr s1, [xR, #a/#b]
        reg = (w0 >> 5) & 31
        if not 19 <= reg <= 28 or ((w2 >> 5) & 31) != reg: continue
        if (w4 & 0xffc003ff) != (0xbd000000 | (reg << 5)): continue     # str s0, [xR, #field]
        field = ((w4 >> 10) & 0xfff) * 4
        if field < 0x4000: stores.append((i * 4, reg, field))
    if len(stores) != 1:
        raise MatchError(f'render-scale function {rs_start:#x} has {len(stores)} scale stores (need 1)')
    store_off, reg, field = stores[0]
    status_off, store_idx = status_idx * 4, store_off // 4
    for i, w in enumerate(ws):
        if status_idx <= i < store_idx:
            continue
        br = _relative(w)
        if br and status_off < i * 4 + br[1] <= store_off:
            raise MatchError(f'render-scale function {rs_start:#x} enters status..store window at +{i * 4 + br[1]:#x}')
    base_regs = {f'x{reg}', f'w{reg}'}
    for op in fn._decoded()[status_idx + 1:store_idx]:
        try:
            _, wr = op.regs_access()
        except Exception as e:
            raise MatchError(f'cannot read registers at {op.address:#x}: {e}') from e
        if {op.reg_name(r) for r in wr} & base_regs:
            raise MatchError(f'render-scale function {rs_start:#x}+{op.address - rs_start:#x} overwrites x{reg}')
    if not _s0_dead_after(fn, store_off + 4):
        raise MatchError(f'render-scale function {rs_start:#x}+{store_off:#x} reads s0 after scale store')
    return rs_start, (status_off, store_off, reg, field)


def _locate_canvas(module, anchor):
    # Verify all three functions as a unit. The two MOV/MOVK pairs reserve
    # the swapchain and scene capacity. x17 is scratch at both sites.
    try:
        display = module.locate(0x554, ['c0cab0dbf6f0644635315a356f8fd23a4701515c4ab4775d52191835b1a12e3c'])
        boot = module.locate(0x570, ['f2c5558922a471ab585d374cc9293013d48da1562d43169367efdc8ea90a3fe8'])
        scene = module.locate(0x273c, ['2227b93a9fa9dd0fd9aeb64359649df6e2ade519a8e47fa560f840efcdb5d7e7'])
    except MatchError:
        return None
    for off in (boot + 0x200, scene + 0x164):
        if module.image[off:off + 8] != bytes.fromhex('084081d208b4c0f2'):
            return None
    return display - anchor, boot + 0x204 - anchor, scene + 0x168 - anchor


def locate_ocarina(module):
    starts = sorted(module.functions)
    fr_start, fr_off = _locate_frame_ratio(module, starts)
    dl_start, du_start = _locate_drs(module)
    rs_start, rs_info = _locate_render_scale(module, du_start)
    found = {'frame_off': fr_off, 'render_scale': rs_info}
    canvas = _locate_canvas(module, fr_start)
    if canvas:
        found['canvas'] = canvas
    others = {'dynamic resolution': dl_start, 'dynamic resolution update': du_start, 'render scale': rs_start}
    return fr_start, found, others


MATCH_FRAME_STEP = {'main': [
    {'name': 'frame ratio from the host\'s step',
     'anchor': 'frame-ratio division and DRS / render-scale call chain',
     'locate': locate_ocarina,
     'others': ('dynamic resolution', 'dynamic resolution update', 'render scale'),
     'stub': frame_step,
     'reviewed': [
         {'frame_off': 0xe4,  'render_scale': (0xce4, 0xd48, 20, 0xe5c),
          'canvas': (0x6502e0 - 0x6e6be0, 0x1202ee4 - 0x6e6be0, 0x31f39f8 - 0x6e6be0)},   # 1.1.1 (v131072)
         {'frame_off': 0x108, 'render_scale': (0xcdc, 0xd40, 20, 0xe5c)},   # 1.1.3 (v0)
         {'frame_off': 0x108, 'render_scale': (0xcd4, 0xd38, 20, 0xe54)},   # 1.0.0 base
     ]},
]}

# The movie player's pictures per frame. Once a frame the player's update (main+0x3b5ca60 on v131072) adds the frame's time (the time object's +0x18, the frame ratio / 60 s, times
# 60) to a count at +0x8, takes its whole pictures (the movie's rate at the player's +0x324; the title's and the opening's are 60 fps) and advances that many (main+0x3b61ea0 pops them from its
# queue and shows the last), but never more than the player's +0x20 (csel at main+0x3b5cb2c), and the count keeps what was left. The constructor (main+0x3b5cec0) sets +0x20 to
# 1, or to 2 when its last argument is 2 or more (cmp w27, #2; cinc w8, w28, ge at +0x1c4, w28 = 1), and the queue's size at +0x50 to twice that; the game's one caller passes 1
# (main+0x3b5c55c). So a frame of two vsyncs shows one picture where the movie had two, the picture falls behind for good (the count only grows), and the movie's sound, a stream of
# the sound engine on real time, runs ahead and ends before the picture: at a 30 fps frame step a movie played at exactly 0.500 of its speed (58.00 s of movie in 115.95 s) with
# the count at 1,350 pictures after 45 s. The console holds one vsync a frame in its movies, so the limit never shows there; here the frame step hands the game steps of 2 and 3.
# The cut gives the constructor's own value for 2 (+0x20 = 2, +0x50 = 4), so a frame of two vsyncs shows every second picture and a movie that fell behind catches up at two
# pictures a frame: at the 30 fps frame step 1.000 (95.00 s in 94.97 s).
movie_pictures = 'movie pictures a frame: up to 2, the constructor\'s value for an argument of 2 or more, whatever its caller passes (1)'
# The update's cap, 3. The constructor's limit also sizes the decoder's pipeline: the picture pool is twice it (video-frame-count, registered from a four-slot array at the player's
# +0x168, which the teardown frees slot by slot) and the inputs in flight are as many as it (their buffers two slots at +0x188 and +0x190: main+0x3b5ff30 takes slot 0 for an id of
# 2 or more). So 3 cannot be the limit: with the game's pool of 6 the registration wrote over the two input buffers (the game stopped at the movie's start with a copy to a null
# pointer in sdk), and with the pool kept at 4 the third input reused slot 0 while in flight (a VideoToolbox decode error after 150 pictures of the title movie). The frame step's
# largest hold is 3 vsyncs, and with a cap of 2 each such frame left the picture one behind for as long as the step stayed at 2. The update reads the limit only for its cap
# (ldr w9, [x0, #0x20] at +0xc0, before the csel); the cut puts 3 there and leaves the limit, the pool and the inputs at the constructor's 2. The advance pops up to that many from
# its own queue and stops when the queue is empty, so a frame takes a third picture only when the decoder has one.
movie_cap = 'movie update cap: 3 pictures a frame, the frame step\'s largest hold, in place of the limit (2), which also sizes the decoder pipeline'
# The movie's frame, which its event follows. The event that plays a movie (its update main+0x3b3e9a0 on v131072) reads the movie's frame (its vtable's +0x78, main+0x3b3ec10: the
# movie object's int at +0x2f8) and moves its timeline up to it when the timeline is behind (main+0x122d520), then measures the movie's sound stream against it (main+0x3b3ea50).
# The opening's timeline carries its subtitles, the narrator's voice lines (EventFlowMsg/Dm_Kokiri_0000, played with them), its rumble and the title logo
# (EventOpenOpeningTitle). The movie's draw (main+0x3b5c710, and main+0x3b5c870 for its first draw) adds 1 to that frame each frame a picture is on screen (ldr, add #1,
# str at +0xb4 and +0x98), so the frame counts frames drawn, not pictures shown: the same while the player takes one picture a frame, half of them when it takes two. With the
# cut above, a frame of two vsyncs showed the picture in real time but the subtitles and voice at half speed, and the logo, due after the movie's end, never showed. The cut
# sets the frame to the pictures the player has taken (the player's +0xc: its update adds what it advances each frame; reset when a movie starts, as +0x2f8 is), so the
# timeline follows the picture whatever the frame takes. The player is the object at +0x10, already read by both draws (main+0x3b5ce80 on it) just before.
movie_frame = 'movie frame: the pictures the player has taken (its +0xc), not 1 more for each frame drawn'


_flag_writers = frozenset((
    'cmp', 'cmn', 'tst', 'fcmp', 'fcmpe', 'ccmp', 'ccmn', 'msr',
    'adds', 'subs', 'ands', 'bics', 'adcs', 'sbcs', 'bl', 'blr',
))


def _find_unique_cstr(img, te, text):
    needle = text + b'\0'
    hits, pos = [], te
    while True:
        i = img.find(needle, pos)
        if i < 0: break
        if i == te or img[i - 1] == 0: hits.append(i)
        pos = i + 1
    if len(hits) != 1:
        raise MatchError(f'expected 1 {text.decode("ascii")!r} string, found {len(hits)}')
    return hits[0]


def _str_ref_fns(module, starts, target_va):
    ws = module.text
    page, lo = target_va & ~0xfff, target_va & 0xfff
    fns = set()
    for i, w in enumerate(ws):
        pc = i * 4
        if (w & 0x9f000000) == 0x10000000:   # adr xD, target_va
            imm = _signed(((w >> 5) & 0x7ffff) << 2 | ((w >> 29) & 3), 21)
            if pc + imm == target_va and (fn := _enclosing_fn(starts, module.functions, pc)) is not None:
                fns.add(fn)
        elif (w & 0x9f000000) == 0x90000000:   # adrp xD, page; ... add x*, xD, #lo
            imm = _signed(((w >> 5) & 0x7ffff) << 2 | ((w >> 29) & 3), 21)
            if (pc & ~0xfff) + (imm << 12) == page:
                rd = w & 31
                for j in range(i + 1, min(i + 9, len(ws))):
                    u = ws[j]
                    if (u & 0xfffffc00) == (0x91000000 | (lo << 10)) and ((u >> 5) & 31) == rd:
                        if (fn := _enclosing_fn(starts, module.functions, pc)) is not None:
                            fns.add(fn)
                        break
                    if _relative(u) or u in (0xd65f03c0, 0xd65f0bff, 0xd65f0fff):
                        break
    return fns


def _locate_movie_pictures(module):
    """Locate the movie player constructor's 1-vs-2 picture-limit cinc structurally."""
    starts = sorted(module.functions)
    mm = _find_unique_cstr(module.image, module.text_end, b'MultimediaHeap')
    mt = _find_unique_cstr(module.image, module.text_end, b'MovieOperateThread')
    cands = sorted(_str_ref_fns(module, starts, mm) & _str_ref_fns(module, starts, mt))
    if len(cands) != 1:
        raise MatchError(f'expected 1 movie player constructor referencing MultimediaHeap/MovieOperateThread, found {len(cands)}')
    s = cands[0]
    fn = Function(module, s, [])
    ws, ops, targets = fn.words, fn._decoded(), fn.branch_targets()
    hits = []
    for i, w in enumerate(ws):
        if (w & 0xffe0fc00) != 0x1a80b400: continue   # cinc wD, wOne, ge
        r_d, r_n, r_m = w & 31, (w >> 5) & 31, (w >> 16) & 31
        if r_n != r_m or r_d == 31 or r_n == 31: continue
        # Preceding straight-line cmp wArg, #2 with no intervening branch, target, flag write, or wOne clobber.
        cmp_i = None
        for j in range(i - 1, max(-1, i - 14), -1):
            if s + (j + 1) * 4 in targets: break
            u = ws[j]
            if (u & 0xfffffc1f) == 0x7100081f:   # cmp wArg, #2
                cmp_i = j; break
            op = ops[j]
            if _relative(u) or op.mnemonic in _flag_writers or op.mnemonic in ('br', 'ret', 'retaa', 'retab'):
                break
            _, wr = op.regs_access()
            if {f'w{r_n}', f'x{r_n}', 'nzcv'} & {op.reg_name(r) for r in wr}:
                break
        if cmp_i is None: continue
        if not any(ws[k] in (0x52800020 | r_n, 0x320003e0 | r_n) for k in range(cmp_i)):
            continue
        # Follow straight-line: str wD, [xSelf, #0x20]; lsl wD2, wD, #1; stp wD2, w16, [xSelf, #0x50] (with w16 == #0x10).
        str_i = lsl_i = stp_i = None
        r_self = r_d2 = r_16 = None
        bad = False
        for j in range(i + 1, min(len(ws), i + 12)):
            if s + j * 4 in targets: break
            u = ws[j]
            if str_i is None and (u & 0xfffffc1f) == (0xb9002000 | r_d):
                rs = (u >> 5) & 31
                if 19 <= rs <= 28 and rs != r_d:
                    str_i, r_self = j, rs
                    continue
            elif str_i is not None and lsl_i is None and (u & 0xffffffe0) == (0x531f7800 | (r_d << 5)):
                cand_d2 = u & 31
                if cand_d2 != r_self:
                    lsl_i, r_d2 = j, cand_d2
                    continue
            elif lsl_i is not None and (u & 0xffff83ff) == (0x290a0000 | (r_self << 5) | r_d2):
                cand_16 = (u >> 10) & 31
                if cand_16 != r_self:
                    stp_i, r_16 = j, cand_16
                    break
            op = ops[j]
            if _relative(u) or op.mnemonic in ('bl', 'br', 'blr', 'ret', 'retaa', 'retab'):
                bad = True; break
            _, wr = op.regs_access()
            wset = {op.reg_name(r) for r in wr}
            if str_i is None and ({f'w{r_d}', f'x{r_d}'} & wset):
                bad = True; break
            if str_i is not None and ({f'w{r_self}', f'x{r_self}'} & wset):
                bad = True; break
            if str_i is not None and lsl_i is None and ({f'w{r_d}', f'x{r_d}'} & wset):
                bad = True; break
            if lsl_i is not None and ({f'w{r_d2}', f'x{r_d2}'} & wset):
                bad = True; break
        if bad or stp_i is None: continue
        mov16 = [k for k in range(max(0, cmp_i - 8), stp_i) if ws[k] in (0x52800200 | r_16, 0x321c03e0 | r_16)]
        if not mov16: continue
        if any({f'w{r_16}', f'x{r_16}'} & {ops[k].reg_name(r) for r in ops[k].regs_access()[1]} for k in range(mov16[-1] + 1, stp_i)):
            continue
        hits.append((i * 4, w, r_d))
    if len(hits) != 1:
        raise MatchError(f'expected 1 movie player limit cinc in {s:#x}, found {len(hits)}')
    off, old_w, r_d = hits[0]
    old_hex = struct.pack('<I', old_w).hex()
    new_hex = struct.pack('<I', 0x52800040 | r_d).hex()   # mov w<r_d>, #2
    why = f'{movie_pictures} (cinc w{r_d}, w{(old_w >> 5) & 31}, ge → mov w{r_d}, #2)'
    return s, [(off, old_hex, new_hex, why)]


def _locate_movie_cap(module):
    """Locate the movie player update's +0x20 cap load before its min(pictures, cap) clamp structurally."""
    starts = sorted(module.functions)
    ws = module.text
    hits = []
    for k, w in enumerate(ws):
        if (w & 0xfffffc00) != 0xb9402000: continue   # ldr wCap, [xPlayer, #0x20]
        r_cap, r_pl = w & 31, (w >> 5) & 31
        if r_cap == 31 or r_pl == 31 or r_cap == r_pl: continue
        if k < 4 or k + 12 >= len(ws): continue
        w_csinc, w_cmp, w_csel = ws[k + 1], ws[k + 2], ws[k + 3]
        if (w_csinc & 0xfffffc00) != 0x1a9f1400: continue   # csinc wPics, wPics, wzr, ne
        r_pics = w_csinc & 31
        if ((w_csinc >> 5) & 31) != r_pics or r_pics == r_cap: continue
        if w_cmp != (0x6b00001f | (r_cap << 16) | (r_pics << 5)): continue   # cmp wPics, wCap
        if (w_csel & 0xffffffe0) != (0x1a80b000 | (r_cap << 16) | (r_pics << 5)): continue   # csel wAdv, wPics, wCap, lt
        r_adv = w_csel & 31
        w_m3, w_m2, w_m1 = ws[k - 3], ws[k - 2], ws[k - 1]
        if (w_m3 & 0xfffffc00) != 0xb9400c00: continue   # ldr wTmp, [xSelf, #0xc]
        r_tmp, r_self = w_m3 & 31, (w_m3 >> 5) & 31
        if not (19 <= r_self <= 28): continue
        if (w_m2 & 0xffe0fc00) != 0x2a000000: continue   # orr wOrr, wPics, wTmp
        r_orr = w_m2 & 31
        if {(w_m2 >> 5) & 31, (w_m2 >> 16) & 31} != {r_pics, r_tmp}: continue
        if w_m1 != (0x7100001f | (r_orr << 5)): continue   # cmp wOrr, #0
        s = _enclosing_fn(starts, module.functions, k * 4)
        if s is None or (k + 4) * 4 > module.functions[s]: continue
        fn = Function(module, s, [])
        fws, targets = fn.words, fn.branch_targets()
        rel_k = k - s // 4
        if any(s + (rel_k + d) * 4 in targets for d in (0, 1, 2, 3)):
            continue
        # Verify movie fps load ([xPlayer, #0x324]), 60.0f constant, accumulator store ([xSelf, #8]),
        # post-clamp bl + taken counter increment ([xSelf, #0xc] += wAdv), and wCap dead after csel.
        has_fps = any((u & 0xffffffe0) == (0xbd432400 | (r_pl << 5)) for u in fws)
        has_60 = any((u & 0xffffffe0) == 0x52a84e00 for u in fws)
        has_acc = any((u & 0xffffffe0) == (0xbd000800 | (r_self << 5)) for u in fws)
        has_inc = any(
            (fws[j] & 0xffffffe0) == (0xb9400c00 | (r_self << 5))
            and j + 2 < len(fws)
            and fws[j + 1] == (0x0b000000 | (r_adv << 16) | ((fws[j] & 31) << 5) | (fws[j] & 31))
            and fws[j + 2] == (0xb9000c00 | (r_self << 5) | (fws[j] & 31))
            and any((fws[b] & 0xfc000000) == 0x94000000 for b in range(rel_k + 4, j))
            for j in range(rel_k + 5, min(len(fws) - 2, rel_k + 20))
        )
        if not (has_fps and has_60 and has_acc and has_inc): continue
        if not _reg_dead_after(fn, (rel_k + 4) * 4, {f'w{r_cap}', f'x{r_cap}'}, kill_on_bl=r_cap < 19):
            continue
        hits.append((s, rel_k * 4, w, r_cap, r_pl))
    if len(hits) != 1:
        raise MatchError(f'expected 1 movie player update cap site, found {len(hits)}')
    s, off, old_w, r_cap, r_pl = hits[0]
    old_hex = struct.pack('<I', old_w).hex()
    new_hex = struct.pack('<I', 0x52800060 | r_cap).hex()   # mov w<r_cap>, #3
    why = f'{movie_cap} (ldr w{r_cap}, [x{r_pl}, #0x20] → mov w{r_cap}, #3)'
    return s, [(off, old_hex, new_hex, why)]


def _locate_movie_frame(module):
    """Locate both movie draw functions' +0x2f8 frame increments (immune to callee-hash drift across updates)."""
    starts = sorted(module.functions)
    ws = module.text
    hits = []
    for add_addr in _find_word(module.image, module.text_end, 0x11000508):   # add w8, w8, #1
        k = add_addr // 4
        if k < 6 or k + 1 >= len(ws): continue
        ldr_w, str_w = ws[k - 1], ws[k + 1]
        if (ldr_w & 0xfffffc1f) != 0xb942f808: continue   # ldr w8, [xR, #0x2f8]
        reg = (ldr_w >> 5) & 31
        if not 19 <= reg <= 28 or str_w != (0xb902f808 | (reg << 5)): continue   # str w8, [xR, #0x2f8]
        # Directly preceded by: ldr x0, [xR, #0x10]; bl <helper>; tbz w0, #0, ...; mov w8, #1; strb w8, [xR, #0x29]
        if (ws[k - 6] != (0xf9400800 | (reg << 5))
                or (ws[k - 5] & 0xfc000000) != 0x94000000
                or (ws[k - 4] & 0xfff8001f) != 0x36000000
                or ws[k - 3] != 0x52800028
                or ws[k - 2] != (0x3900a408 | (reg << 5))):
            continue
        start = _enclosing_fn(starts, module.functions, add_addr)
        if start is None or add_addr - start < 24 or add_addr + 8 > module.functions[start]: continue
        idx = (add_addr - start) // 4
        helper = add_addr - 20 + _signed(ws[k - 5] & 0x3ffffff, 26) * 4
        old_hex = struct.pack('<II', ldr_w, 0x11000508).hex()
        new_hex = struct.pack('<II', 0xf9400808 | (reg << 5), 0xb9400d08).hex()   # ldr x8, [xR, #0x10]; ldr w8, [x8, #0xc]
        why = f'{movie_frame} (ldr w8, [x{reg}, #0x2f8]; add w8, w8, #1 → ldr x8, [x{reg}, #0x10]; ldr w8, [x8, #0xc])'
        hits.append((start, helper, ((idx - 1) * 4, old_hex, new_hex, why)))
    if len(hits) != 2 or hits[0][1] != hits[1][1] or hits[0][0] == hits[1][0]:
        raise MatchError(f'{len(hits)} movie draw frame-increment sites match (need 2 distinct draws sharing their player query)')
    return [(s, [cut]) for s, _, cut in sorted(hits)]


MATCH_CUTS = {'main': [
    {'name': movie_pictures, 'locate': _locate_movie_pictures},
    {'name': movie_cap, 'locate': _locate_movie_cap},
    {'name': movie_frame, 'locate': _locate_movie_frame},
]}

BINDING = [
    {'what': 'movie pictures a frame: up to 2', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': "the game's own movie player constructor, located structurally via its MultimediaHeap/MovieOperateThread string references and +0x20/+0x50 limit-and-queue setup so updates that reorder code, reallocate registers, or change callees still match; Breath of the Wild's and Tears of the Kingdom's movies go through subsdk0's movie::Decoder, not a player in main",
     'checked': 'v131072 (1.1.1) main: structural locator matches main+0x3b5cec0 +0x1c4 byte-identically to the former fingerprint and matches 0/40 other Switch 1/2 mains on the drive (2026-12-16); 1.0.0 (main+0x3aff870) and 1.1.3 (main+0x3b3e800) had the same constructor body and limit cut; the opening movie timed at a 30 fps frame step without and with the cut (2026-11-12, 1.1.3 2026-12-12)'},
    {'what': 'movie update cap: 3 pictures a frame', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': "the game's own movie player update, located structurally via its +0x324 fps division, +0x20 cap load, min(pictures, cap) clamp, and +0xc advance increment with post-csel register-liveness verification so updates still match; it goes with the player's two-picture cut and has no wider binding",
     'checked': 'v131072 (1.1.1) main: structural locator matches main+0x3b5ca60 +0xc0 byte-identically to the former fingerprint and matches 0/40 other Switch 1/2 mains on the drive (2026-12-16); 1.0.0 (main+0x3aff410) and 1.1.3 (main+0x3b3e3a0) had the same update body and cap cut; the opening with frames forced to three vsyncs at cap 2, limit 3 with pool 4 (decode error) and cap 3 (2026-11-16, 1.1.3 2026-12-12)'},
    {'what': 'movie frame: the pictures the player has taken', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': "the game's own movie draw functions, located structurally by their shared player-query call and +0x2f8 increment so updates that change callees or layout still match; it is the counter the same game's player keeps, so it goes with the player's two-picture cut and has no wider binding",
     'checked': '1.0.0 and v131072 mains: structural locator matches both draws uniquely (1.0.0 main+0x3aff0c0/+0x3aff220, 1.1.1 main+0x3b5c710/+0x3b5c870, byte-identical on 1.1.1); 1.1.3 draws verified in PR #4018 (main+0x3b3e050/+0x3b3e1b0, same normalized body and cuts); structural match on 1.1.3 pending retest'},
    {'what': 'frame ratio from the host\'s step', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': "the game's own frame-ratio division, located structurally by its 30/60 fcsel+fdiv pattern with x16/x17 and forward s0-liveness checks so updates that reorder code or globals still match",
     'checked': '1.0.0 and v131072 mains: structural locator matches uniquely (1.0.0 main+0x6b5900 +0x108, 1.1.1 main+0x6e6be0 +0xe4, byte-identical on 1.1.1); 1.1.3 main+0x6a3f30 +0x108 verified in PR #4018 (2026-12-12), structural match on 1.1.3 pending retest; stub in ticks of 1/120 s run natively in test_frame_ratio_stub.py'},
    {'what': 'dynamic resolution: full size, or a climb on the load measured at each level', 'now': 'game', 'goal': 'game', 'purpose': 'rendering',
     'why': "the game's own dynamic-resolution leaf level function and its unique twice-calling update, located structurally with controller-field (+0x8, +0x10, +0x174, +0x1a0) checks so updates still match; switchable (DM_DYNAMIC_RESOLUTION)",
     'checked': '1.0.0 and v131072 mains: structural locator matches uniquely (1.0.0 main+0x7e8920/0x7e7de0, 1.1.1 main+0x8065e0/0x805aa0, byte-identical on 1.1.1); 1.1.3 main+0x7e27c0/0x7e1c80 verified in PR #4018, structural match on 1.1.3 pending retest; 30 fps threshold scaling checked in test_ocarina_drs.py and in play on M2 Air (PR #1954)'},
    {'what': 'render scale: the 3D views at a fraction of the game\'s own size (DM_RENDER_SCALE)', 'now': 'game', 'goal': 'game', 'purpose': 'rendering',
     'why': "the game's own view-size update (unique caller of the dynamic-resolution update), located structurally with its status ubfx, final scale store register/offset and forward s0-liveness verified so site shifts and field-offset changes survive updates",
     'checked': '1.0.0 and v131072 mains: structural locator matches uniquely (1.0.0 main+0x317be20 +0xcd4/+0xd38 [x20,#0xe54], 1.1.1 main+0x31d3200 +0xce4/+0xd48 [x20,#0xe5c], byte-identical on 1.1.1); 1.1.3 main+0x31a72a0 +0xcdc/+0xd40 [x20,#0xe5c] verified in PR #4018, structural match on 1.1.3 pending retest; stubs executed on ARM64 in test_ocarina_drs.py'},
    {'what': 'native fullscreen canvas and live window restore (DM_CANVAS_4K)', 'now': 'game', 'goal': 'game', 'purpose': 'rendering',
     'why': 'reserve window textures at boot, then trigger the matched display update on a new size and rebase the view scale before applying the player multiplier',
     'checked': 'v131072 (1.1.1) main, boot pair and display-update function checked by disassembly and ARM64 tests. Mac gameplay went from 1440p to 4K and back in the same session'},
]
