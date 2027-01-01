# MOUSE: P.I. For Hire (`040094B02455C000`)

The [profile](game.tsv) registers update `v458752` (main-menu version `1.2.2.8822.9fc6dc4`, `16.18 GB` single-update NUP holding the whole game with `0` DLC). The game runs on Unity `6000.3.13f1` IL2CPP with Wwise `2024.1.13` audio on Nintendo SDK `21.4.7` (Ounce / Switch 2) and NVN2 (device API `231.39`).

## What it needs

| Setting | Why |
|---|---|
| `modules main subsdk0 sdk` | `main` (`122.0 MB` text) imports from `subsdk0` (`NintendoSDK_movie`) and `sdk` plus the host. |
| `mem_reserve 0x328000000`, `mem_alias 0x300000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x1000000` | The NPDM declares `16 MiB` of system resource on the Switch 2's `9 GiB` pool; Unity maps its own alias regions and never sets a heap. Opening gameplay reached alias `+7.26 GiB` (`4.51 GiB` mapped at once), so the alias region is sized to `12 GiB` (`0x300000000`) for headroom. |
| `romfs_marker Data/sharedassets4.assets.resS` | Identifies the `11,525`-file (`16.10 GB`) Unity RomFS. |
| `zip_store .assets:.bin:.bnk:.bundle:.dat:.resource:.ress:.metallib` | Stores already-packed Unity assets, bundles, Wwise banks, and Metal shader libraries without recompression. |
| `shader_groups /Data/=data`, `depth_mode zero` | Unity shaders live in `/Data/` (plus `11` built-in GLSLC outputs in `main`), and Unity calls `nvnDeviceSetDepthMode` with `near = 0` before its first frame. |

No game-specific rewriter cuts or host workarounds are needed.

## Mac verification

- Tested in the Mac development host (`scripts/build_ipa_from_nsp.py --platform mac`) on an Apple M4 Pro (`48 GB`, `macOS 27.3`, Xcode `27.3` / `metalfe-32023.928.1`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, fresh save).
- Booted cleanly at `1920×1080` crop on a `3840×2160` swapchain (`upper-left` window origin, `near = 0` depth mode) through the startup logos, first-run setup (Privacy Notice, EULA, Language & Subtitles, Photosensitivity Warning, Screen Bounds, Brightness/Contrast/Gamma over the live 3D noir office, Gameplay Mode, Motion Sensitivity), the **MOUSE: P.I. FOR HIRE** title screen, the 3D desk main menu (`ver. 1.2.2.8822.9fc6dc4`), difficulty selection (**ROOKIE**), and live first-person 3D opening gameplay (**BIG MOUSE, LITTLE HOPE** elevator and hotel lobby, including forward movement and camera look) across `42,000+` frames with `0` `[RED]` lines, `0` pipeline draw waits, and `23` atomic `MouseMount:` save commits (`365–560 us` clone + swap).
- Stereo 48 kHz audio (`audio #0` via `OpenAudioOut OutputStream`, `240` frames, Wwise `AK::AudioMgr`) had `0` underruns (`0.0 ms` zero-padded) across all `140,000` device callbacks in the full opening playthrough.
- Resident memory settled flat at `3,085 MiB` (`979 MiB` Metal GPU allocated) on the main menu and `5,739 MiB` (`2,229 MiB` Metal GPU allocated, `4.51 GiB` guest mapped, alias region peak `+7.26 GiB`) in the opening hotel lobby with no steady growth.

## Frame rate

The game sets present interval `1` (and toggles extended swap interval `0`/`2` in 120 Hz ticks during startup, pacing at 60 Hz) and runs natively at `60.0 fps` on the host display link (`1920×1080` crop, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, Apple M4 Pro, `macOS 27.3`):

| Scene | Resolution | Average FPS | Frame time p50 / p95 | GPU time p50 / p95 |
|---|---|---:|---:|---:|
| Title screen (3D office) | `1920×1080` | `60.0` | `16.66–16.68 / 16.97–17.08 ms` | `4.27–7.90 / 5.54–12.54 ms` |
| Main menu (3D desk, `ver. 1.2.2`) | `1920×1080` | `60.0` | `16.66–16.69 / 17.39–17.49 ms` | `6.21–6.89 / 8.27–9.29 ms` |
| Opening gameplay (`BIG MOUSE, LITTLE HOPE` lobby) | `1920×1080` | `60.0` | `16.66–16.69 / 16.77–17.71 ms` | `5.93–9.40 / 11.72–14.44 ms` |

## Shaders and pipeline prewarm

- `shader_split.py` extracted `51,421` shaders (`25,654` vertex, `25,658` pixel, `102` compute, `3` hull, `3` domain, `1` geometry; `51,410` from `/Data/` and `11` built-in from `main`). All `51,421` translated and compiled cleanly (`0` failures, `0` undecoded bindings, `0` unfillable driver-bank reads) in `9:41` on an M4 Pro.
- `25,651` shader variation pairs (`25,638` pipeline bases prebuilt in `187.7 s`, `13` left to draws, `0` failures).
- The [prewarm seed](pso_manifest.tsv.gz) holds `522` rows (`514` render + `8` compute) from prior inbox captures; all `522` matched `v458752` (`0` missing), prebuilt in `2.1 s`, and loaded from the archive in `3.8 ms` at boot.

## Driving it on the Mac

Build the Mac development host and shaders with `scripts/build_ipa_from_nsp.py "<game folder>" --platform mac`, then run the printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). On a fresh save, scroll to the bottom of the Privacy Notice (`LDown`) and press `A`, scroll to the bottom of the EULA (`LDown`) and press `A`, confirm each first-run setup screen (`A`), press any button at the title screen, select **NEW GAME** (`A`), and confirm difficulty (**ROOKIE**, `A`) to enter the opening hotel elevator and lobby.

## Open

- Extended gameplay past the opening hotel lobby (combat, weapons, later levels, movie playback), save reload, final Mac `.app` and iOS `.ipa` builds, and iOS device testing remain unverified.
- In `rewrite_main.log`, `unity_bucket.py` logs `[RED] main: ALLOC_BUCKET at 0x1ca1bf0: the name is not loaded into x1: its whole reservation stays`; harmless on Mac (`4.51 GiB` mapped, `+7.26 GiB` alias peak), though iOS memory and alias pressure (`5,739 MiB` resident in the opening lobby) remains untested.
