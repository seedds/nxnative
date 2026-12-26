# Hogwarts Legacy (`0100F7E00C70E000`)

Bring-up of the original Switch release with update 1.0.5 (`v327680`, in-game build 1396612). Update 1.0.4 (`v262144`) runs from the same profile (see Mac verification). It uses Unreal Engine 4.27, Nintendo SDK 17.5.4, NVN API 55.15, Wwise audio and Bink movies. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk` and reports all five accompanying add-on packages.

## Memory and graphics

- The NPDM declares 16 MiB of system resource. The game requests a 62 GiB engine region and uses an allocator that reserves a 37 GiB span within it. The shared allocator replacement lets the game boot with the 5 GiB guest reservation and 4.375 GiB alias region used for iOS. In that layout the host gives the engine a 4.06 GiB region. The same Mac boot without the allocator replacement crashed before `nnMain`. [Unreal's FMallocBinned3 replaced by the host allocator](../../../docs/reference/memory.md#unreals-fmallocbinned3-replaced-by-the-host-allocator).
- The game selects near-zero depth and an upper-left origin. Its original present interval is two refreshes on a 60 Hz display.
- The profile selects the full iOS touchscreen controller so that movement and the camera each have a stick.
- The global shader archive and three Phoenix material archives decode through the game's Oodle. The split deduplicates 81,072 records to 65,047 shaders. The translator restores 55 buffer-texture fetches from spilled handles across seven compute shaders. None of these seven keys appeared in the pipeline record from setup through the first gameplay check. [Buffer-texture handles spilled to thread-local memory](../../../docs/reference/shaders.md#buffer-texture-handles-spilled-to-thread-local-memory).
- The affected shader keys are `36d87a5a42ce2919`, `3db1a2ead62c880c`, `4ee4eac24c282bfc`, `68a7fd62118b23dd`, `76df6b03f49b4a63`, `993402ed7006564c` and `e23438faa27dc186`.
- Compute shader `329b62f64273d64b` previously had an unresolved storage binding, `cp_s4`, from literals at `c[1]+0x48`. The corrected translation keeps its driver storage bindings and looks up the remaining addresses in the GPU memory pool table. The host's reflection decoder accepted the rebuilt shader and Metal created its compute pipeline on the M4 Pro. [Embedded shader constants treated as storage-buffer addresses](../../../docs/reference/shaders.md#embedded-shader-constants-treated-as-storage-buffer-addresses).
- All 2,440 `SAM`/`RAM` regions in the shader archives are zero-gradient cube shadow comparisons, in 97 pixel shaders and 77 compute shaders. A translated Maxwell test used a depth cubemap and disabled lane zero in each quad. On the M4 Pro the original translation returned zero for all 24 participating lanes that should pass the depth test. The corrected translation returned the expected result for all 32 lanes. [Zero-gradient cube comparisons between SAM and RAM](../../../docs/reference/shaders.md#zero-gradient-cube-comparisons-between-sam-and-ram).

## Frame rate

The profile defaults to 60 fps. The launcher offers 30 fps as well, and 120 fps (`fps_max 120`) for a 120 Hz screen. At 120 on an M1 Pro's 120 Hz screen, an older host reached about 82 fps at 1080p, and the game's speed looked unchanged. Whether the speed matches at 120 and 60 over the same inputs, which `fps_max 120` asks for, is still to be measured (open). The shared Unreal frame-rate controls use `t.MaxFPS` and `rhi.SyncInterval`, found by name in the game's variable registrations. At 60 fps the host changed both copies of `rhi.SyncInterval` from two refreshes to one. [Unreal's frame limit and present interval, found by name](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name).

On the M4 Pro, the opening sequence from the same copied save held 30 fps at the original interval and 59.8–60.0 fps in settled samples with the 60 fps target. The 99th-percentile display interval went from 33.34 ms to 16.67 ms in those samples. At the first playable scene, the healing action worked and the camera tutorial held 60.0 fps for two consecutive 300-frame samples, with a 16.67 ms display interval at p99 and no dropped frames. The game saved its next checkpoint. Later areas and iOS gameplay at 60 fps remain unverified.

## Render resolution

Docked, the game renders its 3D scene at 1280x720 (or less) and enlarges it to 1920x1080: its scene textures come from a fixed extent, the constant `(1280, 720)` in main's data, and the Switch device profile sets `r.DynamicRes.MaxScreenPercentage` to 66.66. The profile's `render_res 100` makes the host write the extent and both screen percentages for the output's own size on update 1.0.4, so the scene renders at 1920x1080 on the Mac. [A fixed scene size under a screen percentage](../../../docs/reference/rendering.md#a-fixed-scene-size-under-a-screen-percentage).

- On an M1 Pro at 100 %, GPU time was 10.7 ms a frame at 60 fps (8 ms at the game's own size).
- At 200 % (`DM_RENDER_RES=200`, 3840x2160) the game ran out of memory in the 3285 MB pool; with a 6 GB pool it ran at about 40 fps. The Mac launcher offers it as **4K (200%)**, and a render resolution above 150 % raises the pool to 6 GB by itself (`hle_svc.c`; `DM_APP_POOL_MB` overrides). The game resets the percentages when it applies its settings after load; the host writes them back on the next present.
- Both sizes were played on the current host (2026-12-25): 1080p looked sharp and smooth, and at 200 % several outfits, long robes included, showed no cloth jitter. An older host had shown robe vertices jumping at 200 % only.
- Update 1.0.5's extent addresses are not known, so its scene keeps the game's own size.

## Mac verification

On an Apple M4 Pro with macOS 27.2.1 and Xcode 27.2 (27B52), the visible test with the full shader library reached the WB Games license screen through display language, audio language and accessibility options. Input uses the left stick to move the on-screen cursor, A to select, and Y to continue from accessibility options. The setup screens held 30 fps with 33.34 ms p99 on-screen intervals in settled samples, about 2.5 GiB process footprint and zero audio underruns.

The locally signed Mac bundle also booted with its standard save location, loaded the packaged shader library and mounted all five add-ons. It presented over 2,000 setup frames without a red line.

The player completed setup and reached the first controllable gameplay in the same Mac bundle with the Metal HUD enabled. The host logged successive gameplay frames and completed save commits without a red line. Steady samples from this playtest were about 24 fps with a 3.2–3.6 GiB process footprint.

The reported language-screen stall coincided with the window losing focus. Presents resumed when focus returned, including after gaps of 14.5 and 8.9 seconds. On a fresh save, a scripted seven-second loss of guest focus on the display-language menu stopped presents for 7.09 seconds. The game resumed rendering and advanced to the audio-language menu on input. This is the game's focus pause.

The host rebuilt with the buffer-texture fixes loaded the signed Mac bundle's resources and advanced from display language to audio language on a separate test save. After the storage and cube comparison fixes, the final Mac host loaded the signed bundle's resources and produced 882 frames without a red line on another test save.

On an Apple M1 Pro, update 1.0.4 (`v262144`, `main` build `2980e59c32a0e147`) built from this profile with the NSP script (`--platform mac`) and its own decoded shaders: 81,153 shaders split to 65,128, all translated. The profile has no fixed-address fixes, so nothing a 1.0.5 build gates is missing on 1.0.4. A late-game save loaded and played for about six minutes with the host's cheat loader on, with no red line and no missing shader; GPU time was about 8–9 ms per frame.

## iOS build

Xcode 27.2 built an arm64 IPA for iOS 26.0 or later. The archive contains the game image, all five add-ons, the iOS shader library and the three guest modules embedded in the executable. The bundle is unsigned for sideloading, with the increased memory limit entitlement in the executable's ad-hoc signature.

## Found on this game

- [Buffer-texture handles spilled to thread-local memory](../../../docs/reference/shaders.md#buffer-texture-handles-spilled-to-thread-local-memory).
- [Embedded shader constants treated as storage-buffer addresses](../../../docs/reference/shaders.md#embedded-shader-constants-treated-as-storage-buffer-addresses).
- [Zero-gradient cube comparisons between SAM and RAM](../../../docs/reference/shaders.md#zero-gradient-cube-comparisons-between-sam-and-ram).
- [Server environment queries without nsd](../../../docs/reference/services.md#server-environment-queries-without-nsd).
- [Unreal's frame limit and present interval, found by name](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name).
- [Hardware Opus isolated on host libopus (guest libopus symbol collision)](../../../docs/reference/audio.md#hardware-opus-isolated-on-host-libopus-guest-libopus-symbol-collision).
- [A fixed scene size under a screen percentage](../../../docs/reference/rendering.md#a-fixed-scene-size-under-a-screen-percentage).

## Open

- iOS device gameplay, later areas and standalone base-game startup remain unverified. The first Mac gameplay check did not reach the storage-binding shader or the cube shadow comparisons.
- Seen on 1.0.4 with an older host (an independent port of November 2026, before this profile) and not yet checked on the current one:
  - White flashes near goblins, sometimes the whole screen: one or two pixels at 65504 (the half-float maximum) in the RGBA16F translucency target, written by indirect GPU-particle draws of pixel shader `61c8c4c8ccb08c30` (vertex `09ed0b0a21f9db7d`) and probably `a047bc1753f1ff8d` (vertex `e90afd1da7ba14b4`). The pixel shader only scales the particle's vertex colour, so the value likely comes from the particle simulation's buffers or their ordering, not the shader. Open.
  - An Unreal fatal error (`main+0x577cb14`) twice after long sessions with the game's time dilation at 2 (a speed cheat), and when teleporting into Hogwarts' sub-levels. The message text was not logged. Open; unknown whether it happens at normal speed.
  - Destruction smoke very opaque and bright white in dark rooms. Open.
  - Faces blurry for a moment after cutscene cuts while texture streaming catches up (`r.Streaming.FramesForFullUpdate`). Open.
