# Little Nightmares II (`010097100EDD6000`)

Switch update 1.4 (`v262144`) uses Unreal Engine 4.24, Wwise and NVN 53.313 from Nintendo SDK 10.4.1. The [profile](game.tsv) loads `main`, the Nintendo movie module (`subsdk0`) and `sdk` through the standard rewriter.

## Profile

- The NPDM declares 80 MiB of system resource. The existing Unreal allocator and address-region rules fit the 62 GiB engine reservation into 4.06 GiB of the profile's 4.375 GiB alias region. The startup check observed 0.49 GiB mapped there.
- The renderer selects zero-to-one depth. The profile uses that mode for pipeline prebuild.
- The tested add-ons contain the `MaskMokujin` and `BonusScenario` unlock files. Each file is 322 bytes.

## Found on this game

- [Inline NVN shaders in the encrypted version 8 `Helios-Switch.pak`](../../../docs/reference/shaders.md#an-encrypted-legacy-unreal-pak-with-the-shaders-inline).

## Running on the Mac

Run the [NSP build script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`, then use the command it prints. Set `DM_METAL_HUD=1` to show the performance HUD. Press A (J on the Mac keyboard) at the title screen. A fresh save opens Bandai Namco's license agreement before the main menu. Choose New Game to reach the opening of the Wilderness after the corridor cinematic.

## Frame rate

The profile defaults to 60 fps. `Helios/Config/DefaultDeviceProfiles.ini` sets `rhi.SyncInterval=2`, and `DefaultEngine.ini` disables `bUseFixedFrameRate`. The shared Unreal timing code finds the console variable by name and changes both the game and render thread copies to one refresh per frame. Offline inspection found the variable at different addresses in the 1.0 and 1.4 executables. Set `DM_FPS_TARGET=0` in a direct host run for stock timing. [Unreal's frame limit and present interval](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name)

From copies of the same Wilderness save on an Apple M6 Mac mini (macOS 27.2.1), the game displayed **30.0 fps at stock and 60.0 fps at the new target**. Each five-second sample had zero discarded presents. The median display interval went from 33.33 ms to 16.67 ms. A 1.2-second walk to the right moved Mono nearly the same distance relative to the TV at both caps. A rebuild with the new profile also displayed 60.0 fps with `DM_FPS_TARGET` unset. The comparison logs and screenshots are in `<NSP folder>/010097100EDD6000-work/run/fps60-check/`.

## Mac verification

The development build compiled all 20,170 shader stages with Xcode 27.2 (27B52). On an Apple M6 Mac mini running macOS 27.2.1 (26B131), a fresh save reached the Wilderness through New Game. Mono responded to the left stick in the first clearing. Both add-ons mounted, stereo output fed the Mac audio device, and the route logged no crashes, missing shaders or pipeline failures.

In the initial port test, a five-second sample with Mono standing near the TV showed 150 frames (30.0 on-screen FPS) at the game's native present interval, with zero discarded presents. The 1920×1080 game image was shown in a 2560×1440 drawable. The median display interval was 33.33 ms and the 95th percentile was 41.67 ms. Cold startup included a 3.69 s frame while compiling pipelines on first use.

The translator reports an unmatched [SAM/RAM region](../../../docs/reference/shaders.md#zero-gradient-cube-comparisons-between-sam-and-ram) in global pixel shader `9317b163ba8bb276`. It compiled and did not appear in the test's pipeline log. The optional [Unreal dynamic-buffer rule](../../../docs/reference/rendering.md#black-shapes-on-sprites-when-unreals-gpu-work-runs-late) also reported no match. The opening route showed no rendering defect.

The logs, frame timings and screenshots are in `<NSP folder>/010097100EDD6000-work/run/boot-smoke/`. Later chapters, the standalone base version and add-on gameplay remain untested. Final Mac and iOS packages were skipped.
