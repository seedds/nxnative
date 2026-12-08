# BLUE REFLECTION Quartet (`0100DBD024EF6000`)

The 1.0.0 Switch cartridge (`v0`) has six AArch64 programs on Nintendo SDK 20.5.14. Program 0 starts the collection menu. The five rendering programs use Gust's engine on Koei Tecmo's KTGL with NVN. They load `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

| Index | Program | Title ID |
|---|---|---|
| 0 | Dispatcher | `0100DBD024EF6000` |
| 1 | [Collection menu](../0100DBD024EF6001/README.md) | `0100DBD024EF6001` |
| 2 | [Second Light](../0100DBD024EF6002/README.md) | `0100DBD024EF6002` |
| 3 | [Ray](../0100DBD024EF6003/README.md) | `0100DBD024EF6003` |
| 4 | [Sun](../0100DBD024EF6004/README.md) | `0100DBD024EF6004` |
| 5 | [original Blue Reflection](../0100DBD024EF6005/README.md) | `0100DBD024EF6005` |

## What it needs

- Pack the six programs together from the cartridge. The Mac host uses the existing `oe::ExecuteProgram` support and shares one save across them.
- Program 0 uses `shaderless on`. Its 2,272 bytes of main text initialize the SDK and then hand off to program 1 without creating a renderer. [Packing a non-rendering entry program](../../../docs/reference/packing.md#a-non-rendering-entry-program-has-no-shader-library)
- The three DLC NSPs supply licences for indices 239, 901 and 902. Their contents are already in the game.

## Mac testing

The Mac development build compiled all 3,601 shader entries across the five rendering programs with Xcode 27.2 and Metal 32023.922. The dispatcher started the collection menu, and selecting the original Blue Reflection from Start Game started program 5. All four game title screens rendered. Plus skips the opening movie, then A opens the menu.

The Apple M6 test Mac ran macOS 27.2.1. These rates count actual display timestamps in short windowed samples with the Metal HUD and the game's original pacing. [Second Light now defaults to a 60 fps target](../0100DBD024EF6002/README.md#frame-rate).

| Scene | Displayed fps |
|---|---:|
| Collection menu | about 60 |
| Blue Reflection title | 59.6 |
| Ray title | 59.0 |
| Sun title | 59.0 |
| Second Light title | 29.8 |
| Second Light New Game opening | 28.7 |

## Open

- Final Mac app and iOS IPA builds were skipped. iOS and later gameplay are untested. [Second Light had one startup fault](../0100DBD024EF6002/README.md#open) that did not recur in the follow-up runs.
