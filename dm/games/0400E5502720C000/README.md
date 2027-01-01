# TRUXTON EXTREME (`0400E5502720C000`)

The [profile](game.tsv) registers Switch 2 base version `1.0.3` (`v0`, `9.50 GB` NUP, no updates or DLC). The game runs on Unity `6000.3.7f1` IL2CPP with FMOD and statically linked `NintendoSDK_movie` on Nintendo SDK `20.5.28` (Ounce / Switch 2) and NVN2 (`device API 231.30`).

## What it needs

| Setting | Why |
|---|---|
| `modules main sdk` | `main` (`142.2 MB` text) statically links `NintendoSDK_movie` and imports only from `sdk` and the host; no `subsdk*` modules ship. |
| `mem_reserve 0x1a8000000`, `mem_alias 0x180000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x1000000` | The NPDM declares `16 MiB` of system resource on the Switch 2's `9 GiB` pool; Unity maps its own alias regions and never sets a heap. The startup region check reached alias `+2.24 GiB`, and the opening movies, tutorial, title screen, and Stage 1 combat peaked at alias `+4.51 GiB` (`3.02 GiB` mapped simultaneously, settling at `2.75 GiB`), so the alias region is sized to `6 GiB` (`0x180000000`, with the standard `640 MiB` reserve alongside it) for headroom. |
| `romfs_marker Data/StreamingAssets/Switch2/Comic/35d9df9e42f9a673bfb0fc37606565ce.bundle` | Identifies the `202`-file (`9.41 GB`) Unity RomFS (`127` UnityFS `.bundle` archives and `48` H.264 `.mp4` videos under `Data/StreamingAssets/nxmovies/`). |
| `zip_store .assets:.bundle:.dat:.mp4:.png:.ress:.metallib` | Stores already-packed Unity assets, bundles, MP4 videos, and Metal shader libraries without recompression. |
| `shader_groups /Data/=data`, `depth_mode zero` | Unity shaders live under `/Data/` (plus `11` built-in GLSLC outputs in `main`), and Unity calls `nvnDeviceSetDepthMode` with `near = 0` before its first frame. |

No game-specific rewriter cuts or host workarounds are needed. The shared SDK function-matched node-area cut (`AddressRegionManager` `1 GB -> 62 MB`) applies to `sdk`, and `unity_fps.py` locates `Application.targetFrameRate` and `QualitySettings.vSyncCount`.

## Mac verification

- Tested in the Mac development host (`scripts/build_ipa_from_nsp.py "<game folder>" --platform mac`) on an Apple M6 (`16 GB`, `macOS 27.3.1`, Xcode `27.3` / `metalfe-32023.928.1`, chain `d79374484c89`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`).
- Booted cleanly at `1920×1080` crop on a `3840×2160` swapchain (`upper-left` window origin, `near = 0` depth mode) through initial language selection, autosave notice, publisher/developer logos, the `1920×1080` H.264 opening movie (`92` packets decoded via VideoToolbox at `30 fps`, `1.73–2.20 ms` average), interactive tutorial flight and shooting, tutorial skip (`+` → **Yes**), title screen (`v1.0.3`, **HEART STARTER** / **STORY** / **TEAM** / **EXTRAS** / **OPTIONS**), the cruiser launch sequence (`178` H.264 packets decoded at `1.52 ms` average), and active Stage 1 combat with enemy waves, explosions, powerups, and live score updates with `0` `[RED]` lines, `0` `UNIMPL` calls, and atomic transactional `save:` writes (`AutoSaveData`, `4 MiB`).
- Stereo 48 kHz audio (`audio #0` via `OpenAudioOut OutputStream`, `240` frames, FMOD) ran with `0` underruns (`0.0 ms` zero-padded, `4.0` blocks queued on average) across all steady-state callbacks (`10,000` callbacks across menus, tutorial, and Stage 1 combat; brief startup underruns occurred only during initial scene load).
- Resident memory settled flat at `1,880–1,887 MB` (`467 MB` Metal GPU allocated) on boot/menus, `2,438–2,537 MB` (`706–782 MB` Metal GPU allocated) across tutorial and title screen, and `3,120 MB` (`930 MB` Metal GPU allocated, `172–202` residency set allocations / `880–890 MB`, `2.75 GB` guest mapped after launch movie unload, `+4.51 GB` alias high-water mark) in Stage 1 combat with no unbounded growth.

## Frame rate

The game sets present interval `1` and paces natively at `60.0 fps` without a frame-rate patch. Measured across settled 300-frame windows (without screenshot capture I/O) on an Apple M6 (`16 GB`, `macOS 27.3.1`, `1920×1080` crop on a `3840×2160` swapchain, `DM_AUDIO=1`):

| Scene | Settled FPS | Frame time p50 / p95 | Submit+present p50 / p95 | GPU p50 / p95 | CPU / Energy |
|---|---:|---:|---:|---:|---:|
| Boot / menus | `60.0` | `16.67 / 17.57 ms` | `0.61 / 0.83 ms` | `3.60 / 5.18 ms` | `30%`, `0.17 W` |
| Opening H.264 movie (`30 fps` video) | `60.0` | `16.66 / 17.08 ms` | `0.22 / 0.46 ms` | `3.46 / 7.05 ms` | `96%`, `2.96 W` |
| Tutorial (flight and shooting) | `60.0` | `16.66–16.68 / 16.78–17.01 ms` | `0.31–0.82 / 0.37–1.16 ms` | `6.68–6.73 / 9.99–10.39 ms` | `20–49%`, `0.30–0.77 W` |
| Title screen (`v1.0.3`) | `60.0` | `16.67 / 16.93 ms` | `0.85 / 1.31 ms` | `5.96 / 8.06 ms` | `47%`, `0.28 W` |
| Stage 1 opening and combat (Heart Starter) | `60.0` | `16.67 / 16.92–17.54 ms` | `0.66–1.01 / 0.96–1.42 ms` | `6.39–6.45 / 9.29–9.39 ms` | `47–58%`, `0.44–0.48 W` |

## Shaders and pipeline prewarm

- `shader_split.py` extracted `20,180` shaders (`10,013` vertex, `10,017` pixel, `149` compute, `1` geometry; `20,169` from `/Data/` and `11` built-in GLSLC outputs from `main`). All `20,180` translated and compiled cleanly for the Mac on chain `d79374484c89` with `0` failures (`3:03` on an Apple M6).
- Pipeline prebuild processed `10,010` shader variation pairs (`9,997` bases built in `82.6 s`, `13` left to draws, `0` failed) plus the initial `63`-row prewarm manifest (`62` render pipelines, `1` compute pipeline, `0` failed in `0.3 s`).
- The [prewarm seed](pso_manifest.tsv.gz) now holds `107` unique rows (`106` render, `1` compute) from `1.0.3`, merging `44` pipelines recorded during the Mac title, launch sequence, and Stage 1 combat run into the `63`-row inbox seed.

## Driving it on the Mac

Build the Mac development host and shaders with `scripts/build_ipa_from_nsp.py "<game folder>" --platform mac`, then run its printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). On a fresh save, press `A` to confirm language and the autosave notice; during the opening tutorial, press `+`, then `Right` and `A` (**Yes**) to skip to the title screen, and press `A` on **HEART STARTER** to launch Stage 1. Move with the Left Stick / D-pad and hold `B` or `ZR` for auto-fire.

## Found on this game

- [Deferred uniform tracking and invariant stencil store elision](../../../docs/reference/rendering.md#deferred-uniform-tracking-g_ubd_cov-dynamic-bitmap-window-um_ent-16-bit-fence-offsets-ubp_get-reuse-and-invariant-stencil-store-elision): profiling Stage 1 combat on Apple M6 (`DMSH_CHAIN = 25c2cb1d85c4`) cut submit instructions per frame by `14.7%` (`6.10M → 5.20M` across `F2100–F5700`), partial UBO shadow rebuilds by `20.2%`, and TBDR attachment stores by `4.0 MB/frame` (`280 → 276 MB/frame`, `272 → 268 MB/frame` in wave 2 across the two `1920×1080` SMAA passes).

## Open

- Extended gameplay past Stage 1 (Story Mode, Team Mode, bosses, later stages), save reload, final Mac `.app` and iOS `.ipa` builds, and iOS device validation (including `6 GiB` alias headroom in later stages) remain untested.
