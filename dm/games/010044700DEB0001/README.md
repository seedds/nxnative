# Assassin's Creed Rogue (`010044700DEB0001`)

Program 1 of [Assassin's Creed The Rebel Collection](../010044700DEB0000/README.md), base `v0`, Nintendo SDK 8.2.0, NVN and Ubisoft's Scimitar / Anvil engine. Rogue ships as add-on `010044700DEB1001`; its whole RomFS is that add-on's `aoc/1.img`, 22 files and 7.3 GB, packed as this program's RomFS.

**Provisional profile.** `modules`, `romfs_marker`, the memory split and the shader groups are the survey's readings by `dm/games/profile_guess.py`. The program plays with them; the guessed values are not derived from the binaries.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `program_of 010044700DEB0000` | [`game.tsv`](game.tsv) | a program of the collection, packed with it and no row in the games table |
| `modules main sdk` | [`game.tsv`](game.tsv) | no subsdk |
| `romfs_marker videos/secretfiles/Cross.bik` | [`game.tsv`](game.tsv) | the marker is in the add-on's image, which this program mounts as its RomFS |
| 4 GiB layout: `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0` | [`game.tsv`](game.tsv) | survey values; the Mac boot reported a 3.25 GB heap region with 3.14 GB in use |

No `patches.py`: nothing here depends on a build.

## Shaders

The 15 `DataNX*.forge` archives in `aoc/1.img` use Scimitar block-container version 2, which `dm/gfx/tools/forge.py` rejected before the version 2 change; the stock split found 427 shaders, all from `main`, and 73 failed jobs each abandoned a whole entry. With the change the split finds 114,881 shaders (43,728 pixel, 71,153 vertex). See [Scimitar / Anvil forge archives](../../../docs/reference/shaders.md#control-sections-and-code-areas-in-scimitar--anvil-forge-archives).

## Mac verification

Reached from the collection's in-game hub, which calls `oe::ExecuteProgram(1)` (no `DM_PROGRAM` variable), Rogue ran on an Apple M5 Max under macOS 27.0.1 and held controllable third-person gameplay for 5 m 32 s: 10,871 frames presented, frame time p50 33.05 ms, p95 90.76 ms, max 743 ms, with the HUD and minimap drawn and a waypoint's distance moving 277 m → 75 m → 76 m. It mounted `Resources/p1/romfs.img` (14 entries), `aoc/1.img` as AOCGame and `aoc/9.img` as AOCVideo, and save data committed four times. The shader library stamped `game 010044700DEB0001 inputs f0e9fad57fb2`, with `+33147 entries` from the sibling library.

The session printed five non-fatal `[RED]` lines (four 1.0 s `nvnSyncWait` expiries and one 432.3 ms slow residency commit), none a crash or assert.

## Open

- Gameplay beyond the opening mission was not exercised, and saves were not carried across a restart.
- The Extra Content Pack's content was not checked.
- iPhone and iPad were not built or run.
- The launcher route into Rogue beyond the in-game hub was not exercised.
- The profile's guessed values are listed above; boot and a playtest of the opening are verified.
