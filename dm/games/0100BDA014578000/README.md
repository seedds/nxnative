# Space Marshals 2 (`0100BDA014578000`)

Base game 1.0.0 (`v0`, no update), Pixelbite's BITE engine (OpenGL ES 3.0 through EGL) on Nintendo SDK 12.3.3. The [game profile](game.tsv) loads `main` and `sdk` (`subsdk0` `NintendoSDK_OpenGL` stays unloaded) and runs with zero game-specific host branches or rewriter patches.

## Shaders and memory

RomFS ships 12 files (`759.5 MB`), mostly Pixelbite `CRAB` v1 `.bar` archives with a trailing `CAOE` directory (`data.bar`, `missions.bar`, `objects.bar`, `frontend.bar`, `cutscenes.bar`, `shaders.bar`). `/shaders.bar` holds all 116 uncompressed GLSL ES 1.00 `.vsh` / `.fsh` shaders (`97` unique: `51` vertex, `46` fragment). `gl_shaders.py` extracts and translates all 97 offline directly from `/shaders.bar` into `gl_shaders.metallib` in ~3 s without runtime shader capture.

The NPDM declares `0 MB` of system resource (`sys_resource 0x0`). At startup the game allocates a `3.14 GiB` heap inside the `3.25 GiB` heap region. Across the opening cutscene and Mission 1 gameplay, resident footprint stayed steady at `480 MB` (`172 MB` Metal allocated, `73` textures, `3,428` buffers / `26 MB`, with zero growth over more than a minute of 3D gameplay once `glIsTexture` enabled texture cleanup on scene unload).

## Found on this game

- [OpenGL ETC2/EAC compressed textures, `GL_MAX_ELEMENTS_*`, and `glIsTexture`](../../../docs/reference/rendering.md#opengl-etc2eac-compressed-textures-gl_max_elements_-and-glistexture) (`dm/gfx/gl/hle_gl.m`): maps all 10 OpenGL ES 3.0 ETC2/EAC compressed texture formats (`0x9270`–`0x9279`) to their native Metal pixel formats for both 2D and `GL_TEXTURE_2D_ARRAY` storage/uploads, answers `glGetIntegerv(GL_MAX_ELEMENTS_VERTICES / GL_MAX_ELEMENTS_INDICES)` with `1048576`, and implements `glIsTexture`.
- [Pixelbite `CRAB` (`.bar`) shader archives, helper `OpName` stripping, and duplicate stage inputs](../../../docs/reference/shaders.md#pixelbite-crab-bar-spir-v-archives-helper-opname-stripping-and-duplicate-stage-inputs) (`dm/gfx/tools/crab.py`, `dm/gfx/tools/gl_shaders.py`, `dm/games/profile_guess.py`, `scripts/build_ipa_from_nsp.py`): shares the `CRAB` v1 `.bar` reader across `vk_shaders.py` and `gl_shaders.py` so OpenGL Pixelbite titles translate all `.vsh` / `.fsh` shaders offline directly from RomFS without runtime capture.

## Mac verification and frame rate

Tested on an Apple M6 (`Mac18,5`, 16 GB RAM) running macOS 27.3 and Xcode 27.3 (`27C47`), rendering at 1920 × 1080 in a visible window with stereo 48 kHz audio and the Metal HUD (`DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1 DM_SAVE_SYNC=0 DM_BOOTPROF=1 DM_GL_STUBS=1`).

From a fresh save, the Mac development host booted cleanly through the space intro cutscene, committed transactional saves (`save commit #1` and `#2`), rendered Mission 1 in full 3D (lighting, reflections, sparks, cryo-pod, character portraits, minimap, HUD), accepted controller input to advance dialogue and move Burton, and reloaded cleanly from the saved state on a second run. All runs on the final build logged zero `[RED]` lines, zero skipped GL draws (`45` pipelines built), and zero audio underruns (`28,000+` callbacks at 240 frames / 48 kHz, `0.0 ms` zero-padded).

The game sets `eglSwapInterval(2)` (`30 fps` native) with no frame-rate patch. Displayed FPS measured from `[bootprof]` Metal present intervals:

| Scene | Frames shown | Sample | Displayed FPS | GL draws / frame | GL passes / frame |
|---|---:|---:|---:|---:|---:|
| Space intro cutscene | 1,080 | 36.000 s | 30.00 | ~115–190 | 3 |
| Mission 1 opening (dialogue + cryo-bay) | 1,200 | 40.000 s | 30.00 | 255 | 3 |
| Mission 1 active gameplay (post-movement) | 3,000 | 100.000 s | 30.00 | 255 | 3 |
| Save-reload into Mission 1 | 2,040 | 68.000 s | 30.00 | 255 | 3 |

## Mac controls

Press `J` (A) to advance dialogue, move Burton with WASD / left stick, and aim/fire with the right stick and triggers.

## Open

- Combat, later missions, pause/options menus, and extended play beyond Mission 1's opening room remain untested.
- Final Mac `.app` and iOS `.ipa` builds and iOS device execution were skipped for this pass.
