# DAVE THE DIVER – Nintendo Switch 2 Edition (`040097F018538001`)

The [profile](game.tsv) registers Switch 2 version `v1.0.5.1111` (`v0` base package from the `3.49 GB` NUP, bundled with `7` add-on contents: licence-only `010097F018539001` and `010097F018539006`, plus content DLCs `010097F018539002`–`010097F018539005` and `010097F018539007`). The game runs on Unity `6000.0.52f1` IL2CPP with FMOD and statically linked `NintendoSDK_movie` on Nintendo SDK `20.5.14` (Ounce / Switch 2) and NVN2 (`device API 231.30`). The [original Switch edition](../010097F018538000/README.md) has its own profile.

## What it needs

| Setting | Why |
|---|---|
| `modules main sdk` | `main` (`136.9 MB` text) statically links `NintendoSDK_movie` and imports only from `sdk` and the host; no `subsdk*` modules ship. |
| `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x1000000` | The NPDM declares `16 MiB` of system resource on the Switch 2's `9 GiB` pool; Unity maps its own alias regions and never sets a heap. The startup check reached alias `+2.44 GB`, and opening gameplay through the boat and first dive peaked at alias `+3.50 GB` (`2.26 GB` mapped at once), within the `4.375 GiB` (`0x118000000`) alias region. |
| `romfs_marker Data/resources.assets` | Identifies the `2,318`-file (`2.88 GB`) Unity RomFS (`2,278` UnityFS bundles and `2` FMOD banks). |
| `zip_store .assets:.bundle:.dat:.json:.png:.resource:.ress:.metallib` | Stores already-packed Unity assets, bundles, FMOD banks, and Metal shader libraries without recompression. |
| `shader_groups /Data/=data`, `depth_mode zero` | Unity shaders live under `/Data/` (plus `11` built-in GLSLC outputs in `main`), and Unity calls `nvnDeviceSetDepthMode` with `near = 0` before its first frame. |

No game-specific rewriter cuts or host workarounds are needed.

## Mac verification

- Tested in the Mac development host (`scripts/build_ipa_from_nsp.py "<game folder>" --platform mac`) on an Apple M6 (`16 GB`, `macOS 27.3`, Xcode `27.3` / `metalfe-32023.928.1`, chain `db333cfca3b9`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, fresh save).
- Booted cleanly at `1920×1080` crop on a `3840×2160` swapchain (displayed in a `1280×720` Mac window, `near = 0` depth mode). The opening H.264 movie decoded all `91` pictures at `30 fps` (`1920×1080`, present interval `2`), after which the game switched present interval `2 → 1` natively and ran cleanly through the DLC notices, title screen, opening beach/airplane cutscene, boat dialogue, playable boat movement, and the first Blue Hole dive across `116,700` frames with `0` `[RED]` lines and `7` atomic `MySdCard:` save commits (`286–1,776 us` clone + swap).
- All `7` add-on contents (`{1,2,3,4,5,6,7}`) were reported and mounted cleanly.
- Stereo 48 kHz audio (`audio #0` via `OpenAudioOut OutputStream`, `240` frames) had `107` underruns (`535.0 ms` zero-padded) during initial boot in the first `2,000` callbacks, then `0` underruns (`0.0 ms` zero-padded) across the remaining `390,000` callbacks.
- Resident memory settled at `2,579–2,580 MB` (`659 MB` Metal GPU allocated, `242–249` residency set allocations, `2.26 GB` guest alias mapped simultaneously, alias high-water mark `+3.50 GB`) with no growth while standing in the Blue Hole.

## Frame rate

Unlike the original Switch version (which paces at 30 fps stock), the Switch 2 edition switches present interval `2 → 1` after the opening movie and paces natively at `60.0 fps` without a frame-rate patch. Measured across 300-frame windows on an Apple M6 (`16 GB`, `macOS 27.3`, `1920×1080` crop in a `1280×720` Mac window, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`):

| Scene | Settled FPS | Frame time p50 / p95 | Submit+present p50 / p95 | GPU p50 / p95 | CPU / Energy |
|---|---:|---:|---:|---:|---:|
| Title / DLC notices | 60.0 | 16.66–16.67 / 16.82–16.85 ms | 0.34–0.60 / 0.60–0.81 ms | 3.73–4.20 / 6.39–7.50 ms | 30–41%, 0.13–0.22 W |
| Boat (playable) | 60.0 | 16.66–16.67 / 16.80–16.87 ms | 0.77–0.79 / 1.04–1.17 ms | 6.37–6.50 / 7.12–7.82 ms | 42–43%, 0.50–0.53 W |
| Blue Hole (first dive) | 60.0 | 16.66–16.67 / 16.79–16.83 ms | 0.69–0.79 / 0.90–1.01 ms | 3.72–3.87 / 7.80–9.69 ms | 42–45%, 0.73–0.92 W |

## Shaders and pipeline prewarm

- `shader_split.py` extracted `21,486` shaders (`10,608` vertex, `10,612` pixel, `201` compute, `32` hull, `32` domain, `1` geometry; `21,475` from `/Data/` and `11` built-in GLSLC outputs from `main`). All `21,486` translated and compiled cleanly for the Mac on chain `db333cfca3b9` with `0` failures and `0` lost accesses (`3:15` on an Apple M6).
- Pipeline prebuild processed `10,605` shader variation pairs (`10,592` bases built in `91.4 s`, `13` left to draws, `0` failed).
- The [prewarm seed](pso_manifest.tsv.gz) holds `92` unique rows (`88` render, `4` compute): `59` prior inbox captures plus `33` newly captured across the `v1.0.5.1111` title, boat, and first Blue Hole dive.

## Driving it on the Mac

Build the Mac development host and shaders with `scripts/build_ipa_from_nsp.py "<game folder>" --platform mac`, then run its printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). On a fresh save, press `A` to dismiss the DLC notices and select **New Game**, hold `B` (`B~3`) once the skip prompt appears in the opening cutscene, press `A` through Cobra's boat dialogue, move right (`LRight`) to the arrow, and hold `X` (`X~2`) to dive into the Blue Hole.

## Found on this game

- [An end of stream without a picture came at time 0](../../../docs/reference/movies.md#an-end-of-stream-without-a-picture-came-at-time-0) ([PR #4512](https://github.com/seedds/nxnative/pull/4512): empty EOS at `ts = 0` tripped Unity's 5-frame overdue seek check at `main+0x1cef91c..0x1cef974`, hanging on the last frame of the logo movie in 11 of 32 starts).
- [Unity 6000.0 FMOD Switch 2 OutputStream spawns two mixer threads](../../../docs/reference/audio.md#unity-60000-fmod-switch-2-outputstream-spawns-two-mixer-threads) ([issue #4617](https://github.com/seedds/nxnative/issues/4617): `OutputAudioStream::init` at `main+0x1e1a4ec..0x1e1a504` prematurely started the stream and a second `'FMOD mixer thread'` before `startCallback`, causing constant `1024`-frame boundary static on concurrent Darwin pthreads; fixed by an engine-wide structural rule in `dm/tools/engine_patches.py`).

## Open

- Extended gameplay past the opening of the first Blue Hole dive (harpoon/fish catching, sushi bar service, later chapters, and DLC stories), save reload, final Mac `.app` and iOS `.ipa` builds, and iPhone/iPad device validation remain untested.
- Alias region headroom in later areas and on iOS (`+3.50 GB` reached by the first dive against the `4.375 GiB` `mem_alias` layout) remains unverified.
- In `rewrite_main.log`, `unity_bucket.py` logs `[RED] main: ALLOC_BUCKET at 0xcd4334: the name is not loaded into x1: its whole reservation stays`; harmless on Mac (`2.26 GB` mapped, `+3.50 GB` alias peak).
