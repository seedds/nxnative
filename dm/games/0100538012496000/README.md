# Grindstone (`0100538012496000`)

The [profile](game.tsv) registers Switch update `1.1.35` (`v1638400`) over the base NSP (`v0`). It uses Unity `2021.3.8f1` IL2CPP, FMOD, Nintendo SDK `14.3.0`, and NVN. `subsdk0` is `NintendoSDK_movie`.

## What it needs

- **Address space (`stdalloc_cap 0x40000000`)**: the NPDM declares 16 MiB of system resource (virtual address memory). The shared SDK matchers apply both the node-area cut (`sdk+0x12d8b0`, `sdk+0x12d94c`, 1 GiB → 62 MiB) and the 2 MiB large-region alignment (`sdk+0x12daa4`, `sdk+0x12daac`, `sdk+0x12dab0`). Without `stdalloc_cap`, `nn::mem::StandardAllocator::Initialize` (returning to `main+0xa11840`) reserves 3.14 GiB while mapping ~446 MiB by Level 1, which alongside Unity's own virtual allocations (`main+0x13ef4e8`) pushes alias reach to `+4.47 GiB` in the 15-second boot check and `+5.44 GiB` in Level 1 — past unentitled iOS's `4.375 GiB` (`0x118000000`) layout. Setting `stdalloc_cap 0x40000000` (1 GiB) keeps the Switch hardware application pool (`0xCD500000`) and brings Level 1 alias reach down to `+3.30 GiB` (441.8 MiB mapped inside `StandardAllocator`, 1.92 GiB total mapped), leaving `1.08 GiB` of alias headroom inside the compact iOS layout.
- **Near-zero depth (`depth_mode zero`)**: the game sets NVN `near = 0` (`nvnDeviceSetDepthMode`), so offline pipeline bases are built for `main0_z` vertex entries.
- **No game-specific code patches**: no `patches.py` or host overrides are needed.

## Shaders

`shader_split.py` extracted 867 unique shader stages (56 compute, 1 geometry, 407 pixel, 403 vertex; 856 from `Data/` and 11 GLSLC outputs from `main`) and 385 variation pairs (+ 6 cover pairs) in 6 s. On 2026-12-23 with Apple Metal `32023.928` (`metalfe-32023.928.1`) and shader chain `b8e43bbd5791`, `dmsh_build.py` compiled all 867 of 867 Mac shader libraries with zero failures (`695` uniform extent rows in `cb_extent.tsv`). Pipeline prebuild built 373 bases from the 385 variation pairs (12 left to draws, 0 failed) and all 18 inbox seed pipelines in 2.7 s. [pso_manifest.tsv.gz](pso_manifest.tsv.gz) holds 23 render pipeline lines (18 existing inbox captures from `1.1.35` / `1.1.36` plus 5 captured across the mountain map and Level 1 on Mac).

## Mac validation

Tested on 2026-12-23 on an Apple M6 (`Mac18,5`, 16 GB, macOS `27.3` build `26C62`, Xcode `27.3` build `27C47`, `1920 × 1080` swapchain) with `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1`, both on the default 64 GiB Mac alias layout and on the compact unentitled iOS layout (`DM_ALIAS_SIZE=0x118000000 DM_KEEP_ALIAS_CUTS=1`, 60 s / 3,300+ frames):

- Booted cleanly through the loading screen, VideoToolbox H.264 intro comic (`1920 × 1080`, profile 77), title screen (`v1.1.35-3744r`), mountain map, tutorial prompts, and live Level 1 puzzle board with responsive directional selection and chain prompts.
- Transactional save data (`saveData:`) mounted cleanly.
- Zero `[RED]` lines, zero `UNIMPL` calls, and zero crashes across both runs.
- Stereo 48 kHz audio ran with `0` underruns (`0.0 ms` zero-padded) across all `10,000` device callbacks in the 60-second compact-alias run.
- Resident memory settled at `2,480 MB` (`542 MB` GPU allocated) at frame 1,200 and stayed flat through frame 3,300 (no further delta reports).

On the Mac keyboard (`J` = A, `K` = B, arrows / WASD = D-pad / left stick), press A/B to advance past the intro comic and press A on **PLAY** to enter the mountain map and Level 1; select adjacent matching creeps with directions and press A (`GO!`) to attack.

## Frame rate

The game runs natively at 60 fps (`present interval 1`; no frame-rate patch needed). Measured on the Apple M6 Mac window (`1920 × 1080` swapchain, 300-frame timing windows, compact-alias verification run):

| Scene | Game FPS | Frame time p50 / p95 | GPU p50 / p95 | CPU (1 core = 100%) / Energy |
|---|---:|---:|---:|---:|
| Intro movie & title screen (frames 600–900) | 59.4–59.8 | 16.67 / 16.76–16.77 ms | 0.62–1.46 / 3.41–3.53 ms | 17–18% / 0.07–0.25 W |
| Mountain map & tutorial (frames 1,500–1,800) | 59.8 | 16.67 / 16.76–16.80 ms | 1.16–1.20 / 3.09–3.16 ms | 14–17% / 0.28–0.33 W |
| Level 1 puzzle board (frames 2,400–3,300) | 59.4–60.0 | 16.67 / 16.72–16.79 ms | 0.90–1.28 / 2.82–3.25 ms | 10–17% / 0.19–0.40 W |

Intervals without screenshot writes hit **60.0 fps**; intervals writing screenshots or transitioning scenes measured **58.4–59.8 fps**.

## Open

- Final Mac app (`--platform mac-app`) and iOS IPA (`--platform ios`) builds were skipped.
- Base-only (`v0`), save commit/reload after clearing a level, later mountain stages, and iOS runtime remain unverified.
