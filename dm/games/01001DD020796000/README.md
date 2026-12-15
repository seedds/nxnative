# The Expanse: A Telltale Series - Deluxe Edition (`01001DD020796000`)

The [profile](game.tsv) registers the original Switch release 1.0.0 (`v0`). The game uses Unreal Engine 4.27 (project Artemis), Wwise, Nintendo SDK 17.5.8 and NVN 55.15. It loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## Memory and rendering

The NPDM specifies 80 MiB of system resources. The startup heap fits in 128 MiB. The shared Unreal rules run [FMallocBinned3 on the host](../../../docs/reference/memory.md#unreals-fmallocbinned3-replaced-by-the-host-allocator) and [size the engine reservation](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options) to fit the alias region. In the first 15 seconds of `nnMain` the game mapped 0.54 GiB of its 62 GiB Mac reservation. The probe calculated 4.06 GiB available for that reservation in the iPhone layout.

The split reads the global shader cache in `pakchunk0-Switch.pak` and material shaders inline in the IoStore packages across chunks 0 through 5. It found 9,930 unique stages (7,724 pixel, 1,276 vertex, 907 compute and 23 geometry). The game sets upper-left origin and near-zero depth. The profile sets `depth_mode zero` so prebuilt pipelines use the same depth convention. The rewriter matched Unreal's [four-copy dynamic buffer workaround](../../../docs/reference/rendering.md#black-shapes-on-sprites-when-unreals-gpu-work-runs-late).

## Running on the Mac

Run the [NSP build script](../../../scripts/build_ipa_from_nsp.py) with the game folder and `--platform mac`, then use the printed command. Add `DM_METAL_HUD=1` to show the performance HUD.

On a fresh save, press A at the title screen, B to dismiss the optional Telltale account prompt and + at the gamma screen to begin the story. After the airlock scene, **Story → Continue** loads the Episode 1 checkpoint **XO's Rounds**. The test selected X in the first conversation with Cox and A to decline the drink, then reached the third-person view in the Artemis corridor.

## Mac verification

On 2026-12-15 the development build prepared all 9,930 shader stages with Xcode 27.2. The first run overlapped other games and logged slow Metal residency commits and an audio interruption. After those runs ended, the retest loaded a copy of the opening save and reached the corridor with no runtime `[RED]` lines, crashes or reported audio underruns. Resident memory fell from 4,337 MiB early in the conversation to 3,954 MiB at the corridor. Later exploration, other episodes, Archangel and iOS remain untested.

The [prewarm list](pso_manifest.tsv.gz) combines both runs in first-use order. The host validated 425 render and 25 compute entries against the shader map. A separate Mac tool run read all 450 entries and reported zero pipeline failures. Before prewarming, first-use pipeline work contributed to a 1.70 s frame during Continue and a 0.53 s frame entering the corridor. Standing still there averaged 29.90 host FPS over 10 seconds at stock timing.

## Frame rate

The profile targets 60 fps. `SwitchDeviceProfiles.ini` sets `rhi.SyncInterval=2`, so the game normally requests two refreshes per frame at 60 Hz. The [shared Unreal limiter](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name) finds `t.MaxFPS` and `rhi.SyncInterval` by name. With `fps_target 60` the host changed the game and render threads' copies of `rhi.SyncInterval` from 2 to 1. No build-specific addresses are needed. Set `DM_FPS_TARGET=0` for stock timing.

Both runs used copies of the same XO's Rounds save and prewarmed pipelines on an Apple M6 with 16 GB of memory, macOS 27.2.1, a 1920 × 1080 game image and a 1280 × 720 window drawable with audio and the Metal HUD enabled. The display supplied no usable presentation timestamps. Measurements use host frame intervals (`@frame_ms`) and exclude loading.

| Scene | Sample per run | Stock FPS | Default FPS | Frame time p95, stock / default |
|---|---:|---:|---:|---:|
| Story menu | 10 s | 29.85 | 59.80 | 33.95 / 16.92 ms |
| XO's Rounds, conversation with Cox | 84 s | 29.92 | 59.90 | 35.22 / 17.67 ms |

With identical timed inputs, both runs reached the same dialogue choice. Two matching transitions in the draw counts (1,122 and 1,603 draws) were 71.819 s apart at stock timing and 71.834 s apart at the new default. Neither run logged runtime errors or audio underruns. The 60 fps test ended at the choice, before the corridor.
