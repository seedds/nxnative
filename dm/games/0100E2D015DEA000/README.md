# River City Girls Zero (`0100E2D015DEA000`)

The [profile](game.tsv) registers Switch update `1.0.3` (`v196608`) over the base NSP (`v0`). It runs Limited Run Games' Carbon Engine (Super Famicom / SNES emulator) on OpenGL 4.5 (through EGL) with Nintendo SDK `13.3.2` and `NintendoSDK_movie` (which also initializes NVN and compiles two GLSLC shaders during movie startup).

## What it needs

- **Module layout (`main subsdk0 subsdk2 sdk`)**: the host supplies EGL and OpenGL (`dm/gfx/gl/hle_gl.m`), so `subsdk1` (`NintendoSDK_OpenGL`) is not loaded. `subsdk0` (`GLSLC`) and `subsdk2` (`NintendoSDK_movie`) stay loaded for movie decoding and the movie player's NVN initialization.
- **No virtual address memory (`sys_resource 0x0`)**: `main.npdm` declares `0 MB` of system resource, and `main` keeps its working storage in a `1.5 GiB` `.bss` without calling `svcSetHeapSize` (`mem_reserve 0x40000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`).
- **No game-specific code patches**: no `patches.py` or host overrides are needed.

## Shaders

- **OpenGL (`gl_capture.tsv`)**: at startup the game compiles all `10` active GLSL shaders from `/assets/shaders/` (`3` vertex, `7` fragment: `sprite`, `fire`, `lcd`, `fade`, `yuvMovie`, `modelview`, `text`). `gl_shaders.py` translates all `10` into `gl_shaders.metallib` with zero failures.
- **NVN (`glslc_capture`)**: `MoviePlayerSimple` compiles `2` NVN stages (1 vertex, 1 fragment) through `subsdk0`'s `glslcCompile`, captured automatically at boot and compiled cleanly by `dmsh_build.py`.

## Found on this game

- [GL_UNPACK_SKIP_ROWS and GL_UNPACK_SKIP_PIXELS](../../../docs/reference/rendering.md#gl_unpack_skip_rows-and-gl_unpack_skip_pixels): the menu font atlas uploads glyph sub-rectangles with `GL_UNPACK_SKIP_PIXELS` and queries the unpack state via `glGetIntegerv`; without them, menu text rendered garbled (`ESTRAS` instead of `EXTRAS`, scrambled option labels).
- [C-style aggregate initializers before desktop GLSL 4.20](../../../docs/reference/rendering.md#c-style-aggregate-initializers-before-desktop-glsl-420): `assets/shaders/modelview.fs` (`#version 410`) initializes a `Material` struct uniform with `{ ... }`, which NVIDIA accepts without `#extension GL_ARB_shading_language_420pack : enable`.

## Mac validation

Tested on 2026-12-28 on an Apple M6 (`Mac18,5`, macOS `27.3` build `26C62`, Xcode `27.3` build `27C47`, `1280 × 720` GL window surface) with `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1`:

- Booted cleanly from a fresh save through the splash and intro movies (`Logo_Arc.mp4`, `wf_logo.mp4`, `LRGCarbon.mp4`, `intro.mp4`), title screen, main menu (`START GAME`, `EXTRAS`, `IMAGE GALLERY`, `HOW TO PLAY`), file select, manga intro (`Manga01_ENGVO_ENGTXT.mp4`), into the SNES game (`TECHNŌS JAPAN CORP.`, `1P START`, Stage 1 opening) and the `ZR` pause overlay menu.
- Menu text, button prompts, image gallery scans, video playback, and SNES graphics all rendered cleanly (`5` active GL pipelines).
- Transactional save data (`save:`) mounted and committed atomically (`2` commits, `2` save writes).
- Audio ran cleanly on both the 32 kHz AudioRenderer (resampled to 48 kHz; `14,000` callbacks, `0` underruns) and the 48 kHz stereo AudioOut used by the SNES emulator (`8,000` callbacks, `0` underruns, `0.0 ms` zero-padded).
- Resident memory stayed flat over 30 s of SNES runtime: `1281 MB` footprint (`466 MB` Metal allocated; `67` textures, `11` buffers) at both frame 1,800 and frame 3,600.
- Clean `SIGTERM` graceful exit (`rc=0`).
- Harmless game-side startup diagnostics: the game attempts to open two missing RomFS shader files (`assets/shaders/lcd_2x.fs` and `assets/shaders/visualizer.fs`) and passes 0-byte sources (`e3b0c44298fc1c14`) to `glShaderSource`; entering file select with empty save slots triggers three `GL_INVALID_VALUE` calls in `glTexImage2D` and one `glBindTexture` on an uninitialized name (`33885444`); the SNES emulator probes `OpenAudioOut` at 32 kHz (`0x699`) before falling back to 48 kHz. None affect visuals or audio.

Run the command printed by `scripts/build_ipa_from_nsp.py --platform mac`. On the Mac keyboard (`J` = A, `K` = B, `I` = Y, `L` = X, `Enter`/`Return` = Plus, arrows/WASD = movement), hold A to skip movies, press Plus on the title screen, then choose **START GAME → LETS GO! → FILE 1** to launch the SNES game (press `ZR` for the emulator overlay menu).

## Frame rate

The game runs natively at 60 fps (`present interval 1`; no frame-rate patch needed). Measured windowed on an Apple M6 Mac (`1280 × 720` GL surface, `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1`, counting `[gl] frame` emissions over wall time; display link reported `0` dropped/merged frames):

| Scene | Frames | Time | FPS |
|---|---:|---:|---:|
| Main menu (frames 1,800–3,000) | 1,200 | 20.048 s | 59.9 |
| SNES gameplay (frames 2,400–3,600) | 1,200 | 19.999 s | 60.0 |

Individual 300-frame gameplay windows measured **59.9–60.7 fps** (frames 3,000–3,900: `900` frames in `14.945 s`, **60.2 fps**).

## Open

- Final Mac app (`--platform mac-app`) and iOS IPA (`--platform ios`) builds were skipped.
- Later stages, 2-player co-op, alternate language ROMs, save-state reload, standalone base (`v0`), and iOS runtime remain unverified.
