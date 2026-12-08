# Unrailed! (`010042C011476000`)

Switch update 1.0.12 (`v655360`), SDK 16.2.6. The game uses FNA on .NET NativeAOT-NX, FNA3D through desktop OpenGL 4.6 and EGL, and FMOD for audio.

The Mac development host booted from a fresh save through the title, main menu and opening tutorial. The tutorial averaged **59.9 fps** while standing still at 1920×1080 on an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2), measured over 600 OpenGL presents in 10.016 s. Audio reported zero underruns. The run used the offline shader library and the profile's 4.375 GiB alias region.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `modules main subsdk2 sdk` | [`game.tsv`](game.tsv) | `subsdk2` is the movie SDK. The host answers EGL and OpenGL and leaves both NVIDIA driver modules unloaded. |
| 55 GLSL stages | [`gl_capture.tsv`](gl_capture.tsv) | FNA3D assembles GLSL at run time. The capture records 33 vertex and 22 fragment shaders, all translated for the Mac test. No additional stage was requested through entry into the tutorial. |
| `stdalloc_cap 0xc0000000` | [`game.tsv`](game.tsv) | The 40 GiB `StandardAllocator` request needs to fit alongside later regions. The automated 3.53 GiB cap left the game reaching beyond 4.49 GiB at startup. A 3 GiB cap left the tutorial's highest allocation below alias +3.97 GiB. [Host allocator cap](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space) |

## Mac controls

Press Q+E (L+R) to join. K (B) dismisses the update notice. Use WASD (left stick) to scroll the first-run privacy screen and walk in the menu. Press J (A) while standing on **Start Game**, then stand on **Play Tutorial** in the lobby. The test used a disposable local save with game networking off.

## Found on this game

- **Resolved: capture selected Vulkan and found zero shaders.** The boot registered an EGL context and generated GLSL. The profile's recorded shader capture resolves the ambiguous renderer imports. [An EGL game also links a Vulkan loader](../../../docs/reference/rendering.md#an-egl-game-also-links-a-vulkan-loader)

## Open

- The shared OpenGL layer uses one sample when the game requests 8× MSAA. Startup also logs a `glRenderbufferStorage` request for an RGBA8 renderbuffer with dimensions `0×0`. The title, menu and tutorial render through both warnings.
- Later levels and multiplayer are unverified. Final Mac and iOS builds and iPhone testing were skipped.
