# Kirby's Return to Dream Land Deluxe (`01006B601380E000`)

Base game 1.0.0 (v0), SDK 13.3.5. HAL Laboratory's engine uses Basil scripts, NintendoWare and NVN.

## What it needs

- [The profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie for the WebM movies) and `sdk`. The standard SDK patches suffice. There are no game-specific cuts.
- The NPDM requests no system resource. The game's 3.14 GB heap fits the 3.25 GB heap region in the standard 4 GB layout.
- The Mac build translated all 47,099 shaders (14,176 vertex, 32,861 pixel and 62 compute). The shader map draws from `gfx/`, `ptcl/`, `lyt/`, `shader/`, `gfxshader/` and `main`.

## On the Mac

Press A at the title and choose a new file. For offline play, select **Don't Connect** with Left and A, dismiss the notice and select **Story Mode**. After the opening movie, choose whether to enable Helper Magolor (tested with No). Enter Cookie Country with A, walk right to the Stage 1 door and press Up. Dismiss the controller tips with A.

Tested through the start of Stage 1 and back to the world map on reloading the save. On an M4 Pro running macOS 27.2.1, standing still at the start of Stage 1 averaged 59.9 fps (1,197 frames in 20 seconds, median 16.67 ms, p99 23.4 ms). The game presented at 1920×1080 with the Metal HUD on. The test used an isolated cache with pipeline prebuild and prewarming disabled while the development archive was being built. First-use pipeline compilation stalled some transitions. The opening movie decoded 30 pictures per second with an occasional slowdown. Later stages, multiplayer and iOS are untested.

## World map textures

The Popstar map logged 15 texture type mismatches (cube bound to a 3D slot). All 15 translated fragment shaders return before the volume sample when `fp_c7[6].y` is zero. In a captured map frame, 14 of them drew in the same pass. Fragment uniform slot 4 (constant bank 7) had zero at byte offset 100, so those draws skipped the sample. No visible defect or new mismatch appeared in Stage 1. The remaining shader (`47d14738ce21161f`) has the same guard but was absent from the capture. Its runtime value is unverified.
