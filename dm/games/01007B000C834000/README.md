# Asphalt 9: Legends (`01007B000C834000`)

The [profile](game.tsv) registers Switch update `3.2.2d` (`v1638400`, `main=f2a11058e7cc8b53363092dc42dd0df6`) over the base game (`v0`), running Gameloft's Jet Engine on OpenGL ES 3.2 (through EGL) with Nintendo SDK `14.3.0`. Three licence-only DLC packs are mounted and reported as owned.

## What it needs

- **Module layout (`main sdk`)**: the host supplies EGL and OpenGL ES (`dm/gfx/gl/hle_gl.m`), so `subsdk0` (`NintendoSDK_OpenGL`) and `subsdk1` (`NintendoSDK_Vulkan`) are not loaded.
- **Address space (`sys_resource 0x400000`)**: `main.npdm` declares `4 MiB` of system resource, and `main` allocates a `3.14 GiB` heap that fits the `3.25 GiB` heap region (`mem_reserve 0x140000000`, `mem_alias 0x50000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`).
- **Offline Mode fallback (`patches.py`)**: pre-Unite `Asphalt 9: Legends` online servers are unreachable, so play uses the game's built-in **Offline Mode** (`main+0x2e470c`). Reaching Offline Mode requires an existing synced player save (`save://user_state.bin` and `save://config.bin` with at least 23 completed career flags so `isTutorialFinished` returns true; a brand-new empty save cannot complete first-time account provisioning offline). In unpatched `3.2.2d`, `BusinessLogicAdapter::readStateFromDisk` (`main+0x166b690`) also requires `save://gamedb.bin` at `main+0x166c698`:
  - if `save://gamedb.bin` is absent, `readStateFromDisk` discards the loaded `user_state.bin` and `config.bin`, `BusinessLogicAdapter::hasCachedOfflineData()` (`main+0x1671344`) returns `false`, and startup shows the `"No internet connection"` error popup (`main+0x2e82cc`) instead of offering Offline Mode;
  - if `save://gamedb.bin` comes from an older update (such as a `3.0.3a` offline save with Clara binary schema hash `0x239c738d4741b46b` instead of `3.2.2d`'s `0x26f561d41c4ec3f0`), deserialization crashes at `main+0x3c9d3c4`.
  [patches.py](patches.py) hooks `main+0x166c698` to validate the 64-bit Clara binary schema hash of `save://gamedb.bin` (both raw payload type `1` and LZ4 block type `2`) and, when missing or stale, frees any stale buffer and streams the title's built-in `/business-logic/A9-business.claraproject/|/A9-business.gdb` (`2,458,592` bytes) through `this->m_fileSystem` (`[this + 0x5f0]`, `IFileSystem::openInputStream` at `vtable + 0x28`) into a raw `CompressedOrRawPayload`.

## Shaders

The engine assembles GLSL ES 3.20 shaders from `.pack` archives at run time and compiles them via `glShaderSource` / `glCompileShader` (plus five embedded shaders in `main`). The [capture list](gl_capture.tsv) records `1,745` captured stages (`872` vertex, `873` fragment) collected across startup, Offline Mode menus, the 3D garage, and a full Himalayas race; combined with `main`'s embedded stages, `gl_shaders.py` compiles `1,746` shaders into `gl_shaders.metallib` with zero failures.

## Found on this game

- [OpenGL indexed draw-buffer blending, full ASTC 2D LDR formats, and program binary queries](../../../docs/reference/rendering.md#opengl-indexed-draw-buffer-blending-full-astc-2d-ldr-formats-and-program-binary-queries): entering Offline Mode calls `glDisablei(GL_BLEND, ...)` (`main+0x216bad4`) across MRT passes, queries `GL_NUM_PROGRAM_BINARY_FORMATS` / `glGetProgramBinary` and `glGetIntegerv(GL_COMPRESSED_TEXTURE_FORMATS, ...)`, and allocates mipmapped non-square ASTC textures including `GL_COMPRESSED_SRGB8_ALPHA8_ASTC_6x5` (`0x93d3`).

## Mac validation

Tested on 2026-12-30 on an Apple M4 Mac with `3.2.2d` (`v1638400`) and an offline player save (`38` unlocked cars, tested both with a stale `3.0.3a` `gamedb.bin` and with `gamedb.bin` removed):

- Booted through the Gameloft splash and startup sync timeout into the `"Play Offline"` prompt; pressing **A** entered Offline Mode (`Quick Race` / `Split Screen`), loaded the 3D car preview in the garage/car selector, and completed a full 3D Quick Race on the Himalayas track (`~50,000` frames, `269` Metal render pipelines) with HUD, lighting, particles, nitro effects, and audio working and zero missing shaders or dropped draws.
- Also verified in the packaged `.app` bundle on Mac (`--platform mac-app`).

## Open

- First-time boot without an existing synced `user_state.bin` and `config.bin` cannot enter Offline Mode because the game requires completed initial online sync / tutorial flags (`>= 23` career flags).
- Split-screen multiplayer, additional tracks, and iOS device runtime remain untested.
