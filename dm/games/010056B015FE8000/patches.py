# NieR:Automata (010056B015FE8000): patches of this game's own builds, keyed by NSO build ID.
# The rewriter asserts each original byte sequence before applying a CUTS entry.
CUTS = {
  # 1.0.3 (v131072) main: dynamic resolution compares measured frame cost with 45 / 32.01 / 30 ms thresholds for the Switch's 30 fps target.
  # At 60 fps use 1.35 / 0.9603 / 0.9 times 1000/60 ms: 22.5 / 16.005 / 15 ms. These are the four sites verified by FPSLocker Warehouse:
  # https://github.com/masagrator/FPSLocker-Warehouse/blob/v4/SaltySD/plugins/FPSLocker/patches/010056B015FE8000/3C10EC35C5EF4C36.yaml
  # Keep the instruction sequence and replace its constants directly; the profile's present_interval display supplies the 60 Hz presentation target.
  # The game clock already measures elapsed time at 60 ticks per second (main+0x8fc7a8); it needs no frame-step rewrite.
  # 120 fps (fps_max in game.tsv; the player's Frame rate picks it): the clock turns the time an update took into a continuous step of 60 Hz frames and clamps it to at least
  # one frame, so above 60 presents a second every update would carry a whole frame and the game would run fast. The floor is two instructions at main+0x8fc858: the
  # comparison's 1.0 and, for an update below it, the 1.0 the code stores (main+0x8fc86c; found at run time: with only the comparison cut, 120 fps ran 15 % fast). Both
  # become a quarter of a frame: an update at 120 fps carries the half frame it took, at 60 fps one and at 30 fps two, and an update that comes early keeps its own time
  # down to 4.17 ms (a floor of half a frame raised the 14 % of updates under 8.33 ms and ran the game 1 % fast). The tick itself (the 60.0 at main+0x5915e0) stays:
  # every consumer's delta is in 60 Hz frames.
  '3c10ec35c5ef4c3686b4053afb0e58e7': [
    (0x591198, '20008052', '00008052', '60 FPS present interval mode: 1 -> 0'),
    (0x9bad68, '41008052', '21008052', '60 FPS NVN present interval: 2 -> 1'),
    (0x9bf528, 'ac9999528cd9a772', '0c0080520cf0a772', 'handheld lower bound follows preset minimum'),
    (0x9bf534, 'cc648a52aceaa772', '0c0080520cf0a772', 'docked lower bound follows preset minimum'),
    (0x9bf434, '8c46a8528301271e', '8c36a8528301271e', 'dynamic resolution: bad frame cost 45 -> 22.5 ms at 60 fps'),
    (0x9bf484, 'ac4781520c40a872', 'ac4781520c30a872', 'dynamic resolution: optimal frame cost 32.01 -> 16.005 ms at 60 fps (first load)'),
    (0x9bf4d4, 'ac4781520c40a87283cc201e8001271e', 'ac4781520c30a87283cc201e8001271e', 'dynamic resolution: optimal frame cost 32.01 -> 16.005 ms at 60 fps (second load)'),
    (0x9bf4f8, '00d0271e', '00d0251e', 'dynamic resolution: good frame cost 30 -> 15 ms at 60 fps'),
    (0x8fc858, '01102e1e', '01102a1e', 'game clock floor: the comparison, 1 -> 0.25 of a 60 Hz frame an update (120 fps steps half a frame)'),
    (0x8fc86c, '08f0a752', '08d0a752', 'game clock floor: the step stored below it, 1.0 -> 0.25 (the same floor)'),
  ],
}

# Offered only for the verified rewrite with native scale/UV publication intact.
CAPABILITIES = {"3c10ec35c5ef4c3686b4053afb0e58e7": ("DYNAMIC_RESOLUTION",)}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open (cannot close yet, or left open on purpose); checked: what was checked on game files (else a judgement)
BINDING = [
    {'what': '60 fps intervals, dynamic-resolution constants and the game clock\'s floor', 'now': 'build', 'goal': 'game', 'purpose': 'frame rate',
     'checked': "both releases' mains, where the host's rows for them were found; the global main's sites mapped into ASTRAL CHAIN and Bayonetta 1-3 (2026-11-09); the floor's two instructions read in the global main at main+0x8fc858 and main+0x8fc86c (2026-12-11)",
     'why': "the game's own constants; the Asian release's function is the global one's 0x13c0 further on, so one function-matched rule could serve both releases. No PlatinumGames sibling shares the code: none of its sites has an exact match in ASTRAL CHAIN or Bayonetta 1-3 (nso_fnmap, 2026-11-09)",
     'kept': "1.0.3 (v131072) is the newest update of both releases and likely their last: a function match would serve no other build; the rewriter would also need matched rules that write fixups and declare capabilities, a new mechanism (2026-11-09)"},
]
