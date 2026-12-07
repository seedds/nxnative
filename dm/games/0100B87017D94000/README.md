# SUPER BOMBERMAN R 2 (`0100B87017D94000`)

Switch update 1.3.1 (`v327680`) over the base NSP. Unity 2020.3.36f1 IL2CPP uses NVN with Nintendo SDK 14.3.0 and FMOD. The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## Profile and shaders

- The NPDM declares 16 MiB of system resource memory. The game requests a 3.14 GiB StandardAllocator reservation at startup and uses virtual address regions without setting a separate heap. The profile [caps the reservation at 1 GiB](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space) for iOS's address-space limit and keeps the hardware application pool. With that cap, the first 15 seconds reached +2.13 GiB in the alias region. In Planet Fulvita, the highest live reservation ended at +4.373 GiB in the 4.375 GiB region, with a 722 MiB gap between live reservations.
- The SDK's [function-matched address-region rules](../../../docs/reference/memory.md#the-sdks-address-region-node-area) apply. The game chooses near-zero NVN depth, which the profile records for pipeline prebuild.
- The shader split reads Unity assets and bundles under `Data/` and 11 player shaders in `main`. All 18,957 shaders compiled on Mac chain `8f4a2cba9d0c` with Metal 32023.922, with zero unresolved binding slots. Pipeline prebuild made 9,407 of 9,419 bases, left 12 to the draw path and reported zero failures.
- The existing [SDK friends hooks](../../../docs/reference/services.md#sdk-14s-friends-calls-without-a-uid-blocked-user-list-availability-and-cut-object-methods) cover the missing entry points behind the 1.0.0 title-screen abort reported in [#3177](https://github.com/seedds/nxnative/issues/3177).

## On the Mac

The development host on Apple M6 with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52) ran with the Metal HUD and the profile's 4.375 GiB alias region. A fresh save passed initial setup, the title and main menu, then entered Story on Planet Fulvita (World 1). The run exited cleanly with no `[RED]` lines. The final 300 standing gameplay frames averaged 60.0 fps (16.66 ms median, 16.99 ms p95). The stereo output logged 64 underruns in the first 2,000 callbacks and zero in the following 19 samples of 2,000 callbacks each.

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and run the printed command with `DM_METAL_HUD=1`. On a fresh save, confirm language and voice settings and close the autosave prompt. Press any button at the title, choose **Story**, then **New Game** and **Planet Fulvita**. The intro movies can be paused and skipped. J confirms and the arrow keys navigate menus.

## Open

Battle mode on 1.3.1, later Story areas, save reload and iOS are untested. The final Mac app and iOS IPA builds were skipped. The 1.0.0 base build has separate Mac results from the reporter of [#3177](https://github.com/seedds/nxnative/issues/3177).
