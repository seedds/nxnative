# Xuan Yuan Sword 7 (`010029F01BA3E000`)

The [game profile](game.tsv) registers the original Switch base release 1.0.0 (`v0`). The executable identifies its engine branch as `++UE4+Release-4.25Plus`. It uses CRIWARE, Wwise, Nintendo SDK 17.5.3 and NVN 55.15. The host loads `main`, `subsdk0` (`NintendoSDK_movie`) and `sdk`.

## Shaders

The split reads the LZ4-compressed Global and SWD7 shader code archives and shaders inline in the cooked packages. It recovered 77,563 unique stages (66,558 pixel, 10,307 vertex, 635 compute and 63 geometry). The Mac development build prepared all 77,563 stages with zero failures. The game selects upper-left origin and near-zero depth, so the profile sets `depth_mode zero` for the pipeline tools.

The rewriter recognized Unreal's three-copy dynamic-buffer ring but could not locate a constructor load that satisfied the layout checks for the existing four-copy workaround. It left the stock ring in use. No corresponding rendering artifact appeared in the opening run. [Unreal dynamic-buffer race](../../../docs/reference/rendering.md#black-shapes-on-sprites-when-unreals-gpu-work-runs-late)

## Address space

The NPDM declares 80 MiB of system resources. The shared SDK rules match the 62 MiB address-region node area and 2 MiB alignment for large regions. The shared Unreal rules found the 62 GiB engine reservation (`main+0x103e088`) and replaced FMallocBinned3 with a host malloc zone. The Mac boot probe measured 0.42 GiB mapped in that reservation. The address-region check calculated a 4.0625 GiB engine reservation for the iPhone-sized layout within the profile's 4.375 GiB alias budget. [Unreal address region](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options)

## Mac verification

On 2026-12-10, a fresh save booted through the H.264 opening video, brightness setup, title menu and prologue to the first playable room. The windowed run took about four minutes with audio and the Metal HUD enabled. It recorded zero runtime `[RED]` lines, crashes or audio underruns. Process footprint fell from 3,831 MiB to about 3,600 MiB during the first minute of gameplay, with about 1,900 MiB of Metal allocations. Later gameplay and iOS remain unverified. The final Mac app and iOS IPA builds were skipped.

## Frame rate

The profile targets 60 fps with `fps_target 60`. The shared Unreal matcher finds `t.MaxFPS` and `rhi.SyncInterval` by their registered names. In the opening, the host lowered `rhi.SyncInterval` from two refreshes to one on both Unreal threads. `DM_FPS_TARGET=0` restores stock timing. [Unreal's frame limit and present interval](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name)

Measured at 1920 × 1080 game output on an Apple M6 Mac mini (16 GB, macOS 27.2.1, Xcode 27.2) with audio and the Metal HUD enabled. Displayed FPS uses actual presentation timestamps, including time lost to discarded frames. **Continue** loaded the same opening autosave at both rates. A 0.75-second forward input ended at the same spot by the doorway in both runs, within visual comparison. The runs recorded no runtime `[RED]` lines, crashes or audio underruns.

| Scene | Sample per mode | Stock FPS | 60 fps default | Display interval p95, stock / 60 fps |
|---|---:|---:|---:|---:|
| Title menu | 11 s | 29.73 | 60.00 | 33.33 / 16.67 ms |
| Unwelcome Guest, inside the house | 20 s | 29.61 | 60.02 | 41.67 / 16.67 ms |

The 60 fps samples discarded zero frames. The stock samples discarded one in the title menu and five inside the house.

## Driving it on the Mac

Run `scripts/build_ipa_from_nsp.py <game folder> --platform mac`, then use its printed `dmhost` command. On a fresh save, accept the default brightness and dismiss the Zhuolu Chess and Arena of Legacy notices with `A`, choose **New Game**, then dismiss **Basic Control** when the prologue hands over control.
