# Back to the Dawn (`040055202608A000`)

The [profile](game.tsv) registers update `v524288` (title-screen version `V2.0.0.33-RC`, `4.10 GB` NUP holding the `0.05 GB` base, `4.05 GB` update `v524288`, and `1` license-only DLC `040055202608B001`). The game runs on Unity `6000.0.61f1` IL2CPP with FMOD on Nintendo SDK `20.5.21` (Ounce / Switch 2) and NVN2 (device API `231.30`).

## What it needs

| Setting | Why |
|---|---|
| `modules main sdk` | `main` (`67.9 MB` text) imports only from `sdk` and the host; no `subsdk*` modules ship. |
| `mem_reserve 0x180000000`, `mem_alias 0x158000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x1000000` | The NPDM declares `16 MiB` of system resource on the Switch 2's `9 GiB` pool; Unity maps its own alias regions and never sets a heap. Opening gameplay reached alias `+4.02 GiB` (`2.76 GiB` mapped at once), so the alias region is sized to `5.375 GiB` (`0x158000000`) for headroom. |
| `romfs_marker Data/resources.assets.resS` | Identifies the `16`-file (`4.00 GB`) Unity RomFS. |
| `zip_store .assets:.dat:.resource:.ress:.metallib` | Stores already-packed Unity assets, FMOD banks, and Metal shader libraries without recompression. |
| `shader_groups /Data/=data`, `depth_mode zero` | Unity shaders live in `/Data/` (plus `11` built-in GLSLC outputs in `main`), and Unity calls `nvnDeviceSetDepthMode` with `near = 0` before its first frame. |

No game-specific rewriter cuts or host workarounds are needed.

## Mac verification

- Tested in the Mac development host (`scripts/build_ipa_from_nsp.py --platform mac`) on an Apple M4 Pro (`48 GB`, `macOS 27.3`, Xcode `27.3` / `metalfe-32023.928.1`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, fresh save).
- Booted cleanly at `1920×1080` crop on a `3840×2160` swapchain (`upper-left` window origin, `near = 0` depth mode) through the title screen (`V2.0.0.33-RC`), main menu, character select (**Fox · Thomas** / **Black Panther · Bob**), background select (**Broadcast Journalist**), difficulty selection (**Central District Mode**), comic intro, TV broadcast cutscene, and the in-engine 3D/HD-2D arrest prologue across `89,100` frames with zero game `[RED]` lines, zero pipeline draw waits, and `4` atomic `BTTDSave:` commits (`377–479 us` clone + swap).
- DLC license `040055202608B001` was detected and reported (`aoc: reporting 1 add-on contents {1}`), and shared fonts (`standard.ttf`, `chinese_simplified.ttf`) loaded cleanly.
- Stereo 48 kHz audio (`audio #0` via `OpenAudioOut OutputStream`, `240` frames) had `226` underruns (`1,130.0 ms` zero-padded) during initial startup/archive open in the first `2,000` callbacks, then `0` underruns (`0.0 ms` zero-padded) across the remaining `296,000` callbacks.
- Resident memory settled flat at `3,240 MiB` (`952 MiB` Metal GPU allocated, `2.75 GiB` guest mapped, alias region peak `+4.02 GiB`) with no growth.

## Frame rate

The game sets present interval `1` and paces natively at `60.0 fps` on the host display link (`1920×1080` crop, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, Apple M4 Pro, `macOS 27.3`):

| Scene | Resolution | Average FPS | Frame time p50 / p95 | GPU time p50 / p95 |
|---|---|---:|---:|---:|
| Title screen (`V2.0.0.33-RC`) | `1920×1080` | `60.0` | `16.66–16.68 / 16.98–17.19 ms` | `9.80–10.92 / 13.92–15.18 ms` |
| Character / background / mode select | `1920×1080` | `60.0` | `16.66–16.67 / 17.03–17.12 ms` | `9.36–10.69 / 11.47–14.03 ms` |
| In-engine arrest prologue (3D/HD-2D) | `1920×1080` | `60.0` | `16.64–16.73 / 18.87–19.31 ms` | `6.72–7.55 / 9.72–12.06 ms` |

## Shaders and pipeline prewarm

- `shader_split.py` extracted `16,217` shaders (`8,048` vertex, `8,052` pixel, `116` compute, `1` geometry; `16,206` from `/Data/` and `11` built-in from `main`). All `16,217` translated cleanly (`0` failures) in `2:35` on an M4 Pro.
- `8,045` shader variation pairs (`7,438` pipeline bases prebuilt in `44.9 s`, `0` failures).
- The [prewarm seed](pso_manifest.tsv.gz) holds `84` render pipeline rows (`51` prior inbox captures plus `33` captured across the `V2.0.0.33-RC` character select, comic intro, and arrest prologue).

## Driving it on the Mac

Build the Mac development host and shaders with `scripts/build_ipa_from_nsp.py "<game folder>" --platform mac`, then run the printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). Press `A` at the title screen, select **New Game** (`A`), pick **Fox · Thomas** (`A`), choose a background (`A`), confirm **Central District Mode** (`A`, then `A` on the confirmation dialog), and press `A` to advance the comic intro panels into the arrest prologue.

## Open

- Extended gameplay past Thomas's arrest prologue (prison exploration, daily schedule, mini-games, Bob's route), save reload, final Mac `.app` and iOS `.ipa` builds, and iOS device testing remain unverified.
- In `rewrite_main.log`, `unity_bucket.py` logs `[RED] main: ALLOC_BUCKET at 0x414c14: the name is not loaded into x1: its whole reservation stays`; harmless on Mac (`2.76 GiB` mapped, `+4.02 GiB` alias peak), though iOS alias pressure in later prison scenes remains untested.
