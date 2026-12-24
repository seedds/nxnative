# Starsand Island (`0400C3F0272EE000`)

The [profile](game.tsv) registers update `v524288` (title-screen version `1.0.0.15234.219951`, `22.43 GiB` NUP holding the `10.88 GB` base, `12.36 GB` update `v524288`, and `3` license-only DLCs `0400C3F0272EF002`–`004`). The game runs on Unity `6000.0.46f1` IL2CPP with Wwise on Nintendo SDK `20.5.15` (Ounce / Switch 2), NVN2 (device API `231.30`), and Switch 2 DLSS (backed by MetalFX temporal scaling on the host).

## What it needs

| Setting | Why |
|---|---|
| `modules main sdk` | `main` (`184.7 MB` text) takes its C / C++ runtime imports from the host; `subsdk0` and `subsdk1` are C / libc libraries and need not be loaded. RomFS also ships `/Plugins/GPMSwitchPlugin.nro` registered by `/.nrr/dynamic.nrr`, which the build collects and rewrites automatically. |
| `mem_reserve 0x328000000`, `mem_alias 0x300000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x1000000` | The NPDM declares `16 MiB` of system resource on the Switch 2's `9 GiB` pool; Unity maps its own alias regions and never sets a heap. Opening island gameplay reached alias `+7.75 GiB` (`5.26 GiB` mapped at once), so the alias region is sized to `12 GiB` (`0x300000000`) for headroom. |
| `romfs_marker Data/globalgamemanagers` | Identifies the `11,633`-file (`12.19 GB`) Unity RomFS. |
| `zip_store .ab:.assets:.bnk:.bytes:.dat:.json:.low:.mp4:.ress:.wem:.xml:.metallib` | Stores already-packed UnityFS `.ab` bundles, Wwise banks/streams, MP4 movies, Unity assets, and Metal shader libraries without recompression. |
| `shader_groups /Data/=data`, `depth_mode zero` | Unity shaders live in `/Data/` (plus `11` built-in GLSLC outputs in `main`), and Unity calls `nvnDeviceSetDepthMode` with `near = 0` during startup. |
| `fps_target 60` | The game defaults to `30 fps` (`Application.targetFrameRate = 30`, `QualitySettings.vSyncCount = 2`). `unity_fps.py` finds both fields structurally in `main`, unlocking steady `60 fps` on Apple silicon while keeping the `30` / `60` fps launcher toggle. |

No game-specific rewriter cuts or host workarounds are needed.

### Found on this game

- **`nvnDeviceGetFlags`**: Unity's Switch 2 DLSS plugin queries `nvnDeviceGetFlags(dev)` and checks bit 10 (`0x400`) before enabling DLSS. Implementing `nvnDeviceGetFlags` in `dm/gfx/nvn/hle_nvn.c` to return the flags saved by `nvnDeviceInitialize` enables the game's Switch 2 DLSS path on MetalFX (`960×540` → `1920×1080` temporal scaling).
- **`nvnCommandBufferSetConservativeRasterDilate` and `nvnCommandBufferSetSubpixelPrecisionBias`**: the DLSS / render state restore path resets both to `0`; implemented in `dm/gfx/nvn/hle_nvn.c` as zero-argument no-ops with a once-log on non-zero values, matching `nvnCommandBufferSetConservativeRasterEnable`.

## Mac verification

- Tested in the Mac development host (`scripts/build_ipa_from_nsp.py --platform mac`, then rebuilt `dm/host` with the NVN2 fixes) on an Apple M6 (`16 GB`, `macOS 27.3`, Xcode `27.3` / `metalfe-32023.928.1`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`).
- Booted cleanly at `1920×1080` (`upper-left` window origin, `near = 0` depth mode, Switch 2 DLSS via MetalFX temporal scaler `960×540` → `1920×1080`) through the animated train title screen (`Version: 1.0.0.15234.219951`), opening anime cutscene (skippable by holding `B`), 3D character selection, outfit and appearance customization, name roll (`X`), initial island arrival ("Return to the cabin in the woods"), and save reload directly back into the island world with zero `[RED]` lines, zero missing shaders, zero pipeline draw waits once settled, and atomic `save:` commits (`440–1,978 us` clone + swap).
- All `3` DLC licenses (`0400C3F0272EF002`–`004`) were detected and reported (`aoc: reporting 3 add-on contents {2,3,4}`).
- Dual stereo 48 kHz audio outputs (`audio #0` and `audio #1` via `OpenAudioOut OutputStream`, `240` frames each) ran with `0` underruns (`0.0 ms` zero-padded) across `34,000+` callbacks on the `60 fps` verification run (`90,000+` callbacks on the initial `30 fps` boot).
- Resident memory settled flat at `6,283 MiB` (`1,392–1,403 MiB` Metal GPU allocated, `5.26 GiB` guest mapped, alias region peak `+7.75 GiB`) with no growth.

## Frame rate

The game defaults to `30 fps` (`VSync = 2`, `Application.targetFrameRate = 30`). With `fps_target 60` (`DM_FPS_TARGET=60`), `unity_fps.py` overrides both to `1` vsync / `60 fps` and the game paces smoothly at `60.0 fps` with MetalFX temporal scaling (`960×540` → `1920×1080`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, Apple M6, `macOS 27.3`):

| Scene | Mode | Resolution | Average FPS | Frame time p50 / p95 | GPU time p50 / p95 |
|---|---|---|---:|---:|---:|
| Title screen (`1.0.0.15234.219951`) | Native (`30 fps`) | `1920×1080` | `30.0` | `33.34 / 34.20 ms` | `2.87 / 4.20 ms` |
| Character creation (3D station) | Native (`30 fps`) | `1920×1080` | `30.0` | `33.34 / 33.63 ms` | `6.60 / 7.67 ms` |
| Opening island world (cabin path, DLSS) | Native (`30 fps`) | `1920×1080` (`960×540` DLSS) | `30.0` | `33.35 / 33.88 ms` | `7.54 / 10.35 ms` |
| Title screen (`1.0.0.15234.219951`) | `fps_target 60` | `1920×1080` | `60.0` | `16.63–16.71 / 17.45–17.61 ms` | `2.82–3.44 / 3.78–4.73 ms` |
| Opening island world (cabin path, DLSS) | `fps_target 60` | `1920×1080` (`960×540` DLSS) | `59.6–60.0` | `16.65–16.67 / 16.91–17.11 ms` | `6.98–7.14 / 9.28–10.04 ms` |

## Shaders and pipeline prewarm

- `shader_split.py` extracted `74,902` shaders (`37,165` vertex, `37,169` pixel, `476` compute, `45` hull, `45` domain, `2` geometry; `74,891` from `/Data/` and `11` built-in from `main`). All `74,902` translated cleanly (`0` failures) in `22:56` on an Apple M6 (`51,867` reused, `24,005` compiled).
- `36,960` shader variation pairs (`+ 18` cover); `36,353` pipeline bases prebuilt in `903.4 s` (`607` left to draws, `0` failures).
- The [prewarm seed](pso_manifest.tsv.gz) holds `441` rows (`419` render, `22` compute: `25` prior inbox captures plus `416` captured across title, character creation, and opening island gameplay on `1.0.0.15234.219951`).

## Driving it on the Mac

Build the Mac development host and shaders with `scripts/build_ipa_from_nsp.py "<game folder>" --platform mac`, then run the printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). Press `A` at the title screen, hold `B` to skip the opening cutscene, press `A` to select a character, `Y` past outfit and appearance customization, `X` to roll a name (or `A` for the software keyboard), and `Y` to enter the island. On subsequent boots, `A` at the title screen loads straight into the saved island game.

## Open

- Extended gameplay past the opening forest cabin arrival (movement/controls, farming, town interiors, NPC interactions, software keyboard text entry, Switch 2 mouse mode, multiplayer/online flows), final Mac `.app` and iOS `.ipa` builds, and iOS device testing (especially given the `5.26 GiB` resident working set and `+7.75 GiB` alias peak) remain unverified.
