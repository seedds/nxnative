# The Talos Principle (`010092A00D43C000`)

Update 1.0.2 (`v131072`) over the base game. Croteam's Serious Engine uses Vulkan with SDK 6.5.0. The host loads `main` and `sdk` and supplies the Vulkan imports. The game's 3.14 GiB heap fits in the profile's 3.25 GiB heap region.

## Found on this game

- Resolved. The offline Vulkan build reads the shipped SPIR-V cache. Its 3,146 records yield 2,569 unique modules, 2,555 of which match the Mac boot capture byte for byte. The remaining captured module is an empty fragment shader made at boot and is listed in `vk_capture.tsv`. Together the two sources supply 2,570 unique modules. All 14 archive modules absent from the capture passed translation and an offline Metal syntax check. [SPIR-V cache in GRO archives](../../../docs/reference/shaders.md#serious-engine-spir-v-cache-in-gro-archives).
- Resolved. The profile sets the engine's title-screen and menu limit to 60 in both Switch graphics presets through a generated GRO overlay. [Serious Engine's menu frame limit](../../../docs/reference/frame-rate.md#serious-engines-menu-frame-limit).

## Frame rate

On the Apple M6 Mac mini with macOS 27.2.1 and 1920×1080 game output, the stock title screen and main menu measured **33.0 fps**. The 60 fps preset edit raised the title screen to **60.0 fps** over 15 seconds. With the packed overlay, the main menu held **60.0 fps** over 20 seconds and the opening courtyard held **60.0 fps** over 10 seconds while standing still, matching the stock courtyard rate. The engine loaded `NX-QL2.cfg` in the playtest. Offline packing produced the same two updated presets from both 1.0.0 and 1.0.2.

## Mac check

On 2026-12-04, an Apple M6 Mac mini running macOS 27.2.1 and Xcode 27.2 booted the development build with the captured shaders, selected a local user and started the main campaign. The opening courtyard rendered with no missing shaders or skipped draws. Gameplay checks used 1.0.2 and covered the opening only. Road to Gehenna and iOS are untested.

## Running on the Mac

Use [`scripts/build_ipa_from_nsp.py`](../../../scripts/build_ipa_from_nsp.py) with the base and update NSPs and `--platform mac`. Use the printed run command with `DM_METAL_HUD=1` for the performance HUD. Press a button at the title screen, choose a local user, then select **Play**, **Talos Principle**, and **New Game**. The intro leads to the first courtyard.
