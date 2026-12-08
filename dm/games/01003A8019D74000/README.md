# R-Type Tactics I • II Cosmos (`01003A8019D74000`)

Switch update 1.0.11 (`v720896`) over the base cartridge, Unreal Engine 5.6.1 (`SDK MW+EpicGames+UnrealEngine-5_6_1` in `main`), Nintendo SDK 20.5.17 and NVN 55.15. The host loads `main`, `subsdk0` (`NintendoSDK_movie`) and `sdk`. The game mounts the five available add-on content images at startup. [Game profile](game.tsv)

## What it needs

- The NPDM declares 80 MiB of system resource. Unreal reserves a 62 GiB virtual region at `main+0x137e4` and uses FMallocBinned3. The shared Unreal rewriter gates let the host size the region to 4.06 GiB under the profile's 4.375 GiB alias layout and run the allocator on a host malloc zone. A 20-second Mac startup check under that alias layout reached the frame loop and mapped up to +1.25 GiB. [Unreal's engine region](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options) [Unreal's allocator](../../../docs/reference/memory.md#unreals-fmallocbinned3-replaced-by-the-host-allocator)
- The game sets NVN's near clip depth to zero. Pipeline prebuild uses the corresponding `main0_z` vertex entry points.
- The shared IoStore reader decoded 25 `SF_GLSL_SWITCH` shader archives using the game's Oodle decoder. The split found 18,338 unique shaders (3,369 vertex, 12,554 pixel, 2,411 compute and 4 geometry). [IoStore shader libraries](../../../docs/reference/shaders.md#unreal-engine-56-iostore-shader-libraries)

## Mac controls

Use `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and run the printed command with `DM_METAL_HUD=1`. Use the D-pad and A/B to navigate as on a Switch controller.

## Frame rate

On the Apple M6 (`Mac18,5`), with 1920 × 1080 game output and a 1280 × 720 drawable, the game requested one display tick per frame. It submitted **59.5 fps** in the main menu (8 s), **60.0 fps** in the opening of Stratospheric Exercise (10 s), and **59.6 fps** in the first unit deployment screen (2.5 s). Frame-time p95 was 17.83 ms, 17.66 ms and 17.35 ms, respectively. Metal supplied no usable drawable presentation timestamps in this session, so these are frame submission rates.

## Mac validation

December 8, 2026, macOS 27.2.1 (26B131), Xcode 27.2 (27B52), shader chain `ffed2188ff44`. The Mac development build prepared all 18,338 shaders. The game played the intro, created a new save, mounted the add-on content images, and reached unit deployment in R-Type Tactics mission 01, Stratospheric Exercise. The visible run logged zero `[RED]` lines and zero audio underruns. The test ended at deployment.

## Open

Tactics II and Cosmos were locked on a fresh save. Later missions, multiplayer, the standalone base version and iOS remain untested. Final Mac and iOS builds were skipped.
