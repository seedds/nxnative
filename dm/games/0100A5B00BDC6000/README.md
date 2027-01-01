# FINAL FANTASY VII (`0100A5B00BDC6000`)

Update 1.0.3_5 (v393216), BaseEngine, Nintendo SDK 7.3.2. The game renders with OpenGL ES 3.2 through EGL. The Mac development build reaches the train-platform field and its first dialogue.

## Files and rendering

- The host loads `main`, the NintendoSDK_movie module (`subsdk2`) and `sdk`. The host supplies EGL and GL. It translates the 17 loose GLSL files in `ff7/shaders` and the embedded sources in `main` into a library of 22 shader entries.
- **Resolved: missing font and loading icon.** BaseEngine lowercases each path before its case-sensitive RomFS lookup. The file-open trace showed a request for `tbgopro_regular.fnt`, while the archive stores `TBGoPro_Regular.fnt`. The matching atlas and `doingSomethingIcon.png` are the only other mixed-case paths in the base and update manifests. The first battle also requires the normalizer: both the stock and 60 FPS builds crashed when the prior blanket case patch let `BATTLE/scene.bin` reach RomFS as written. The profile now bypasses normalization only for the three exact mixed-case paths, so the battle file resolves to `battle/scene.bin`. The normalizer is function-matched on 1.0.3_5 and 1.0.0.
- **Resolved: hq4x pipeline error.** The game's upscale shader writes fragment depth while drawing to a framebuffer with no depth attachment. The shared OpenGL layer now selects the correct Metal specialization. See [OpenGL fragment depth in a framebuffer without depth](../../../docs/reference/rendering.md#opengl-fragment-depth-in-a-framebuffer-without-depth).

## Mac testing

On an Apple M6 Mac mini running macOS 27.2.1, the development host booted from a fresh scratch save. The title menu, New Game controls screen, opening movie, train platform and first dialogue rendered correctly at 1280×720, with zero `[RED]` lines and no audio underruns in the measured callback windows. The game ran with its own frame pacing.

| Scene | Measured FPS |
|---|---:|
| Title menu | 60.0 |
| Opening movie | 15.0 |
| Train-platform field | ~30 |

Rates are calculated from 300-frame intervals between host swap counters. The opening H.264 video is encoded at 15 fps. The stock FPS sample ends at the first dialogue. Save/reload, the base game's boot, the packaged Mac app and iOS remain unverified.

## Optional native 60 FPS on Mac

From an existing `--platform mac` build of 1.0.3_5, use the same Python environment to prepare a separate English-language launcher.

```sh
python3 scripts/prepare_ff7_60.py "<title ID>_build" "<7th Heaven NX checkout>"
```

The script uses the timing-only preset from [7th Heaven NX](https://github.com/ppkantorski/7th-Heaven-NX/tree/80c6f032ad7d31de3c8a75ce0eaea8f69b3245bb) at revision `80c6f032`. It verifies the supplied game code and data through the upstream patcher, rewrites the patched `main` through nxnative, and stages the patched English game data and battle archive together. Open `Play FINAL FANTASY VII at 60 FPS.command` in the resulting `60fps-v393216` folder. The launcher uses the usual Mac development save.

The Switch port runs a recompiled version of the original game. Fields, battles and the world map have separate timing loops, and raising their limits requires matching changes to scripts, movement and battle animation waits. Those rules belong to FFVII. The adaptation uses the patcher's verified build-specific implementation because the translated functions and the game data have to agree. The upstream patcher checks both inputs and refuses unfamiliar versions.

On the Apple M6 host above at 1280×720, the train platform went from 30.4 to 59.9 rendered fps. The first battle held 59.7 rendered fps, and its data loaded through the corrected path normalizer. The opening movie played at 15 fps in both runs, and its decoder ran for 119.6 seconds in each. The upstream builder scaled 726 battle animation waits and left four unrecognized animation scripts as shipped. The Mac smoke test covered the opening field and the first battle through its command menu. The world map and later battles remain unverified.

## Found on this game

- [The 60 fps Mac launcher prepares its run folder](../../../docs/reference/packing.md#a-mac-variant-launcher-cannot-enter-the-run-folder).
- [GLSL ES 3.10/3.20 without the `es` profile](../../../docs/reference/rendering.md#glsl-es-310320-without-the-es-profile) and [GL queries of the blend, depth and stencil state](../../../docs/reference/rendering.md#gl-queries-of-the-blend-depth-and-stencil-state).
- [OpenGL fragment depth in a framebuffer without depth](../../../docs/reference/rendering.md#opengl-fragment-depth-in-a-framebuffer-without-depth), in the hq4x filter.
