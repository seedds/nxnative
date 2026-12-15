# HITMAN World of Assassination – Signature Edition (`04006CC0223D2000`)

Switch 2 base game `v0` displays version 1.0.12. IO Interactive's Glacier engine uses Wwise, SDK 20.5.1 (Ounce) and NVN2.

## What it needs

- The [profile](game.tsv) loads `main` and `sdk`. The host supplies the imports that would otherwise need `subsdk0` and `subsdk1`.
- The NPDM declares 16 MiB of system resource and enables virtual address memory. The application pool is 9 GiB. Startup reserves 62 GiB at alias +64 MiB (`main+0x1f63d8`). Mappings reach beyond 54 GiB. Both gameplay checks used the profile's 64 GiB alias and 256 MiB stack regions on Mac.
- `depth_mode zero` matches the near = 0 mode selected during NVN device initialization.
- `Runtime/chunk0.rpkg` identifies the base RomFS. The 31 RPKG archives share one shader group. The standalone NDSR network uses the existing NDSR reader.

## Found on this game

- [Glacier material and embedded shaders](../../../docs/reference/shaders.md#glacier-material-and-embedded-shaders). The loader calls at `main+0x113ad1c` and `main+0x113ad54` pair the two vertex programs with their respective controls. The resulting keys are `ff2d912b5304e9f1` and `24005527effd01ad`.
- [Socket allocator result at startup](../../../docs/reference/services.md#socket-allocator-result-at-startup). The result check after `main+0x223e28` reached a trap at `main+0x223e44` with the allocator pointer's low word. The SDK implementation at `sdk+0x167880` returns zero on success.
- [Device debug labels](../../../docs/reference/nvn-objects.md#device-debug-labels) during NVN initialization.

## Mac validation

Press A at the title screen. Select **Go Offline** after the connection fails. On first launch, select **Confirm** at the bottom of the language menu. The prologue opens at the ICA Training Facility. The standing sample starts at the Camera Control prompt on the helipad.

The development build prepared all 5,145 shaders on chain `97f5972d0e85` (5,113 from materials, 30 from NDSR, two from `main`). The first run logged a 122 ms Metal residency commit during loading.

The first standing run produced 29.9 fps. The repeat produced **30.0 fps** on an Apple M6 at 1280×720 (macOS 27.2.1, Metal HUD enabled). Over 10 seconds the game submitted 300 frames with a median frame time of 33.33 ms. The game chose present interval 2 on a 60 Hz link. Metal supplied no positive drawable presentation timestamps during the sample, so the measurement covers game frames only. The repeat logged no red lines.

## Open

Later missions, online services and iOS are untested. The 64 GiB alias reservation needs device validation.
