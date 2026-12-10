# Suika Game (`0100800015926000`)

Switch update 2.4.3 (`v3080192`), Unity 2022.3.13f1 IL2CPP with FMOD, Nintendo SDK 16.2.6, and NVN 55.15. The [game profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie), and `sdk`. The packer extracted all 29 supplied license-only add-ons.

**Mac single player verified.** The development build reached the title screen, opened the first-run tutorial, and entered Single player. Fruit drops advanced the score. The run had zero `[RED]` lines and zero stereo output underruns in the first 12,000 audio callbacks. Save reload, other modes, add-on gameplay, and online features remain untested. The final Mac app and iOS IPA builds were skipped, and iOS device behavior remains unverified.

## Frame rate

Displayed FPS from the Mac development host on an Apple M6 Mac mini with 16 GB RAM, macOS 27.2.1 and Xcode 27.2. The game rendered at 1920×1080 to a 2560×1440 drawable with audio and the Metal HUD enabled. Each sample covers about 12 seconds at the game's own frame rate.

| Scene | Displayed FPS | Frame time p50 / p95 |
|---|---:|---:|
| Title screen | 59.7 | 16.66 / 19.36 ms |
| Single player after the first drops | 61.0 | 16.66 / 19.64 ms |

## Address space

The provisional 4.375 GiB alias region booted but crashed when entering Single player. In a repeat of that run on the Mac, the SDK's `AllocateAddressRegion` returned `0x1803` to the graphics worker at `main+0x19100ec`. Unity's `ALLOC_GFX_THREAD` allocator then returned a null block base and tried to initialize the header of a 16 MiB block at `main+0xa178d4`, writing to `0xffffe0`.

The same Mac host and rewritten modules reached Single player and handled fruit drops with a 5 GiB alias region and the profile's compact stack size. The game mapped up to alias +4.76 GiB. The profile reserves a 5.625 GiB guest block for that layout, preserving the original heap, stack and application pool sizes. It uses the existing SDK-wide address-region node and alignment rules. The Mac normally supplies the [Switch-sized alias region](../../../docs/reference/memory.md#the-macs-alias-region-is-the-switchs-64-gb).

## Shaders and Mac controls

The existing UnityFS reader and the GLSLC scan of `main` found 664 shaders, all built for Mac. The game selects near-zero depth at boot, which the profile supplies to the pipeline prebuild.

Build the development host with `scripts/build_ipa_from_nsp.py <game folder> --platform mac` and run the printed command. Select **Single player play**, then **Game Start** on the tutorial with `A` (`J` on the Mac keyboard). Use the arrow keys or left stick to aim and `A` to drop.
