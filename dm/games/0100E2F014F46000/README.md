# NINJA GAIDEN Σ (`0100E2F014F46000`)

Update 1.0.4 (`v262144`) over the base game, SDK 10.9.0. Team NINJA's engine on NVN; modules `main`, `subsdk0` (`NintendoSDK_movie`) and `sdk`. Plays on the Mac through the logos, title scene and opening gameplay (tested up to 14,702 frames, ~4 minutes) at 60 fps with sound and zero `[RED]` lines. iOS builds have not been tested yet.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `depth_mode zero` | [`game.tsv`](game.tsv) | `[nvn-mtl] depth mode: near=0, vertex shaders use the main0_z entry` in the run log |
| 4 GB layout: `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0` | `game.tsv` | the NPDM declares 0 MB system resource (`META +0x14 = 0`, no virtual address memory); `nninitStartup` sets a 3.14 GB heap |

## Files and shaders

- RomFS: 555 entries (3.25 GB): `databin/databin` (2.47 GB, 6,515 entries), `patchbin/patchbin` (4.6 MB, 26 entries), 530 `.kno` BGM files and 17 `.mp4` movies. `romfs_marker` is `databin/databin`.
- Shaders: 1,296 unique GLSLC outputs in [`shader_map.tsv`](shader_map.tsv) — 13 in `main` (12 pixel, 1 vertex) and 1,283 from 17 `tdpack` entries (`6310`–`6326`, 1,301 GLSLC outputs) inside `databin/databin`. Before `databin_jobs` / `databin_shaders` were added to [`shader_split.py`](../../gfx/tools/shader_split.py), only the 13 shaders from `main` were split and the screen stayed black from boot while sound and input worked.

## Status on the Mac

- **Tested (update 1.0.4, Mac):** gameplay tested up to **14,702 frames** (~4 minutes) with no issues: 60.0 fps (`p50 16.66 / p95 16.81 / max 17.10 ms` at frame 14700), sound, 0 `[RED]` lines, ~1,512 MB resident and ~746 MB Metal allocated (flat from frame 6300). 211 pipeline bases were saved to `pso_archive` at exit.
- **Open:** later chapters and iOS IPA testing.

## Found on this game

- **Team NINJA `databin` / `patchbin` archives** (`databin_jobs` / `databin_shaders` in `shader_split.py`, shared with Ninja Gaiden Sigma 2 and Ninja Gaiden 3: Razor's Edge): [Team NINJA databin / patchbin archives](../../../docs/reference/shaders.md#team-ninja-databin--patchbin-archives).
