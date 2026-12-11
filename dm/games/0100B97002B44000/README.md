# ACA NEOGEO THE KING OF FIGHTERS 2000 (`0100B97002B44000`)

Base game 1.0.0 (`v0`), Nintendo SDK 1.3.1. HAMSTER’s ACA NEOGEO emulator uses NVN on Switch.

The [profile](game.tsv) records the module build IDs and checks for `c1.bin.gz` in RomFS. This release also loads `subsdk1`, `subsdk2` and `subsdk3`. The packer captures one vertex shader and one pixel shader compiled through `subsdk0` and builds their Metal libraries. [Runtime shader capture](../../../docs/reference/shaders.md#built-in-shaders-compiled-with-the-games-own-glslc)

## Mac gameplay

After player and striker selection, K’ faced Chang on the shopping street. The round clock counted down from 50 to 39. Tested in the Mac host’s windowless mode with a fresh save folder and the user selector dismissed.

Use the shared instructions to start a one-player game. [Arcade controls](../0100EBE002B3E000/README.md#arcade-controls)

## SDK 1 limitations

The host outputs the dry audio signal when the game requests I3DL2 reverb. It also reports an unknown NVN entry point, `nvnDeviceWaitForError`, during startup. The game reached the scene above with both diagnostics. [SDK 1 audio renderer](../../../docs/reference/audio.md#sdk-1-the-renderer-is-the-audrenu-service)

## iOS and remaining validation

The unsigned `AcaNeogeoTheKingOfFighters2000.ipa` contains the matching game modules, RomFS and iOS Metal shader library. Later opponents, two-player play, save reload and gameplay on an iPhone remain unverified.
