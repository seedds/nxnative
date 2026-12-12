# Crysis Remastered (0100E66010ADE000): the rewriter's patches of this game's own builds. dm/tools/patch_nso.py loads every profile's patches.py and applies those of a module's NSO build ID;
# CUTS as described there ("Registered patches"). Patches of Nintendo SDK module builds are in dm/tools/sdk_patches.py
CUTS = {
  # 1.8.0 (v524288) main: the render thread sleeps until a frame has lasted its minimum frame time (main+0x284d2cc..f4), a float its constructor sets to 0.022 s: 45 fps at most,
  # whatever sys_maxfps says. 0.008 s leaves the cap to sys_maxfps. The game's own configs set sys_maxfps = 30 (engine/config/console.cfg and console_nx.cfg), under which a frame
  # already lasts 33 ms and this cut changes nothing: the game runs at 30 fps until a config overlay raises sys_maxfps (the game note's "Frame rate")
  '45ce2b6625a3577162a1015d9f358ab6': [
    (0x2847f48, '082b8752', 'e84d8252', 'render thread minimum frame time 0.022 s → 0.008 s (mov w8, low half)'),
    (0x2847f4c, '8896a772', '6880a772', 'render thread minimum frame time 0.022 s → 0.008 s (movk w8, high half)'),
  ],
}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open (cannot close yet, or left open on purpose); checked: what was checked on game files (else a judgement)
BINDING = [
    {'what': 'render thread minimum frame time 0.022 s → 0.008 s (a 45 fps limit beside sys_maxfps)', 'now': 'build', 'goal': 'game', 'purpose': 'frame rate',
     'checked': '1.8.0 (v524288) main on the Mac, 2026-12-12: with sys_maxfps raised to 60 by a local config overlay the first level held 60 fps (frame p50 16.67 ms); the stock configs keep 30 fps',
     'why': "the engine's own render-thread limiter constant, set in a constructor; a function-matched rule could carry it over the game's updates"},
]
