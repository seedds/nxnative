# ACE COMBAT 7: SKIES UNKNOWN DELUXE EDITION (`0100E3401D660000`)

Base release 1.0.0 (`v0`), Nintendo SDK 15.3.2 and NVN API 55.15. The game uses Unreal Engine 4.18.2 with trueSKY for clouds. RomFS holds `Nimbus/Content/Paks/Nimbus-Switch.pak` and 85 CRI USM movies. The pak contains Wwise audio banks. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The supplied 13 add-ons are licence-only.

## Memory and graphics

The NPDM declares 16 MiB of system resource. Startup asks for a 16 GiB engine region, with no process-heap request seen in the boot check. The shared Unreal rewriter gate gives the engine 4.0625 GiB of the profile's 4.375 GiB alias region on the iPhone layout. The Mac's default layout has room for the full reservation. [Unreal's engine address region](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options)

The game sets NVN near depth to zero during startup. The profile uses that mode to build pipeline bases. The profile selects the full on-screen controller layout for iOS.

## Shaders

The version 4 pak uses Zlib blocks and has an unencrypted index. It holds the Unreal global shader cache and material shaders inline in the cooked packages. The trueSKY plugin also stores 68 standalone GLSLC files, with 67 distinct shader keys. The split finds 19,913 unique stages. The Mac build translated all of them, with zero unresolved buffer or texture bindings. [Unreal Engine 4.18 inline shaders](../../../docs/reference/shaders.md#unreal-engine-418-shaders-inline-in-cooked-packages)

## Frame rate

The stock game sets `t.MaxFPS` to 90 and asks NVN to present every two display ticks in flight. The profile sets `fps_target 60`. The rewriter finds `t.MaxFPS` by its registered name so the host can set both Unreal thread copies and apply its engine-backed present cap of one tick. `r.VSync` stays at 1. This uses the shared Unreal mechanism without build-specific offsets. [Unreal's frame limit and present interval](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name)

In Mission 1 at 1920 × 1080 on the Apple M6 Mac mini described below, the stock profile submitted 29.4 fps with a median frame time of 33.34 ms over 13.6 seconds of flight. The 60 fps profile submitted 59.5 fps with a median frame time of 16.77 ms over 10.1 seconds of flight, with 60.0 fps over a separate 5.0-second sample. The mission timer counted down 12.18 seconds over 12.17 seconds of wall time in the longer flight check. An earlier clock check with long frames counted down 7.25 seconds over 8.23 seconds.

## Mac verification

An Apple M6 Mac mini on macOS 27.2.1 (26B131) with Xcode 27.2 (27B52) rendered the startup logos, title and first-run licence agreement in a window with the Metal HUD. The 1920 × 1080 title ran at 59.4 fps over 20 seconds, with 16.67 ms median frame time. The host reported roughly 2.1 GiB resident by the licence screen and no `[RED]` lines. The six-channel and stereo streams opened on a stereo CoreAudio device. There were audio underruns at startup that settled after the first callback sample.

The Mac app passed strict signature verification and opened its settings window from Finder. The rendering checks used the app's game data and shader library with the development host. The repacked app defaults to 60 fps. It builds its pipeline bases locally on first launch.

At the title screen, use J (A) to continue. K is B and Return is +. The player accepted the first-run licence and reached Mission 1 flight in both frame-rate tests.

## iOS package

The unsigned IPA builds with all 19,913 shaders, the RomFS image and the 13 add-on licences. Its 71 ZIP entries passed CRC verification. The app targets the title ID `0100E3401D660000` and display version 1.0.0, with 60 fps as the default.

## Found on this game

- The shader split stalled on large audio entries while checking for zlib-compressed shader records. [Unreal inline shader scan stalls on large pak entries](../../../docs/reference/shaders.md#unreal-inline-shader-scan-stalls-on-large-pak-entries)
- The pak reader skipped the trueSKY plugin's GLSLC outputs. [Standalone GLSLC outputs inside Unreal paks](../../../docs/reference/shaders.md#standalone-glslc-outputs-inside-unreal-paks)
- trueSKY coarse cloud raytrace shaders `1ab0afe629408955` and `47617f333997d188` queried only Z on 3D separate texture slot 131 (`256×256×32`), fell back to a 1×1 2D dummy, and clipped upper clouds into 40×23 mosaic tiles (GitHub issue #4313). [A query-only texture slot with no other instruction gets a 2D binding](../../../docs/reference/shaders.md#a-query-only-texture-slot-with-no-other-instruction-gets-a-2d-binding)

## Open

- Later missions and iPhone and iPad gameplay await verification.
