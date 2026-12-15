# Resident Evil (`010050F00BC1A000`)

The HD Remaster. Base game 1.0.0 (v0), SDK 5.4.0. Capcom's MT Framework on NVN. Modules `main`, `subsdk0` (the SDK's movie module, NintendoSDK_movie) and `sdk`. Plays on the Mac.

## What it needs

| Setting | Where | Why |
|---|---|---|
| 4 GB layout: `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0` | [`game.tsv`](game.tsv) | the NPDM declares no system resource: `main` sets a heap of at most the pool − 64 MB (a 3,328 MB heap region), as the survey's provisional profile gave it |
| `tex_dirty_upload on`, `depth_mode zero` | `game.tsv` | inherited from [The Great Ace Attorney Chronicles](../010036E00FB20000/README.md), another MT Framework game. The Mac test kept both settings. The host handles flush uploads for all games. |
| `romfs_marker nativeNXx64/sa/NX_64/root.arc` | `game.tsv` | the archive with the engine's root shader package, as in Ace Attorney |

## Files and shaders

- Everything is under `nativeNXx64/`: 3,899 ARC archives (`*.arc`) of **version 9**, beside Opus sound, `.stqr` sound tables and 64 H.264 `.mp4` movies. Version 9 has 64-byte paths and a 0x54-byte directory entry: version 7's fields with a u32 (2 in every entry) before the offset; the first member starts at 0x8000, and every member is a zlib stream, even a 0x10-byte one stored in 0x18 bytes (`shader_split.py` `mtarc_members`).
- Shaders: 19,104 in three shader packages, each the only member of its archive: `sc\NX_64\root` (1,726), `sc\NX_64\Title` (56) and `sc\NX_64\Game` (17,322) in `nativeNXx64/sa/NX_64/{root,Title,Game}.arc`; 19,060 unique (9,530 vertex, 9,530 pixel). The records are not back to back as in Ace Attorney: binding data, a 0x20-byte header naming the control and code lengths, the control section (0x850 bytes on SDK 5), then the code area (`shader_split.py` `mtspk_headed_shaders`). The package's own vertex / pixel combinations are not read, so the vertex shaders are paired with the single-stage cover. All build.

## Frame rate

The profile targets **60 fps**. `DM_FPS_TARGET=0` keeps the original 30 fps. In 1.0.0, `sBhdMain::initApp` sets both the base rate and the cap to 30 at `main+0xce5ec` and selects elapsed-time updates. The [MT Framework matcher](../../../docs/reference/frame-rate.md#mt-frameworks-elapsed-time-frame-cap) found the cap at `[main+0x1ec6cf0]+0x4c`. The base at `+0x48` stays at 30 Hz.

On an Apple M6 running macOS 27.2.1 with the Metal HUD on and 1920×1080 game output, start a new game as Chris, skip the opening scenes with Plus, then open and close the inventory in the dining room. Standing still there for 20 seconds gave these results.

| Target | Game frames | Game fps | Median frame time | p95 |
|---|---:|---:|---:|---:|
| Original | 599 | 29.95 | 33.33 ms | 33.59 ms |
| 60 | 1,199 | 59.95 | 16.67 ms | 16.78 ms |

The 60 fps run advanced 19.997 game seconds in that sample. At `main+0xcf310`, the usual step at `sBhdMain+0x58418` was 0.5 ticks and the step at `+0x58420` was 1/60 second. With the override set to 0, the opening ran at 30 fps with one tick and 1/30 second per frame. The 530-frame title movie took 17.9 seconds at 60 and 18.0 at 30. Metal returned no positive display timestamps in either follow-up run, so the table measures game frames. No `[RED]` lines appeared.

## Status on the Mac

- The original 30 fps run covered rooms, doors and cutscenes with no rendering or audio problems seen. The 60 fps check reached the first playable room and inventory. Not tried on the iPhone.

## Found on this game

- [MT Framework's elapsed-time frame cap](../../../docs/reference/frame-rate.md#mt-frameworks-elapsed-time-frame-cap).
- **MT Framework ARC version 9 and its headed SPK records**: [SPK shader package in an MT Framework ARC](../../../docs/reference/shaders.md#spk-shader-package-in-an-mt-framework-arc).
