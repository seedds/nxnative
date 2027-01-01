# RichMan 10 (`0100C1E01666E000`)

The [profile](game.tsv) registers the base game `v0` (display version `1.0.0`, `1.25 GB` NSP). The game runs on Unity `2019.4.3f1` IL2CPP with FMOD on Nintendo SDK `10.4.1` and NVN (device API `53.313`).

## What it needs

| Setting | Why |
|---|---|
| `modules main subsdk0 sdk` | `main` (`34.9 MB` text) imports from `subsdk0` (`NintendoSDK_movie`) and `sdk` (`nnSdk`). |
| `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x1000000` | The NPDM declares `16 MiB` of system resource on the Switch's `3.21 GiB` application pool; Unity maps its own alias regions and never sets a heap. The address-region check reached alias `+3.29 GB` and active 3D board play reached `+3.25 GB` (`1.00–1.26 GB` mapped at once), within the `4.375 GiB` alias region. |
| `romfs_marker Data/resources.assets` | Identifies the `447`-file (`1.21 GB`) Unity RomFS. |
| `zip_store .assets:.bytes:.dat:.mp4:.resource:.ress:.metallib` | Stores already-packed Unity assets, obfuscated StreamingAssets bundles, intro video, FMOD/metadata files, and Metal shader libraries without recompression. |
| `shader_groups /Data/=data`, `depth_mode zero` | Unity shaders live in `/Data/` (including `374` XOR-obfuscated UnityFS bundles under `/Data/StreamingAssets/*.bytes`, plus `10` built-in GLSLC outputs in `main`), and Unity calls `nvnDeviceSetDepthMode` with `near = 0` before its first frame. |

No game-specific rewriter cuts or host workarounds are needed.

## Found on this game

- All `374` UnityFS asset bundles under `Data/StreamingAssets/*.bytes` XOR every fourth byte with `0x01` (`TnitxFS\0`). Without unmasking them, the split found `9,846` shaders and active 3D board play reported `4` missing shaders (`Projector/Multiply` drop-shadow pair `2a13028ee1f3ee4c`/`0faacd37de1d1360` and `JiuYiYuanMing/pc_dice` 3D dice pair `72a3c4d3c6c59d59`/`bbd1140351aa2173`). Recognizing repeating 4-byte XOR masks in `unityfs.bundle_payload` extracts all `374` bundles cleanly (`+108` unique shaders, `9,954` total): [XOR-obfuscated UnityFS bundles](../../../docs/reference/shaders.md#xor-obfuscated-unityfs-bundles).

## Mac verification

- Tested in the Mac development host (`scripts/build_ipa_from_nsp.py --platform mac`) on an Apple M6 (`16 GB`, `macOS 27.3`, Xcode `27.3` / `metalfe-32023.928.1`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, `DM_LANG=en-US`, fresh save).
- Booted cleanly at `1920×1080` (`upper-left` window origin, `near = 0` depth mode) through the loading screen, Softstar logo, `1920×1080` H.264 intro movie (`NintendoSDK_movie` via VideoToolbox), title screen, main menu (**Player vs. CPU**), **New Game** settings, **Character Select**, and active 3D board gameplay (Space Station random map, dice roll, Little Angel event animation, and AI opponent turn; plus an earlier run on the coastal windmill board) across `5,100+` frames with `0` `[RED]` lines, `0` `UNIMPL` calls, and `4` atomic `GameData:` save commits (`265–454 us` clone + swap).
- Stereo 48 kHz audio (`audio #0` via `OpenAudioOut`, `240` frames, plus `audio #1` during intro movie playback) had `0` underruns (`0.0 ms` zero-padded) across all `16,000` device callbacks.
- Resident memory settled at `1,203–1,322 MB` during boot, intro, and menus, and flat at `1,704–1,782 MB` on the 3D board (`1.00–1.26 GB` guest mapped, alias region peak `+3.25 GB`) with no growth.

## Frame rate

The game paces natively at `60.0 fps` on the host display link (`1920×1080`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, Apple M6, `macOS 27.3`):

| Scene | Resolution | Steady-state FPS | Frame time p50 / p95 | GPU time p50 / p95 |
|---|---|---:|---:|---:|
| Intro movie & startup | `1920×1080` | `60.0` | `16.65–16.67 / 16.79–17.12 ms` | `1.38–1.55 / 1.45–3.92 ms` |
| Title screen | `1920×1080` | `59.2–60.0` | `16.67 / 16.84–16.87 ms` | `3.53–3.70 / 4.02–4.52 ms` |
| Main menu / New Game / Character Select | `1920×1080` | `59.2–60.0` | `16.66–16.67 / 16.78–16.79 ms` | `1.54–1.67 / 1.64–1.79 ms` |
| Active 3D board gameplay (Space Station) | `1920×1080` | `59.2–60.0` | `16.66–16.67 / 16.75–17.15 ms` | `5.79–6.74 / 7.82–10.01 ms` |

## Shaders and pipeline prewarm

- `shader_split.py` extracted `9,954` shaders (`5,123` vertex, `4,810` pixel, `20` compute, `1` geometry; `9,944` from `/Data/` and `10` built-in from `main`). All `9,954` translated and compiled cleanly (`0` failures, `lost without failing: nothing`) on an M6.
- Unity 2019.4 exports `0` variation pairs (`+ 3` single-stage cover pairs). The [prewarm seed](pso_manifest.tsv.gz) holds `70` render pipeline rows captured across boot, intro, menus, character select, and active 3D board gameplay.

## Driving it on the Mac

Build the Mac development host and shaders with `scripts/build_ipa_from_nsp.py "<game folder>" -k <prod.keys> --platform mac`, then run the printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). Press `A` to skip the intro movie and pass the title screen, move down to **Player vs. CPU** and press `A`, press `A` on **New Game** for **Next**, press `A` to select a character and `Y` to start the match, then press `A` on the board to roll the dice.

## Open

- Extended multi-turn board gameplay, Story mode (**Single Entry Model**), mini-games, multiplayer/stock UI, save reload, other languages (`ja`, `zh-Hant`, `zh-Hans`), final Mac `.app` and iOS `.ipa` builds, and iOS device testing remain unverified.
