# Little Nightmares (`01002FC00412C000`)

Switch update 1.0.4 (`v262144`) uses Unreal Engine 4 and NVN from Nintendo SDK 3.5.1. The [profile](game.tsv) loads `main`, the Nintendo movie module (`subsdk0`) and `sdk` through the standard rewriter.

## Profile

- The NPDM declares zero system resource. The game requested a 3.14 GiB heap within the 3.25 GiB region.
- The renderer selects zero-to-one depth. The profile matches that mode for pipeline prebuild.
- The two add-on indexes in the tested NSP folder are license-only DLCs.
- The existing Unreal pak reader finds 12,286 unique inline NVN stages in the version 4 `Atlas/Content/Paks/Atlas-Switch.pak`. The pak contains zlib-compressed and stored entries.

## Found on this game

- [Audio startup abort when the game reuses the renderer event's storage](../../../docs/reference/audio.md#the-renderer-event-belongs-to-the-renderer-not-the-game).
- [Lighter and lantern shadows when a clear reaches only one cube face](../../../docs/reference/rendering.md#clears-of-layered-render-targets-in-a-pass-that-is-not-layered).

## Running on the Mac

Run the [NSP build script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`, then run the command it prints. Press A through the title and first-run brightness screens, choose New Game, then start Six's story. On the Mac keyboard, press J for A and use W/A/S/D for the left stick. A toggles the lighter during play. Set `DM_METAL_HUD=1` to show the performance HUD.

## Mac verification

The development build compiled all 12,286 stages with Xcode 27.2 (27B52). On an Apple M6 Mac mini running macOS 27.2.1 (26B131), the game booted from a fresh save through the startup movie and into Six's opening room in The Prison. Six moved out of the suitcase and lit the lighter. The wall, pipes and floor picked up the light. The audio renderer produced non-silent output, and the host reported add-on indexes 1 and 2. The run showed no crashes, missing shaders or pipeline errors.

With Six standing beside the suitcase and the lighter lit, five seconds averaged **59.7 on-screen FPS** at the game's native present interval. The 1280×720 image was presented in a 2560×1440 drawable. Median and 95th-percentile display intervals were 16.67 ms and 25.00 ms, with zero discarded presents in the sample. Cold startup compiled pipelines on demand and included a 2.29 s frame. The logs, timings and screenshots are in `<NSP folder>/01002FC00412C000-work/run/boot-smoke/`.

The standalone base version, later chapters and the Kid's story remain untested. Final Mac and iOS packages were skipped.
