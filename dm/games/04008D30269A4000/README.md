# SHINOBI: Art of Vengeance (`04008D30269A4000`)

The [profile](game.tsv) registers Switch 2 base version `1.0.0` (`v0`, `31.50 GB` NUP bundled with `11` licence-only add-on contents `04008D30269A5001`–`04008D30269A500B`). The game runs on Unity `6000.0.56f2` IL2CPP with Wwise and statically linked `NintendoSDK_movie` on Nintendo SDK `20.5.14` (Ounce / Switch 2) and NVN2 (`device API 231.30`). The [original Switch edition](../010046701B488000/README.md) has its own profile.

## What it needs

| Setting | Why |
|---|---|
| `modules main sdk` | `main` (`102.2 MB` text) statically links `NintendoSDK_movie` and imports only from `sdk` and the host; no `subsdk*` modules ship. |
| `mem_reserve 0x180000000`, `mem_alias 0x158000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x1000000` | The NPDM declares `16 MiB` of system resource on the Switch 2's `9 GiB` pool; Unity maps its own alias regions and never sets a heap. The startup region check reached alias `+2.89 GiB`, and the opening movie plus Oboro Village gameplay peaked at alias `+4.11 GiB` (`3.54 GiB` mapped simultaneously, settling at `3.23 GiB`), so the alias region is sized to `5.375 GiB` (`0x158000000`) for headroom. |
| `romfs_marker Data/StreamingAssets/aa/Switch2/globalscene_scenes_all_9fbfb3a9b319396d7ec3bc40baf75f3e.bundle` | Identifies the `699`-file (`31.43 GB`) Unity RomFS (`358` UnityFS bundles, `51` Wwise `.bnk` banks, `206` `.wem` streams). |
| `zip_store .assets:.bnk:.bundle:.dat:.png:.ress:.metallib` | Stores already-packed Unity assets, bundles, Wwise banks, and Metal shader libraries without recompression. |
| `shader_groups /Data/=data`, `depth_mode zero` | Unity shaders live under `/Data/` (plus `11` built-in GLSLC outputs in `main`), and Unity calls `nvnDeviceSetDepthMode` with `near = 0` before its first frame. |

No game-specific rewriter cuts or host workarounds are needed. The shared SDK function-matched node-area cut (`AddressRegionManager` `1 GB -> 62 MB`) applies to `sdk`, and `unity_fps.py` locates `Application.targetFrameRate` and `QualitySettings.vSyncCount`.

## Mac verification

- Tested in the Mac development host (`scripts/build_ipa_from_nsp.py "<game folder>" --platform mac`) on an Apple M6 (`16 GB`, `macOS 27.3.1`, Xcode `27.3` / `metalfe-32023.928.1`, chain `c961160a56c1`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, fresh save).
- Booted cleanly at `1920×1080` crop on a `3840×2160` swapchain (`upper-left` window origin, `near = 0` depth mode) through the title screen, **Play** / **New Game 1** / **Normal Mode** / **Start Game** menus, **Oboro Village** briefing, the opening `1920×1080` VP8 movie (`2,036` packets decoded at `30 fps`, `4.80 ms` average / `16.71 ms` max), Naoko's opening dialogue, and playable standing and moving gameplay in Oboro Village across `27,300` frames with `0` `[RED]` lines, `0` `UNIMPL` calls, `0` runtime pipeline compiles or draw waits, and `4` atomic transactional `Mist:` save commits.
- All `11` add-on contents (`{1..11}`) were reported (`aoc: reporting 11 add-on contents`) and `dlc2DataMount:` mounted cleanly.
- Stereo 48 kHz audio (`audio #0` via `OpenAudioOut OutputStream`, `240` frames, `AK::EventManager`) had `0` underruns (`0.0 ms` zero-padded, `4.0` blocks queued on average) across all `90,000` device callbacks.
- Resident memory settled flat at `2,651–2,798 MB` (`425–523 MB` Metal GPU allocated) on the title/menus and `3,685–3,726 MB` (`785–807 MB` Metal GPU allocated, `155–175` residency set allocations, `3.23 GiB` guest mapped after movie unload, `+4.11 GiB` alias high-water mark) in Oboro Village with no growth.

## Frame rate

The game sets present interval `1` and paces natively at `60.0 fps` without a frame-rate patch. Measured across settled 300-frame windows on an Apple M6 (`16 GB`, `macOS 27.3.1`, `1920×1080` crop on a `3840×2160` swapchain, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`):

| Scene | Settled FPS | Frame time p50 / p95 | Submit+present p50 / p95 | GPU p50 / p95 | CPU / Energy |
|---|---:|---:|---:|---:|---:|
| Title screen | `60.0` | `16.66–16.67 / 16.80–17.05 ms` | `0.11–0.13 / 0.22–0.29 ms` | `1.56–1.60 / 1.83–1.95 ms` | `16–18%`, `0.18–0.26 W` |
| Menus (New Game / Mode) | `60.0` | `16.68 / 17.17–17.19 ms` | `0.37–0.38 / 0.45–0.47 ms` | `2.23–2.24 / 2.27–2.28 ms` | `48–50%`, `0.06–0.07 W` |
| Oboro Village briefing | `60.0` | `16.67–16.69 / 17.53–17.66 ms` | `0.77–0.90 / 1.10–1.17 ms` | `3.41–3.55 / 3.65–3.69 ms` | `44–56%`, `0.11–0.19 W` |
| Opening VP8 movie (`30 fps` video) | `60.0` | `16.60–16.72 / 18.30–18.78 ms` | `0.75–0.97 / 1.09–1.30 ms` | `1.30–1.55 / 1.81–2.06 ms` | `56–64%`, `0.13–0.23 W` |
| Naoko opening dialogue | `60.0` | `16.55–16.62 / 18.65–18.74 ms` | `0.27–0.29 / 0.35–0.37 ms` | `0.88–0.89 / 0.93–0.94 ms` | `32–37%`, `0.04–0.06 W` |
| Oboro Village gameplay (standing / moving) | `60.0` | `16.52–16.67 / 19.05–19.33 ms` | `0.81–0.96 / 1.06–1.23 ms` | `3.32–3.95 / 3.49–4.10 ms` | `50–63%`, `0.08–0.16 W` |

## Shaders and pipeline prewarm

- `shader_split.py` extracted `6,897` shaders (`3,388` vertex, `3,392` pixel, `116` compute, `1` geometry; `6,886` from `/Data/` and `11` built-in GLSLC outputs from `main`). All `6,897` translated and compiled cleanly for the Mac on chain `c961160a56c1` with `0` failures, `0` undecoded binding slots, and `0` unsupported driver-bank reads (`0:51` on an Apple M6).
- Pipeline prebuild processed `3,385` shader variation pairs (`2,778` bases built in `18.2 s`, `607` left to draws, `0` failed) plus the `57`-row prewarm manifest (`56` render pipelines, `1` compute pipeline, `0` failed in `0.3 s`).
- The [prewarm seed](pso_manifest.tsv.gz) holds `57` unique rows (`56` render, `1` compute) from `1.0.0`, which matched all pipelines drawn across the Mac playtest (`0` new rows added to `pso_user.tsv`).

## Driving it on the Mac

Build the Mac development host and shaders with `scripts/build_ipa_from_nsp.py "<game folder>" --platform mac`, then run its printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). Press `A` at the title screen, then choose **Play**, **New Game 1**, **Normal Mode**, and **Start Game**. Press `A` at the **Oboro Village** briefing to start the opening movie (or hold `B` to skip the Naoko dialogue into playable Oboro Village gameplay).

## Found on this game

- [Sub-viewport render-pass area shrinking, clean-clear depth/stencil tracking, and unused-load elision](../../../docs/reference/rendering.md#sub-viewport-render-pass-area-shrinking-clean-clear-depthstencil-tracking-and-unused-load-elision): cut Oboro Village gameplay TBDR attachment traffic from `101–102 MB load / 137 MB store` (`5` load-all store-all passes) to `16 MB load / 52 MB store` (`0` load-all store-all passes; `−71.5%`), eliminated steady-state residency-set commit churn (`22–24 commits / 1.1–16.9 ms` per 300 frames → `0 / 0.0 ms`), and cut World Map GPU frame span from `1.77–2.22 ms` to `0.88–1.14 ms` (`DM_NVN_GPUPROF=every:150`).

## Open

- Extended gameplay past the opening of Oboro Village (combat encounters, bosses, later stages, and DLC content), save reload, final Mac `.app` and iOS `.ipa` builds, and iOS device validation (including `5.375 GiB` alias headroom in later levels) remain untested.
