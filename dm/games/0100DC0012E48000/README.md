# Wreckfest (`0100DC0012E48000`)

Switch update 1.0.2 (`v131072`) over the base game (`v0`) uses Bugbear Entertainment's ROMU engine, Wwise, Nintendo SDK 12.3.9 and NVN. The [profile](game.tsv) loads `main` and `sdk` with no game-specific code patches.

## What it needs

- **Address space**: the NPDM declares 0 MB of system resource (`sys_resource 0x0`), so `IsVirtualAddressMemoryEnabled` is false and the game sets a 2.96 GiB conventional heap inside the 3.00 GiB heap region (`mem_reserve 0xf0000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`).
- **Near-zero depth (`depth_mode zero`)**: the game calls `nvnDeviceSetDepthMode` with near = 0; setting `depth_mode zero` matches offline pipeline preparation to runtime `main0_z` vertex entries so all 78 archived bases from `pso_manifest.tsv.gz` are reused at boot.
- **60 fps display pacing (`fps_target 60`, `present_interval display`)**: the game requests present interval 2 (30 fps) on Switch and advances simulation by real elapsed time (verified below). The launcher's **Frame rate** setting also offers 30 fps.

## Shaders

`shader_split.py` finds all 468 GLSLC binary shaders under `data/shader/` (234 vertex `.glslcv`, 234 pixel `.glslcf`). On 2026-12-18 with Xcode 27.3 (`27C47`), Apple Metal `32023.928` (`metalfe-32023.928.1`) and shader chain `c0e6d4725a27`, all 468 stages built with zero failures, zero unresolved bindings, zero silent losses, 0 unbounded `c1` shaders, and 1,055 bounded uniform slots across 391 shaders (`cb_extent.tsv`). `pso_prebuild` prepared all 140 prewarm lines from `pso_manifest.tsv.gz` (78 unique bases, 0 failed), and the permanent-profile boot reused all 78 bases from the archive in 0.00 s.

## Mac controls

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and launch with the printed command. Press **A** at the title screen, **A** on **Career**, **A** on **Regional Juniors**, **A** on the opening **Fairfield Grass Field** demolition arena event, and **A** in the paddock (`EAT DIRT!`) to start the event. Hold **ZR** to accelerate, steer with the left stick, and press **Y** to reset. Set `DM_METAL_HUD=1` for the Metal performance HUD.

## Mac validation

- On 2026-12-18 on an Apple M6 (16 GB) with macOS 27.3 (`26C62`), Xcode 27.3 (`27C47`) and shader chain `c0e6d4725a27`, the windowed Mac development host (1600 × 900 render target in a 1280 × 720 window, audio and Metal HUD enabled) booted 1.0.2 (`v131072`) with all 12 DLC licences reported (`{1..12}`).
- **Native 30 fps (`present_interval game`, interval 2)**: navigated the title screen, Career menus, paddock, and entered the **Fairfield Grass Field** demolition arena (16 lawnmowers), drove full throttle into a head-on collision (`HEAD-ON! 100`, ragdoll eject, `PRESS Y TO RESET`), committed saves atomically, settled at 1,626–1,908 MB resident / 2,009–2,397 MB GPU allocated, reported zero `[RED]` lines and zero audio underruns across 14,000 callbacks, and exited cleanly on `SIGTERM`.
- **Permanent profile at 60 fps (`fps_target 60`, `present_interval display`, no environment overrides)**: reused all 78 archived pipeline bases in 0.00 s, navigated the same route into active driving in **Fairfield Grass Field**, settled at 1,617–1,800 MB resident / 2,076–2,365 MB GPU allocated across 3,300+ frames, reported zero `[RED]` lines and zero audio underruns across 10,000 callbacks, and exited cleanly on `SIGTERM`.
- **Simulation speed & consecutive frames**: at native 30 fps the 3-minute arena timer stepped from `02:57` (frame 1,200) to `02:47` (frame 1,500; 300 frames = 10.0 s). At 60 fps the timer stepped from `02:56` (frame 2,400) to `02:46` (frame 3,000; 600 frames = 10.0 s) and `02:36` (frame 3,600; 600 frames = 10.0 s), confirming 1× real-time pacing. Four consecutive active-driving frames (2,690–2,693 at 63 km/h) differed by 62.4%–65.1% of raw bytes on every step.

## Frame rate

Windowed Mac development host on Apple M6 (16 GB), macOS 27.3 (`26C62`), audio and Metal HUD enabled, rendering at 1600 × 900 into a 1280 × 720 drawable (300-frame host timing windows):

| Mode & scene | Game FPS | Frame time p50 / p95 | GPU p50 / p95 |
|---|---:|---:|---:|
| Native 30 fps — title / menus (frames 301–600) | 29.8 | 33.33–33.38 / 33.76–34.00 ms | 5.63–6.29 / 7.83–7.88 ms |
| Native 30 fps — Fairfield Grass Field arena (frames 1,201–2,100) | 29.8–29.9 | 33.36–33.41 / 34.06–34.97 ms | 4.48–5.54 / 6.55–7.64 ms |
| Default 60 fps — title / menus (frames 301–600) | 59.8 | 16.65 / 18.67 ms | 6.16 / 9.15 ms |
| Default 60 fps — paddock (frames 1,801–2,400) | 59.8–60.0 | 16.61–16.64 / 17.77–17.87 ms | 6.01–6.09 / 8.13–8.25 ms |
| Default 60 fps — Fairfield Grass Field arena (frames 2,401–3,300) | 58.4–59.6 | 16.65–16.79 / 17.88–19.07 ms | 4.27–5.22 / 6.29–7.59 ms |

## Open

Circuit races, later championships, garage customization, multiplayer/LAN, save reload after career progress, base-only (`v0`) play, and iOS remain untested. Final Mac app and iOS IPA builds were skipped.

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports a short check of build 1.0.2 on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main`: **60 fps** in a race. Longer play remains untested.
