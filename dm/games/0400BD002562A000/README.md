# RIICHI MAHJONG (`0400BD002562A000`)

The [game profile](game.tsv) registers Switch 2 base `v0` (display version `1.0.2`, `0.78 GB` NUP, no updates or DLC). The game runs on Unity `6000.0.52f1` IL2CPP with FMOD and statically linked `NintendoSDK_movie` on Nintendo SDK `20.5.17` (Ounce / Switch 2) and NVN2 (device API `231.30`).

## What it needs

| Setting | Why |
|---|---|
| `modules main sdk` | `main` (`55.0 MB` text) imports only from `sdk` and the host; no `subsdk*` modules ship. |
| `mem_reserve 0x1a8000000`, `mem_alias 0x180000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x1000000` | The NPDM declares `16 MiB` of system resource on the Switch 2's `9 GiB` pool; Unity maps its own alias regions and never sets a heap. Boot reached alias `+3.85 GB`, and entering a 3D Mahjong match peaked at alias `+5.04 GB` (`3.01 GB` mapped at once, settling at `2.98 GB`), exceeding the provisional `4.375 GiB` guess; the alias region is sized to `6 GiB` (`0x180000000`) for headroom. |
| `romfs_marker Data/sharedassets0.assets.resS` | Identifies the `30`-file (`0.73 GB`) Unity RomFS. |
| `zip_store .assets:.bin:.bundle:.dat:.mp4:.ress:.metallib` | Stores already-packed Unity assets, Addressables bundles, the H.264 logo video, and Metal shader libraries without recompression. |
| `shader_groups /Data/=data`, `depth_mode zero` | Unity shaders live in `/Data/` (plus `11` built-in GLSLC outputs in `main`), and Unity calls `nvnDeviceSetDepthMode` with `near = 0` before its first frame. |

No game-specific rewriter cuts or host workarounds are needed; the shared SDK-wide `AddressRegionManager` node-area patch applies automatically to `sdk`, and the shared `Unity 6000.0 FMOD OutputAudioStream::init` duplicate-start patch applies automatically to `main`.

## Mac verification

- Tested in the Mac development host (`scripts/build_ipa_from_nsp.py --platform mac`) on an Apple M6 (`Mac18,5`, `16 GB`, `macOS 27.3.1`, Xcode `27.3` `27C47` / `metalfe-32023.928.1`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, fresh save).
- Booted cleanly on a `3840×2160` swapchain (`3` textures, format `0x38`, `1920×1080` picture shape, upper-left window origin, `near = 0` depth mode, present interval `1`) through the H.264 intro logo video (`logo.mp4`, `3840×2160`, `92` packets, `3.88 ms` mean decode), title screen, language selection, main mode menu, and active 3D Riichi Mahjong match (tile draw/discard, melds, and CPU turns) across `12,000+` frames with **0 `[RED]` lines**, **0 `[YELLOW]` lines**, **0 pipeline archive misses**, **0 draw waits**, and `3` atomic save commits (`save01`).
- Stereo 48 kHz audio (`audio #0` via `OpenAudioOut OutputStream`, `240` frames) ran with **0 underruns** (`0.0 ms` zero-padded) across `42,000` callbacks.
- Resident memory settled flat at `2,462–2,464 MiB` on the title screen and `3,376–3,403 MiB` (`1,187–1,192 MiB` GPU allocated) during an active 3D Mahjong match with no growth.

## Frame rate

The game sets present interval `1` and paces natively at `60.0 fps` on the host display link (`3840×2160` swapchain, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, Apple M6, `macOS 27.3.1`):

| Scene | Resolution | Average FPS | Frame time p50 / p95 | GPU time p50 / p95 |
|---|---|---:|---:|---:|
| Title screen (3D tiles) | `3840×2160` | `59.9–60.1` | `16.66–16.67 / 16.86–16.93 ms` | `6.53–6.70 / 9.83–10.68 ms` |
| Active 3D Mahjong match | `3840×2160` | `59.7–60.3` | `16.64–16.68 / 16.94–17.40 ms` | `7.54–8.66 / 8.58–10.72 ms` |

## Shaders and pipeline prewarm

- `shader_split.py` extracted `5,199` shaders (`2,539` vertex, `2,543` pixel, `116` compute, `1` geometry; `5,188` from `/Data/` and `11` built-in from `main`). All `5,199` compiled for macOS on chain `481d0309988f` (`Xcode 27.3`, Metal `32023.928`) in `36 s` with `0` failures, `0` unresolved bindings, and `0` lost branches.
- `2,536` variation pairs (`1,929` pipeline bases prebuilt in `9.5 s`, `0` failures).
- The [prewarm seed](pso_manifest.tsv.gz) holds `44` render pipeline rows (`12` prior inbox rows from `1.0.2` plus `32` gameplay rows recorded across language selection, menus, and an active 3D Mahjong match).

## Driving it on the Mac

Run `scripts/build_ipa_from_nsp.py "<NUP folder>" --platform mac` for a development build and run the printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). Press `A` on the title screen, `X` on the first-run Language screen to confirm English, and `A` to start a Mahjong match (`L`/`R` stick or D-pad selects tiles, `A` discards).

## Open

- Full match completion, hand scoring, customization menus, other modes (3-player / 4-player rules), save reload, final Mac `.app` and iOS `.ipa` builds (skipped on request), and iOS device testing remain open.
