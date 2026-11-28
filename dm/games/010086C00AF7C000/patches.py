# Yo-kai Watch 4++ (010086C00AF7C000): the rewriter's patches of this game's own builds. dm/tools/patch_nso.py loads every profile's patches.py and applies those of a
# module's NSO build ID; CUTS and FRAME_STEP as described there ("Registered patches"). Patches of Nintendo SDK module builds are in dm/tools/sdk_patches.py
from nso_asm import ADRP, B

# Frame rate: fps_target 60 (game.tsv), by one frame-step stub (_fps_target below, in FRAME_STEP).
# The static constructor at main+0x36520 fills the display settings block at main+0x56b82bc. Its store at main+0x3656c writes 8 bytes (02 01 01 00 00 00 01 00) to main+0x56b82e8.
# The first byte is the vsyncs per frame, n. It is 2 for 30 fps, as shipped. The second byte switches the frame limiter.
# nnMain (main+0x94ecc0) reads n once (main+0x94ed10, into w20; nothing else in the module reads the byte). It keeps n in w20 and at [sp, #0x34], and takes three things from it:
#   - the present interval (n from [sp, #0x34] at main+0x94fa88 and main+0x94fc40, then nvnWindowSetPresentInterval through main+0x95b71c)
#   - its own limiter's frame time, (n - 1) / 60 + 0.015 s (s11, main+0x94ed2c to main+0x94ed80, compared at main+0x950c40; a sleep and then a spin on the system tick)
#   - the rate 60 / n of its GPU load check for the dynamic resolution (the float at [sp, #0x30], main+0x94ed40 to main+0x94ed60, read at main+0x9503c0; YW4Recomp's notes)
# The game's step is not n. Each frame it takes the time that passed (at most 0.2 s, main+0x94ee78) and stores it at main+0x586527c. That clamp does not read n.
# With n = 1 the game asks for present interval 1 and runs at 60 fps at the same speed. The limiter (15 ms) ends before the vsync the acquire waits for.
# The addresses agree with YW4Recomp's notes on this build (runtime/src/framerate.c).

# Picture size and shape, on the frame step's state page (patch_nso.py "Frame step").
# The page holds these values (the target at +0x0 is used by the frame-rate stub; +0x5c, +0x60 and the table at +0x400 by the camera rule below):
#   +0x10  float  the render scale s (DM_RENDER_SCALE, 1.0 is the game's size)
#   +0x48  u32    the output's height at a width of 1920 (DM_SCREEN_ASPECT, 0 is 16:9, 1200 at 1.6)
#   +0x58  float  1920 divided by that height
# None of these sets a frame rate; the stub that does is the one for the target, below.
#
# The game's own sizes are all docked. The handheld rows (main+0x56b82d4 on) are left alone.
#   - The display block's resolution table (constructor main+0x36520, u16 each). The width is at +0xe (1920) and the window lines at +0x10 (1080).
#     The 3D view's current and largest lines are at +0x12 and +0x14 (900), and its smallest docked lines at +0x16 (900).
#     The 3D width is not stored there. In the 1920x1200 build the render targets (1920x1200, copies 960x600, 639x399, 480x300, 240x150) fit min(lines x 16/9, the output's width).
#   - The window and layer size (graphics init main+0x94a560, main+0x94a61c). It is 1920 | 1080 << 16, stored at [x27, #0x1b0]. nn::vi::CreateLayer and the window textures take it.
#   - The output clamp (main+0x94be98 to main+0x94beb8). The UI's target is min(window width, 1600) x min(window lines, 900).
#     It is written at [x27, #0x1b8] (width) and [x19, #0x1674a] (height).
#     The height compare reads the window lines at [x19, #0x16742], the high half of the word stored at [x27, #0x1b0].
#
# At 16:9 (height 0) every size is multiplied by s, and each side is rounded to a multiple of 2.
# That gives window 1920s x 1080s, clamp 1600s x 900s, table width 1920s, window lines 1080s and 3D lines 900s.
# As in other profiles with a render scale (render_base in game.tsv), s multiplies the game's own 3D size, 1600x900 docked. So the clamp is 1600s x 900s, not the window's size.
# The loader holds DM_RENDER_SCALE to 0.5..1.0 (ctx.render_scale below).
# With this game's stock data the render-target pool is full above 1.0 at 16:10 and at about 1.5 at 16:9.
# The pool is a 298 MB NVN pool (a u32 at main+0x14d1040), carved from the 1448 MB `Device` row of data/common/system/app_config_4.00.20.cfg.bin. See README.md, "Render scale above 1".
#
# With a shape (height H), the window, clamp, table width and every line value use 1920s and Hs.
# At s = 1 and H = 1200 that is exactly the ten cuts of the 1920x1200 build. At s = 1 and 16:9 each stub takes its original path.
# The 3D width follows the output's, so with no camera rule a shape would keep the Switch's vertical view and crop the sides; the camera rule below widens the view instead.
#
# Every stub starts with adrp x16 (the state page). Besides the registers it sets, it uses only x16, x17 and s16..s18.
# The original instructions did not use those either. I checked each site's whole function: none of x16, x17, v16, v17, v18 is used there.
# Each stub is this sequence, then its own computation:
#   s16 = s (1.0 if the page holds none). With no shape and s = 1 it runs the original instructions. Otherwise it goes to 'work'.
#   2 * round(base * s / 2) is: mov w17, #base/2; scvtf s17, w17; fmul s17, s17, s16; fcvtns w17, s17; lsl w17, w17, #1
#   For a shape's lines, base = H and scvtf reads the page's u32 H.
# The bodies below are assembled words with the asm as comments.
# 'adrp' stands for adrp x16, state, and 'b' for the branch back into the game's code. _stub fills in both.

_table = [
    'adrp',   # adrp x16, state
    0xbd401210,   # ldr s16, [x16, #0x10]
    0x1e202208,   # fcmp s16, #0.0
    0x5400004c,   # b.gt +2   (keep s)
    0x1e2e1010,   # fmov s16, #1.0
    0xb9404a11,   # ldr w17, [x16, #0x48]
    0x35000091,   # cbnz w17, work
    0x1e2e1011,   # fmov s17, #1.0
    0x1e312200,   # fcmp s16, s17
    0x54000480,   # b.eq orig
    # work:
    0x52807811,   # mov w17, #960
    0x1e220231,   # scvtf s17, w17
    0x1e300a31,   # fmul s17, s17, s16
    0x1e200231,   # fcvtns w17, s17
    0x531f7a31,   # lsl w17, w17, #1
    0x79001d31,   # strh w17, [x9, #0xe]
    0xb9404a11,   # ldr w17, [x16, #0x48]
    0x35000211,   # cbnz w17, shape
    0x52804391,   # mov w17, #540
    0x1e220231,   # scvtf s17, w17
    0x1e300a31,   # fmul s17, s17, s16
    0x1e200231,   # fcvtns w17, s17
    0x531f7a31,   # lsl w17, w17, #1
    0x79002131,   # strh w17, [x9, #0x10]
    0x52803851,   # mov w17, #450
    0x1e220231,   # scvtf s17, w17
    0x1e300a31,   # fmul s17, s17, s16
    0x1e200231,   # fcvtns w17, s17
    0x531f7a31,   # lsl w17, w17, #1
    0x79002531,   # strh w17, [x9, #0x12]
    0x79002931,   # strh w17, [x9, #0x14]
    0x79002d31,   # strh w17, [x9, #0x16]
    0x1400000d,   # b orig
    # shape:
    0xb9404a11,   # ldr w17, [x16, #0x48]
    0x1e220231,   # scvtf s17, w17
    0x1e300a31,   # fmul s17, s17, s16
    0x1e2c1012,   # fmov s18, #0.5
    0x1e320a31,   # fmul s17, s17, s18
    0x1e200231,   # fcvtns w17, s17
    0x531f7a31,   # lsl w17, w17, #1
    0x79002131,   # strh w17, [x9, #0x10]
    0x79002531,   # strh w17, [x9, #0x12]
    0x79002931,   # strh w17, [x9, #0x14]
    0x79002d31,   # strh w17, [x9, #0x16]
    0x14000001,   # b orig
    # orig:
    0xb21003ea,   # mov x10, #0x1000000010000
    'b',   # b after (back into the game's code)
]

_window = [
    'adrp',   # adrp x16, state
    0xbd401210,   # ldr s16, [x16, #0x10]
    0x1e202208,   # fcmp s16, #0.0
    0x5400004c,   # b.gt +2   (keep s)
    0x1e2e1010,   # fmov s16, #1.0
    0xb9404a11,   # ldr w17, [x16, #0x48]
    0x35000091,   # cbnz w17, work
    0x1e2e1011,   # fmov s17, #1.0
    0x1e312200,   # fcmp s16, s17
    0x54000300,   # b.eq orig
    # work:
    0x52807811,   # mov w17, #960
    0x1e220231,   # scvtf s17, w17
    0x1e300a31,   # fmul s17, s17, s16
    0x1e200228,   # fcvtns w8, s17
    0x531f7908,   # lsl w8, w8, #1
    0xb9404a11,   # ldr w17, [x16, #0x48]
    0x35000111,   # cbnz w17, shape
    0x52804391,   # mov w17, #540
    0x1e220231,   # scvtf s17, w17
    0x1e300a31,   # fmul s17, s17, s16
    0x1e200231,   # fcvtns w17, s17
    0x531f7a31,   # lsl w17, w17, #1
    0x2a114108,   # orr w8, w8, w17, lsl #16
    'b',   # b after (back into the game's code)
    # shape:
    0xb9404a11,   # ldr w17, [x16, #0x48]
    0x1e220231,   # scvtf s17, w17
    0x1e300a31,   # fmul s17, s17, s16
    0x1e2c1012,   # fmov s18, #0.5
    0x1e320a31,   # fmul s17, s17, s18
    0x1e200231,   # fcvtns w17, s17
    0x531f7a31,   # lsl w17, w17, #1
    0x2a114108,   # orr w8, w8, w17, lsl #16
    'b',   # b after (back into the game's code)
    # orig:
    0x5280f008,   # mov w8, #0x780
    0x72a08708,   # movk w8, #0x438, lsl #16
    'b',   # b after (back into the game's code)
]

_clamp_w = [
    'adrp',   # adrp x16, state
    0xbd401210,   # ldr s16, [x16, #0x10]
    0x1e202208,   # fcmp s16, #0.0
    0x5400004c,   # b.gt +2   (keep s)
    0x1e2e1010,   # fmov s16, #1.0
    0xb9404a11,   # ldr w17, [x16, #0x48]
    0x35000091,   # cbnz w17, work
    0x1e2e1011,   # fmov s17, #1.0
    0x1e312200,   # fcmp s16, s17
    0x54000160,   # b.eq orig
    # work:
    0xb9404a11,   # ldr w17, [x16, #0x48]
    0x52806409,   # mov w9, #800
    0x34000051,   # cbz w17, +2
    0x52807809,   # mov w9, #960
    0x1e220131,   # scvtf s17, w9
    0x1e300a31,   # fmul s17, s17, s16
    0x1e200229,   # fcvtns w9, s17
    0x531f7929,   # lsl w9, w9, #1
    0x6b09011f,   # cmp w8, w9
    'b',   # b after (back into the game's code)
    # orig:
    0x7119011f,   # cmp w8, #0x640
    0x5280c809,   # mov w9, #0x640
    'b',   # b after (back into the game's code)
]

_clamp_h = [
    'adrp',   # adrp x16, state
    0xbd401210,   # ldr s16, [x16, #0x10]
    0x1e202208,   # fcmp s16, #0.0
    0x5400004c,   # b.gt +2   (keep s)
    0x1e2e1010,   # fmov s16, #1.0
    0xb9404a11,   # ldr w17, [x16, #0x48]
    0x35000091,   # cbnz w17, work
    0x1e2e1011,   # fmov s17, #1.0
    0x1e312200,   # fcmp s16, s17
    0x54000220,   # b.eq orig
    # work:
    0xb9404a11,   # ldr w17, [x16, #0x48]
    0x350000f1,   # cbnz w17, shape
    0x52803849,   # mov w9, #450
    0x1e220131,   # scvtf s17, w9
    0x1e300a31,   # fmul s17, s17, s16
    0x1e200229,   # fcvtns w9, s17
    0x531f7929,   # lsl w9, w9, #1
    'b',   # b after (back into the game's code)
    # shape:
    0xb9404a11,   # ldr w17, [x16, #0x48]
    0x1e220231,   # scvtf s17, w17
    0x1e300a31,   # fmul s17, s17, s16
    0x1e2c1012,   # fmov s18, #0.5
    0x1e320a31,   # fmul s17, s17, s18
    0x1e200229,   # fcvtns w9, s17
    0x531f7929,   # lsl w9, w9, #1
    'b',   # b after (back into the game's code)
    # orig:
    0x52807089,   # mov w9, #0x384
    'b',   # b after (back into the game's code)
]

_norm = [
    0xa9bd7bfd,   # stp x29, x30, [sp, #-0x30]!
    0x910003fd,   # mov x29, sp
    0xa90153f3,   # stp x19, x20, [sp, #0x10]
    0xaa0003f3,   # mov x19, x0
    'adrp',   # adrp x16, state
    0xb9404a11,   # ldr w17, [x16, #0x48]
    0x34000711,   # cbz w17, 0xf8
    0xb942ea61,   # ldr w1, [x19, #0x2e8]
    0xb9405a02,   # ldr w2, [x16, #0x58]
    0x5291c723,   # mov w3, #0x8e39
    0x72a7fc63,   # movk w3, #0x3fe3, lsl #16
    0x6b03003f,   # cmp w1, w3
    0x540000e1,   # b.ne 0x4c
    0xb902ea62,   # str w2, [x19, #0x2e8]
    0xbd406201,   # ldr s1, [x16, #0x60]
    0x1e202028,   # fcmp s1, #0.0
    0x540005c4,   # b.mi 0xf8
    0x52800006,   # mov w6, #0x0
    0x14000007,   # b 0x64
    0x6b02003f,   # cmp w1, w2
    0x54000541,   # b.ne 0xf8
    0xbd406201,   # ldr s1, [x16, #0x60]
    0x1e202028,   # fcmp s1, #0.0
    0x540004e4,   # b.mi 0xf8
    0x52800026,   # mov w6, #0x1
    0xd344fe63,   # lsr x3, x19, #4
    0x92401c63,   # and x3, x3, #0xff
    0x91100204,   # add x4, x16, #0x400
    0x52800205,   # mov w5, #0x10
    0x8b031087,   # add x7, x4, x3, lsl #4
    0xf94000e0,   # ldr x0, [x7]
    0xeb13001f,   # cmp x0, x19
    0x54000180,   # b.eq 0xb0
    0xb40000c0,   # cbz x0, 0x9c
    0x91000463,   # add x3, x3, #0x1
    0x92401c63,   # and x3, x3, #0xff
    0x710004a5,   # subs w5, w5, #0x1
    0x54ffff01,   # b.ne 0x74
    0x14000018,   # b 0xf8
    0x34000146,   # cbz w6, 0xc4
    0xf90000f3,   # str x19, [x7]
    0xb942e661,   # ldr w1, [x19, #0x2e4]
    0xb90008e1,   # str w1, [x7, #0x8]
    0x14000013,   # b 0xf8
    0x340000a6,   # cbz w6, 0xc4
    0xb94008e0,   # ldr w0, [x7, #0x8]
    0xb942e661,   # ldr w1, [x19, #0x2e4]
    0x6b01001f,   # cmp w0, w1
    0x540001c0,   # b.eq 0xf8
    0xaa0703f4,   # mov x20, x7
    0xf9000293,   # str x19, [x20]
    0xbd42e660,   # ldr s0, [x19, #0x2e4]
    0x1e2c1001,   # fmov s1, #0.50000000
    0x1e210800,   # fmul s0, s0, s1
    'tanf',   # bl tanf
    'adrp',   # adrp x16, state
    0xbd405e01,   # ldr s1, [x16, #0x5c]
    0x1e210800,   # fmul s0, s0, s1
    'atanf',   # bl atanf
    0x1e202800,   # fadd s0, s0, s0
    0xbd02e660,   # str s0, [x19, #0x2e4]
    0xbd000a80,   # str s0, [x20, #0x8]
    0xa94153f3,   # ldp x19, x20, [sp, #0x10]
    0xa8c37bfd,   # ldp x29, x30, [sp], #0x30
    0xd65f03c0,   # ret
]

_cam_entry = [
    0xa9bf7be0,   # stp x0, x30, [sp, #-0x10]!
    'norm',   # bl norm
    0xa8c17be0,   # ldp x0, x30, [sp], #0x10
    0x394c0008,   # ldrb w8, [x0, #0x300]
    'b',   # b after (back into the game's code)
]

_cam_copy = [
    0xa9be27e8,   # stp x8, x9, [sp, #-0x20]!
    0xa9017bea,   # stp x10, x30, [sp, #0x10]
    0xaa0a03e0,   # mov x0, x10
    'norm',   # bl norm
    0xa9417bea,   # ldp x10, x30, [sp, #0x10]
    0xa8c227e8,   # ldp x8, x9, [sp], #0x20
    0xf1002129,   # subs x9, x9, #0x8
    'b',   # b after (back into the game's code)
]

_plt = {'tanf': 0x1088340, 'atanf': 0x1088330}   # libc's PLT stubs in main (the builder's own bl at main+0x97e37c goes to tanf)


def _stub(ctx, site, orig, words, after, why, calls=None):
    """The stub of words at the site (its original bytes orig), ending in a branch to after; the site becomes a branch to it. calls: names a word may hold -> addresses (a bl); returns the stub's start"""
    ctx.site(site, orig)
    start = ctx.here()
    calls = dict(_plt, **(calls or {}))
    for w in words:
        ctx.emit(ADRP(16, ctx.here(), ctx.state) if w == 'adrp' else B(ctx.here(), after) if w == 'b' else B(ctx.here(), calls[w]) | 0x80000000 if w in calls else w)
    ctx.put(site, [B(site, start)], why)
    return start


# Widescreen 16:10, the camera (YW4Recomp decision 0033's rule, applied at the source), and Vert+.
# The camera's settings are fovy +0x2e4, aspect +0x2e8 (16/9 from the constructor main+0x1b6370), near +0x2ec and far +0x2f0.
# The projection builder (main+0x97e340, x0 = camera) reads them (tanf of fovy / 2 at main+0x97e37c, m11 = 1 / tan, m00 = m11 / aspect), and so do many other readers
# (culling, markers, the per-frame copy main+0x97f510 into the working fields +0x1a4 and +0x1a8).
# norm (the routine below, x0 = camera) runs at the builder's entry (main+0x97e358) and in the per-frame copy's loop (main+0x97f52c, x10 = camera), so the settings are right before either reads them.
# With a shape set, a camera whose aspect is exactly 16/9 gets the shape's aspect (state +0x58). Unless DM_SCREEN_FOV=off (state +0x60 negative), its fovy then becomes
# 2 atan(tan(fovy / 2) k), k = (16/9) / the shape's ratio (state +0x5c): the sides stay 16:9's and the taller screen shows more above and below.
# The settings are changed in place, so every reader agrees. Widening must not repeat, and the vertical angle has other writers (some write it alone, an animated zoom every frame),
# so the routine keeps a table on the state page (+0x400, 256 slots of camera pointer and the fovy it last wrote, linear probing over 16 slots):
#   aspect 16/9: aspect = shape's, widen, record.
#   aspect = the shape's: not in the table, the camera is taken as widened (recorded as it is); in the table with another fovy, a writer changed it, so widen and record; same fovy, nothing.
#   another aspect, or no shape: nothing. A full probe run: nothing.
# x0 and x30 (builder) or x8, x9, x10 and x30 (copy loop) are saved around the call; the routine keeps x19, x20, x29, x30 and uses x0-x7, x16, x17, s0, s1.
# At the copy loop's site the original subs sets the flags the loop's b.ne reads, and the stub runs it last. At the builder's entry the flags are free because a cbz follows.
def _frame_step(ctx):
    _stub(ctx, 0x3655c, 'ea0310b2', _table, 0x36560, 'resolution table (docked): width, window lines and the 3D view\'s lines from the render scale and the shape (state +0x10, +0x48); at 1.0 and 16:9 the game\'s values')
    _stub(ctx, 0x94a61c, '08f080520887a072', _window, 0x94a624, 'window and layer size: 1920 | 1080 << 16 from the render scale and the shape; at 1.0 and 16:9 the game\'s size')
    _stub(ctx, 0x94be98, '1f01197109c88052', _clamp_w, 0x94bea0, 'output width clamp: min(window width, 1600 s) or the shape\'s 1920 s (w9 = the limit, cmp w8, w9); at 1.0 and 16:9 cmp w8, #0x640')
    _stub(ctx, 0x94bea4, '89708052', _clamp_h, 0x94bea8, 'output height clamp: w9 = 900 s or the shape\'s height; at 1.0 and 16:9 mov w9, #0x384')
    ctx.site(0x94beb4, '1f110e71')
    ctx.put(0x94beb4, [0x6b09011f], 'output height clamp: cmp w8, #0x384 -> cmp w8, w9 (w9 holds 900 on the game\'s own path, which nothing between the two writes)')
    norm = ctx.here()
    for w in _norm:
        ctx.emit(ADRP(16, ctx.here(), ctx.state) if w == 'adrp' else B(ctx.here(), _plt[w]) | 0x80000000 if w in _plt else w)
    _stub(ctx, 0x97e358, '08004c39', _cam_entry, 0x97e35c, 'camera settings before the projection is built: aspect 16/9 -> the shape\'s (state +0x58) and, unless DM_SCREEN_FOV=off, fovy widened to 2 atan(tan(fovy / 2) k) (state +0x5c), once per value (table on the state page); none without a shape', {'norm': norm})
    _stub(ctx, 0x97f52c, '292100f1', _cam_copy, 0x97f530, 'the same camera rule in the per-frame copy of settings into the working fields, before each camera is copied (the loop\'s subs runs last in the stub)', {'norm': norm})
    ctx.capabilities.add('SCREEN_ASPECT')
    ctx.render_scale = 1   # 0.5 to 1.0: the stubs' arithmetic takes larger scales, but the game's render-target pool (see "Render scale above 1" in README.md) does not


# Frame rate, the target (state +0): the vsyncs per frame n that nnMain reads once at main+0x94ed10 (ldrb w20, [x8, #0x2e8]) become 60 / target, 1 at 60 fps and 2 at 30.
# Every reader of n takes it from that load (see the top of this file), so the present interval, the limiter and the GPU load check follow the target together, and the game keeps its step by the time that passed.
# The host's frame step then paces the presents (hle_nvn.c fstep_tick): 1 vsync a frame at 60, 2 at 30. It also holds a late frame longer, where the game, which steps by elapsed time, stays at its speed.
# At target 0 (DM_FPS_TARGET=0) the site runs the original instruction, so n is the game's own 2: 30 fps, the Switch's.
# The target is a float the loader writes (0, 30 or 60: nothing else is taken). n is never 0: a target above 60 gives 1.
# x16 and x17 are free here (nnMain's first use of either is a write, main+0x94f28c), and the flags are not live (the next instructions are adrp, ldr and a call). x8 is the page of the original load and is set again at main+0x94ed14.
_fps_target = [
    'adrp',   # adrp x16, state
    0xbd400210,   # ldr s16, [x16]           target fps (0 = off)
    0x1e380211,   # fcvtzs w17, s16
    0x340000d1,   # cbz w17, orig
    0x52800790,   # mov w16, #60
    0x1ad10a14,   # udiv w20, w16, w17       n = 60 / target
    0x35000054,   # cbnz w20, done
    0x52800034,   # mov w20, #1
    'b',   # done: b after (back into the game's code)
    # orig:
    0x394ba114,   # ldrb w20, [x8, #0x2e8]
    'b',   # b after (back into the game's code)
]

def _fps_step(ctx):
    _stub(ctx, 0x94ed10, '14a14b39', _fps_target, 0x94ed14, 'vsyncs per frame n: 60 / the target fps (state +0) where nnMain reads the display settings byte; at target 0 the byte itself (2)')


def _frame_step_all(ctx):
    _frame_step(ctx)
    _fps_step(ctx)


FRAME_STEP = {'c7dab27f22acd2edfa334aeec30e5786': _frame_step_all}   # 2.2.0 (v917504) main

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open (cannot close yet, or left open on purpose); checked: what was checked on game files (else a judgement)
BINDING = [
    {'what': 'vsyncs per frame: 60 / the target fps where nnMain reads the display settings byte (frame-step stub)', 'now': 'build', 'goal': 'game', 'purpose': 'frame rate',
     'why': "the game's own constant, read once by nnMain; the launcher's Frame rate (fps_target) is the setting; a function-matched rule could carry it over an update",
     'kept': 'one registered build, 2.2.0; a rule is worth writing when another build appears',
     'checked': 'v917504 main on a MacBook Pro M5 Pro, macOS 27.2.1, 2026-11-28, headless and capped, a house and a gate scene: fps_target 60 frame p50 16.67 and 16.65 ms (mean p95 17.59 and 17.62 ms), time step 0.0164 to 0.0168 s; DM_FPS_TARGET=30 p50 33.36 and 33.36 ms (mean p95 34.46 and 34.55 ms), time step 0.0331 to 0.0336 s; a walk from the gate ends in the same place at 30 and 60; 0 [RED], 0 attachment-less'},
    {'what': "render size and shape: the display block's table, the window and layer size and the output clamp, from the render scale and the screen shape", 'now': 'build', 'goal': 'game',
     'purpose': 'rendering', 'why': "the game's own size constants; found on 2.2.0 only",
     'kept': "one registered build, 2.2.0; the render scale stops at 1.0 because the game's 298 MB render-target pool is full above it (README.md, Render scale above 1)",
     'checked': 'MacBook Pro M5 Pro, macOS 27.2.1, 2026-11-28, headless and capped, stock data: no setting gives a 1920x1080 layer, 13 render targets at 1600x900 and the game\'s FXAA; DM_SCREEN_ASPECT=1.6 a 1920x1200 layer (p50 16.67 ms); DM_RENDER_SCALE 0.5 and 0.75 in both shapes right (0 [RED], 0 attachment-less); 1.25 and above measured, the pool full at 16:10 1.25 and 16:9 1.5 (loader refuses above 1.0)'},
    {'what': 'camera settings: aspect 16/9 -> the screen shape and, unless DM_SCREEN_FOV=off, the vertical angle widened to keep 16:9\'s sides (routine called from the projection builder entry and the per-frame copy)', 'now': 'build', 'goal': 'game', 'purpose': 'rendering',
     'why': "the engine's own camera settings; changed at the source so culling and markers agree with the projection; a table keeps a widened angle from being widened twice", 'kept': 'one registered build, 2.2.0',
     'checked': 'MacBook Pro M5 Pro, macOS 27.2.1, 2026-11-28, headless: house, gate, the Pad and a conversation at 1920x1200 show the 16:9 picture\'s sides (0 px shift) with 60 more lines above and below, HUD, minimap and speech bubbles in place, 0 [RED]; frame p50 16.68 ms (house) and 16.68 ms (gate); DM_SCREEN_FOV=off equals the earlier picture; battles, moving-camera cutscenes and 3D models in menus not checked'},
]
