# Barony (`0100A4E00F670000`)

The [profile](game.tsv) registers Switch update 4.3.2 (`v655360`). Barony runs on Turning Wheel's custom C++ / OpenGL 3.2 engine with FMOD audio, an Epic Online Services NRO (`nro/EOSSDK-Switch-Shipping.nro`), and Nintendo SDK 18.3.1. The host supplies EGL and runs its OpenGL calls on Metal. The rewriter processes `main`, `sdk`, and `EOSSDK-Switch-Shipping.nro`. The package also includes two licence-only DLCs (indices 1 and 2), which the host mounts and reports as owned.

## Build and boot

The NPDM declares 16 MiB of system resource. The 3.14 GiB startup heap fits the 3.25 GiB heap region (`mem_reserve 0x140000000`, `mem_alias 0x50000000`), and the address-region check observed no additional regions. `subsdk0` (OpenGL), `subsdk1` (Vulkan), `subsdk2` (movie), and `subsdk3` (GLSLC) are not loaded.

The game assembles its GLSL 1.50 shader sources at run time (prepending `#version 150 core`). The [capture list](gl_capture.tsv) records all 25 vertex and fragment stages (9 vertex, 16 fragment): 24 compiled during startup and one lazy vertex shader (`minimap shader`, `4860a4517724e5db.vert`) compiled on first entry into a dungeon. `gl_capture_route` presses A after the opening story completes (~85–90 s) to enter the tutorial and collect the minimap shader. All 25 stages translate into the Mac Metal library with zero failures.

The startup splash screen's `gear shader` attaches an OpenGL geometry shader (`GL_GEOMETRY_SHADER`, `0x8dd9`, `1593d9934d659523`), which the OpenGL host layer does not implement; its draws on the startup splash are skipped cleanly with three one-time `[RED]` log lines and do not affect menus or gameplay.

## Mac verification

Run the command printed by `scripts/build_ipa_from_nsp.py --platform mac`. On a fresh save, wait for the illustrated opening story to finish (~85 s), press A at **PRESS TO START**, and press A for the tutorial (or B for the main menu and A through **Play** to start Floor 1). Move with the left stick (`WASD`), look with the right stick, interact with A (`J`), and close prompts with B (`K`).

The development host reached the 3D title screen, the tutorial dungeon (verified sign interaction, camera turning, and movement), and Floor 1 (Barbarian start with voxel weapon/shield, sky/world/sprite rendering, HDR auto-exposure, and translucent minimap). Memory stayed flat (~1.59–1.83 GiB footprint), audio reported zero underruns across all callbacks, and gameplay logged zero missing shaders and zero dropped draws before exiting cleanly on `SIGTERM`.

Final Mac app and iOS IPA builds were skipped. Later dungeon floors, multiplayer, the standalone base version, and iOS runtime are unverified.

## Frame rate

Measured on an Apple M4 Pro MacBook Pro (`Mac16,7`, macOS 27.2.1, Xcode 27.2 build 27B52), windowed at 1920 × 1080 (`2560 × 1440` drawable) with audio and Metal HUD enabled. Samples count EGL swaps over elapsed time; the display link reported zero frame merges.

| Scene | Frames | Time | FPS |
|---|---:|---:|---:|
| 3D title screen (initial transition bucket) | 300 | 5.067 s | 59.2 |
| 3D title screen (settled) | 900 | 15.00 s | 60.0 |
| Floor 1 dungeon, standing still | 600 | 10.079 s | 59.5 |

## Found on this game

- [OpenGL pixel pack buffers, glMapBuffer and half-float readbacks](../../../docs/reference/rendering.md#opengl-pixel-pack-buffers-glmapbuffer-and-half-float-readbacks) fixed the null-pointer crash when Barony's HDR framebuffer locked its double-buffered exposure PBOs, and prevented `GL_GEOMETRY_SHADER` stages from being misclassified as fragment shaders.
