# Crysis Remastered (0100E66010ADE000): the rewriter's patches of this game's own builds. dm/tools/patch_nso.py loads every profile's patches.py and applies those of a module's NSO build ID;
# CUTS as described there ("Registered patches"). Patches of Nintendo SDK module builds are in dm/tools/sdk_patches.py
CUTS = {
  # 1.8.0 (v524288) main: the render thread sleeps until a frame has lasted its minimum frame time (main+0x284d2cc..f4), a float its constructor sets to 0.022 s: 45 fps at most,
  # whatever sys_maxfps says. 0.008 s leaves the cap to sys_maxfps. The game's own configs set sys_maxfps = 30 (engine/config/console.cfg and console_nx.cfg), under which a frame
  # already lasts 33 ms and this cut changes nothing: the game runs at 30 fps until a config overlay raises sys_maxfps (the game note's "Frame rate")
  '45ce2b6625a3577162a1015d9f358ab6': [
    (0x2847f48, '082b8752', 'e84d8252', 'render thread minimum frame time 0.022 s → 0.008 s (mov w8, low half)'),
    (0x2847f4c, '8896a772', '6880a772', 'render thread minimum frame time 0.022 s → 0.008 s (movk w8, high half)'),
    # Render size 1920x1200, fixed: every size the game renders and presents at, each a constant in its code or data (the game note's "Render size"). The game picks a render
    # height of 720 or 900 from a flag byte at start (main+0x2844290..a8: mov w8,#900; mov w9,#720; csel) and again in a callback on a mode change (main+0x2835d50..5c), takes
    # the width from it (main+0x283b07c: 1152 for 720, else 1440) and makes its swap chain textures 1440x900 at three sites. All of them become 1920x1200, the 16:10 shape of
    # the game's own sizes, whichever height the flag picks. Always on for this build: static cuts, not a stub that reads the host's render scale (state +0x10,
    # DM_RENDER_SCALE), which is how Hades II raises its size; the game note says why
    (0x2844298, '88708052', '08968052', 'render height at start: 900 → 1200 (mov w8)'),
    (0x28442a0, '095a8052', '09968052', 'render height at start: 720 → 1200 (mov w9)'),
    (0x2835d54, '085a8052', '08968052', 'render height on a mode change: 720 → 1200 (mov w8)'),
    (0x2835d58, '89708052', '09968052', 'render height on a mode change: 900 → 1200 (mov w9)'),
    (0x283b080, '08b48052', '08f08052', 'render width for a height other than 720: 1440 → 1920 (mov w8)'),
    (0x2849540, '14b48052', '14f08052', 'swap chain width 1440 → 1920 (mov w20)'),
    (0x2849544, '97708052', '17968052', 'swap chain height 900 → 1200 (mov w23)'),
    (0x2849a3c, '01b48052', '01f08052', 'swap chain width 1440 → 1920 (mov w1)'),
    (0x2849a40, '82708052', '02968052', 'swap chain height 900 → 1200 (mov w2)'),
    (0x2849c00, '01b48052', '01f08052', 'swap chain width 1440 → 1920 (mov w1)'),
    (0x2849c04, '82708052', '02968052', 'swap chain height 900 → 1200 (mov w2)'),
    # The 3D targets take their size from a table of 16 sizes in main's data (main+0x2d33878, {u32 width, u32 height}: 1440x900 down to 640x400), through a ladder of compares
    # on the render height (main+0x283b198..2d4) that gives the entry's index. A height the ladder does not know leaves the 3D targets at the size they had: with the rows above
    # alone the output was 1920x1200 with 1440x900 3D targets and the menu 1440x900 inside black bars. So entry 0 becomes 1920x1200, and the compare that selects it takes 1200
    (0x2d33878, 'a005000084030000', '80070000b0040000', 'size table entry 0: 1440x900 → 1920x1200 (data)'),
    (0x283b284, '5f110e71', '5fc11271', 'size table lookup: height 1200, not 900, selects entry 0 (cmp w10)'),
  ],
}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open (cannot close yet, or left open on purpose); checked: what was checked on game files (else a judgement)
BINDING = [
    {'what': 'render thread minimum frame time 0.022 s → 0.008 s (a 45 fps limit beside sys_maxfps)', 'now': 'build', 'goal': 'game', 'purpose': 'frame rate',
     'checked': '1.8.0 (v524288) main on the Mac, 2026-12-12: with sys_maxfps raised to 60 by a local config overlay the first level held 60 fps (frame p50 16.67 ms); the stock configs keep 30 fps',
     'why': "the engine's own render-thread limiter constant, set in a constructor; a function-matched rule could carry it over the game's updates"},
    {'what': 'render size 1920x1200 (render height and width, swap chain, the 3D targets\' size table and its lookup)', 'now': 'build', 'goal': 'game', 'purpose': 'rendering',
     'checked': '1.8.0 (v524288) main: the 13 rows\' original bytes read from the unpatched main, and on the Mac, 2026-12-12, in the first level: 105 targets of 1920x1200 in a pass '
                'dump (960x600, 480x300 and 240x150 below them), menu and HUD over the whole frame, frame p50 16.66 ms with the 60 fps limits lifted, no [RED] line',
     'why': "the game's own size constants in its code and one table in its data; a stub that sizes them by the host's render scale (DM_RENDER_SCALE, as Hades II's does) would let "
            'the player choose and could be found by function match on the game\'s updates: not written, because it could not be run where this change was prepared'},
]
