# Sifu (`01007B5017A12000`)

The Switch update is `v393216`. Its NACP reports display version `0.1`. It uses Unreal Engine 4.26.2, Nintendo SDK 13.3.2, NVN and Wwise. The tested extraction includes the Deluxe Cosmetic Pack (add-on index 1).

## Memory and shaders

The startup check measured 0.01 GiB of initial heap (rounded) and a 62 GiB Unreal address reservation. The existing engine-wide gate sizes that reservation for the smaller iOS address space. The Mac check saw up to 0.77 GiB mapped inside it during the first 15 seconds in `nnMain`. Sifu sets NVN near depth to zero, which the profile uses when prebuilding pipelines. [Unreal's engine address region](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options)

The two version 11 paks in `Sifu/Content/Paks/` hold the global and material shader libraries as version 2 archives with LZ4-compressed shaders. The patch pak supplies both libraries at the same paths as the base pak. The shader split found 28,368 distinct stages and covered all 461 shaders requested in the headless startup check.

The rewriter found Unreal's three-copy setting and lock rotation. Its optional fourth-copy rule requires a verified load of the count in the constructor, so it kept Sifu's original three-copy behavior. [Unreal's dynamic buffer copies](../../../docs/reference/rendering.md#black-shapes-on-sprites-when-unreals-gpu-work-runs-late)

## Mac verification

The development host booted through first-run setup into the playable courtyard in the prologue on an Apple M6 Mac mini running macOS 27.2.1 (26B131) with Xcode 27.2 (27B52). It started stereo output, reported the add-on and responded to right-stick camera input while the character stood still. Press `J` (Switch A) through the title, setup and story menu. Hold Shift and press a horizontal arrow key to turn the camera.

All 2,015 observed shader stages compiled with zero unresolved bindings. The repeat run reached the courtyard with no missing shaders or crashes.

Testing covered the opening only. The final macOS and iOS builds, combat, later levels and iOS device testing were skipped.

## Frame rate

The Switch device profile sets `rhi.SyncInterval=2`, and the engine config sets `bUseFixedFrameRate=False`. The profile now targets 60 fps. The shared Unreal limiter finds `rhi.SyncInterval` and `t.MaxFPS` by their registered names. It changes the sync interval to one refresh on both Unreal threads. Set `DM_FPS_TARGET=0` to restore the game's original rate. [Unreal's frame limit and present interval](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name)

On the M6 Mac mini, 10 seconds standing still in the opening courtyard went from 29.8 to 60.0 submitted fps. Median frame time went from 33.42 to 16.64 ms. Both runs used the same save, a 60 Hz display and 1920 × 1080 game output. The Metal presentation callbacks did not provide a usable on-screen rate.

A 0.35 s right-stick hold turned the camera farther at 60 fps. A 0.175 s hold at 60 fps gave a similar turn to 0.35 s at the stock rate. This check measured camera response. Combat timing and later levels remain unverified.
