# EA SPORTS FC 25 (`010054E01D878000`)

Update 1.7e.e73a (`v1703936`) uses Frostbite and Nintendo SDK 17.5.0. The game loads its NVN renderer from `Engine.Render.Core2.PlatformNvn.nro`, which the NSP script collects from the RomFS.

## Memory

The NPDM declares 6 MiB of system resource. The game asks for a 1.22 GiB heap, which fits in a 1.25 GiB heap region. The shared SDK rules shrink the address-region node area and align large regions to 2 MiB in the compact layout. The short Mac match test ran with a 4.25 GiB alias region. Near 15 minutes on the match clock, 622 live regions reached within 64 KiB of the top, with about 1.37 GiB in gaps and a largest gap of 126 MiB. Longer sessions and the compact layout on iOS remain unverified. [The SDK's address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area)

## Graphics

The shared Frostbite reader extracts `CompiledBytecode` resources from the `Data` and `Patch` superbundles with the game's Oodle decoder. Ten of 49 captured startup shaders had identical code to extracted records and differed only in control bytes `0x7d0` through `0x7e7`. The renderer shares control sections across these GLSLC compile metadata variants. The profile excludes that range from shader keys, resolving all 49 captures and reducing the map from 10,333 to 8,547 keys. All 8,547 Mac shader libraries built. The game sets the NVN near plane to zero, which the profile also selects for prebuild. [Frostbite superbundles](../../../docs/reference/shaders.md#compiledbytecode-resources-in-frostbite-superbundles) · [Shared control sections](../../../docs/reference/shaders.md#control-sections-shared-among-shaders-that-differ-only-in-their-compile-information)

## Mac testing

On 2026-12-09, the development build passed first-run setup and reached 15:04 in offline Kick Off, Atlanta United vs. Orlando City at Mercedes-Benz Stadium. Two 15-second samples on an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2, 1920 × 1080 game image, 1280 × 720 drawable) both submitted 29.9 FPS. Median frame intervals were 33.30 and 33.34 ms. Metal did not provide display timestamps for those samples.

The match used native 30 FPS pacing. The optional Frostbite frame-rate override logged that it could not locate the type information for `SimulationTimeSettings` in this build. The run had no missing shaders or crashes. Audio recorded intermittent underruns, concentrated at startup. Final Mac and iOS packages, online play, and a full match were outside this check.

A separate boot with the default Mac address layout reached 300 frames with the refreshed prewarm list. The 572 rows captured from this update prepared in 4.44 seconds with the pipeline archive off. The host skipped shader keys from the older captures that are absent from this update's map.
