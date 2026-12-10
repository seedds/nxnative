# Unavowed (`0100C18014DC0000`)

Switch update 1.1.0 (`v65536`), Adventure Game Studio with bgfx on Vulkan 1.0, Nintendo SDK 10.4.1. The [game profile](game.tsv) loads `main` and `sdk` and uses the shared Vulkan and audio paths. The Mac development host booted from a fresh save and opened the title screen, controls tutorial and opening rooftop scene in a 110-second run. It logged no `[RED]` lines, no skipped draws and no audio underruns in the first 20,000 callbacks.

## Frame rate

Displayed FPS on an Apple M6 Mac mini with 16 GB RAM, macOS 27.2.1 and Xcode 27.2. The game rendered at 1280×720 in a 2560×1440 drawable with audio and the Metal HUD enabled. Each sample measures 600 displayed frames with the game's default frame pacing.

| Scene | Displayed FPS |
|---|---:|
| Title menu | 60.7 |
| Controls tutorial | 47.5 |
| Opening rooftop scene | 60.9 |

## Mac controls

Move the cursor with WASD or the left stick. Use the arrow keys or D-pad to jump between buttons and hotspots. Press J (A) or K (B) to select. Choose **New Game**, then **Exit Tutorial** to enter the opening scene.

## Found on this game

- **Resolved: the packer needed a boot capture for shaders already in `main`.** The offline reader found 21 records containing 20 unique SPIR-V modules. All 20 matched the boot capture byte for byte and translated for the Mac. The capture boot took 21 seconds on the test Mac. [Vulkan shaders in bgfx v6 and v8 records](../../../docs/reference/shaders.md#vulkan-shaders-in-bgfx-v6-and-v8-records)

## Open

- Later scenes and save reload remain untested. Final Mac app and iOS IPA builds were skipped, and iOS device behavior remains unverified.
