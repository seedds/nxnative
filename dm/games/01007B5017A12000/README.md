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

Sifu requests two refreshes per frame. At the original 30 fps limit the development host recorded 29.8 submitted fps over 10 seconds standing still in the opening courtyard, with a median frame time of 33.51 ms. The 1920 × 1080 game output was shown in a 1280 × 720 Mac window on a 60 Hz display. The Metal presentation callbacks did not provide a usable on-screen rate.
