# ACA NEOGEO METAL SLUG 4 (`01009CE00AFAE000`)

Update 1.0.1 over the base game (`v65536`), Nintendo SDK 4.5.0. HAMSTER’s ACA NEOGEO emulator uses NVN on Switch.

The [profile](game.tsv) records the module build IDs and checks for `c1.bin.gz` in RomFS. The packer captures one vertex shader and one pixel shader compiled through `subsdk0` and builds their Metal libraries. [Runtime shader capture](../../../docs/reference/shaders.md#built-in-shaders-compiled-with-the-games-own-glslc)

## Mac gameplay

Mission 1 opened on the city street. The P1 marker appeared between the parked cars and the score reached 400. Tested in a Mac window with a local player.

Use the shared instructions to start a one-player game. [Arcade controls](../0100EBE002B3E000/README.md#arcade-controls)

## iOS and remaining validation

The unsigned `AcaNeogeoMetalSlug4.ipa` contains the matching game modules, RomFS and iOS Metal shader library. Later missions, two-player play, save reload and gameplay on an iPhone remain unverified.
