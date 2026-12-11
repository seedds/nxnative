# ACA NEOGEO METAL SLUG 2 (`010086300486E000`)

Base game 1.0.0 (`v0`), Nintendo SDK 1.3.1. HAMSTER’s ACA NEOGEO emulator uses NVN on Switch.

The [profile](game.tsv) records the module build IDs and checks for `c1.bin.gz` in RomFS. This release also loads `subsdk1`, `subsdk2` and `subsdk3`. The packer captures one vertex shader and one pixel shader compiled through `subsdk0` and builds their Metal libraries. [Runtime shader capture](../../../docs/reference/shaders.md#built-in-shaders-compiled-with-the-games-own-glslc)

## Mac gameplay

Mission 1 reached the desert. Marco stood on the dunes with the ammunition display active and the mission clock counting down. Tested in a Mac window with a local player.

Across 350 consecutive Mission 1 frames on an M4 Pro with macOS 27.2.1, the median frame interval was 16.67 ms. The mean was 25.28 ms, including one 2.97 s stall. Screenshot capture and other builds were active during this sample.

Use the shared instructions to start a one-player game. [Arcade controls](../0100EBE002B3E000/README.md#arcade-controls)

## SDK 1 limitations

The host outputs the dry audio signal when the game requests I3DL2 reverb. It also reports an unknown NVN entry point, `nvnDeviceWaitForError`, during startup. The game reached the scene above with both diagnostics. [SDK 1 audio renderer](../../../docs/reference/audio.md#sdk-1-the-renderer-is-the-audrenu-service)

## iOS and remaining validation

The unsigned `AcaNeogeoMetalSlug2.ipa` contains the matching game modules, RomFS and iOS Metal shader library. Later missions, two-player play, save reload and gameplay on an iPhone remain unverified.
