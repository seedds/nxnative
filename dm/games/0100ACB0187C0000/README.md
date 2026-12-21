# RichMan11 (`0100ACB0187C0000`)

The [profile](game.tsv) registers update `v458752` (display version `1.0.7`, `1.62 GB` base NSP plus `2.00 GB` update NSP). The game runs on Unity `2020.3.35f1` IL2CPP with FMOD on Nintendo SDK `14.3.0` and NVN (device API `55.15`).

## What it needs

| Setting | Why |
|---|---|
| `modules main subsdk0 sdk` | `main` (`32.3 MB` text) imports from `subsdk0` (`NintendoSDK_movie`) and `sdk` (`nnSdk`). |
| `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x1000000`, `stdalloc_cap 0x40000000` | The NPDM declares `16 MiB` of system resource on the Switch's `3.21 GiB` application pool. Without `stdalloc_cap`, `StandardAllocator` took `3.14 GiB` and startup hit alias `+4.25 GB` of `4.375 GiB` in 5 s. Capping `StandardAllocator` to `1 GiB` kept the address-region check to `+3.31 GB` (`+4.50 GB` high-water mark with `2.01 GB` mapped through the intro movie, menus, and active board gameplay on the Mac's 64 GiB alias region). |
| `romfs_marker Data/resources.assets` | Identifies the `335`-file (`2.15 GB`) Unity RomFS (`Data/` serialized assets, `252` XOR-masked UnityFS `.bytes` bundles under `Data/StreamingAssets/`, and `Data/StreamingAssets/movie.mp4`). |
| `zip_store .assets:.bytes:.dat:.mp4:.resource:.ress:.metallib` | Stores already-packed Unity assets, AssetBundles, the H.264 intro movie, and Metal shader libraries without recompression. |
| `shader_groups /Data/=data`, `depth_mode zero` | Unity shaders live in `/Data/` (including the `252` XOR-masked `Data/StreamingAssets/*.bytes` bundles, plus `11` built-in GLSLC outputs in `main`), and Unity calls `nvnDeviceSetDepthMode` with `near = 0` before its first frame. |

No game-specific rewriter cuts or host workarounds are needed.

## Found on this game

- `252` UnityFS AssetBundles under `Data/StreamingAssets/*.bytes` (`1.02 GB`) are masked across the whole file by XORing every fourth byte with `1` (`TnitxFS\0` → `UnityFS\0`), hiding `215` `Shader` objects (`2,682` additional distinct stage shaders, including character face shaders `ddp/PC/FaceAnimction` and board tile shaders `ddp/PC/eventPoint`): [XOR-obfuscated UnityFS bundles](../../../docs/reference/shaders.md#xor-obfuscated-unityfs-bundles).
- The opening H.264 movie (`Data/StreamingAssets/movie.mp4`, `1920×1080` 25 fps, `1,420` video samples) ends with sample `1419`, a 5-byte End-of-Sequence NAL unit (`00 00 00 01 0a`, NAL type `10`), which caused VideoToolbox `-12909` before `hle_movie_avc.c` skipped NAL types `10` and `11`: [H.264 end-of-sequence and end-of-stream NAL units](../../../docs/reference/movies.md#h264-end-of-sequence-and-end-of-stream-nal-units).

## Mac verification

- Tested in the Mac development host (`scripts/build_ipa_from_nsp.py --platform mac`) on an Apple M6 (`16 GB`, `macOS 27.3`, Xcode `27.3` / `metalfe-32023.928.1`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, `DM_LANG=en-US`, fresh save).
- Booted cleanly at `1920×1080` (`upper-left` window origin, `near = 0` depth mode) through the opening `1920×1080` H.264/AAC movie (`Data/StreamingAssets/movie.mp4`), title screen, **Local Game** → **Single-play Mode** → **New Free Game**, map select (**Burried by Volcanoes**), **Play Settings**, **Character Select** (**Xiaomei**), and active 3D board gameplay (rolling the dice, moving along the board, and triggering the Lottery bonus prompt) across `17,100` frames with `0` missing shaders, `0` pipeline draw waits, and `6` atomic `GameData:` save commits (`301–671 us` clone + swap).
- Stereo 48 kHz audio (`audio #0` via `OpenAudioOut`, `240` frames) had `0` steady-state underruns (`0.0 ms` zero-padded) from callback `4,000` through `58,000` (`94` startup underruns during initial asset load before callback `2,000`), and the movie's `AudioRenderer` (`audio #1`, `audren`) had `0` underruns across `10,000` callbacks (`0.01–0.02 ms` mean render time).
- Resident memory settled at `2,541–2,542 MiB` during the opening movie, `2,293–2,294 MiB` in menus, and `2,986–2,993 MiB` (`635–638 MiB` GPU allocated, `2.01 GB` guest alias mapped) on the **Burried by Volcanoes** board with no growth.
- The `10`/`11` NAL-unit fix in `dm/host/hle_movie_avc.c` was added after the gameplay run and verified with `t_movie_avc` and real VideoToolbox `t_codec_video` (ASan/UBSan); re-running the 57 s intro movie end-to-end on the updated host was not repeated.

## Frame rate

The game sets present interval `1` and paces natively at `60.0 fps` on the host display link (`1920×1080`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, Apple M6, `macOS 27.3`):

| Scene | Resolution | Steady-state FPS | Frame time p50 / p95 | GPU time p50 / p95 |
|---|---|---:|---:|---:|
| Opening movie (`movie.mp4`) | `1920×1080` | `60.0` | `16.65–16.67 / 16.83–17.34 ms` | `1.05–1.12 / 1.23–1.43 ms` |
| Title screen & menus | `1920×1080` | `60.0` | `16.66–16.67 / 16.79–16.82 ms` | `0.99–1.02 / 1.05–1.11 ms` |
| Active board gameplay (**Burried by Volcanoes**) | `1920×1080` | `60.0` | `16.66–16.68 / 17.21–17.68 ms` | `5.43–6.54 / 8.03–9.42 ms` |

## Shaders and pipeline prewarm

- `shader_split.py` extracted `21,085` shaders (`10,512` vertex, `10,516` pixel, `56` compute, `1` geometry; `21,074` from `/Data/` including the `252` XOR-masked `StreamingAssets/*.bytes` bundles, and `11` built-in from `main`). All `21,085` translated and compiled cleanly (`0` failures) in `2:02` on an M6.
- `10,509` shader variation pairs (`+ 6` single-stage cover pairs): `10,496` pipeline bases prebuilt/archived (`13` left to draws, `0` failures).
- The [prewarm seed](pso_manifest.tsv.gz) holds `487` pipeline rows (`484` render, `3` compute), all `487` matched and prebuilt (`0` failures), covering every pipeline drawn during the Mac session (`0` new rows logged to `pso_user.tsv`).

## Driving it on the Mac

Build the Mac development host and shaders with `scripts/build_ipa_from_nsp.py "<game folder>" -k <prod.keys> --platform mac`, then run the printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). After the opening movie finishes, press `A` on **Local Game**, `A` on **Single-play Mode**, `A` on **New Free Game**, select a map with the D-pad and press `A`, press `A` on **Play Settings**, select a character with `A` and press `+` to start, then press `A` on **GO** to roll the dice.

## Open

- Extended multi-turn board gameplay, other maps and challenge/multi-play modes, save reload, compact-alias (`DM_ALIAS_SIZE=0x118000000`) testing, other languages (`en-GB`, `ja`, `zh-Hant`, `zh-Hans`), final Mac `.app` and iOS `.ipa` builds, and iOS device testing remain unverified.
