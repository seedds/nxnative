# Assassin's Creed The Rebel Collection (`010044700DEB0000`)

Switch 1 base version 1.0.0 (`v0`), Nintendo SDK 8.2.0, NVN and Ubisoft's Scimitar / Anvil engine. One application of two programs, packed as one: Black Flag is program 0, Rogue is program 1, shipped as add-on `010044700DEB1001`. The Extra Content Pack is add-on `010044700DEB1009`. There is no update NSP, so both programs are `v0`.

**Provisional profile.** The memory split, the shader groups, `zip_store`, and Rogue's modules and RomFS marker are the readings of the survey by `dm/games/profile_guess.py`, not values derived by hand. Both programs boot on the Mac with them; Rogue reached controllable gameplay through the collection's in-game hub, and Black Flag rendered its opening mission's cinematics. This note separates what was measured from what is still guessed.

| Program | What it is | Here |
|---|---|---|
| 0, Black Flag (this profile) | Scimitar / Anvil on NVN, SDK 8.2.0 | renders: splash, title, save load and the opening mission's cinematics, 11,700 frames in 5 m 45 s; no player-controlled frame yet |
| 1, [Rogue](../010044700DEB0001/README.md) | the same engine, its whole RomFS in the add-on's `aoc/1.img` | plays: 5 m 32 s of controllable third-person gameplay, 10,871 frames |

## How it is one game

- **Profiles.** `programs 1=010044700DEB0001` in this profile; Rogue's sets `program_of 010044700DEB0000`, has its own modules and memory layout, and no row in the games table.
- **Content.** Rogue's add-on (`010044700DEB1001`) extracts to `aoc/1.img`, 22 files and 7.3 GB, and is packed as program 1's RomFS. The Extra Content Pack (`010044700DEB1009`) extracts to `aoc/9.img`, 225 files and 1.29 GB, and is packed as add-on content.
- **Packing.** One NSP script run with `--platform mac-app` packs the base, both programs and both add-ons into one app (22.7 GB).
- **Switching.** Rogue was reached through the collection's in-game hub, which calls `oe::ExecuteProgram(1)`; no `DM_PROGRAM` variable was used. The launcher's own route into Rogue beyond that hub was not exercised.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `programs 1=010044700DEB0001` | [`game.tsv`](game.tsv) | packs Rogue with Black Flag |
| `modules main sdk` | both [`game.tsv`](game.tsv) files | neither program loads a subsdk |
| 4 GiB layout: `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0` | both `game.tsv` files | survey values: the NPDM declares no system resource, and the Mac boot reported a 3.25 GB heap region with 3.14 GB in use |
| `romfs_marker` | both `game.tsv` files | `DataNX_CaribbeanSea.forge` in the base RomFS; `videos/secretfiles/Cross.bik` in Rogue's `aoc/1.img` |

No `patches.py`: nothing here depends on a build.

## Shaders

The stock split found 33,147 shaders for Black Flag (34 files unreadable) and 427 for Rogue (73 files unreadable). Rogue's were `main`'s alone: the 15 `DataNX*.forge` archives in `aoc/1.img` use Scimitar block-container version 2, which `dm/gfx/tools/forge.py` rejected, and each failing entry abandoned its whole job.

With the version 2 reader, the split finds 147,601 shaders for Black Flag (54,211 pixel, 93,390 vertex) and 114,881 for Rogue (43,728 pixel, 71,153 vertex). In four archives (DataNX, DataNX_Abstergo, DataNX_extra and DataNX_Homestead), all 29,338 compressed chunks over 29,274 blocks decoded to their declared sizes; zlib, raw deflate, lz4 and zstd each failed none of them. The archives are read through `liblzo2` on the build machine. See [Scimitar / Anvil forge archives](../../../docs/reference/shaders.md#control-sections-and-code-areas-in-scimitar--anvil-forge-archives).

## Mac verification

The Mac app is 22.7 GB. On an Apple M5 Max running macOS 27.0.1, both programs were started from the app and entered through the collection's in-game hub, which calls `oe::ExecuteProgram(1)`; no `DM_PROGRAM` variable was used.

Rogue reached controllable third-person gameplay and held it for 5 m 32 s: 10,871 frames presented, frame time p50 33.05 ms, p95 90.76 ms, max 743 ms, with the HUD and minimap drawn and a waypoint's distance moving 277 m → 75 m → 76 m. It mounted `Resources/p1/romfs.img` (14 entries), `aoc/1.img` as AOCGame and `aoc/9.img` as AOCVideo, and the shader library stamped `game 010044700DEB0001 inputs f0e9fad57fb2` with `+33147 entries` from the sibling library. Save data committed four times.

Black Flag booted through the hub to splash, title and save load and rendered the opening mission's cinematics for 5 m 45 s: 11,700 frames, frame time p50 33.33 ms, p95 38.34 ms, max 56.94 ms. No player-controlled frame was captured, so this is rendering, not a playtest. Save data committed once.

The session printed five `[RED]` lines, all non-fatal: four `nvnSyncWait: a 1.0 s wait on sync <addr> expired after 1.0 s (its acquire wait not satisfied, fence <addr>)` and one `[nvn-mtl] [RED] slow residency commit: 432.3 ms (adds 1, 2.0 MB; removes 0, 0.0 MB) on thread NVN queue replay (#1)`. There were no crash, assert or Break lines.

## Open

- Black Flag player control was not captured, and gameplay beyond the opening mission was not exercised in either program.
- Saves were committed but not carried across a restart.
- The Extra Content Pack's content was not checked.
- iPhone and iPad were not built or run.
- The launcher route into Rogue beyond the in-game hub was not exercised.
- The profile's guessed values are listed at the top; boot, rendering and Rogue's playtest are verified, the rest is not.
