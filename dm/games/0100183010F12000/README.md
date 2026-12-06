# JUMP FORCE Deluxe Edition (`0100183010F12000`)

Switch update 1.08 (v458752), Unreal Engine 4.22.3, Nintendo SDK 9.3.1, NVN 53.313 and CRIWARE. The game loads `main`, Nintendo's movie module `subsdk0`, and `sdk`.

## Mac validation

The Mac development host ran the opening video, created a local save and reached avatar creation through the prologue with networking off. On an Apple M6 Mac mini with 16 GB, macOS 27.2.1 and Xcode 27.2, 10-second samples at 1920×1080 averaged 30.0 FPS on the title screen, 29.9 FPS in the prologue and 29.5 FPS in avatar creation, with three discarded presents in the avatar sample. All three samples had a 33.33 ms median on-screen interval and used stock frame pacing. The final Mac app and iOS IPA were skipped. Combat, iPhone, online play and DLC gameplay remain untested.

On the Mac, press **A** to clear the controller notice and **+** to skip the opening video. Press **A** at the title screen to start.

## What it needs

- The game selects near-zero NVN depth and an upper-left window origin. The profile selects the matching vertex entry point for pipeline prebuild.
- The NPDM declares 40 MiB of system resource. The shared Unreal allocator takes over at startup, and the guest does not grow its Horizon heap during the boot check.
- The two version 8 Unreal paks have unencrypted indexes and contain 221,889 entries, stored or Zlib-compressed. The shared splitter found 16,963 shaders, with material shaders inline in cooked packages. The Mac shader build reported all 16,963 ready. The seven supplied DLC packages are license-only.

## Found on this game

- The host now supports [importing TLS certificates before offline play](../../../docs/reference/services.md#importing-tls-certificates-before-offline-play). The fix applies to the shared SSL context and requires no game-specific rewriter cuts.
