# Teenage Mutant Ninja Turtles: Splintered Fate – Nintendo Switch 2 Edition (`04005CF01E784001`)

The [profile](game.tsv) registers Switch 2 version `1.14.0` (`v0` base package from the `3.19 GB` NUP, program 1 of application `01005CF01E784000`, bundled with `1` licence-only add-on content `01005CF01E785004`). The title screen labels it `v1.14.0 - Power Rebalance`. The game runs on Super Evil Megacorp's engine with FMOD and `subsdk0` (`NintendoSDK_movie`) on Nintendo SDK `20.5.17` (Ounce / Switch 2) and NVN2 (`device API 231.30`). The [original Switch edition](../01005CF01E784000/README.md) has its own profile.

## What it needs

| Setting | Why |
|---|---|
| `modules main subsdk0 sdk` | `main` imports `subsdk0` (`NintendoSDK_movie`) and `sdk` (`nnSdk` `20.5.17` Ounce). |
| `mem_reserve 0x250000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x0` | The NPDM declares zero system resource on the Switch 2's `9 GiB` pool. `main`'s `514.4 MB` `.bss` is counted as used memory, and the game opens an `8.43 GiB` heap in the `8.50 GiB` heap region (`256 MiB` alias and `256 MiB` stack regions). |
| `romfs_marker PackData/dupes.pak2` | Identifies the `12`-file (`1.67 GB`) Switch 2 RomFS (`Defaults.ini`, `Startup.ini`, and `10` `PackData/*.pak2` archives); the Switch 2 build runs entirely from its own RomFS without mounting program 0's `Data/`. |
| `zip_store .pak2:.metallib` | Stores already-packed PAK2 archives and Metal shader libraries without recompression. |
| `shader_groups /PackData/=packdata` | Archive shaders live in `/PackData/*.pak2` (`3,710` shaders via the [PAK2 reader](../../../docs/reference/shaders.md#super-evil-megacorp-pak2-shader-resources)), alongside `136` built-in GLSLC outputs in `main`. The game uses the default NVN depth mode (`near = -w`). |

No game-specific rewriter cuts or host workarounds are needed.

## Mac verification

- Tested in the Mac development host (`scripts/build_ipa_from_nsp.py "<game folder>" --platform mac`) on an Apple M4 Pro (`48 GB`, `macOS 27.3.1`, Xcode `27.3` / `metalfe-32023.928.1`, chain `6fb7777ce1a5`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, fresh save).
- Booted cleanly at `2560×1440` crop on a `3840×2160` swapchain (lower-left origin, `near = -w` depth mode). The opening `1920×1080` H.264 movies decoded at `30 fps` (`present interval 2`) with `44.1 kHz` stereo AAC audio, after which the game switched present interval `2 → 1` natively and ran cleanly through the Terms of Use and Privacy Policy prompts, the `v1.14.0 - Power Rebalance` title screen, the tutorial prompt, Leonardo's opening dialogue, and playable standing/movement/attack gameplay as Michelangelo in **Chapter One: The Sewers** across `10,800` frames with `0` `[RED]` lines, `0` missing shader reports, and `10` atomic `save:` commits (`485–1,636 us` clone + swap).
- The bundled add-on content (`{4}`, `01005CF01E785004`) was reported and mounted cleanly.
- Stereo `48 kHz` audio (`audio #0` via `OpenAudioOut OutputStream`, `240` frames) logged `0` underruns (`0.0 ms` zero-padded) across all `42,000` device callbacks.
- Resident memory settled flat at `2,981–2,996 MB` (`1,050–1,051 MB` Metal GPU allocated, `1,151–1,158` residency set allocations) across frames `5,400–10,800` with no growth.

## Frame rate

The Switch 2 edition paces natively at `60 fps` (`present interval 1`) in menus and gameplay (switching to `present interval 2` / `30 fps` only during the intro movies). Measured across 300-frame windows on an Apple M4 Pro (`48 GB`, `macOS 27.3.1`, `2560×1440` crop, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`):

| Scene | Settled FPS | Frame time p50 / p95 | Submit+present p50 / p95 | GPU p50 / p95 | CPU / Energy |
|---|---:|---:|---:|---:|---:|
| Title / menus | 59.9 | 16.68–16.69 / 16.75 ms | 0.14 / 0.15 ms | 1.15 / 1.72–3.96 ms | 13%, 0.29–0.30 W |
| Chapter One: The Sewers (standing & opening movement) | 59.6–60.0 | 16.67–16.69 / 16.77–18.35 ms | 0.63–0.81 / 0.69–0.89 ms | 5.99–7.02 / 9.21–12.43 ms | 24–30%, 0.72–0.86 W |

## Shaders and pipeline prewarm

- `shader_split.py` extracted `3,846` shaders (`1,213` vertex, `2,633` pixel; `3,710` from `/PackData/` and `136` from `main`). All `3,846` translated and compiled cleanly for Mac on chain `6fb7777ce1a5` with `0` failures and `0` lost accesses (`0:37` on an Apple M4 Pro).
- Pipeline prebuild processed `2,728` shader variation pairs (`2,728` bases built in `15.7 s`, `0` left to draws, `0` failed).
- The [prewarm seed](pso_manifest.tsv.gz) holds `171` unique render (`R`) rows captured across the `1.14.0` opening playtest.

## Driving it on the Mac

Build the Mac development host and shaders with `scripts/build_ipa_from_nsp.py "<game folder>" --platform mac`, then run its printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). On a fresh save, press `A` (`J` on keyboard) to accept the Terms of Use and Privacy Policy prompts, then `A` on **PLAY** to enter the tutorial and advance Leonardo's opening dialogue into **Chapter One: The Sewers**.

## Open

- Extended gameplay past the opening of Chapter One: The Sewers (combat encounters, bosses, later biomes, co-op, and DLC content), save reload, final Mac `.app` and iOS `.ipa` builds, and iPhone/iPad device validation remain untested.
- Online play was outside the offline smoke test.
