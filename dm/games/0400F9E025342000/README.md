# Bubsy 4D (`0400F9E025342000`)

The [game profile](game.tsv) registers Switch 2 base `v0` (display version `1.4.1`, `1.56 GB` NUP with `10` license-only DLCs `0400F9E025343001`–`0400F9E02534300A`). The game runs on Unity `6000.0.62f1` IL2CPP with FMOD and statically linked `NintendoSDK_movie` on Nintendo SDK `20.5.29` (Ounce / Switch 2) and NVN2 (device API `231.30`).

## What it needs

| Setting | Why |
|---|---|
| `modules main sdk` | `main` (`139.8 MB` text) imports only from `sdk` and the host; no `subsdk*` modules ship. |
| `mem_reserve 0x1a8000000`, `mem_alias 0x180000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x1000000` | The NPDM declares `16 MiB` of system resource on the Switch 2's `9 GiB` pool; Unity maps its own alias regions and never sets a heap. Opening cutscene and spaceship hub gameplay peaked at alias `+5.12 GiB` (`3.38 GiB` mapped at once, settling at `2.97 GiB` / `+4.74 GiB`), so the alias region is sized to `6 GiB` (`0x180000000`) for headroom. |
| `romfs_marker Data/resources.assets.resS` | Identifies the `212`-file (`1.47 GB`) Unity RomFS. |
| `zip_store .assets:.bin:.bundle:.dat:.png:.resource:.ress:.metallib` | Stores already-packed Unity assets, Addressables bundles, and Metal shader libraries without recompression. |
| `shader_groups /Data/=data`, `depth_mode zero` | Unity shaders live in `/Data/` (plus `11` built-in GLSLC outputs in `main`), and Unity calls `nvnDeviceSetDepthMode` with `near = 0` before its first frame. |

No game-specific rewriter cuts or host workarounds are needed; the shared SDK-wide `AddressRegionManager` node-area patch applies automatically to `sdk`.

## Mac verification

- Tested in the Mac development host (`scripts/build_ipa_from_nsp.py --platform mac`) on an Apple M6 (`Mac18,5`, `16 GB`, `macOS 27.3.1`, Xcode `27.3` `27C47` / `metalfe-32023.928.1`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, fresh save).
- Booted cleanly on a `3840×2160` swapchain (`3` textures, format `0x25`, `1920×1080` picture shape, upper-left window origin, `near = 0` depth mode, present interval `1`) through the VP8 intro video (`153` packets, `3.28 ms` mean decode), loading screen, in-engine living-room cutscene, spaceship transition, and playable 3D spaceship hub (Virgil dialogue, jumping, HUD prompts) across `26,400` frames with **0 game `[RED]` lines**, **0 pipeline archive misses**, **0 draw waits**, and `22` atomic save commits (`SaveData0`, `SaveData1`, `SaveData2`, `SettingsData`).
- Stereo 48 kHz audio (`audio #0` via `OpenAudioOut OutputStream`, `240` frames) had `3` underruns (`12.7 ms` zero-padded) during initial startup in the first `2,000` callbacks, then **0 underruns** (`0.0 ms` zero-padded) across the next `82,000` callbacks.
- Resident memory settled flat at `3,106–3,253 MiB` (`1,263–1,433 MiB` GPU allocated) during the opening cutscene and `3,613–3,665 MiB` (`1,647 MiB` GPU allocated) in the spaceship hub with no growth.

## Frame rate

The game sets present interval `1` and paces natively at `60.0 fps` on the host display link (`3840×2160` swapchain, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, Apple M6, `macOS 27.3.1`):

| Scene | Resolution | Average FPS | Frame time p50 / p95 | GPU time p50 / p95 |
|---|---|---:|---:|---:|
| Opening video / loading | `3840×2160` | `60.0` | `16.81 / 17.92 ms` | `0.82 / 2.18 ms` |
| Living-room intro cutscene (3D) | `3840×2160` | `60.0` | `16.66–16.67 / 16.87–17.20 ms` | `6.20–6.81 / 8.47–10.77 ms` |
| Spaceship hub (3D playable) | `3840×2160` | `60.0` | `16.65–16.67 / 16.78–17.18 ms` | `5.98–6.94 / 7.40–9.35 ms` |

## Shaders and pipeline prewarm

- `shader_split.py` extracted `4,525` shaders (`2,060` vertex, `2,064` pixel, `347` compute, `20` hull, `20` domain, `14` geometry; `4,514` from `/Data/` and `11` built-in from `main`). All `4,525` compiled for macOS on chain `fcf0003672c2` (`Xcode 27.3`, Metal `32023.928`) in `37 s` with `0` failures, `0` unresolved bindings, and `0` lost branches.
- `2,057` variation pairs (`2,044` pipeline bases prebuilt in `12.0 s`, `0` failures).
- The [prewarm seed](pso_manifest.tsv.gz) holds `133` rows (`118` render pipelines, `15` compute pipelines; all prebuilt in `1.0 s` with `0` failures), which covered every pipeline used across boot, intro cutscene, and spaceship hub (`0` new rows recorded).

## Driving it on the Mac

Run `scripts/build_ipa_from_nsp.py "<NUP folder>" --platform mac` for a development build and run the printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). Press `A` to advance the opening living-room dialogue through the spaceship transition and Virgil's intro to enter playable 3D hub control (`B` jumps, `A` talks / interacts).

## Open

- Platforming stages past the spaceship hub (VR Sims / levels), save reload, final Mac `.app` and iOS `.ipa` builds (skipped on request), and iOS device testing remain open.
