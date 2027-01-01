# ACA NEOGEO THE KING OF FIGHTERS '98 (`0100B42001DB4000`)

Update 1.0.2 over the base game (`v131072`), Nintendo SDK 9.3.1. HAMSTER’s ACA NEOGEO emulator uses NVN on Switch.

The [profile](game.tsv) records the module build IDs and checks for `c1.bin` in RomFS. The packer captures one vertex shader and one pixel shader compiled through `subsdk0` and builds their Metal libraries. [Runtime shader capture](../../../docs/reference/shaders.md#built-in-shaders-compiled-with-the-games-own-glslc)

## Mac gameplay

Kyo faced Kensou on the forest stage. The player scored 300 and the round clock reached 37. Tested in the Mac host’s windowless mode with a fresh save folder and the user selector dismissed.

Use the shared instructions to start a one-player game. [Arcade controls](../0100EBE002B3E000/README.md#arcade-controls)

## iOS and remaining validation

The unsigned `AcaNeogeoTheKingOfFighters98.ipa` contains the matching game modules, RomFS and iOS Metal shader library. Later opponents, two-player play, save reload and gameplay on an iPhone remain unverified.
