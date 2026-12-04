# The Talos Principle (`010092A00D43C000`)

Update 1.0.2 (`v131072`) over the base game. Croteam's Serious Engine uses Vulkan with SDK 6.5.0. The host loads `main` and `sdk` and supplies the Vulkan imports. The game's 3.14 GiB heap fits in the profile's 3.25 GiB heap region.

## Found on this game

- Resolved. The offline Vulkan build reads the shipped SPIR-V cache. Its 3,146 records yield 2,569 unique modules, 2,555 of which match the Mac boot capture byte for byte. The remaining captured module is an empty fragment shader made at boot and is listed in `vk_capture.tsv`. Together the two sources supply 2,570 unique modules. All 14 archive modules absent from the capture passed translation and an offline Metal syntax check. [SPIR-V cache in GRO archives](../../../docs/reference/shaders.md#serious-engine-spir-v-cache-in-gro-archives).

## Mac check

On 2026-12-04, an Apple M6 Mac mini running macOS 27.2.1 and Xcode 27.2 booted the development build with the captured shaders, selected a local user and started the main campaign. The opening courtyard rendered at 1920×1080 with no missing shaders or skipped draws. With the player stationary and the Metal HUD enabled, the display link showed **60.0 fps** over 5.0 seconds in the courtyard and **33.0 fps** over 9.1 seconds at the main menu. The test covered the opening only. The base build alone, Road to Gehenna and iOS are untested.

## Running on the Mac

Use [`scripts/build_ipa_from_nsp.py`](../../../scripts/build_ipa_from_nsp.py) with the base and update NSPs and `--platform mac`. Use the printed run command with `DM_METAL_HUD=1` for the performance HUD. Press a button at the title screen, choose a local user, then select **Play**, **Talos Principle**, and **New Game**. The intro leads to the first courtyard.
