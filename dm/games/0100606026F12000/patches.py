# FINAL FANTASY RESONANCE (0100606026F12000): the rewriter's patches of this game's own builds (dm/tools/patch_nso.py, "Registered patches"). v65536 (1.0.1) main only.
# Screen shape (DM_SCREEN_ASPECT): a screen taller than 16:9, such as the iPhone Duo's inner screen (1920x1342 at 1.43, 1920x1350 at 1.422 with screen_aspect_step 2).
# Every stub is gated (see below): a 16:9 run executes the game's own instructions at every site. Where the picture size comes from, and what was checked: README.md, Screen shape.
import struct
from nso_asm import B, BL, ADRP, LDRX

# Everything below is GATED: a stub runs the game's own instructions unless the window-size globals (width 0x77c61a8, height
# 0x77c61b0, u32 in bss) hold a picture taller than 16:9 (16*H > 9*W). Only the host puts one there: under DM_SCREEN_ASPECT it
# adds the profile's screen_aspect_args (-ResX=1920 -ResY=<height>, game.tsv), which the startup code parses into those globals
# (main+0x13568 / +0x13594). Without it they hold the defaults 1280x720 and then the r.SetRes size 1920x1080, so a 16:9 run takes
# the original paths everywhere. (Cuts at the SetScreenResolution / object-default sites are not needed: probes showed none of those
# functions runs; the picture comes from the r.SetRes sink below.)
win_page, win_w, win_h = 0x77c6000, 0x1a8, 0x1b0
gengine = 0x8c29430                    # UEngine* GEngine (SetEnableWorldRendering's native main+0x2be5778 reads it)
get_world = 0x33b7ff8                  # UEngine::GetWorldFromContextObject(this, object, 1)
get_viewport = 0x3318d90               # UWorld::GetGameViewport(this)
set_anchors = 0x257152c                # UUserWidget::SetAnchorsInViewport(this, FAnchors in d0..d3)

def _b(frm, to): return B(frm, to)
def _bcond(frm, to, cond): return 0x54000000 | ((((to - frm) >> 2) & 0x7ffff) << 5) | cond
def _cbz(rt, frm, to, x=False): return (0xb4000000 if x else 0x34000000) | ((((to - frm) >> 2) & 0x7ffff) << 5) | rt
def _tbz0(rt, frm, to): return 0x36000000 | ((((to - frm) >> 2) & 0x3fff) << 5) | rt
def _ldrw(rt, rn, off): return 0xb9400000 | ((off // 4) << 10) | (rn << 5) | rt
def _strw(rt, rn, off): return 0xb9000000 | ((off // 4) << 10) | (rn << 5) | rt
cond_hs = 2

def _stub(ctx, site, orig_hex, body, why):
    """Assemble body(emit-helpers) into the patch area; branch there from site. body returns nothing; it must end by branching back."""
    ctx.site(site, orig_hex)
    start = ctx.here()
    words, labels, fixes = [], {}, []
    pc = [start]
    def emit(w): words.append(w); pc[0] += 4
    def here(): return pc[0]
    def label(n): labels[n] = pc[0]
    def ref(kind, n, *a): fixes.append((len(words), pc[0], kind, n, a)); emit(0)
    body(emit, here, label, ref)
    for i, frm, kind, n, a in fixes:
        to = labels[n]
        words[i] = {'b': lambda: B(frm, to), 'bhs': lambda: _bcond(frm, to, cond_hs), 'cbzw': lambda: _cbz(a[0], frm, to),
                    'cbzx': lambda: _cbz(a[0], frm, to, True), 'tbz0': lambda: _tbz0(a[0], frm, to)}[kind]()
    for w in words: ctx.emit(w)
    assert ctx.here() == pc[0]
    ctx.put(site, [B(site, start)], why)

def tall(emit, here, ref, ra, rb, not_tall):
    emit(ADRP(rb, here(), win_page)); emit(_ldrw(ra, rb, win_w)); emit(_ldrw(rb, rb, win_h))
    emit(0x0b000000 | (ra << 16) | (3 << 10) | (ra << 5) | ra)        # add wa, wa, wa, lsl #3     9*W
    emit(0x6b000000 | (rb << 16) | (4 << 10) | (ra << 5) | 31)        # cmp wa, wb, lsl #4         9*W vs 16*H
    ref('bhs', not_tall)                                              # b.hs: not taller than 16:9

# 1. The r.SetRes sink (FSystemResolution, main+0x33a74b0): parses the cvar string (0x33a6940) into X [x29+0x1c] / Y [x29+0x18] /
# window mode, stores GSystemResolution (0x8c29440) and hands (X, Y) to the window listeners (vtable +0x68 at 0x33a75e8 ->
# main+0x5250f0, which writes the window-size globals). A probe showed 1920x1080 arriving here at frame 5. When tall, the parsed Y
# becomes X*H/W (1920 -> 1342 at 1.43), so the listeners write the same tall size back and the gate stays on; the rest runs as written.
def sink(emit, here, label, ref):
    emit(0xb9400fe8)                                   # ldr w8,[sp,#0xc]          the original instruction
    tall(emit, here, ref, 10, 11, 'back')
    ref('cbzw', 'back', 10)                            # cbz w10,back              (W = 0: leave it)
    emit(_ldrw(12, 29, 0x1c))                          # ldr w12,[x29,#0x1c]       X
    emit(0x1b007c00 | (11 << 16) | (12 << 5) | 12)     # mul w12,w12,w11           X*H
    emit(0x0b000000 | (12 << 16) | (3 << 10) | (12 << 5) | 12)   # add w12,w12,w12,lsl #3   9*X*H (w10 holds 9*W after the check)
    emit(0x1ac00800 | (10 << 16) | (12 << 5) | 12)     # udiv w12,w12,w10          9*X*H / 9*W = X*H/W
    emit(_strw(12, 29, 0x18))                          # str w12,[x29,#0x18]       Y
    label('back'); emit(B(here(), 0x33a7520))

# 2. FMinimalViewInfo::CalculateProjectionMatrixGivenViewRectangle (main+0x293213c; x0 view info (x20), w1 axis constraint (w21)).
# bConstrainAspectRatio is view+0x68 bit 0 (reflection params 0x6aaa378, setter 0x1f5c988); +0x64/+0x60 the axis-override
# bool/value. When tall: skip the constrained (letterboxed) path and use Maintain-X FOV, so
# the taller frame shows more above and below. x11/x12 are not read anywhere after these sites.
def proj_constrain(emit, here, label, ref):
    ref('tbz0', 'go', 8)                               # tbz w8,#0,go              not constrained: as written
    tall(emit, here, ref, 11, 12, 'con')
    label('go'); emit(B(here(), 0x2932190))
    label('con'); emit(B(here(), 0x29321e8))           # the original tbnz target

def proj_axis(emit, here, label, ref):
    emit(0x1a8b02aa)                                   # csel w10,w21,w11,eq       the original instruction
    tall(emit, here, ref, 11, 12, 'back')
    emit(0x5280002a)                                   # mov w10,#1                EAspectRatioAxisConstraint Maintain X FOV
    label('back'); emit(B(here(), 0x29321b8))

# 3. Movies. The CRI Mana movies play in a UMG widget the game makes full screen: CreateMovieScreen (UFunction exec
# main+0x3fa6354 -> main+0x4383f38) creates it, keeps it at this+0x30 (m_pMovieScreen) and calls UUserWidget::AddToViewport(widget, 0)
# (main+0x25671e0), whose default anchors (0,0)-(1,1) stretched the 16:9 movie 1.244x at 1920x1344. When tall, after that call the
# widget's viewport anchors become a centred full-width 16:9 band (SetAnchorsInViewport; the band is (9/16)/0.7 of the height, the
# shape of 1920x1344 at 1.43; at 1920x1350 the band is 0.4 % taller than 16:9) and the 3D world stops rendering (UGameplayStatics::SetEnableWorldRendering(false), as its
# inlined native main+0x2be5778 does: GEngine->GetWorldFromContextObject(widget)->GetGameViewport() +0x6c bit 1,
# bDisableWorldRendering), so the strips above and below are black instead of the scene behind. RemoveMovieScreen (exec
# main+0x3fa63d4 -> main+0x4384018) turns world rendering back on after it removes the widget. x0-x17/d0-d7 are free at both sites
# (each function returns next; x19 = this survives the calls).
movie_band_top = (1.0 - (9.0 / 16.0) / 0.7) / 2.0

def world_rendering(emit, here, label, ref, disable, done):
    emit(ADRP(8, here(), gengine & ~0xfff)); emit(LDRX(0, 8, (gengine & 0xfff) // 8))   # GEngine
    emit(0xf9401a61)                                   # ldr x1,[x19,#0x30]        the movie widget
    emit(0x52800022)                                   # mov w2,#1
    emit(BL(here(), get_world)); ref('cbzx', done, 0)
    emit(BL(here(), get_viewport)); ref('cbzx', done, 0)
    emit(0x3941b009)                                   # ldrb w9,[x0,#0x6c]
    emit(0x321f0129 if disable else 0x121e7929)        # orr w9,w9,#2 / and w9,w9,#~2   bDisableWorldRendering
    emit(0x3901b009)                                   # strb w9,[x0,#0x6c]

def movie_create(emit, here, label, ref):
    tall(emit, here, ref, 9, 10, 'orig')
    emit(0xf9401a60)                                   # ldr x0,[x19,#0x30]        the movie screen widget
    ref('cbzx', 'orig', 0)
    emit(0x2f00e400)                                   # movi d0,#0                Minimum.X
    for v, r in ((movie_band_top, 1), (1.0 - movie_band_top, 3)):   # d1 Minimum.Y, d3 Maximum.Y via x9
        lo, hi = struct.unpack('<II', struct.pack('<d', v))
        emit(0xd2800009 | ((lo & 0xffff) << 5)); emit(0xf2a00009 | ((lo >> 16) << 5))
        emit(0xf2c00009 | ((hi & 0xffff) << 5)); emit(0xf2e00009 | ((hi >> 16) << 5))
        emit(0x9e670120 | r)                           # fmov dR,x9
    emit(0x1e6e1002)                                   # fmov d2,#1.0              Maximum.X
    emit(BL(here(), set_anchors))
    world_rendering(emit, here, label, ref, True, 'orig')
    label('orig'); emit(0xf9401a60)                    # ldr x0,[x19,#0x30]        the original instruction
    emit(B(here(), 0x4384008))

def movie_remove(emit, here, label, ref):
    tall(emit, here, ref, 9, 10, 'orig')
    world_rendering(emit, here, label, ref, False, 'orig')
    label('orig'); emit(0xf9001a7f)                    # str xzr,[x19,#0x30]       the original instruction
    emit(B(here(), 0x4384048))

# 4. Safety net: world rendering also comes back on at every world start. RemoveMovieScreen skips its body (and the stub
# above) when m_pMovieScreen is null or pending kill (main+0x438402c cbz / +0x4384034 tbnz #30), and the native end-of-movie path
# main+0x42764d0.. reaches it only past five validity checks, so a movie dropped another way (level travel, a widget already
# collected) would leave bDisableWorldRendering set on the persistent UGameViewportClient. UWorld::BeginPlay (main+0x331a660, called
# from LoadMap main+0x33be104 and main+0x3321fb4) is hooked after its prologue at `mov x19,x0` (x0 = the world; x30 is saved, and
# the next instruction is a call, so x0-x17 are free): when tall, GetGameViewport(world) +0x6c bit 1 is cleared. The game's own
# loading screen (main+0x3cce150) also writes that bit; it hides with it clear.
def world_begin(emit, here, label, ref):
    emit(0xaa0003f3)                                   # mov x19,x0                the original instruction
    tall(emit, here, ref, 9, 10, 'back')
    emit(BL(here(), get_viewport)); ref('cbzx', 'back', 0)
    emit(0x3941b009)                                   # ldrb w9,[x0,#0x6c]
    emit(0x121e7929)                                   # and w9,w9,#~2             bDisableWorldRendering off
    emit(0x3901b009)                                   # strb w9,[x0,#0x6c]
    label('back'); emit(0xaa1303e0)                    # mov x0,x19                the world again
    emit(B(here(), 0x331a67c))

def screen_shape(ctx):
    _stub(ctx, 0x33a751c, 'e80f40b9', sink, 'FFR r.SetRes sink: when taller than 16:9, Y = X*H/W of the window globals (gated)')
    _stub(ctx, 0x293218c, 'e8020037', proj_constrain, 'FFR projection: when taller than 16:9, ignore bConstrainAspectRatio (gated)')
    _stub(ctx, 0x29321b4, 'aa028b1a', proj_axis, 'FFR projection: when taller than 16:9, Maintain-X FOV (gated)')
    _stub(ctx, 0x4384004, '601a40f9', movie_create, 'FFR CreateMovieScreen: when taller than 16:9, 16:9 band anchors + world rendering off (gated)')
    _stub(ctx, 0x4384044, '7f1a00f9', movie_remove, 'FFR RemoveMovieScreen: when taller than 16:9, world rendering back on (gated)')
    _stub(ctx, 0x331a678, 'f30300aa', world_begin, 'FFR UWorld::BeginPlay: when taller than 16:9, world rendering back on (safety net, gated)')

STUBS = {'84e182f72ee1da4f477804bd05b54c15': screen_shape}
# The launcher's Picture shape row (dm/games/settings.tsv, condition fixups:SCREEN_ASPECT) shows only for a build whose main.fixups.tsv
# lists the capability; FFR has no frame step to declare it through ctx.capabilities, so it is listed here (metadata only, no code)
CAPABILITIES = {'84e182f72ee1da4f477804bd05b54c15': ('SCREEN_ASPECT',)}

BINDING = [
    {'what': 'screen shape: the r.SetRes height, the projection and the movie band (DM_SCREEN_ASPECT)', 'now': 'build', 'goal': 'game', 'purpose': 'rendering',
     'why': "the height is the host's (game arguments), but where the game takes its render size, its cameras and its movie widget is this build's code",
     'blocked': 'the stubs have no function-matched form yet',
     'checked': 'v65536 main disassembled at each site; gated on the window-size globals the host sets under DM_SCREEN_ASPECT; Mac runs at 1.43, 1.422 and 16:9 (2026-12)'},
]
