# Tony Hawk's Pro Skater 3 + 4 (`01000AD01F94A000`)

The [profile](game.tsv) registers Switch update 1.07 (`v393216`) over the base game. It uses Unreal Engine 4.27.2, Nintendo SDK 18.3.2, NVN 55.15, Wwise and Bink. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. It also rewrites and loads the registered `libPlayFabMultiplayer.nro` and `Party.nro`. The three supplied DLC packages are licenses, reported by the host as indices 1–3.

## Memory and graphics

- The NPDM declares 80 MiB of system resources. On the Mac with the profile's 4.375 GiB alias region, the [shared Unreal sizing rule](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options) gives the engine 4.06 GiB of the 62 GiB it requests. [FMallocBinned3 uses host allocation](../../../docs/reference/memory.md#unreals-fmallocbinned3-replaced-by-the-host-allocator).
- NVN uses near-zero depth. The 56 version 11 paks hold the global shader cache and inline shaders in cooked exports, with the Oodle blocks decoded by the game's own code. The strict split finished with zero unreadable inputs and found 76,329 unique shaders (7,803 vertex, 67,824 pixel, 699 compute and 3 geometry).

## Mac verification

An Apple M6 Mac mini on macOS 27.2.1 and Xcode 27.2 (27B52) booted the rewritten game with the profile's alias size, real audio output and a partial Mac shader library. The opening Bink movie averaged 30.0 displayed fps in a 10-second sample at 1280×720, with a 33.34 ms median and 33.52 ms p95 frame time. The game selects a two-refresh present interval at 60 Hz. The game reached the title and the first-run Software License and Service Agreement. A 10-second sample on the agreement screen measured 29.9 displayed fps at 1920×1080.

The first test library lacked the calibration post-process shader and materials used in the tutorial and Foundry. After compiling the observed shaders into the temporary library, the calibration icon appeared, the tutorial plaza and ramps rendered with their lighting, and Foundry's floor, ramps and furnace lighting rendered. A 10-second sample of skating in Foundry at 1920×1080 game output averaged 29.7 displayed fps, with 33.32 ms median and 35.78 ms p95 frame times. The test library held 2,486 translated shaders and the sample had no shader load failures. A front-end brush shader was requested after the measured run.

On the Mac, Return (Plus) can skip the opening montage. J (A) advances from the title. Dismiss the network notice to play offline, then select Foundry.

## Frame rate

The profile targets 60 fps through the [shared Unreal frame-rate controls](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name). The rewriter finds `rhi.SyncInterval` by name, and the host changes it from two refreshes to one in both the game and render threads. The stock NVN interval mode stays in use. The launcher still offers 30 fps.

On the same M6 Mac mini, a 10-second Foundry run at 1920×1080 with the development shader library averaged 59.5 fps in the host frame trace (16.64 ms median, 19.19 ms p95). The session clock went from 1:20 to 1:10 while the skater rolled through the park. The earlier stock-rate skating sample averaged 29.7 fps. The 60 fps test covered basic movement and the timer in Foundry.

## Found on this game

- [Unreal shader scans report encrypted configuration files](../../../docs/reference/shaders.md#unreal-shader-scans-report-encrypted-configuration-files).
- [Linear virtual-pool scans and false sparse render-target splits](../../../docs/reference/frame-rate.md#linear-virtual-pool-scans-and-false-sparse-render-target-splits) ([issue #3835](https://github.com/seedds/nxnative/issues/3835)).

## Open

The opening tutorial and Foundry were checked with the partial Mac shader library. The full Mac shader build, Mac app packaging and iOS build and device validation were skipped. Online play and the base game by itself were not tested.

The tutorial's first frame took 12.1 seconds in the development run while the host created 270 pipelines and loaded 182 shader libraries. Rendering resumed and the tutorial scene was captured after the load.
