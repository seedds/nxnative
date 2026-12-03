# The Sokoban (`01003B4015BE4000`)

Switch base game 1.0.0 (`v0`), Unity 2019.4.28f1 IL2CPP with FMOD, Nintendo SDK 11.4.3, NVN 55.15. The [game profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie), and `sdk`.

## What it needs

- The NPDM declares 16 MiB of system resource. Unity uses address regions and made no heap request during the startup check. The existing [SDK node-area and alignment rules](../../../docs/reference/memory.md#the-sdks-address-region-node-area) matched the SDK by function fingerprint. With the profile's 4.375 GiB alias region enforced on the Mac, the reservations reached +3.27 GiB by the results screen. The port uses the shared host and rewriter without adding a game-specific patch.
- The game sets NVN depth to near = 0. The profile uses that mode for offline pipelines. The standard shader split found 509 stages in Unity's `Data/` files and in `main`. All 509 compiled for Mac with zero unresolved binding slots. The host built the render pipelines on first use.

## Mac testing

On Apple M6 with macOS 27.2.1 and Xcode 27.2 (27B52), a fresh save reached the title, opened Set 1, and cleared stage 1-1 in six moves. The host committed the result and exited cleanly. The rendered run had no red diagnostics or missing shaders. Across 700 frames on the puzzle board, median frame time was 16.67 ms and p95 was 16.69 ms.

The first run captured non-silent stereo PCM. One title-to-menu transition coincided with long frames and 249 audio underruns, totaling 1.24 s of zero padding. A fresh repeat without the HUD, screenshots, or PCM dumping reported zero underruns across 6,000 device callbacks. The cause of the first dropout is unknown.

From a fresh save, press A (J on the Mac) to enter the menu, dismiss the welcome screen, and confirm Set 1 and stage 1-1. Press A through the tutorial and use the D-pad or Mac arrow keys to move.

## Open

- Later stages, save reload, and iOS remain untested. Final Mac and iOS packages were skipped.
