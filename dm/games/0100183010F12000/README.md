# JUMP FORCE Deluxe Edition (`0100183010F12000`)

Switch update 1.08 (v458752), Unreal Engine 4.22.3, Nintendo SDK 9.3.1, NVN 53.313 and CRIWARE. The game loads `main`, Nintendo's movie module `subsdk0`, and `sdk`.

## Mac validation

The Mac development host ran the opening video, created a local save, completed avatar creation and reached the first battle tutorial and active offline combat. The final Mac app and iOS IPA were skipped. iPhone, online play and DLC gameplay remain untested.

On the Mac, press **A** to clear the controller notice and **+** to skip the opening video. Press **A** at the title screen to start.

## Frame rate

- The profile defaults to 60 FPS. The [shared Unreal limiter](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name) finds the registered `t.MaxFPS` by name. The rewriter found it at different addresses in the base release and update 1.08. The 1.08 runtime test raised both the game and render thread copies from 30 to 60. The game requested NVN present interval 1. The test made no writes to the engine's fixed-rate property. The launcher still offers 30 FPS.
- On an Apple M6 Mac mini with 16 GB, macOS 27.2.1 and Xcode 27.2, 10-second samples at 1920×1080 went from 30.0 to 59.9 presented FPS at the title and in the initial avatar preview. The median on-screen interval went from 33.33 to 16.67 ms. At the 60 FPS setting, standing still in the battle tutorial averaged 59.8 FPS, and a busy prologue sample averaged 53.7 FPS. The original port check measured 29.9 FPS in the prologue and 29.5 FPS in an avatar creation sample with three discarded presents.
- The sequence of draw counts over 114 seconds of the prologue aligned within 1% between stock and 60 FPS, and the avatar preview accepted the same timed rotation input at both rates. Active combat exposed a separate clock. The stock 30 FPS mode makes the J5 battle update run two 1/60-second simulation steps per rendered frame. With only `t.MaxFPS` raised, it still ran two steps and combat sped up. The profile's matched stub selects one native step when the game-thread `t.MaxFPS` reads 60, preserving the game's own count at stock 30. The frame-rate override is gated on finding both the battle selector and `t.MaxFPS`.
- In a Times Square match on the same Mac mini, probes read one step at 60 FPS and two at 30 FPS, and the player confirmed normal combat speed at 60. The first 7.5-second sample with newly built effects pipelines averaged 53.2 presented FPS. An 8.1-second sample after those pipelines were available averaged 58.0 presented FPS with a 16.67 ms median interval. The same match averaged 29.4 presented FPS at the 30 FPS cap.

## Character lighting

- **Resolved in Umbras Base.** The [host's stencil-mode texture view](../../../docs/reference/rendering.md#stencil-mode-reads-expose-stencil-on-each-channel) dropped the avatar's lighting channel. A shader-only diagnostic restored the channel on 31,553 pixels in a 1280×720 mask. Their median luminance rose by 10.7 levels out of 255, compared with 0.9 elsewhere in the frame. The shaded upper arm went from 36 to 79 out of 255. Switching between 30 and 60 FPS at the same pose changed arm luminance by at most 1.4 levels.
- The patched Mac host supplied the corrected stencil channels to the original game shader. The player confirmed the lighting looked right in that run. On the M6 Mac mini at 1920×1080, five-second lobby samples averaged 59.4 presented FPS before the fix and 60.0 after. A 5.5-second patched Times Square combat sample averaged 53.3 presented FPS while new pipelines were compiling.
- The reported Luffy and Naruto cutscene was darker on Mac than in the matching [Switch capture](https://apptrigger.com/2020/09/06/jump-force-deluxe-edition-review/). A replay of that exact shot with the fix remains open.

## What it needs

- The game selects near-zero NVN depth and an upper-left window origin. The profile selects the matching vertex entry point for pipeline prebuild.
- The NPDM declares 40 MiB of system resource. The shared Unreal allocator takes over at startup, and the guest does not grow its Horizon heap during the boot check.
- The two version 8 Unreal paks have unencrypted indexes and contain 221,889 entries, stored or Zlib-compressed. The shared splitter found 16,963 shaders, with material shaders inline in cooked packages. The Mac shader build reported all 16,963 ready. The seven supplied DLC packages are license-only.

## Found on this game

- The host now supports [importing TLS certificates before offline play](../../../docs/reference/services.md#importing-tls-certificates-before-offline-play). The fix applies to the shared SSL context and requires no game-specific rewriter cuts.
- [Stencil-mode reads expose stencil on each channel](../../../docs/reference/rendering.md#stencil-mode-reads-expose-stencil-on-each-channel).
