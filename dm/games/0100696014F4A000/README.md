# NINJA GAIDEN Σ2 (`0100696014F4A000`)

Update 1.0.2 (`v131072`) over the base game, SDK 10.9.0. Team NINJA's engine on NVN; modules `main`, `subsdk0` (`NintendoSDK_movie`) and `sdk`. Plays on the Mac through the logos, opening movie, title scene and opening gameplay (tested up to 5,960 frames, ~107 s) at 60 fps with sound and zero `[RED]` lines. iOS builds have not been tested yet.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `depth_mode zero` | [`game.tsv`](game.tsv) | `[nvn-mtl] depth mode: near=0, vertex shaders use the main0_z entry` in the run log |
| 4 GB layout: `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0` | `game.tsv` | the NPDM declares 0 MB system resource (`META +0x14 = 0`, no virtual address memory); `nninitStartup` sets a 3.14 GB heap |

## Files and shaders

- RomFS: 31 entries (3.98 GB): `databin/databin` (3.56 GB), `patchbin/patchbin` (4.1 MB, 26 entries with 24-byte index records), 4 `.xws` stream banks (`stream_bgm.xws`, `stream_rtm.xws`, `stream_se.xws`, `stream_voice.xws`), 19 `.mp4` movies and `databin/sound/stream.dat`. `romfs_marker` is `databin/databin`.
- Shaders: 699 unique GLSLC outputs in [`shader_map.tsv`](shader_map.tsv) — 439 in `main` (345 pixel, 94 vertex) and 260 in `databin/databin` (228 pixel, 32 vertex). Before `databin_jobs` / `databin_shaders` were added to [`shader_split.py`](../../gfx/tools/shader_split.py), only the 439 shaders from `main` were split (2D UI and limited effects rendered while the 3D scene was mostly blank).

## Status on the Mac

- **Tested (update 1.0.2, Mac):** opening section tested up to **5,960 frames** (~107 s) with no issues: 60.0 fps, sound (0 underruns across 18,000 audio callbacks), 0 `[RED]` lines, ~1,601 MB resident and ~1,037 MB Metal allocated (flat from frame 1500). 192 pipeline bases were saved to `pso_archive` at exit.
- **Open:** later chapters and iOS IPA testing.

## Found on this game

- **Team NINJA `databin` / `patchbin` archives** (`databin_jobs` bounds check relaxed from `0x1c` to `0x10` for `patchbin`'s 24-byte entries): [Team NINJA databin / patchbin archives](../../../docs/reference/shaders.md#team-ninja-databin--patchbin-archives).
