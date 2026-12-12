# Eigengrau (`010079701C15C000`)

The [profile](game.tsv) registers Switch update 1.3.4 (`v393216`). Eigengrau runs on Martin Mauersics's Core Engine with SDL2 audio/input, OpenGL 4.6 through EGL, and Nintendo SDK 17.5.6. The host supplies EGL and runs the OpenGL calls on Metal (`subsdk0`, `NintendoSDK_OpenGL`, is not loaded).

## Build and boot

The NPDM declares 128 MiB of system resource. The 2.00 GiB startup heap fits a 2.00 GiB heap region (`mem_reserve 0x140000000`, `mem_alias 0xa0000000`). The game reserves 1 GiB virtual address regions in the alias region during startup and stage loading; all fit within the 64 GiB alias space.

Core Engine assembles its GLSL shaders at run time from `data/shaders/*.vert`, `*.frag`, and `*.glsl` with engine `#define` headers and `#version 110` (because the Switch configuration disables UBOs and uses plain uniforms). All 201 shader stages (98 vertex, 103 fragment) compile during startup before the first frame with no user input required; the [capture list](gl_capture.tsv) records all 201, and `gl_shaders.py` translates all 201/201 into the Mac Metal library with zero failures.

The engine requests a 4× multisampled renderbuffer once during startup, which logs one pre-existing `[RED] multisampled renderbuffer (4 samples): made with one sample` line; rendering in menus and gameplay is sharp and unaffected.

## Mac verification

Run the Mac development host printed by `scripts/build_ipa_from_nsp.py --platform mac` (or `make -C dm/host GAME=010079701C15C000 dmhost`). On a fresh save, choose a language, press A at **PRESS ANY BUTTON**, select **PLAY GAME**, move down to **START**, press A, move left to the checkmark on **Are you ready ?**, and press A to enter **STAGE 0-1**. Move with the left stick (`WASD`) or D-pad, fire with A (`J`), and pause/back with B (`K`).

The development host verified the language selection screen, **PRESS ANY BUTTON**, main menu, **SETTINGS** (including live option changes and save prompt), **SELECT GAME MODE**, and active **STAGE 0-1** gameplay (ship launch, movement, firing, spinning 3D enemies, shield collision/damage, scoring, rank HUD, rain/cloud/lightning 3D background, and save commits). Across the full run, 61 Metal pipelines were built with zero missing shaders, zero dropped/merged frames, zero audio underruns across 10,000 stereo 48 kHz callbacks, and a flat ~831 MB memory footprint (239 MB Metal allocated) before exiting cleanly on `SIGTERM`.

Final Mac app and iOS IPA builds were skipped. Later stages, co-op, standalone base version `v0`, and iOS runtime are unverified.

## Frame rate

Measured on an Apple M4 Pro MacBook Pro (`Mac16,7`, macOS 27.2.1, Xcode 27.2 build 27B52) at 1920 × 1080 with audio enabled and no screenshots active. Samples count OpenGL frames over monotonic wall time; the display link reported zero frame merges and zero late-latch timeouts.

| Scene | Frames | Time | FPS |
|---|---:|---:|---:|
| Title / main menu | 300 | 5.001 s | 59.99 |
| Stage 0-1 gameplay (active combat) | 600 | 10.000 s | 60.00 |
| Stage 0-1 gameplay (settled) | 900 | 15.000 s | 60.00 |

## Found on this game

- [OpenGL legacy GLSL version preprocessing, macro gl_FragColor and shadow2D lowering](../../../docs/reference/rendering.md#opengl-legacy-glsl-version-preprocessing-macro-gl_fragcolor-and-shadow2d-lowering) kept `#version 110` shaders on the game's plain-uniform `#if` branch instead of flipping to UBOs, avoided injecting dead `gm_FragColor` outputs on `#define gl_FragColor`, and lowered `shadow2D`/`shadow2DProj` calls.
- [OpenGL compact uniform locations, advertised ARB entry points, multi-bind textures and 10_10_10_2 vertex formats](../../../docs/reference/rendering.md#opengl-compact-uniform-locations-advertised-arb-entry-points-multi-bind-textures-and-10_10_10_2-vertex-formats) kept uniform locations within Core Engine's `int8_t` cache, satisfied GLEW's `ARB_framebuffer_object`/`ARB_vertex_array_object`/`ARB_vertex_buffer_object` checks so offscreen FBOs work, and implemented `glBindTextures`, `GL_INT_2_10_10_10_REV` / `GL_UNSIGNED_INT_2_10_10_10_REV`, `GL_RGB16F`/`GL_RGB32F`, `glInvalidate*`, `GL_GENERATE_MIPMAP` / `glGenerateTextureMipmap`, `GL_DITHER`, and UBO reflection/indexed queries.
