# Tiny Thor (`010002401AE94000`)

The [profile](game.tsv) registers Switch update `1.0.2` (`v131072`) over the base NSP (`v0`). It runs on Monkey X (`buildv86e`) / Mojo2 with `NintendoSDK_movie` and Nintendo SDK `16.2.0`. The intro movie (`gfx/gf/gf.mkv`) plays through NVN (`55.15`) using two runtime-compiled GLSLC shaders, and the game then switches to OpenGL ES 3.2 through EGL.

## What it needs

- **Module layout (`main subsdk0 subsdk1 sdk`)**: `subsdk0` is `GLSLC` (compiles the two NVN movie shaders at run time) and `subsdk1` is `NintendoSDK_movie` (1080p H.264 + 44.1 kHz stereo AAC intro video). `subsdk2` (`NintendoSDK_OpenGL`) stays unloaded because the host's GL layer answers `main`'s EGL imports directly on Metal.
- **Memory (`mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `sys_resource 0x0`)**: `main.npdm` declares `0 MiB` of system resource (`IsVirtualAddressMemoryEnabled` is false), and `nninitStartup` requests a `3.14 GiB` heap inside the `3.25 GiB` heap region.
- **No game-specific code patches**: no `patches.py` or host overrides are needed.

## Shaders and pipelines

- **NVN (`shader_groups /glslc_capture/=runtime`)**: `GLSLC` compiles `2` stages (`d3ff93e32f2f20dc` vertex, `5295c34e7179442e` pixel) for the opening movie. Both translated and compiled cleanly for macOS with shader chain `ebadfbdaf0cf` (`0` failures). `pso_manifest.tsv.gz` holds the `1` render pipeline (`1/1` prebuilt with `0` failures; no additional NVN pipelines recorded during play).
- **OpenGL ES 3.2 ([`gl_capture.tsv`](gl_capture.tsv))**: Mojo2 assembles `24` GLSL stages (`9` vertex, `15` fragment) at startup from `mojo2_program.glsl` and the game's lighting/sprite/effect shaders (`mojo2_bumpshader.glsl`, `mojo2_matteshader.glsl`, `mojo2_fastshader.glsl`, `mojo2_lightmapshader.glsl`, `mojo2_shadowshader.glsl`, `greyscale.glsl`, `solidcolor.glsl`) before the first frame without user input. All `24/24` translated and compiled into `gl_shaders.metallib` with `0` failures. Four optional/scene-specific `.glsl` templates in RomFS (`crt.glsl`, `fixedpalette.glsl`, `ghostfx.glsl`, `scroller.glsl`) did not compile during startup or Level 1 gameplay and are untested.

## Mac validation

Tested on 2026-12-28 on an Apple M6 (`Mac18,5`, macOS `27.3` build `26C62`, Xcode `27.3` build `27C47`, `1280 × 720` window drawable, `1920 × 1080` NVN / GL swapchain) with `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1`:

- Booted cleanly from a fresh save through the 1080p intro movie (`gfx/gf/gf.mkv`, 141 H.264 video frames via VideoToolbox + 203 AAC frames), title screen, main menu (`Play` / `Options`), save-slot selection (`[SLOT A] New Game`), Asgard/Bifrost intro cutscene, Level 1 (`1 - Birthday Boy`) load (`370 ms`), opening raven dialogue, platforming/combat (jumping, hitting a heart block, cobra enemies), and the pause menu.
- Rendered cleanly with crisp pixel art, parallax backgrounds, lighting, portraits, and UI, with **0 host/game `[RED]` lines**, **0 `UNIMPL` calls**, and **0 missing shaders** across `30,000` OpenGL frames.
- Audio ran cleanly on both the intro movie's `AudioOut` (`audio #0`, 44.1 kHz stereo) and the game's `AudioRenderer` (`audio #1`, 48 kHz, 66 voices, `100,000` device callbacks, `0` underruns, `0.0 ms` zero-padded, render time mean `0.01–0.02 ms` / max `0.16 ms`).
- Save data (`save:`) committed atomically (`achievements_v1.dat`, `savegame_v5_0.dat`).
- Resident memory stayed flat during Level 1 gameplay (`1,175 MB` footprint / `289 MB` Metal allocated at frame `18,000`, `1,180 MB` / `289 MB` at frame `25,200`, `1,203 MB` / `289 MB` at frame `27,000`, `1,215 MB` / `289 MB` at frame `28,800`).
- Clean `SIGTERM` graceful exit (`rc=0`, `0.012 s`).

Run the command printed by `scripts/build_ipa_from_nsp.py --platform mac`. From the title screen, press `A` (`J` on keyboard) to open the main menu, `A` on **Play**, `A` on **[SLOT A] New Game**, hold `A` to skip the intro cutscene, and press `A` through the opening dialogue to reach Level 1 (`1 - Birthday Boy`).

## Frame rate

The game runs natively at 60 fps (`Set Frame Rate to: 60`, `present interval 1`; no frame-rate patch needed). Measured windowed on an Apple M6 Mac (`1280 × 720` drawable, `1920 × 1080` swapchain, `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1`):

- **Intro movie (NVN, 30 fps video)**: decoded 141/141 frames at 30 pictures/s (`0.1 ms` GPU).
- **Title screen, menus, cutscene, and Level 1 gameplay (OpenGL ES 3.2)**: locked **60.0 fps** across every settled 300-tick display-link window (`300/300` presents per 300 ticks, `0` empty ticks, `0` dropped frames, callback-to-target mean `16.58–16.62 ms`; present command buffer GPU time `p50 0.215–0.220 ms`, `p95 0.219–0.304 ms` across `30,000` frames).

## Open

- Final Mac app (`--platform mac-app`) and iOS IPA (`--platform ios`) builds were skipped.
- Optional/later-scene GLSL shaders (`crt.glsl` in Options, `fixedpalette.glsl`, `ghostfx.glsl`, `scroller.glsl`), deeper levels/bosses, standalone base (`v0`), and iOS runtime remain unverified.
