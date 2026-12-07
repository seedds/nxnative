# Assassin's Creed III Remastered (01007F600B134000): the rewriter's patches of this game's own builds. dm/tools/patch_nso.py loads every
# profile's patches.py and applies those of a module's NSO build ID; CUTS as described there ("Registered patches"). The folder packs two
# games: AC III (nro0) and Liberation (nro1).
#
# Liberation's 63 fps ceiling. In SystemLoop::UpdateSystemClock (nro1+0xfc5800) the mode-2 arm (ldr w8,[x19,#0x94]; cmp w8,#2; b.ne) takes
# the next-tick deadline as now + frame period x the CPU tick frequency and stores it at [SystemLoop+0x70]. Its frame period is this
# constant, 15.6666 ms (float 0x417AAA64), loaded by the adrp/ldr pair at nro1+0xfc5870/0xfc5874 from nro1+0x7751288 and referenced by no
# other instruction pair in the module: 1000 / 15.6666 = 63.83 fps, exactly the ~63 observed with every host frame-rate setting.
# 2.0 ms (0x40000000) puts the deadline at 500 fps, past anything the host presents, so the engine's deadline never binds before the
# host's pacer and the launcher's 60 / 120 / Uncapped setting decides the rate. The simulation step is computed from measured elapsed CPU
# ticks, not from this constant, so game speed and Liberation's fixed 24 fps ExoticEagle state are unchanged, and 30 and 60 fps stay as
# they were. AC III (nro0, build 498a4cdf...) has a different mode-2 arm (min(elapsed, max) at nro0+0xf9f884) and holds no occurrence of
# 0x417AAA64, so it is untouched.
CUTS = {
    'a969763cd820d79a6cce031b323261e1': [   # Liberation, nro1
        (0x7751288, '64aa7a41', '00000040',
         'Liberation SystemLoop::UpdateSystemClock (nro1+0xfc5800): mode-2 frame period 15.6666 ms (63.83 fps) -> 2.0 ms (500 fps), so the host pacer sets the rate'),
    ],
}
# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding
# now, the loosest it could have (goal), purpose, why; blocked or kept: why the gap stays open
BINDING = [
    {'what': "Liberation's 15.6666 ms mode-2 frame period, cut to 2.0 ms", 'now': 'build', 'goal': 'game', 'purpose': 'frame rate',
     'why': "the period is a float constant this build of SystemLoop::UpdateSystemClock loads by address; a function match on that routine could find it in another update of this title",
     'blocked': "no MATCH_CUTS fingerprint for the routine yet, and AC III (nro0) does not share the code"},
]
