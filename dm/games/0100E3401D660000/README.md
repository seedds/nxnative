# ACE COMBAT 7: SKIES UNKNOWN DELUXE EDITION (`0100E3401D660000`)

Base release 1.0.0 (`v0`), Nintendo SDK 15.3.2 and NVN API 55.15. The game uses Unreal Engine 4.18.2 with trueSKY for clouds. RomFS holds `Nimbus/Content/Paks/Nimbus-Switch.pak` and 85 CRI USM movies. The pak contains Wwise audio banks. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The supplied 13 add-ons are licence-only.

## Memory and graphics

The NPDM declares 16 MiB of system resource. Startup asks for a 16 GiB engine region, with no process-heap request seen in the boot check. The shared Unreal rewriter gate gives the engine 4.0625 GiB of the profile's 4.375 GiB alias region on the iPhone layout. The Mac's default layout has room for the full reservation. [Unreal's engine address region](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options)

The game sets NVN near depth to zero during startup. The profile uses that mode to build pipeline bases. The profile selects the full on-screen controller layout for iOS.

## Shaders

The version 4 pak uses Zlib blocks and has an unencrypted index. It holds the Unreal global shader cache and material shaders inline in the cooked packages. The trueSKY plugin also stores 68 standalone GLSLC files, with 67 distinct shader keys. The split finds 19,913 unique stages. The Mac build translated all of them, with zero unresolved buffer or texture bindings. [Unreal Engine 4.18 inline shaders](../../../docs/reference/shaders.md#unreal-engine-418-shaders-inline-in-cooked-packages)

## Mac verification

An Apple M6 Mac mini on macOS 27.2.1 (26B131) with Xcode 27.2 (27B52) rendered the startup logos, title and first-run licence agreement in a window with the Metal HUD. The 1920 × 1080 title ran at 59.4 fps over 20 seconds, with 16.67 ms median frame time. The host reported roughly 2.1 GiB resident by the licence screen and no `[RED]` lines. The six-channel and stereo streams opened on a stereo CoreAudio device. There were audio underruns at startup that settled after the first callback sample.

The Mac app passed strict signature verification and opened its settings window from Finder. The rendering check used the app's game data and shader library with the development host. The app builds its pipeline bases locally on first launch.

At the title screen, use J (A) to continue. K is B and Return is +. The first-run licence agreement needs the player's decision before the campaign check can continue.

## iOS package

The unsigned IPA builds with all 19,913 shaders, the RomFS image and the 13 add-on licences. Its 71 ZIP entries passed CRC verification. The app targets the title ID `0100E3401D660000` and display version 1.0.0.

## Found on this game

- The shader split stalled on large audio entries while checking for zlib-compressed shader records. [Unreal inline shader scan stalls on large pak entries](../../../docs/reference/shaders.md#unreal-inline-shader-scan-stalls-on-large-pak-entries)
- The pak reader skipped the trueSKY plugin's GLSLC outputs. [Standalone GLSLC outputs inside Unreal paks](../../../docs/reference/shaders.md#standalone-glslc-outputs-inside-unreal-paks)

## Open

- Campaign startup, flight controls and iPhone and iPad gameplay await verification.
