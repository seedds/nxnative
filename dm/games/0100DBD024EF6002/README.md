# BLUE REFLECTION Quartet, Second Light (`0100DBD024EF6002`)

Program 2 of [BLUE REFLECTION Quartet](../0100DBD024EF6000/README.md). Cartridge 1.0.0, Nintendo SDK 20.5.14, Gust's engine on NVN. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

Its 9.2 GiB RomFS is also mounted by the other rendering programs as `rom2:`. Its own split found 1,938 shaders. The game sets the window's present interval from 1 to 2 when it reaches the animated title scene.

## Open

- One direct start in the combined Mac host crashed at frame 327 during the transition to the animated title. At `main+0x3bfe2c` the guest dereferenced `x0 + 0x58` with `x0 = 0`. The preceding call to `main+0xa28dec` selected the render-target table's null slot at offset `0x30`. Two clean boot retries, a boot with probes on the slot selection and release, and a run with file tracing through the New Game opening passed. The reason the alternate slot was selected while empty remains unknown.
