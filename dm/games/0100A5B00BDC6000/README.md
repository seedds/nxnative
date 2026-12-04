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

Rates are calculated from 300-frame intervals between host swap counters. The opening H.264 video is encoded at 15 fps. The sample ends at the first dialogue. Battles, later areas, save/reload, the base game's boot, the packaged Mac app and iOS remain unverified.

## Found on this game

- [GLSL ES 3.10/3.20 without the `es` profile](../../../docs/reference/rendering.md#glsl-es-310320-without-the-es-profile) and [GL queries of the blend, depth and stencil state](../../../docs/reference/rendering.md#gl-queries-of-the-blend-depth-and-stencil-state).
- [OpenGL fragment depth in a framebuffer without depth](../../../docs/reference/rendering.md#opengl-fragment-depth-in-a-framebuffer-without-depth), in the hq4x filter.
