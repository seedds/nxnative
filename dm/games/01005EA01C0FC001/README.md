# Sonic Generations (`01005EA01C0FC001`)

Program 1 of [SONIC X SHADOW GENERATIONS](../01005EA01C0FC000/README.md), update v131072 (display version 1.01). The Switch port of the original Hedgehog Engine uses Havok, CRIWARE, Nintendo SDK 17.5.3 and NVN. The [profile](game.tsv) loads `main`, `subsdk0` (`NintendoSDK_movie`) and `sdk`. It is packed with the first program and shares its save folder.

## Profile and shaders

- Seven uncompressed `raw/shader_nx64_release*.ar.*` parts contain 4,884 unique Needle shader stages in `.wvu` and `.wpu` entries. The shared Needle reader also found nine stages in `main`. All 4,893 Mac libraries compiled on Xcode 27.2 (27B52).
- The game chooses depth mode near = 0. Its first 15 seconds reached alias +2.33 GiB of the 4.375 GiB configured for iOS.

## Mac verification

On an Apple M6 with 16 GiB RAM and macOS 27.2.1 (26B131), the combined game's selection menu launched Sonic Generations through `oe::ExecuteProgram(1)`. Sonic used the profile's 4.375 GiB alias region. The development host rendered the title screen, the first-run brightness and hint settings, and the opening of Green Hill Act 1 with Sonic standing and the stage timer running. The log had no red lines.

At the combined title, press A and close any add-on notices with B. Select Sonic and press A to start it. At the Sonic title, press A, then confirm the first-run brightness and hint settings to start Green Hill.

Later stages, the in-game return to the selection menu, and iOS gameplay remain untested. The Mac app and iOS IPA were not built.
