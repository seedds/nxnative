# BLUE REFLECTION Quartet, Second Light (`0100DBD024EF6002`)

Program 2 of [BLUE REFLECTION Quartet](../0100DBD024EF6000/README.md). Cartridge 1.0.0, Nintendo SDK 20.5.14, Gust's engine on NVN. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

Its 9.2 GiB RomFS is also mounted by the other rendering programs as `rom2:`. Its own split found 1,938 shaders.

## Frame rate

The Switch executable changes the NVN window's present interval from one refresh to two at the animated title screen and keeps it at two in the first in-engine New Game scene. At `main+0xa40b98` in cartridge 1.0.0, that branch uses a built-in interval of two when the scene's override is unset (`-1` in the title and opening probes). The same update loop converts elapsed system ticks to seconds at `main+0xa40a0c` and passes the resulting step to the scene updates at `main+0xa40acc` and `main+0xa40ae8`.

The Second Light profile uses [the host's display pacing](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode) with a 60 fps target. It applies to this program across builds. Use `DM_FPS_TARGET=30` for a 30 fps cap or `DM_PRESENT_INTERVAL=game` for the original scene intervals.

On Apple M6 with macOS 27.2.1, short windowed samples counted 29.4 → 60.0 displayed fps on the animated title and 29.8 → 59.8 fps in the first in-engine New Game scene. The median sampled update step in that scene went from 33.33 to 16.67 ms. The rebuilt Mac development host applied the profile without environment overrides and reached the first classroom at 59.5 fps while standing still.

## Open

- An intermittent crash during the transition to the animated title has occurred with both original and 60 fps pacing, before the first request for present interval two. At `main+0x3bfe2c` the guest dereferences `x0 + 0x58` with `x0 = 0`. In the original-pacing failure, the preceding call to `main+0xa28dec` selected the render-target table's null slot at offset `0x30`. Retried boots have reached the title and New Game opening in both modes. The reason the alternate slot was selected while empty remains unknown.
