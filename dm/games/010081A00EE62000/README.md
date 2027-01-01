# Boomerang Fu (`010081A00EE62000`)

The [game profile](game.tsv) registers updates 1.3.7 (`v1441792`, two licence-only DLC: Fresh Flavors Pack, Just Desserts) and 1.4.0 (`v1507328`, adding the third licence-only DLC: Street Food DLC) over the base game, SDK 18.3.5. Both use Unity 2022.3.54f1 IL2CPP with FMOD on NVN. Modules `main`, `subsdk0` (the movie module, which `main` imports from; the game plays no movie) and `sdk`; both updates ship the same `sdk` and `subsdk0` builds as Monster Train 2 ([010051701FB46000](../010051701FB46000/README.md)). Neither update needed a host change or game-specific patch.

On the Mac (1.3.7): the title ("Press any button"), the main menu with both DLC listed, character select with a bot, the game mode and ready screens, the controls card and Free for All matches against the bot over several arenas with the round scoreboards between them, at 60 fps (the game asks for present interval 1), no red line; about 1.6 GB resident and 1.2 GB of Metal allocations, flat over 10 minutes. On an iPhone (iPhone19,4, A20 Pro, iOS 27.3 beta, 1.3.7): played by hand, with the game files as a 619 MB `Documents/romfs.img` and both DLC in `Documents/aoc`; the logged session ran at 60 fps (p99 16.67 ms, no dropped frames after the first seconds) with a 1.67 GB footprint, 1.25 GB of Metal allocations, thermal state 0 and no red line.

On the Mac (1.4.0, Apple M6, macOS 27.3, Xcode 27.3 / metal 32023.928, `DM_ALIAS_SIZE=0x118000000` with `app_pool 0xCD500000` and `stdalloc_cap 0x40000000`): booted cleanly to `V 1.4.0` with all three DLC listed (`FRESH FLAVORS PACK`, `JUST DESSERTS DLC`, `STREET FOOD DLC`), navigated character select with a bot, Free for All mode, Ready screen and controls card into active match gameplay at 60.0 fps (steady match frames 20,700–21,300: frame time p50 16.66–16.67 ms, p95 16.72–16.75 ms, p99 16.81–16.91 ms, max 16.95–17.01 ms; GPU p50 2.05–2.09 ms, p95 2.34–2.76 ms), 0 audio underruns across 72,000 callbacks, 0 runtime pipeline base compiles and zero `[RED]` lines.

## What it needs

| Setting | Where | Why |
|---|---|---|
| Node area cut 1 GB → 62 MB and regions of 4 MB and more aligned to 2 MB, as SDK 20 | `dm/tools/sdk_patches.py`, the SDK-wide rules (`MATCH_CUTS`) on `sdk` build `60751516…` (Super Mario Galaxy's and Monster Train 2's) | already matched automatically for every build of this SDK |
| `sys_resource 0x1000000` | [`game.tsv`](game.tsv) | the NPDM's 16 MB of system resource: virtual address memory |
| 5 GB guest layout: `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `stdalloc_cap 0x40000000` | `game.tsv` | hardware application pool with a 1 GB cap on StandardAllocator's address space for the iPhone's 4.375 GB alias region; see [Memory](#memory) |
| `shader_groups /Data/=data` | `game.tsv` | everything is under `Data/` |
| `depth_mode zero` | `game.tsv` | Unity calls `nvnDeviceSetDepthMode` with near = 0; offline pipeline bases are built for that mode |
| No `pad_layout` (the 2D default) | `game.tsv` | left stick, A, B, X; see [Input](#input) |

## Memory

- As Monster Train 2: 16 MB of system resource, `nninitStartup` hands pool − used memory to StandardAllocator as virtual address memory and sets no heap. The earlier heap check found the hardware pool's region taking the alias region to +4.26 GB in `nninitStartup` and set a 1 GB pool (`app_pool 0x40000000`), which the Mac and iPhone playtests above used (giving StandardAllocator 956 MB). Following [The heap check's 1 GB pool picked a game's low graphics](../../../docs/reference/memory.md#the-heap-checks-1-gb-pool-picked-a-games-low-graphics), `game.tsv` keeps the hardware pool (`app_pool 0xCD500000`) and caps StandardAllocator to 1 GB (`stdalloc_cap 0x40000000`) instead.
- Measured on the Mac over 10 minutes of matches (1.3.7, with the earlier 1 GB pool): about 1.0 GB mapped, 1.6 GB resident, 1.2 GB of GPU memory, flat.
- Measured on the Mac on 1.4.0 under `DM_ALIAS_SIZE=0x118000000` with `app_pool 0xCD500000` and `stdalloc_cap 0x40000000`: StandardAllocator capped to 1.00 GB (`main+0x14be4b0`), 1.00 GB mapped, alias high-water mark reached +2.26 GB of 4.38 GB in a ~6-minute boot and opening-match session, 1,837–1,844 MB resident and 630 MB GPU allocated during active match gameplay.
- **Current: the alias region's high-water mark reaches +4.27 GB of 4.375 GB within 4 minutes and stays there.** Not a leak: the SDK's AddressRegionManager puts a new region in the highest free gap first (`sdk+0x13bfd0`), and Unity's 16.25 MB pools come and go with every round; with probes on the allocation's success path (`sdk+0x13bf8c`) and `FreeAddressRegion` (`sdk+0x13c7e0`) 2.06 GB were live, StandardAllocator's 956 MB at +64 MB among them, with gaps of up to 742 MB below the top. Once the top was full the game played on for 6 more minutes with no failed allocation ([An alias high-water mark near the top is not exhaustion](../../../docs/reference/memory.md#an-alias-high-water-mark-near-the-top-is-not-exhaustion)).

## Frame rate

- 60 fps; the game asks for present interval 1. On 1.3.7 under heavy machine load (other builds, load average 46 on 12 cores) frames of 25–75 ms showed every few seconds in menus and matches, none with pipeline compiles.
- On 1.4.0 on an Apple M6 (macOS 27.3), steady active match gameplay ran at 60.0 fps (frame time p50 16.66–16.67 ms, p95 16.72–16.75 ms, p99 16.81–16.91 ms, max 16.95–17.01 ms; GPU p50 2.05–2.09 ms, p95 2.34–2.76 ms; 0 runtime pipeline base compiles).

## Input

- Controller only. Left stick moves, A slashes, B dashes, X throws the boomerang; in menus A joins and confirms, B goes back, left / right on the "Hold A to begin" bar adds bots, and A held starts. One player plays against bots (up to six players locally).
- It stays docked at 1920x1080 with the 2D pad layout, which has every control the game uses. Whether it reads touch has not been tried.

## Files and shaders

- 1.3.7: 10,035 shaders in the player's serialized files under `Data/` and `main` (the player's own GLSLC outputs).
- 1.4.0: 10,273 shaders (5,115 vertex, 5,119 pixel, 38 compute, 1 geometry; 10,262 under `Data/` and 11 in `main`). All 10,273 compiled cleanly for macOS (chain `4f30b7b394ac`, zero unresolved bindings); pipeline prebuild built 5,099 of 5,112 pairs (13 left to draws, 0 failed) and 335 of 344 entries from `pso_manifest.tsv.gz` (333 render, 2 compute, 0 failed).
- The three DLC (`010081A00EE63001` Fresh Flavors Pack, `010081A00EE63002` Just Desserts DLC, `010081A00EE63003` Street Food DLC) are licence-only (1 placeholder file each, no content): the host reports all three as owned and the 1.4.0 main menu lists all three.

## Mac routes

- From a fresh save: `DM_KEYS="f2700:A,f2900:A,f3100:A,f3300:A,f3450:LRight~0.2,f3550:A~2,f3800:A,f4000:A,f4500:A,f4800:LUp~0.5*300/40,f4810:X*300/40,f4820:LRight~0.4*300/40,f4830:A*300/40,f4840:LDown~0.5*300/40,f4850:B*300/40,f4860:LLeft~0.4*300/40"` goes from the title through the menus (one player, one bot, Free for All) into the first match at about frame 4,600 and keeps playing rounds.

## Found on this game

No host or tool change was needed. The alias high-water mark under the SDK's region placement (above) is [An alias high-water mark near the top is not exhaustion](../../../docs/reference/memory.md#an-alias-high-water-mark-near-the-top-is-not-exhaustion), found on SUPER ROBOT WARS Y, which ships the same `sdk` build (`60751516…`, placement at `sdk+0x13bfd0`).

## Open

- Re-running on an iPhone with 1.4.0 and the updated `app_pool 0xCD500000` + `stdalloc_cap 0x40000000` layout (Mac `DM_ALIAS_SIZE=0x118000000` is verified above).
- Final Mac `.app` and iOS `.ipa` packaging for 1.4.0 (skipped in the 1.4.0 Mac development bring-up).
