# The Legend of Zelda: Tears of the Kingdom – Nintendo Switch 2 Edition (0400F2C0115B6001): the rewriter's patches of this game's own code. dm/tools/patch_nso.py loads every
# profile's patches.py; MATCH_FRAME_STEP as described there ("Registered patches")
from nso_asm import ADRP, B

# The game's dynamic resolution. Once a frame its controller (main+0x6b8580, 1.4.3) asks a level function (main+0x6b90c0, a leaf; its only two callers are in the controller) which
# tier of the 3D scene's size its cost input calls for: w0 = a tier index, or -1 for none (full size, the answer on almost every frame). The controller steps its tier
# toward that answer and returns the tier's scale, which its caller applies to the scene. It is the Switch 1 edition's controller (1.4.3 main+0x584300) built for Switch 2: the
# same tier counters at +0x140..+0x144 and marks at +0x134 / +0x138. The level function leaves by two rets: +0x21c after mov w0,#-1, and +0x214 with the tier it computed. The
# stub at +0x214 keeps that answer when the launcher's Dynamic resolution is on (state +0x40 = 1, DM_DYNAMIC_RESOLUTION, written by the loader) and answers -1 otherwise, so the
# controller stays at full size with its own state consistent: off by default, as in Ocarina of Time (whose stub also answers its level function) and NieR:Automata. The function
# still runs whole, its stores included. x16 / x17 and the flags are free at a return (both callers set the flags before they test them). This rule is the profile's one
# frame-step rule: a later frame step or render scale for this game goes into it (others)
drs_level = (   # after the ADRP of the state page into x16
    0xb9404211,   # ldr w17,[x16,#0x40]    DM_DYNAMIC_RESOLUTION (1 = the game's own tiers)
    0x35000051,   # cbnz w17,+2            on: return the tier the function computed
    0x12800000,   # mov w0,#-1             off: no tier, full size
    0xd65f03c0)   # ret
# With the render scale below (when its function matched): under a host render scale below 1.0 (state +0x10, float bits in 1..0x3f7fffff) the level function answers -1 too,
# so the game's tiers do not multiply into a fixed scale (Ocarina of Time's render scale holds its level the same way). x16 is free at a return
drs_level_guarded = (   # after the ADRP of the state page into x16
    0xb9404211,   # ldr w17,[x16,#0x40]    DM_DYNAMIC_RESOLUTION
    0x340000f1,   # cbz w17,off (+7)       off: no tier
    0xb9401211,   # ldr w17,[x16,#0x10]    the host render scale's bits (0 = unset)
    0x34000091,   # cbz w17,keep (+4)
    0x52a7f010,   # mov w16,#0x3f800000    1.0
    0x6b10023f,   # cmp w17,w16
    0x54000043,   # b.lo off (+2)          a scale below 1.0: no tier
    0xd65f03c0,   # keep: ret              the tier the function computed
    0x12800000,   # off: mov w0,#-1
    0xd65f03c0)   # ret
drs_site = 0x214

# Render scale (DM_RENDER_SCALE, state +0x10, a float the loader writes: 1.0 by default, 0.5 to 1.0). The controller's caller turns the returned scale into +0xe1c and copies it into
# every view's scale (+0x3c30 / +0x3c34 of its entry, main+0x6b6eac). The view-size function (main+0x868214, 1.4.3, 0x200 bytes, one caller) sizes a view as the screen's size times
# that scale (fmul s0,s2,s4 at +0xa4, fmul s1,s3,s5 at +0xb0), clamps it to 8..16384 and floors it to the view's alignment: the same function the Switch 1 edition's render scale
# multiplies in. The stub runs the two multiplies, multiplies both extents by the host's scale when it is above 0, and runs the two instructions between them (fmov s6,#8.0; fmov
# s4,w8: w8 holds 16384.0 from +0xa0), then returns to +0xb4. x9 is free there (loaded again at +0xbc) and the flags are set again by the fcmp after it. The dynamic-resolution path
# (x7 set) and the path back from +0x1bc pass through +0xa4 too; the 8x8 size of a view switched off does not. The path through main+0x2930870 cannot run in 1.4.3: the call before it (main+0x2930868) returns 0, and its test then goes back to +0x9c.
# 1.0, the default, multiplies by 1.0: the game's own size, bit for bit
rs_view = (   # after the ADRP of the state page into x9; a B back to +0xb4 follows
    0x1e240840,   # fmul s0,s2,s4          (original +0xa4) width x the view's scale
    0x1e250861,   # fmul s1,s3,s5          (original +0xb0) height x the view's scale
    0xbd401126,   # ldr s6,[x9,#0x10]      the host render scale
    0x1e2020c8,   # fcmp s6,#0.0
    0x5400006d,   # b.le skip (+3)         not set (or NaN)
    0x1e260800,   # fmul s0,s0,s6
    0x1e260821,   # fmul s1,s1,s6
    0x1e241006,   # skip: fmov s6,#8.0     (original +0xa8)
    0x1e270104)   # fmov s4,w8             (original +0xac) 16384.0
rs_site, rs_back = 0xa4, 0xb4
# The view-size function's other factor (with x7 set, main+0x868354: an entry's +0x28 of a second dynamic-resolution controller, the sub-structure at +0x58 of the
# singleton created at main+0x94c0c8) needs no hold: its init (main+0x94ce8c) clears its enable bit (+0x1c = 0x804), no code that sets it was found, and the updater adjusts the
# factor only with that bit set (main+0x2b22b8), so the factor should stay at its initial 1.0 and the path not run (the same on Switch 1); its probe never fired in play


def dynamic_resolution(ctx):
    site = ctx.base + drs_site
    ctx.site(site, 'c0035fd6')   # ret
    view = ctx.others.get('render scale')
    start = ctx.here(); ctx.emit(ADRP(16, ctx.here(), ctx.state))
    for w in (drs_level_guarded if view is not None else drs_level): ctx.emit(w)
    why = ('dynamic resolution: the tier the level function asks for, -1 (none, full resolution) unless state +0x40 (DM_DYNAMIC_RESOLUTION) lets the game\'s own answer through'
           + (', and -1 under a render scale below 1.0' if view is not None else ''))
    ctx.put(site, [B(site, start)], why)
    ctx.capabilities.add('DYNAMIC_RESOLUTION')


def render_scale(ctx):
    view = ctx.others.get('render scale')
    if view is None: return   # the view-size function did not match in this build (a red line from the locator): no render scale
    site = view + rs_site
    ctx.site(site, '4008241e0610241e0401271e6108251e')   # fmul s0,s2,s4; fmov s6,#8.0; fmov s4,w8; fmul s1,s3,s5
    start = ctx.here(); ctx.emit(ADRP(9, ctx.here(), ctx.state))
    for w in rs_view: ctx.emit(w)
    ctx.emit(B(ctx.here(), view + rs_back))
    ctx.put(site, [B(site, start)], 'render scale: each view\'s size x the host render scale (state +0x10, 1.0 = the game\'s own size)')
    ctx.render_scale = 1


def stub(ctx):   # the rule's stubs: the level function's answer, then the views' size
    dynamic_resolution(ctx)
    render_scale(ctx)


MATCH_FRAME_STEP = {'main': [
    {'name': 'dynamic resolution and render scale', 'size': 0x3bc, 'fingerprints': ['325b197a1019d34c7c489e7d263c76330b2b476d31fc2dbe145cdd906063239c'], 'stub': stub,   # 1.4.3 main+0x6b90c0
     'others': {'render scale': {'size': 0x200, 'fingerprints': ['90b0b76045273c57fe4f708a08eb38a68337fce962272ca0a48a8bf65d62a329']}}},   # main+0x868214, the view-size function
]}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open (cannot close yet, or left open on purpose); checked: what was checked on game files (else a judgement)
BINDING = [
    {'what': 'render scale: the 3D views at a fraction of the game\'s own size (DM_RENDER_SCALE)', 'now': 'game', 'goal': 'game', 'purpose': 'rendering',
     'why': "the game's own view-size function, found by its function's fingerprint on any build that keeps it, as the dynamic-resolution rule's other function; the level "
            "function's stub above answers no tier under a scale below 1.0",
     'checked': '1.4.3 main: one function with this fingerprint (main+0x868214, 0x200 bytes, one caller main+0x8680e8); the two multiplies at +0xa4 / +0xb0, the paths through them, '
                'x9 free and the fill of the views\' scale from the caller\'s +0xe1c (main+0x6b6eac) read by disassembly; on the title screen at 1.0 / 0.75 / 0.5 docked the scene at '
                '2560x1440 / 1920x1080 / 1280x720 in every sample and handheld 1920x1080 / 1440x808 at 1.0 / 0.75, the HUD canvas and the swap chain unchanged, the controller\'s '
                'scale 1.0 at 0.75 with Dynamic resolution on (2026-12-07); both stubs run on ARM64 in test_totk_sw2_render_scale.py'},
    {'what': 'dynamic resolution: full size, or the game\'s own tiers (DM_DYNAMIC_RESOLUTION)', 'now': 'game', 'goal': 'game', 'purpose': 'rendering',
     'why': "the game's own dynamic-resolution level function, found by its function's fingerprint on any build that keeps the function; the Switch 1 edition's controller is the "
            "same code built for another target and has other fingerprints",
     'checked': '1.4.3 main: one function with this fingerprint (main+0x6b90c0, 0x3bc bytes, a leaf, its two callers in the controller main+0x6b8580); its two rets and the free '
                'x16 / x17 read by disassembly, the controller matched to the Switch 1 one (1.4.3 main+0x584300) by its tier counters and epilogue; on the title screen, read with DM_PROBE '
                'after the controller: off, the applied and the controller\'s own scale 1.0 on every controller call and the scene at 2560x1440 in every sample; on, the game\'s 0.9 window '
                'back (2026-12-06); the stub run on ARM64 in test_totk_sw2_drs.py'},
]
