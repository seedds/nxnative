# Biped 2 (`01004240237F6000`)

Update 2.0.1 (`v393216`) over the base game (`v0`). SDK 20.5.15, Unity 6000.1.14f1 IL2CPP with Wwise and FMOD on NVN. Modules `main`, `subsdk0` (`NintendoSDK_movie`) and `sdk`, plus 5 registered NROs in RomFS (43.1 MB). Plays on the Mac (MacBook Air M4, macOS 27.3.1) as a double-clickable Mac app (`Biped 2.app`, 10 GB, ad-hoc signed) at 60 fps in both menus and gameplay with no `[RED]` log lines.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `sys_resource 0x1000000` | [`game.tsv`](game.tsv) | the NPDM's 16 MB of system resource: virtual address memory |
| 5 GB guest layout: `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000` | `game.tsv` | the NSP script's layout for a game with a system resource; the pool is the Switch's |
| `depth_mode zero` | `game.tsv` | the game calls `nvnDeviceSetDepthMode` with near = 0 (the NSP script's check boot) |
| `fps_target 60`, `present_interval display` | `game.tsv` | raises gameplay from 30 fps to 60 fps: see [Frame rate](#frame-rate) |

No code of the game is cut.

## Memory

- In the NSP script's address region check (first 15 s in `nnMain`), the game's regions reach alias `+2.13 GB` of the `4.38 GB` alias region.

## Files and shaders

- RomFS (`v393216`): 416 files, 5.94 GB, including 5 `.nro` / 5 `.nrr` files (43.1 MB), Wwise `.wem` (72) and `.bnk` (19), 7 `.webm` and 2 `.mp4` videos. All 5 registered NROs are collected and rewritten cleanly.
- 100,344 shaders: 50,101 vertex, 50,106 pixel, 136 compute and 1 geometry shader (100,320 from `Data/`, 13 from NROs, 11 GLSLC outputs from `main`), 50,092 variation pairs (+18 cover). All built for the Mac with no failures (`lost without failing: nothing`, `unrecognized binding kind 0`).
- Offline Mac pipeline archive (`applegpu_g16g`): 50,079 render bases + 136 compute pipelines (2,382 MB across 2 files, 13 layer-output pairs left to the device) plus 342 unique prewarm pipelines compiled from 417 rows of [`pso_manifest.tsv.gz`](pso_manifest.tsv.gz) (10 MB, 0 left out).

## Frame rate

- By default the game runs menus at 60 fps and gameplay at 30 fps (`Application.targetFrameRate` = `30`, `QualitySettings.vSyncCount` level 0 = `2`).
- The host finds both automatically through Unity's internal-call table (`dm/tools/unity_fps.py`): `targetFrameRate` at `main+0xa89a120`, `vSyncCount` at `[main+0xab9c108]+0x20 + [+0x64] * 0x100 + 0x88`.
- Tested on the Mac with `DM_FPS_TARGET=60` and `DM_PRESENT_INTERVAL=display` in `env.txt`: the log reports `Application.targetFrameRate 30 → 60 fps` and `QualitySettings.vSyncCount (level 0) 2 → 1 vsyncs (60 fps)`, and gameplay runs cleanly at 60 fps with normal speed.
- Power log up to frame 1200 on MacBook Air M4: `58.4 fps`, CPU `1.30 W` (`22.2 mJ` per frame, `53%` of one core, `95%` on performance cores).

## Testing

- 2026-12-26, Mac (MacBook Air M4, macOS 27.3.1, Xcode 27.3, shader chain `639cc368a284`): built `Biped 2.app` (10 GB, ad-hoc signed) from `v0` + `v393216` (2.0.1) using the provisional profile, then ran with `DM_FPS_TARGET=60` and `DM_PRESENT_INTERVAL=display`.
- Menus and gameplay ran smoothly at 60 fps with normal game speed and 0 `[RED]` lines across the entire log (`grep "\[RED\]"` empty).
- Not tested: iPhone / iPad builds, full playthrough, later levels, long-session memory growth, and a rebuild on the newer shader chain `a0c0ae340c91`.

## Open

- `Job.Worker 0` yields frequently (`14653` times up to frame 1200), already mitigated by the host's back-off sleeps (1.30 W total CPU).
