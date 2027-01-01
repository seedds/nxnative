# ACA NEOGEO THE KING OF FIGHTERS '94 (`0100EB2001DCC000`)

Update 1.0.1 over the base game (`v65536`), Nintendo SDK 6.4.0. HAMSTER’s ACA NEOGEO emulator uses NVN on Switch.

The [profile](game.tsv) records the module build IDs and checks for `c1.bin` in RomFS. The packer captures one vertex shader and one pixel shader compiled through `subsdk0` and builds their Metal libraries. [Runtime shader capture](../../../docs/reference/shaders.md#built-in-shaders-compiled-with-the-games-own-glslc)

## Mac gameplay

Terry Bogard fought Takuma in the opening bout. The round clock advanced, the health bars changed and the player scored. Tested in a Mac window with a local player.

Across 350 consecutive fight frames on an M4 Pro with macOS 27.2.1, the median frame interval was 16.66 ms. The mean was 17.73 ms, including a 385 ms frame when the host captured a screenshot. Other builds were running during this sample.

Use the shared instructions to start a one-player game. [Arcade controls](../0100EBE002B3E000/README.md#arcade-controls)

## iOS and remaining validation

The unsigned `AcaNeogeoTheKingOfFighters94.ipa` contains the matching game modules, RomFS and iOS Metal shader library. Later opponents, two-player play, save reload and gameplay on an iPhone remain unverified.
