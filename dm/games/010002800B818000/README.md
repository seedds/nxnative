# Velocity 2X (`010002800B818000`)

The [profile](game.tsv) registers Switch update `1.0.10` (`v65536`) over the base NSP (`v0`). It uses FuturLab's Flayed engine (`flayed::`), Nintendo SDK `4.5.0`, and NVN.

## What it needs

- **No virtual address memory (`sys_resource 0x0`)**: the NPDM declares 0 MB of system resource, so `IsVirtualAddressMemoryEnabled` is false and `nninitStartup` sets a `3.14 GB` heap inside the `3.25 GB` heap region (`mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`). The shared SDK matcher applies the older `VammManager` cuts (`sdk+0x93dfc`, `sdk+0x93e8c`, `sdk+0x93fe0`).
- **Default GL depth mode and lower-left origin**: the game uses NVN's default lower-left window origin and GL depth mode (`near = -w`; `nvnDeviceSetDepthMode` is not called), so `depth_mode` stays at its default.
- **SDK 4 audio renderer**: the host auto-detects the SDK 4 `DeviceSink` command (ID `0xf`, 0x130 bytes) in `nn::audio::AudioRenderer` (48 kHz, 240 samples/frame).
- **No game-specific code patches**: no `patches.py` or host overrides are needed.

## Shaders

`shader_split.py` extracted 118 unique shader stages (57 pixel, 61 vertex; all 118 from GLSLC compiler outputs in `main`) and 63 variation pairs in 3 s. On 2026-12-23 with Apple Metal `32023.928` (`metalfe-32023.928.1`) and shader chain `b8e43bbd5791`, `dmsh_build.py` compiled all 118 of 118 Mac shader libraries with zero failures (`92` shaders / `175` bounded uniform slots in `cb_extent.tsv`). Pipeline prebuild built all 63 bases from the 63 variation pairs (0 left to draws, 0 failed) in 1.1 s. [pso_manifest.tsv.gz](pso_manifest.tsv.gz) holds 39 render pipeline lines captured on Mac across the title screen, menu, Level Select, opening cutscene, and Level 01 (`01. Unconscious`).

## Mac validation

Tested on 2026-12-23 on an Apple M6 (`Mac18,5`, 16 GB, macOS `27.3` build `26C62`, Xcode `27.3` build `27C47`, `1920 × 1080` swapchain) with `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1`, both on the default 64 GiB Mac alias layout and with the compact iOS alias size (`DM_ALIAS_SIZE=0x10000000`):

- Booted cleanly to the title screen, menu sidebar, Level Select (`01. Unconscious`), opening cutscene, and live Level 01 Quarp Jet gameplay with responsive boost (`ZR`), movement, firing, and survivor rescue (`01 / 80`, score `00000010`).
- Transactional save data (`save:`) mounted, committed atomically (`save commit #1`), and unmounted cleanly.
- Zero `[RED]` lines, zero `UNIMPL` calls, and zero crashes across all four runs (14,000+ frames total).
- Stereo 48 kHz audio ran with `0` underruns (`0.0 ms` zero-padded) across all steady playback windows after initial startup/level load (`18,000` steady callbacks in menus/cutscene and `6,000` steady callbacks in Level 01).
- Resident memory settled at `808–812 MB` (`156 MB` GPU allocated) on the title screen and menus (flat through frame 5,100) and `963–965 MB` (`386–395 MB` GPU allocated) in Level 01.

On the Mac keyboard (`J` = A, `K` = B, `I` = Y, arrows / WASD = movement, `O` / `ZR` = boost), press Y at the title screen to open the menu, A on **Level Select**, A on **01. Unconscious** to start, and Y to skip the opening cutscene.

## Frame rate

The game runs natively at 60 fps (`present interval 1`; no frame-rate patch needed). Measured on the Apple M6 Mac window (`1920 × 1080` swapchain, 300-frame timing windows, `DM_ALIAS_SIZE=0x10000000`):

| Scene | Game FPS | Frame time p50 / p95 | GPU p50 / p95 | CPU (1 core = 100%) / Energy |
|---|---:|---:|---:|---:|
| Title screen & menus (frames 900–5,100, steady windows) | 60.0 | 16.64–16.69 / 17.15–17.62 ms | 1.64–2.08 / 1.91–2.55 ms | 26–52% / 0.08–0.33 W |
| Level 01 (`01. Unconscious`) active flight & boost (frames 1,200–1,500) | 59.6 | 16.67 / 17.31 ms | 1.99 / 2.29 ms | 46% / 0.11 W |
| Level 01 (`01. Unconscious`) steady gameplay (frames 1,800–2,400) | 59.8–60.0 | 16.66–16.68 / 17.44–17.56 ms | 2.11–2.20 / 2.60–2.64 ms | 35–40% / 0.21–0.27 W |

Steady intervals without scene transitions or screenshot writes hit **59.6–60.0 fps**; intervals containing level loads or PNG screenshot writes measured **57.8–59.2 fps**.

## Open

- Final Mac app (`--platform mac-app`) and iOS IPA (`--platform ios`) builds were skipped.
- Base-only (`v0`), on-foot platforming sections, later levels, save reload after completing a level, and iOS runtime remain unverified.
