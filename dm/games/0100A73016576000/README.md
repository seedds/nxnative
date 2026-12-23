# Tinykin (`0100A73016576000`)

The [profile](game.tsv) registers Switch update `1.1.1` (`v262144`) over the base NSP (`v65536`). It uses Unity `2020.3.35f1` IL2CPP, Wwise, FMOD, Nintendo SDK `14.3.0`, and NVN. `subsdk0` is `NintendoSDK_movie`.

## What it needs

- **Address space (`stdalloc_cap 0x40000000`)**: the NPDM declares 16 MiB of system resource (virtual address memory). The shared SDK matchers apply both the node-area cut (`sdk+0x12d8b0`, `sdk+0x12d94c`, 1 GiB → 62 MiB) and the 2 MiB large-region alignment (`sdk+0x12daa4`, `sdk+0x12daac`, `sdk+0x12dab0`). Without `stdalloc_cap`, `nn::mem::StandardAllocator::Initialize` (returning to `main+0x3d29c0`) reserves 3.14 GiB and pushes the boot check to alias `+4.25 GiB` of unentitled iOS's `4.375 GiB` (`0x118000000`) layout before entering 3D gameplay. Setting `stdalloc_cap 0x40000000` (1 GiB) keeps the Switch hardware application pool (`0xCD500000`) and brings the 15-second boot check to `+2.71 GiB` and live Transidor Crossing gameplay on the compact iOS layout to `+3.01 GiB` (`1.75 GiB` mapped), leaving `1.37 GiB` of alias headroom.
- **Near-zero depth (`depth_mode zero`)**: the game sets NVN `near = 0` (`nvnDeviceSetDepthMode`), so offline pipeline bases are built for `main0_z` vertex entries.
- **60 fps target (`fps_target 60`)**: the game runs at present interval 2 (30 fps) on Switch. The shared Unity internal-call matcher (`unity_fps.py`) locates `Application.targetFrameRate` (`main+0x5252508`) and `QualitySettings.vSyncCount` (`[[main+0x55d4ee0]+0x30] + [[main+0x55d4ee0]+0x4c] * 0xa8 + 0x68`), changing level 0 `vSyncCount` from `2` to `1` for locked 60 fps (`DM_FPS_TARGET=0` restores native 30 fps).
- **No game-specific code patches**: no `patches.py` or host overrides are needed.

## Shaders

`shader_split.py` extracted 12,333 unique shader stages (56 compute, 519 geometry, 5,881 pixel, 5,877 vertex; 12,322 from `Data/` and 11 GLSLC outputs from `main`) and 5,873 variation pairs (+ 9 cover pairs) in 8 s. On 2026-12-23 with Apple Metal `32023.928` (`metalfe-32023.928.1`) and shader chain `b8e43bbd5791`, `dmsh_build.py` compiled all 12,333 of 12,333 Mac shader libraries with zero failures, zero undecoded bindings, and zero unfillable driver-bank reads (`11,975` uniform extent rows in `cb_extent.tsv`). Pipeline prebuild built 5,860 bases from the 5,873 variation pairs (13 left to draws, 0 failed) and all 6 inbox seed pipelines in 35.1 s. [pso_manifest.tsv.gz](pso_manifest.tsv.gz) holds 130 render pipeline lines (6 existing inbox captures from `1.1.1` plus 124 captured across the intro, loading screen, and Transidor Crossing on Mac).

## Mac validation

Tested on 2026-12-23 on an Apple M6 (`Mac18,5`, 16 GB, macOS `27.3` build `26C62`, Xcode `27.3` build `27C47`, `1920 × 1080` swapchain) with `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1`, both on the default 64 GiB Mac alias layout at stock 30 fps and on the compact unentitled iOS layout (`DM_ALIAS_SIZE=0x118000000 DM_KEEP_ALIAS_CUTS=1`) at `DM_FPS_TARGET=60` (55 s / 3,300+ frames):

- Booted cleanly through the tinyBuild logo, VideoToolbox H.264 opening movie (`1920 × 1080`, 25 fps, profile 66, subtitles and `Skip B`), Ridmi opening dialogue, and live 3D gameplay in Transidor Crossing (Chrysal Hub) with working left-stick movement and Ridmi cutscene trigger.
- Transactional save data (`SaveData:` → `SaveGame.save` and `Tinykin.settings`) mounted, committed, and reloaded cleanly straight back into Transidor Crossing.
- Zero `[RED]` lines, zero `UNIMPL` calls, zero missing shaders (`DM_NVN_SHDUMP` empty), and zero crashes across all runs.
- Stereo 48 kHz audio ran with `0` underruns (`0.0 ms` zero-padded) across all `10,000` device callbacks in the 55-second 60 fps compact-alias run.
- Resident memory settled at `2,484 MB` (`702 MB` GPU allocated) at frame 1,800 and remained flat through frame 3,000+ (no further delta reports).

On the Mac keyboard (`J` = A, `K` = B, arrows / WASD = left stick), press `K` during the opening movie to show **Skip B** and press/hold `K` to skip, then press `J` through the opening dialogue to enter Transidor Crossing (on subsequent boots with a save, press `J` to load directly into the hub).

## Frame rate

Tinykin natively paces at 30 fps (`present interval 2`). With `fps_target 60`, the host sets Unity's `QualitySettings.vSyncCount` from `2` to `1` ([Unity's frame-rate settings](../../../docs/reference/frame-rate.md#unitys-vsynccount-and-targetframerate-found-through-the-internal-call-table)). Identical timed `0.8 s` left-stick walks (`LLeft~0.8`) from the Transidor Crossing spawn pad produced matching displacement and camera framing at 30 fps and 60 fps, confirming `1.0×` game speed.

Measured on the Apple M6 Mac window (`1920 × 1080` swapchain, 300-frame steady windows without screenshot writes):

| Mode & Scene | Game FPS | Frame time p50 / p95 | GPU p50 / p95 | CPU (1 core = 100%) / Energy |
|---|---:|---:|---:|---:|
| Stock 30 fps — Transidor Crossing (frames 600–900) | 30.0 | 33.35 / 33.97 ms | 4.11 / 5.70 ms | 41% / 0.15 W |
| 60 fps target (`compact alias`) — Boot & load (frames 300–600) | 60.0 | 16.66 / 16.96 ms | 0.26 / 0.45 ms | 14% / 0.03 W |
| 60 fps target (`compact alias`) — Transidor Crossing (frames 1,800–3,000) | 60.0 | 16.66–16.68 / 17.20–18.23 ms | 3.41–3.99 / 3.75–4.72 ms | 36–42% / 0.38–0.51 W |

## Open

- Final Mac app (`--platform mac-app`) and iOS IPA (`--platform ios`) builds were skipped.
- Base-only (`v65536`), later rooms and Tinykin throwing/puzzle gameplay, and iOS device runtime remain unverified.
