# EA SPORTS FC 26 (`01004FF021942000`)

Update 1.8b.4f9e (`v1835008`), Frostbite 2024.1.2, Nintendo SDK 19.3.3, and NVN. The host loads `main`, `sdk`, and `Engine.Render.Core2.PlatformNvn.nro`, which the NSP script collects from the RomFS. The host mounted the supplied add-on at index 2.

## Memory

The NPDM declares 6 MiB of system resource. The boot asks for a 1.24 GiB heap. The existing SDK-wide address-region rule shrinks the node area for compact layouts. The match on the Mac's full-size alias layout, with that rule enabled for measurement, reached +4.01 GiB. The profile reserves 4.5 GiB of alias space for headroom and retains the measured 1.25 GiB heap region. A headless Mac boot with that layout and pipeline archive writes disabled passed 300 frames without red lines. The 6.25 GiB guest block exceeds the ordinary iOS reservation limit. Compact-layout match play and the iOS reservation remain unverified. [The SDK's address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area)

## Graphics

The shared Frostbite reader extracts `CompiledBytecode` resources from the `Data` and `Patch` superbundles and decodes them with the game's Oodle decoder. Eight shader keys missing from a diagnostic boot matched the packaged shaders after excluding the GLSLC compile metadata at `0x7d0+0x18`. The renderer shares control sections across those metadata variants. Applying the same range when splitting and at runtime reduced the map from 11,240 to 9,710 keys. All 9,710 Mac shader libraries built, and the pipeline prebuild reported zero failures. The game sets the NVN near plane to zero, which the profile also selects for prebuild. [Frostbite superbundles](../../../docs/reference/shaders.md#compiledbytecode-resources-in-frostbite-superbundles) · [Shared control sections](../../../docs/reference/shaders.md#control-sections-shared-among-shaders-that-differ-only-in-their-compile-information)

## Frame rate

The profile preserves the game's native 30 FPS pacing. On an Apple M6 Mac mini running macOS 27.2.1, the game rendered at 1920 × 1080 into a 2560 × 1440 window drawable. First-run setup and the Atlanta United–Orlando City match each submitted 450 frames in a 15-second sample (30.0 FPS). Metal presented 400 setup frames (26.7 FPS) and 415 match frames (27.7 FPS). The display link dropped the remaining frames while merging queued frames. In the match, the submission interval was 33.27 ms at the median and 34.92 ms at the 95th percentile.

## Mac testing

On 2026-12-08, the Mac development build (Xcode 27.2) reached the title and an offline Kick Off match with the Metal HUD. Play reached 21:46 on the match clock between Atlanta United and Orlando City with zero red lines or crashes. The audio device recorded underruns, including 338 ms of padding during one 2,000-callback batch. A full match, the add-on's content, and iOS hardware remain unverified. Final Mac app and iOS IPA packaging were skipped.
