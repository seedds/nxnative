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
drs_site = 0x214


def dynamic_resolution(ctx):
    site = ctx.base + drs_site
    ctx.site(site, 'c0035fd6')   # ret
    start = ctx.here(); ctx.emit(ADRP(16, ctx.here(), ctx.state))
    for w in drs_level: ctx.emit(w)
    ctx.put(site, [B(site, start)], 'dynamic resolution: the tier the level function asks for, -1 (none, full resolution) unless state +0x40 (DM_DYNAMIC_RESOLUTION) lets the game\'s own answer through')
    ctx.capabilities.add('DYNAMIC_RESOLUTION')


MATCH_FRAME_STEP = {'main': [
    {'name': 'dynamic resolution', 'size': 0x3bc, 'fingerprints': ['325b197a1019d34c7c489e7d263c76330b2b476d31fc2dbe145cdd906063239c'], 'stub': dynamic_resolution},   # 1.4.3 main+0x6b90c0
]}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open (cannot close yet, or left open on purpose); checked: what was checked on game files (else a judgement)
BINDING = [
    {'what': 'dynamic resolution: full size, or the game\'s own tiers (DM_DYNAMIC_RESOLUTION)', 'now': 'game', 'goal': 'game', 'purpose': 'rendering',
     'why': "the game's own dynamic-resolution level function, found by its function's fingerprint on any build that keeps the function; the Switch 1 edition's controller is the "
            "same code built for another target and has other fingerprints",
     'checked': '1.4.3 main: one function with this fingerprint (main+0x6b90c0, 0x3bc bytes, a leaf, its two callers in the controller main+0x6b8580); its two rets and the free '
                'x16 / x17 read by disassembly, the controller matched to the Switch 1 one (1.4.3 main+0x584300) by its tier counters and epilogue; on the title screen, read with DM_PROBE '
                'after the controller: off, the applied and the controller\'s own scale 1.0 on every controller call and the scene at 2560x1440 in every sample; on, the game\'s 0.9 window '
                'back (2026-12-06); the stub run on ARM64 in test_totk_sw2_drs.py'},
]
