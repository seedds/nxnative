# Clubhouse Games: 51 Worldwide Classics (Switch 2, `040047700D540000`)

The [game profile](game.tsv) registers the Switch 2 build (`2.0.1`, stored as `v0` in the supplied NUP, Nintendo SDK 20.5.3 Ounce). It uses NintendoWare Bezel Engine 1.44.0 and NVN2, and needs no game-specific code patches; the shared SDK-wide `AddressRegionManager` node-area patch applies automatically to `sdk`. The host loads `main`, `subsdk0` (GLSLC), `subsdk1` (NintendoSDK_movie) and `sdk`. One NRR (`tbl.nrr`) registers the 89 NROs in `nro/Ounce_Release`, which the standard loader and rewriter handle ([NRO loading](../../../docs/reference/services.md#nnro-and-its-port)). The [original Switch edition](../010047700D540000/README.md) has its own profile.

## What it needs

| Setting | Why |
|---|---|
| `sys_resource 0x0`, `app_pool 0x240000000` and `mem_reserve 0x270000000` | The NPDM declares no system resource. The game requests an 8.94 GiB heap in the 9 GiB Switch 2 heap region. |
| `depth_mode zero` | The game sets `nvnDeviceSetDepthMode` to near = 0 (`main0_z` vertex entry points). |
| `op_mode handheld` | Handheld mode keeps the game's native 1920×1080 swap chain on Switch 2 while enabling touchscreen input for menus, figurine setup and board games. |
| `romfs_marker Archive/menu2.ounce.bea` | This menu archive identifies the Switch 2 RomFS. |

The game selects present interval 1 (`1920×1080` swap chain, 2 textures, upper-left window origin).

## Files and shaders

- RomFS holds 9,137 files (2.11 GB): 463 Bezel Engine archives (`.bea`), 8,494 `.bfstm` audio files, 89 `.nro` modules (`nro/Ounce_Release`), 88 `.webm` movies, `boot.lua`, `ts.ounce.timestamp` and `.nrr`.
- `shader_split.py` found **170,966 shaders** (85,511 vertex, 85,432 pixel and 23 compute) and 86,205 variation pairs across the Bezel Engine archives, `main` and movie resources ([Bezel Engine archives](../../../docs/reference/shaders.md#bnsh-in-bezel-engine-archives)).
- All 170,966 shaders compiled for macOS on chain `fcf0003672c2` (Xcode 27.3 `27C47`, Metal `32023.928`) with 0 failures, 0 unresolved bindings and 0 lost branches.
- The offline pipeline prebuild built all 86,205 pairs and all 635 rows in the existing prewarm list (`pso_manifest.tsv.gz`) with 0 failures.

## Mac playtest

Tested on an Apple M6 (`Mac18,5`, 16 GB, macOS 27.3.1, Xcode 27.3) with the Mac development build (`DM_WINDOW=1 DM_AUDIO=1 DM_OPMODE=0`, 1920×1080 swap chain in a 2560×1440 drawable):

- Booted cleanly to `Ver. 2.0.1` (`L + R Start`), navigated **Single System** → **1 Player** (with **GameShare** shown on the main menu), completed the opening dialogue and figurine setup using both controller and touch input, centered and invited Halim on the Game Guides globe to write `TblSaveData` (1,788,464 bytes), skipped the Mancala skit, loaded `nro/Ounce_Release/gam045.nro` (`nro32`) and played a Mancala turn followed by the CPU's turn.
- Exited with **0 `[RED]` lines** and **0 audio underruns** across steady gameplay (146,000 device callbacks; `audren` mean render time `0.07 ms`, max `0.36 ms`).
- Resident memory stayed flat: `2,178 MB` (`846 MB` GPU) at the title screen, `2,227–2,248 MB` (`875–893 MB` GPU) in menus and the globe, and `2,519–2,525 MB` (`1,073 MB` GPU) over 2,700 frames of Mancala gameplay.

| Scene | FPS | Frame time (p50 / p95) | GPU time (p50 / p95) |
|---|---:|---:|---:|
| Title screen | 60.0 | 16.67 / 16.72 ms | 2.28–2.34 / 3.39–3.71 ms |
| Mancala gameplay (`gam045.nro`) | 60.0 | 16.66–16.67 / 17.87–18.53 ms | 2.55–2.62 / 4.21–4.79 ms |

Final Mac app bundle, iOS IPA build, save reload, other board games, GameShare / multiplayer and iOS device checks remain open (final Mac and iOS builds were skipped).

## Driving it on the Mac

Run `scripts/build_ipa_from_nsp.py <NUP folder> --platform mac` for a development build and use the command it prints. Press `L+R` at the title screen, choose **Single System** → **1 Player**, complete figurine setup (using controller or mouse touch), invite Halim on the globe to create `TblSaveData`, and enter a game.
