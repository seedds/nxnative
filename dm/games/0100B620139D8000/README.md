# The Game of Life 2 (`0100B620139D8000`)

Switch update 1.0.2 (`v1048576`), Unity 2022.3.43f1 IL2CPP with FMOD, Nintendo SDK 18.3.2, and NVN 55.15. The [game profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie), and `sdk`.

## What it needs

- The NPDM declares 16 MiB of system resource, and the existing [SDK address-region rules](../../../docs/reference/memory.md#the-sdks-address-region-node-area) matched. With the original 3.14 GiB `StandardAllocator` reservation, Classic World ran out of room under the 4.375 GiB alias limit after passing the startup check. The asset loader passed a null destination to its decompressor (`main+0x7323d4`, `str q0, [x8]`). The same route loaded the board with the Mac's 64 GiB alias region. The profile uses the [existing allocator gate](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space) to reserve 2 GiB for `StandardAllocator` so Unity has address space for scene buffers under the iOS limit.
- The game sets NVN near = 0. The profile records that depth mode for the offline pipeline bases.
- The outfit and Classic World water shaders leave a 1×1×1 volume bound in [cube and 2D slots](../../../docs/reference/rendering.md#a-3d-texture-in-a-2d-array-slot-binds-the-zero-2d-array).
- The standard shader split found 9,994 stages in Unity data and `main`, including 5,027 first found in the supplied DLC at index 1. Every stage compiled for Mac, with zero unresolved binding slots. The development pipeline prebuild built 4,918 bases from 4,931 pairs and left 13 for the draws, with zero failures. DLC index 2 is a license without content.

## Mac testing

On an Apple M6 running macOS 27.2.1 and Xcode 27.2 (27B52), a fresh save reached the title, loaded the single-player Classic World board, advanced through CPU turns, and committed saves. With the 4.375 GiB alias limit enforced, the host recorded 1,497 game frames over a 25-second board sample (59.9 FPS, median frame time 16.67 ms, p95 17.24 ms). The rendered run had zero red diagnostics or crashes and exercised both texture fallbacks. Stereo audio reported underruns during startup and none after the first ten seconds.

Press A (J on Mac) for **Start**, dismiss the outfit unlock if shown, and choose **Play**, **Single Player**, **Classic World**, **Play**, and **Start**.

## Open

- Full matches, DLC boards, save reload, multiplayer, the base-only package, and iOS remain untested. Final Mac and iOS packages were skipped.
