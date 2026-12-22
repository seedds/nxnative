# Space Marshals 3 (`0100FC10159EC000`)

Base game 1.0.0 (`v0`, no update), Pixelbite's BITE engine (`application Space Marshals 3, engine BITE`, Vulkan 1.2) on Nintendo SDK 13.3.5. The [game profile](game.tsv) loads `main` and `sdk` (`subsdk0` `NintendoSDK_Vulkan` and `subsdk1` `NintendoSDK_OpenGL` stay unloaded) and runs with zero game-specific host branches or rewriter patches.

## Shaders and memory

RomFS ships 12 files (`1.34 GB`), mostly Pixelbite `CRAB` v1 `.bar` archives with a trailing `CAOE` directory (`data.bar`, `missions.bar`, `objects.bar`, `frontend.bar`, `shaders.bar`, `shaders_glsl.bar`). `/shaders_glsl.bar` holds all 178 uncompressed `.spv` shaders (167 unique). `vk_shaders.py` translates 165 of them offline into `vk_shaders.metallib` and skips the 2 raw `Shiny` fragment modules (`Shiny.frag.spv`, `ShinyHilight.frag.spv`) whose unpatched archive SPIR-V has duplicate `Location` decorations. At startup, the game runs embedded SPIRV-Reflect (`main+0x4439ec`) to rewrite mismatched fragment input `Location` decorations in-place (`spvReflectChangeInputVariableLocation`) to match each paired vertex shader's outputs by name (`50` patched modules at boot); those relinked SPIR-V modules compile cleanly through the host's runtime `vk_spirv.cpp` fallback on both macOS and iOS.

The NPDM declares `0 MB` of system resource (`sys_resource 0x0`). At startup the game allocates a `3.14 GiB` heap inside the `3.25 GiB` heap region. Across windowed title, New Game, and save-reload runs, resident footprint stayed steady at `0.93–0.94 GiB` (`60.6 MB` of Vulkan buffer memory on the title screen, `72.9 MB` steady in the opening 3D evaluation room with `0` copies over 300 frames).

## Found on this game

- [Switch Vulkan `VK_LAYER_NN_vi_swapchain`, `A2B10G10R10_SNORM_PACK32`, and ETC2/EAC + full ASTC formats](../../../docs/reference/rendering.md#switch-vulkan-vk_layer_nn_vi_swapchain-a2b10g10r10_snorm_pack32-and-etc2eac--full-astc-formats) (`dm/gfx/vk/hle_vk.m`): exposes `VK_LAYER_NN_vi_swapchain` in `vkEnumerateInstanceLayerProperties` and accepts it in extension queries, adds `VK_FORMAT_A2B10G10R10_SNORM_PACK32` (`MTLVertexFormatInt1010102Normalized`) for physical-device vertex-format probing, and adds all 10 ETC2/EAC plus all remaining 20 ASTC LDR/sRGB block texture formats (`textureCompressionETC2 = 1`).
- [Pixelbite `CRAB` (`.bar`) SPIR-V archives, helper `OpName` stripping, and duplicate stage inputs](../../../docs/reference/shaders.md#pixelbite-crab-bar-spir-v-archives-helper-opname-stripping-and-duplicate-stage-inputs) (`dm/gfx/tools/vk_shaders.py`, `dm/gfx/vk/vk_spirv.cpp`): parses `CRAB` v1 `.bar` archives directly, strips `OpName` on `OpFunction` IDs so helper functions (such as `length_squared`) do not collide with Metal stdlib names under `using namespace metal;`, and skips unpatched offline fragment modules with duplicate `(Location, Component)` stage inputs.

## Mac verification and frame rate

Tested on an Apple M6 (`Mac18,5`, 16 GB RAM) running macOS 27.3 and Xcode 27.3 (`27C47`), rendering at 1920 × 1080 (`VK_PRESENT_MODE_MAILBOX_KHR`, 3 swapchain images) in a visible window with stereo 48 kHz audio and the Metal HUD (`DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1 DM_SAVE_SYNC=0 DM_BOOTPROF=1`).

From a fresh save, the Mac development host booted cleanly to the title screen, accepted controller input through **New Game** → **Choose Your Badge Number** → **Start New Game**, committed transactional saves (`save commit #1` and `#2`), rendered the 3D opening evaluation room (characters, drone, glowing green forcefields with bloom, dynamic shadows, lighting, dialogue portraits and UI), and reloaded directly into the saved game via **Continue** on the next run. All runs logged zero `[RED]` lines, zero skipped Vulkan draws (`79` pipelines built), and zero audio underruns (`8,000` + `4,000` callbacks at 240 frames / 48 kHz, `0.0 ms` zero-padded).

On Switch, `main+0x242ff8` hardcodes interval `2` (`30 fps`, `target_dt = 1/30 s`) in `main+0x244b2c`, and the frame-end limiter (`main+0x244b58`) truncates the remaining sleep time to integer milliseconds (`usleep`), yielding `~30.4–30.5 fps` natively with no frame-rate patch. Displayed FPS measured from `[bootprof]` Metal present intervals:

| Scene | Frames shown | Sample | Displayed FPS | Vulkan draws / frame | Vulkan submits / frame |
|---|---:|---:|---:|---:|---:|
| Title screen | 480 | 15.767 s | 30.44 | 31 | 1 |
| Opening evaluation room (New Game) | 360 | 11.817 s | 30.46 | 468 | 1 |
| Opening evaluation room (Continue) | 240 | 7.883 s | 30.46 | 468 | 1 |

## Mac controls

Press `J` (A) at the title screen to select **New Game** (or **Continue** after saving), `J` (A) again at **Choose Your Badge Number** to start, and `J` (A) to advance dialogue. Move Burton with WASD / left stick and aim/fire with the right stick and triggers.

## Open

- Active combat, later missions, Options toggles, and extended play beyond the opening evaluation room remain untested.
- Final Mac `.app` and iOS `.ipa` builds and iOS device execution were skipped for this pass.
