# WRC Generations - The FIA WRC Official Game (`0100041018810000`)

Update 1.2.2 (`v262144`), Nintendo SDK 13.3.0, NVN API 55.15 and FMOD audio. KT Racing's KT Engine stores assets in PPKG chunks and PWS track files. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The five supplied add-ons are licence-only. [KT Engine](https://kylotonn.com/en/)

## Memory and graphics

The NPDM declares 16 MiB of system resource. At startup the game asks for a 3.10 GiB process heap and allocates four 1 GiB virtual address regions that reach alias +4.09 GiB with the existing SDK node-area and alignment rules. The profile leaves a 3.125 GiB heap and a 4.375 GiB alias in an 8 GiB virtual reservation. The Mac development host booted with that layout forced by `DM_ALIAS_SIZE=0x118000000`. The iOS reservation is above the documented unentitled limit. [SDK address region rules](../../../docs/reference/memory.md#sizing-the-pool-and-alias-region-for-virtual-address-memory), [iOS address space](../../../docs/reference/memory.md#partitioning-the-guest-block-between-alias-region-stacks-and-heap)

The game sets the window origin to upper left and selects zero for near depth. The profile uses the zero-depth pipeline entries.

## Frame rate

The shipped `COMMON/SETTINGS/SETTINGS.CFG` sets `Engine.Device.Switch.VSyncMode` to `E_VSYNCMODE_30FPS`. The [build default](kt_defaults.tsv) selects the engine's `E_VSYNCMODE_60FPS` in the staged RomFS. NVN then sees interval 1 at window initialization, and the host follows the game's requested interval. The setting has engine binding through the named KT Engine device table and applies when an update keeps that table. The source RomFS retains its original settings.

The staged image booted to the title and reached the Rally Estonia shakedown start on the M6 Mac mini at 1920 × 1080. With the Toyota stationary, 300-frame windows at the same start measured median frame times of 33.32 ms with the stock image and 16.65 ms with the staged image. The 95th percentile went from 35.32 to 19.59 ms and measured process CPU power went from 0.81 to 1.35 W.

## Mac verification

The full development shader build produced 1,218 libraries. On an Apple M6 Mac mini with macOS 27.2.1 (26B131), Xcode 27.2 (27B52) and Metal 32023.922, the development host rendered the opening movie, title and first-run licence agreement. After first-run setup it reached Rally Estonia's Basic Controls start and the Monte Carlo shakedown. At the first-run screen, resident memory settled near 3.0 GiB and Metal allocations near 1.9 GiB. Both stereo output streams opened in CoreAudio.

After both lighting fixes, the Hyundai's paint, wheels and surrounding crowd show detail at the title screen, and the Toyota shows rear body and tire detail at the Estonia shakedown start. One instrumented boot stopped advancing during the opening movie. A clean boot played through to the title without input.

At the title screen, press J (A) or Return (+) to open first-run setup. K is B. The first-run licence agreement is displayed before the main menu.

## Found on this game

- [KT Engine PFX shaders in PPKG archives](../../../docs/reference/shaders.md#kt-engine-pfx-shaders-in-ppkg-archives)
- [Copies between 2D textures and 3D texture planes](../../../docs/reference/rendering.md#copies-between-2d-textures-and-3d-texture-planes)
- [Cubemap lighting lost through an uncompressed image alias](../../../docs/reference/rendering.md#cubemap-lighting-lost-through-an-uncompressed-image-alias)
- [Cubemap mip writes through a 2D array](../../../docs/reference/rendering.md#cubemap-mip-writes-through-a-2d-array)
- [Domain shaders without patch inputs](../../../docs/reference/shaders.md#domain-shaders-without-patch-inputs)

## Open

- Full stage completion, longer sessions and online modes await verification.
- Final Mac app and iOS packaging and device validation were skipped for this port.
