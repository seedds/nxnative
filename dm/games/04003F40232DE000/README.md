# Hyrule Warriors: Age of Imprisonment (`04003F40232DE000`)

A Switch 2 game: update v196608, SDK 20.5.15 built for the Switch 2 (`Ounce`). Koei Tecmo's KTGL engine on NVN2, modules `main`, `subsdk0` (NintendoSDK_movie: VP9 movies) and `sdk`. **Plays on the Mac** from a new save through the first-run settings, the opening movies and cutscenes, the first field and the first battle, with long frames every few frames on a 16 GB Mac ([Performance](#performance)). The battle completes and play continues; a later save commits `DATA.BIN` to disk ([Saves](#saves)). No IPA has been built.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `mem_reserve 0x270000000`, `app_pool 0x240000000` | [`game.tsv`](game.tsv) | Donkey Kong Bananza's 9 GB layout, as Pokopia's; not measured here. The NPDM declares no system resource |
| `pad_layout full` | `game.tsv` | the camera is on the right stick |

The rewritten modules take 62.5 MB, so the default `mem_used` (64 MB) covers them. The profile needs no game-specific cut for this build (the rewriter applies the shared KTGL parallel-inflate batching stub).

## Files

- One [NUP container](../../../docs/development.md#the-packing-script-in-detail) of 47 GB: the base game and update v196608, whose RomFS (46 GB, 2,174 files) is whole; [`pack_nup.py`](../../../scripts/pack_nup.py) packs it without the base's. It carries no NACP or icon; its name record says "HWAoI", so the app takes the profile's name.
- RomFS: KTGL's RDB under `b6e28c40` (`root.rdb`, `system.rdb`, 1,922 `.fdata` files, `data/*.file` and per-language `data/*.file`), and 129 `.bin` archives under `ebc8c781`.

## Shaders

- 101,860 in `shader_map.tsv` (101,644 from the RDB, 161 GLSLC outputs in `main`, 55 others), split in about 90 s ([KTGL on NVN2](../../../docs/reference/shaders.md#ktgl-on-nvn2-switch-2-glslc-outputs-and-ld_--li_-linkdata)). The runs here used a partial Mac library of the 15,344 keys asked from boot to the first field ([Building selected Mac shaders](../../../docs/development.md#building-selected-mac-shaders)): 11,451 of them at boot, as KTGL makes its programs up front. A full Mac build was estimated at 13 hours. [`shader_seen.tsv`](shader_seen.tsv) lists the 15,449 keys of the playtests' library (the first-run settings, the opening, the first field and the areas a 12-minute playtest reached), which [Building selected Mac shaders](../../../docs/development.md#building-selected-mac-shaders) builds alone: 11,451 of them took about 30 minutes here from an empty cache, the next 3,900 another 29.
- Resolved: vertex shader `cc679c7b4d3e703c` (Pokopia's too) and pixel shader `059a0a910ff87a26` stopped at an indexed read of c1 with the bank in the address register ([LDC with the bank in its address register](../../../docs/reference/shaders.md#ldc-with-the-bank-in-its-address-register-is), chain 316fb82e2f22). With it every shader of the playtests' list translates.
- Resolved: pixel shaders `02e49c189b769074` and `49241cf469c76830` stopped at the barrier moves around their warp shuffles ([Barrier moves around warp shuffles](../../../docs/reference/shaders.md#barrier-moves-around-warp-shuffles), chain 95ba69b5403e).
- Resolved: pixel shader `02e49c189b769074` (Gloom clustered decal in the post-game Depths battle "Fateful Clash with the Forbidden", [GitHub issue #4513](https://github.com/seedds/nxnative/issues/4513)) hung Apple GPUs (`kIOGPUCommandBufferCallbackErrorHang`) on Metal 3 and Metal 4 when `-O1` deleted its cluster-count loop guard while AGX kept discarded helper lanes executing through the loop for post-loop `spvQuadBroadcast` and implicit-LOD 3D `.sample()` calls ([A discard before a loop with a convergent operation hangs Apple GPUs](../../../docs/reference/shaders.md#a-discard-before-a-loop-with-a-convergent-operation-hangs-apple-gpus), chain `0cd149fe3251`). Rebuilt all 101,860 shaders cleanly (`101,860/101,860 ok`) and verified the live Forbidden Construct battle on Apple M6 on both Metal 4 (p50 16.81 ms, GPU p50 6.86 ms) and Metal 3 (p50 16.85 ms, GPU p50 8.05 ms); reporter retest on M1 Pro and iPad Pro M2 remains open.
- The opening movie's frame is drawn by pixel shader `3aafef4169955790` from `main`; while it was missing from the library the movie stayed black under its "+ Skip" prompt. The movie needs no `tex_flush_upload`.

## Performance

- The first field, from boot: frame time p50 16.6 ms, p95 about 18 ms, p99 100–114 ms on an M6 Mac with 16 GB. Each frame takes 3–6 ms of GPU time; the long frames wait for Metal's submission queue.
- Through and after the first battle on an M6 Mac (macOS 27.2.1; memory size and p99 not reported): steady 300-frame windows were 16.75–16.87 ms p50, 17.96–18.33 ms p95 and 2.7–4.0 ms GPU, at a 6.37 GB process footprint. This run used a partial library and Xcode 27.3's unregistered Metal compiler (`32023.925`) through `--allow-other-metal`; no wrong picture was seen on this route, but it is not shader-chain validation.
- Resolved: about 10 fps (p50 100 ms) in the field. Each dedicated c1 constant block of the partial library was a Metal buffer of its own, and the residency set's 16,118 objects made every commit slow ([Dedicated c1 constants as slices of a bank](../../../docs/reference/frame-rate.md#dedicated-c1-constants-as-slices-of-a-bank)).
- Current (open): the Metal driver wires and unwires memory for each submission, 2.8 s of every 4 s in a Metal System Trace. The game's own GPU memory pool is a constant 4,655 MB (`main+0x19eb098`), with a second pool of 350 MB, and its GPU allocations total 7 GB; the 16 GB Mac had 9.7 GB wired system-wide and about 160 MB free. With fewer commits per frame (`DM_NVN_CUT=0`) p99 was 52–69 ms. A Mac with more memory has not been tried.

## Saves

- The save is one file, `DATA.BIN` (8 MB). A new save creates it at boot with its defaults (operation 0 of the game's file request routine, `main+0x1325be0`); every boot reads its header and three areas (operations 1, 6, 7 and 8).
- The game writes it at its autosave points (operation 2; four of its nine write requests come from the state machine of the save manager, a sequence the game creates only when it saves, `main+0x15463d4`). A new save commits its initial two writes about eight seconds after boot; the opening and the first field reach no autosave point, so until a later save every boot starts at the first-run settings again. A later play run reached `save commit #3`: the host atomically swapped `save.work` into `save`, after six save writes, leaving an 8 MiB `DATA.BIN` on disk. The battle's earlier autosave indication alone still did not make a write.
- The autosave icon in the lower right corner after confirming the first-run settings is not a write: the game makes no request and no SDK call while it shows.
- Reloading this later committed save has not been checked yet.

## Driving it on the Mac

Run headless: `DM_WINDOW` set to anything, `0` too, opens a window, and a covered window takes the focus away (`oe focus state → 2`), which slows the display link to about once a second and holds `DM_CTL` screenshots. Shots of the 3840x2160 swap chain hold the 1920x1080 picture in its top-left quarter. From a new save: about 40 s to the settings screen, `A` (Next), `A` (Yes), `A` at the autosave notice, then the movies and cutscenes, `A` every 25 s or so; a tap of `Plus` does not skip. Zelda is in the field about 8 minutes after boot, and `LUp` walks. Following the objectives from there reaches and completes the first battle. Presses during fades are lost. The work folder has `boot.sh`, `ctl.sh`, `see.sh`, `shaders.sh` and `to_field.sh`.

## Open

- The long frames ([Performance](#performance)).
- Reloading the committed save, the picture against a Switch 2, an IPA (a full iOS shader build first).

## Found on this game

- [GameChat at boot](../../../docs/reference/services.md#gamechat-at-boot): boot aborts.
- [No Game language row in an app packed from a NUP or a dump](../../../docs/reference/packing.md#no-game-language-row-in-an-app-packed-from-a-nup-or-a-dump): its NUP has no NACP. With `DM_LANG` it boots in German, Dutch and Simplified Chinese; Russian and Portuguese, which it lacks, show English.
- [Whether the language selection is limited](../../../docs/reference/services.md#whether-the-language-selection-is-limited).
- [The target frame rate (graphics frame length)](../../../docs/reference/services.md#the-target-frame-rate-graphics-frame-length).
- [Dedicated c1 constants as slices of a bank](../../../docs/reference/frame-rate.md#dedicated-c1-constants-as-slices-of-a-bank): about 10 fps in the first field.
- [Barrier moves around warp shuffles](../../../docs/reference/shaders.md#barrier-moves-around-warp-shuffles): two pixel shaders left out of the build.
- [LDC with the bank in its address register (`.IS`)](../../../docs/reference/shaders.md#ldc-with-the-bank-in-its-address-register-is): two shaders left out of the build.
- [A completed build still needs its original package or NUP](../../../docs/reference/packing.md#a-completed-build-still-needs-its-original-package-or-nup): rebuilding the 43 GB extracted build folder without the 44 GB NUP.
- [KTGL's compressed stream reader overflows its 16,000-slot task slab](../../../docs/reference/memory.md#ktgls-compressed-stream-reader-overflows-its-16000-slot-task-slab): boot-time `SIGSEGV` at `main+0x289bc` on fast/cached storage when two large `_S2G7000` shader archives inflate concurrently (`engine_patches.py` `ktgl_batch_inflate_tasks`).
- [A discard before a loop with a convergent operation hangs Apple GPUs](../../../docs/reference/shaders.md#a-discard-before-a-loop-with-a-convergent-operation-hangs-apple-gpus): GPU hang (`kIOGPUCommandBufferCallbackErrorHang`) starting the Depths battle "Fateful Clash with the Forbidden" (`02e49c189b769074`, issue [#4513](https://github.com/seedds/nxnative/issues/4513)).
- [VOTEU writes the uniform predicate](../../../docs/reference/shaders.md#voteu-writes-the-uniform-predicate): the torches in the Depths camp lit nothing (five spot lights with a NaN position, from a lost store in the particle spawn kernel `8ceffafa4599a3e2`); with the fix the floor and the pillars light up as in Switch 2 captures. The lamps on the walls are authored at 0.001 and light little on the console too.
