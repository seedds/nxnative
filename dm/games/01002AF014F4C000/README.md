# NINJA GAIDEN 3: Razor's Edge (`01002AF014F4C000`)

Update 1.0.1 (`v65536`) over the base game, SDK 10.4.1. Team NINJA's engine on NVN; modules `main`, `subsdk0` (`NintendoSDK_movie`) and `sdk`. Plays on the Mac through the logos, opening movie, title scene and opening gameplay (tested up to 3,848 frames, ~68 s) at 60 fps with sound and zero `[RED]` lines. iOS builds have not been tested yet.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `depth_mode zero` | [`game.tsv`](game.tsv) | `[nvn-mtl] depth mode: near=0, vertex shaders use the main0_z entry` in the run log |
| 4 GB layout: `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0` | `game.tsv` | the NPDM declares 0 MB system resource (`META +0x14 = 0`, no virtual address memory); `nninitStartup` sets a 3.14 GB heap |

## Files and shaders

- RomFS: 39 entries (3.78 GB): `databin/databin` (2.56 GB), `patchbin/patchbin` (1.1 MB), 5 `.xws` stream banks (`stream_bgm.xws`, `stream_rtm.xws`, `stream_rtm_1.xws`, `stream_rtm_2.xws`, `stream_system.xws`), 26 `.mp4` movies and `databin/sound/stream.dat`. `romfs_marker` is `databin/databin`.
- Shaders: 1,179 unique GLSLC outputs in [`shader_map.tsv`](shader_map.tsv) — 873 in `main` (720 pixel, 153 vertex) and 306 in `databin/databin` (258 pixel, 48 vertex). Before `databin_jobs` / `databin_shaders` were added to [`shader_split.py`](../../gfx/tools/shader_split.py), only the 873 shaders from `main` were split (2D UI and limited effects rendered while the 3D scene was mostly blank).

## Status on the Mac

- **Tested (update 1.0.1, Mac):** opening gameplay tested up to **3,848 frames** (~68 s) with no issues: 60.0 fps, sound, 0 `[RED]` lines, ~1,647 MB resident and ~1,104 MB Metal allocated at frame 2400. 5 new pipeline bases were saved to `pso_archive` at exit.
- **Open:** later chapters and iOS IPA testing.

## Found on this game

- **Team NINJA `databin` / `patchbin` archives** (shared with Ninja Gaiden Sigma and Ninja Gaiden Sigma 2): [Team NINJA databin / patchbin archives](../../../docs/reference/shaders.md#team-ninja-databin--patchbin-archives).
