# Professor Layton and the New World of Steam (`01007E301AA90000`)

The Switch update `v65536` displays version 1.0.1. Level-5's game runs on Unreal Engine 5.5 / 5.6 (`FMallocBinned3`, IoStore shader code archives), Nintendo SDK 21.4.2, CRIWARE and NVN. The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`; `main` imports `nn::ro` and loads five NROs from the RomFS at run time, which the rewriter collects beside the other modules.

## What it needs

| Setting | Where | Why |
|---|---|---|
| 5 GB block: `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x1400000` | [`game.tsv`](game.tsv) | the NPDM declares 20 MB of system resource (virtual address memory); `main` never sets a heap and Unreal maps its engine region itself |
| `modules main subsdk0 sdk` | `game.tsv` | `subsdk0` is the movie library |
| `shader_groups ShaderArchive-Global-=global ShaderArchive-=game` | `game.tsv` | the shaders are the two decoded shader code archives (version 11 paks keep them compressed in IoStore; the NSP script decodes them on the Mac) |

The existing Unreal matchers replace `FMallocBinned3` with the host allocator and size the engine's requested 62 GB region to the space available (15.69 GB in the iPhone's alias region, the whole 62 GB on the Mac). No code of the game is cut and no run-time key is set.

## Memory

- Mac: about 2.2 GB resident at the language selection screen, 1.55 GB of it GPU allocations; the Unreal heap on the host zone reached 0.25 GB.
- iPhone 18 Pro Max (12 GB): plays with the `increased-memory-limit` capability.

## Files and shaders

- RomFS: 24 files, 9.64 GB, nearly all of it the two IoStore containers (`L5LT_UE-Switch.ucas`, `.utoc`) and one `.pak`.
- 12,298 shaders in the two shader code archives (6,679 vertex, 7,670 pixel, 2,839 compute and 2 geometry), 12,173 after the split's de-duplication. Four compute shaders (archive `a1b6036ed3d34cc5`, indices 102, 1765, 2058 and 2218: thread group 1×1×1, 40 KB to 1.2 MB of code) carry a control section extension of 0x7908 to 0xe432c bytes after the standard 0x880.

## Rendering

- Deferred, 1920×1080 at 30 fps (the game paces itself); the Mac's frame time was p50 33.4 ms / p95 33.8 ms over frames 300 to 900, 26 draws a frame, 534 pipelines built in the first 300 frames.
- **Resolved: the build stopped at the shader split** on the four extended control sections ([Extended control sections in a raw Unreal shader archive](../../../docs/reference/shaders.md#extended-control-sections-in-a-raw-unreal-shader-archive)).
- **Resolved: a null read in `FMallocBinned3::Malloc` from the SDK's own static initialiser** ([The SDK's thread-local allocator callbacks](../../../docs/reference/memory.md#the-sdks-thread-local-allocator-callbacks)).

## iPhone

2026-12-10, iPhone 18 Pro Max, iOS 27.0.1, a shared shell build (NX2Apple 1.5.4): the game boots, shows the language selection, and plays (`DM_LANG=zh-Hans`, `DM_FPS_TARGET=30`). The touch layout is the profile's default; the game is played with a controller or the virtual sticks.

## Mac routes

- Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`; its last line runs the game.
- The base game alone was not tested; the update is the registered build. A fresh save starts at the language selection (Text / Voice), then the title.

## Testing

- 2026-12-10, Mac (Apple M3 Pro, macOS 27.2.1): boot from an empty save through the language selection at a steady 30 fps, with the game's audio threads running; no red diagnostic. Not played past the first screen on the Mac.
- 2026-12-10, iPhone 18 Pro Max: the user played it (the language selection and into the game).

## Open

- No `smoke.tsv`. The [prewarm seed list](pso_manifest.tsv.gz) is the 277 rows (224 render and 53 compute pipelines) imported from the prewarm inbox's recordings of 1.0.1 (`tools/prewarm: import inbox seed lists`); the list was not read in the tests below, and what the recorded route covers was not checked.
- Not reached in testing: puzzles, movies, saving.

## Found on this game

- [Extended control sections in a raw Unreal shader archive](../../../docs/reference/shaders.md#extended-control-sections-in-a-raw-unreal-shader-archive).
- [The SDK's thread-local allocator callbacks](../../../docs/reference/memory.md#the-sdks-thread-local-allocator-callbacks).
