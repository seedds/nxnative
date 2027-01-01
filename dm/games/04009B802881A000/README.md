# Mewgenics (`04009B802881A000`)

The [profile](game.tsv) registers display version `1.1.21220` (`v0`, `5.20 GB` NUP). The game runs on the Glaiel Engine (`MewgenicsEngine`) over SDL3 (`SDLGPU` Vulkan backend) and Nintendo SDK `21.4.4` (Ounce).

## What it needs

| Setting | Why |
|---|---|
| `graphics vulkan` | `main` links SDL3's Switch 2 `SDL_GPU NVN2`, `SDL_GPU Vulkan` (`SDLGPU`), and EGL backends and ships both `shaders/nvn/` (`84` BNSH) and `shaders/spirv/` (`84` SPIR-V); `glaiel::ApplicationBase::create_gpu_device()` explicitly calls `SDL_CreateGPUDevice(SPIRV, false, "vulkan")`. Setting `graphics vulkan` selects `vk_shaders.py` over the NVN split/chain ([Explicit graphics API for multi-backend binaries](../../../docs/reference/packing.md#explicit-graphics-api-for-multi-backend-binaries)). |
| `modules main sdk` | Loads the game and `sdk`; the host supplies Vulkan (`dm/gfx/vk/hle_vk.m`), leaving `subsdk0` (`NintendoSDK_Vulkan`), `subsdk1` (`NintendoSDK_OpenGL`), and `subsdk2` (`NintendoSDK_movie`) unloaded. |
| `mem_reserve 0x2f8000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x4000000` | The NPDM declares 64 MiB of system resource on the 9 GiB Switch 2 application pool, and `nninitStartup` requests a `6.94 GB` conventional heap. |
| `romfs_marker pswfs/events.pswf` | Identifies the 20,758-file (`5.11 GB`) RomFS. |

No game-specific rewriter cuts or host workarounds are needed.

## Mac verification

- Tested in the Mac development host (`scripts/build_ipa_from_nsp.py --platform mac`) on an Apple M6 (`macOS 27.3`, Xcode `27.3` / `metalfe-32023.928.1`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, fresh save).
- Booted cleanly at native `1920×1080` through the opening animated cinematic, title screen (`1.1.21220`), Specimen 1–3 save-slot selection, and Dr. Beanies's opening sequence, running `69,600` frames (`61` Vulkan graphics pipelines) with zero `[RED]` lines, zero skipped draws, and `3` atomic save commits.
- Stereo 48 kHz audio (`audio #0` via `OpenAudioOut`, 240 frames) completed `232,000` device callbacks with `0` underruns (`0.0 ms` zero-padded).
- Resident memory settled flat at `5,949–6,070 MiB` (`647 MiB` Metal GPU allocated, `288.0 MB` Vulkan buffer memory) across `1,166 s` of runtime with no growth.

## Frame rate

The game creates a 3-image `VK_PRESENT_MODE_MAILBOX_KHR` swapchain at `1920×1080` and paces natively at 60 fps via the host display link (`DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1` on Apple M6, `macOS 27.3`):

| Scene | Resolution | Window | Average FPS | Display-link tick mean | Present GPU p50 / p95 |
|---|---|---|---:|---:|---:|
| Title, save select, and opening sequence | `1920×1080` | 1,200 presents / 1,200 60 Hz ticks (0 empty) | 60.0 | 16.61 ms | 0.08–0.16 / 0.13–0.34 ms |

## Shaders

- `dm/gfx/tools/vk_shaders.py` translated all `84` SPIR-V files in `shaders/spirv/` (`65` unique shaders after SHA-256 deduplication) cleanly into `vk_shaders.metallib` with zero failures.

## Driving it on the Mac

Build the Mac development host and Vulkan shaders with `scripts/build_ipa_from_nsp.py <game folder> --platform mac`, then run the printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). Press `A` to advance past the intro to the title screen, select **Play** (`A`), choose a Specimen slot (`Right` / `A`), and press `A` to advance dialogue.

## Open

- Extended gameplay beyond the opening sequence (house management, breeding, and tactical combat), save reload, final Mac `.app` and iOS `.ipa` builds, and iOS device runs remain unverified.

## Found on this game

- [Aliased Vulkan SPIR-V descriptor bindings](../../../docs/reference/shaders.md#aliased-vulkan-spir-v-descriptor-bindings) (`crazyeyebackground.shader.frag` aliases three `sampler2D` variables at set 2 binding 0; each variable now receives its own Metal slot).
- [Vulkan `VK_PRESENT_MODE_MAILBOX_KHR` swapchain support](../../../docs/reference/rendering.md#vulkan-vk_present_mode_mailbox_khr-swapchain-support) (`glaiel::ApplicationBase::create_gpu_device()` aborts if `SDL_SetGPUSwapchainParameters(..., MAILBOX)` fails).
- [Explicit graphics API for multi-backend binaries](../../../docs/reference/packing.md#explicit-graphics-api-for-multi-backend-binaries) (`graphics vulkan` in `game.tsv` for binaries linking both `SDL_GPU NVN2` and `SDL_GPU Vulkan` alongside both shader directories).
