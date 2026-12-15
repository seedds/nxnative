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

The [prewarm list](pso_manifest.tsv.gz) combines both runs in first-use order. The host validated 425 render and 25 compute entries against the shader map. A separate Mac tool run read all 450 entries and reported zero pipeline failures. The gameplay measurements predate this list. First-use pipeline work contributed to a 1.70 s frame during Continue and a 0.53 s frame entering the corridor.

## Frame rate

The profile retains the game's timing. `SwitchDeviceProfiles.ini` sets `rhi.SyncInterval=2`, and the game requested two refreshes per frame at 60 Hz. The retest used an Apple M6 with 16 GB of memory, macOS 27.2.1, a 1920 × 1080 game image and a 1280 × 720 window drawable with audio and the Metal HUD enabled. The display supplied no usable presentation timestamps. The rates below use the host's frame intervals (`@frame_ms`) and exclude loading.

| Scene | Sample | Host FPS | Frame time p95 |
|---|---:|---:|---:|
| Story menu | 15 s | 29.93 | 33.54 ms |
| XO's Rounds, conversation and choices | 215 s | 29.87 | 34.99 ms |
| Artemis corridor, standing still | 10 s | 29.90 | 34.19 ms |
