# Tony Hawk's Pro Skater 1 + 2 (`0100CC00102B4000`)

The [profile](game.tsv) registers Switch update 1.0.3 (`v196608`) over the base game. It uses Unreal Engine 4.24, Nintendo SDK 11.4.0, NVN 55.15, Wwise and Bink. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The supplied DLC packages are licenses for indices 1, 3 and 4.

## Memory and graphics

- The NPDM declares 80 MiB of system resources. In the development boot the [shared Unreal sizing rule](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options) gave the engine 4.06 GiB of address space in the profile's 4.375 GiB alias region. The game requested 62 GiB. [FMallocBinned3 uses host allocation](../../../docs/reference/memory.md#unreals-fmallocbinned3-replaced-by-the-host-allocator).
- The game selects near-zero depth and a two-refresh present interval at 60 Hz. The 45 version 8 paks hold the global shader cache and shaders inline in cooked exports, with Oodle blocks decoded by the game's own code. The split finished with zero unreadable inputs and found 28,097 unique shaders (3,802 vertex, 23,719 pixel, 530 compute and 46 geometry).

## Mac verification

An Apple M6 Mac mini with 16 GB RAM, macOS 27.2.1 and Xcode 27.2 (27B52) ran the opening, showed the three DLC grants and entered the tutorial.

The menu-only development library left the tutorial park black behind the skater and its video overlay. Compiling the shader keys requested by the tutorial restored the floor, ramps, lighting and markers on the same stopping-lesson screen. The movement exercise advanced its marker count from 0/3 to 1/3 as the skater rolled through the park.

The movement exercise averaged 29.2 fps over 10 seconds at 1920×1080 game output, from 292 frames in the NVN trace. Median frame time was 33.33 ms and p95 was 33.56 ms. First-use pipeline compilation caused a few hitches, with a longest frame of 132.94 ms. The development library covered 1,622 shaders and the measured run had no shader load failures or crash.

Return (Plus) skips the opening montage. J (A) confirms the game's prompts. After first-run setup, reopen the tutorial from **Hub → Extras → Tutorials**.

## Found on this game

- [A sparse mapping scan reads a finalized pool object](../../../docs/reference/nvn-objects.md#a-sparse-mapping-scan-reads-a-finalized-pool-object).

## Open

The local check covered the first tutorial lesson with a partial development shader library. Other parks, online play and the base game by itself were outside this check. The final Mac and iOS builds and iOS device testing were skipped.
