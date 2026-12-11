# ACA NEOGEO METAL SLUG 5 (`01004C000AFDC000`)

Base game 1.0.0 (`v0`), Nintendo SDK 6.4.0. HAMSTER’s ACA NEOGEO emulator uses NVN on Switch.

The [profile](game.tsv) records the module build IDs and checks for `v1.bin.gz` in RomFS. The packer captures one vertex shader and one pixel shader compiled through `subsdk0` and builds their Metal libraries. [Runtime shader capture](../../../docs/reference/shaders.md#built-in-shaders-compiled-with-the-games-own-glslc)

## Mac gameplay

Mission 1 put the player in a canoe. Enemies boarded from the jungle and the score reached 900. Tested in a Mac window with a local player.

Use the shared instructions to start a one-player game. [Arcade controls](../0100EBE002B3E000/README.md#arcade-controls)

## iOS and remaining validation

The unsigned `AcaNeogeoMetalSlug5.ipa` contains the matching game modules, RomFS and iOS Metal shader library. Later missions, two-player play, save reload and gameplay on an iPhone remain unverified.
