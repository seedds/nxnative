# The Elder Scrolls V: Skyrim (`01000A10041EA000`)

Update 1.1.404.0 (`v393216`) over the base game. Bethesda's Creation Engine uses Havok, Bink movies and NVN on SDK 14.3.0. The modules are `main` and `sdk`. The merged RomFS is 12.4 GiB and contains 89 BSA archives, game and add-on data, and the Bink startup movie.

## What it needs

| Setting | Why |
| --- | --- |
| `mem_alias 0x200000000`, `mem_reserve 0x228000000` | The boot reserves through alias +6.92 GiB and the opening carriage scene reaches +7.11 GiB. Forcing the profile's 8 GiB alias on the Mac passes both. With 5.375 GiB of alias space in a 6 GiB guest block, the game crashes on a null pointer at `main+0xc02e54` before presenting. The Mac defaults to the console's 64 GiB alias region. |
| `sys_resource 0x800000` | The NPDM declares 8 MiB of system resource and the game maps its memory itself. |
| `depth_mode zero` | The game selects near-zero depth through `nvnDeviceSetDepthMode` at boot. |

The SDK rewriter applies its existing rules to `2aef2cff…`.

## Mac validation

All 23,133 shaders compiled with Xcode 27.2 (27B52). A 60-second windowed run with the Metal HUD and the 8 GiB alias region on Apple M6, macOS 27.2.1, reached the title menu, the controller notice, and the opening carriage scene from a new save. The run logged zero missing shaders and zero crashes. In the carriage scene, frames 1201–1500 had a median frame time of 33.34 ms and a p95 of 33.61 ms at 1600×900.

In the Mac window, press J for A to open the title menu, select **New**, then acknowledge the controller notice. For the same brief smoke route from a fresh save, use `DM_KEYS=11:A,14:A,17:A`.

## Found on this game

- [Creation Engine FXP shaders in BSA archives](../../../docs/reference/shaders.md#creation-engine-fxp-shaders-in-bsa-archives). The split finds 23,080 keys in `Data/Skyrim - Shaders.bsa` and 53 in `main`. The archive supplies 24 of the 30 keys requested in the first 15 seconds of the instrumented boot. The executable supplies the other six.
- [Linear textures whose rows overlap](../../../docs/reference/nvn-objects.md#linear-textures-whose-rows-overlap).

## Open

- The unsigned iOS IPA and all 23,133 iOS shaders built with Xcode 27.2. The IPA uses `--romfs separate` and the matching `RomFS.img`. Its `DM_ENTITLEMENTS` plist requests Increased Memory Limit and [Extended Virtual Addressing](https://developer.apple.com/documentation/bundleresources/entitlements/com.apple.developer.kernel.extended-virtual-addressing). Device signing must grant extended addressing for the 8.625 GiB guest reservation. Device boot and gameplay remain untested.
- The base game alone and later gameplay remain untested.
