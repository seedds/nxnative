# ACA NEOGEO THE KING OF FIGHTERS 2003 (`0100EF100AFE6000`)

Base game 1.0.0 (`v0`), Nintendo SDK 6.4.0. HAMSTER’s ACA NEOGEO emulator uses NVN on Switch.

The [profile](game.tsv) records the module build IDs and checks for `c1.bin.gz` in RomFS. The packer captures one vertex shader and one pixel shader compiled through `subsdk0` and builds their Metal libraries. [Runtime shader capture](../../../docs/reference/shaders.md#built-in-shaders-compiled-with-the-games-own-glslc)

## Mac gameplay

The opening tag-team fight took place in front of a steam locomotive. The fighters exchanged hits and the round clock counted down from 58 to 54. Tested in the Mac host’s windowless mode with a fresh save folder and the user selector dismissed.

Use the shared instructions to start a one-player game. [Arcade controls](../0100EBE002B3E000/README.md#arcade-controls)

## iOS and remaining validation

The unsigned `AcaNeogeoTheKingOfFighters2003.ipa` contains the matching game modules, RomFS and iOS Metal shader library. Later opponents, two-player play, save reload and gameplay on an iPhone remain unverified.
