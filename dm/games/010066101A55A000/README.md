# Little Nightmares III (`010066101A55A000`)

Switch update 1.2.2 (`v589824`) uses Unreal Engine 4.27.2, Wwise and NVN from Nintendo SDK 20.5.27. The [profile](game.tsv) loads `main`, `subsdk0` (Nintendo's movie module) and `sdk`.

## Profile

- The NPDM declares 80 MiB of system resource. The startup heap was about 0.01 GiB within a 128 MiB heap region. The boot probe confirmed that the [shared Unreal address-region rule](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options) can fit its 62 GiB reservation into 4.06 GiB in the profile's iPhone layout.
- The game selects zero-to-one depth. The profile uses the same mode for pipeline prebuild.
- `SMG031MP-Switch.pak` contains the global and game shader archives, with 1,770 and 40,027 LZ4-compressed entries. The existing Unreal reader decodes both archives.
- The seven supplied add-ons are license-only packages.

## Running on the Mac

Run the [NSP build script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`, then use the command it prints. Set `DM_METAL_HUD=1` to show the performance HUD. On the Mac keyboard, J selects (A) and Return pauses (+). From a fresh save, apply the brightness setting and review the first-launch license agreement. Choose Single Player, New Game, an empty slot, Main Story, and Alone to reach the tested opening.

## Frame rate

The profile defaults to 60 fps. The Switch device profile sets `rhi.SyncInterval=2`, and `DefaultEngine.ini` disables `bUseFixedFrameRate`. The shared Unreal frame-rate control finds `t.MaxFPS` and `rhi.SyncInterval` by name. The Mac run changed both thread copies of `rhi.SyncInterval` from two refreshes per frame to one. Both names resolved at different addresses in the 1.0.0 base and 1.2.2 update. Set `DM_FPS_TARGET=0` in a direct host run for stock timing. [Unreal's frame limit and present interval](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name)

In the opening room on the M6 Mac mini, the stock run averaged **30.0 on-screen FPS** over 10 seconds and the rebuilt host averaged **60.0 FPS** over 20 seconds with `DM_FPS_TARGET` unset. Both samples used a 1920×1080 game image and a 2560×1440 drawable, with zero discarded presents. The median display interval fell from 33.33 to 16.67 ms. An earlier 10-second sample at the new default averaged 58.65 FPS with eight discarded presents. The first checkpoint recorded 71.44 seconds of play time at stock and 70.58 seconds at 60 fps. Timing and screenshots for the new default are under `run/boot-smoke/fps-default/` in the build folder.

## Mac verification

The development build translated all 40,667 unique shaders with Xcode 27.2 (27B52). An Apple M6 Mac mini running macOS 27.2.1 (26B131) booted through first-launch setup and into the main story. Alone and Low stood by the broken mirror in the opening room, and the pause menu responded. The game mounted all seven add-ons, committed the opening save, and reported zero steady-state audio underruns.

The original port run used the stock frame interval. The first load into the opening sequence had a 2.05 s frame, including 0.50 s of pipeline and shader-library work. The title screen submitted 29.8 FPS over five seconds. The build logs are in `<NSP folder>/010066101A55A000_build/logs/` and the original gameplay log, timings and screenshots are under `run/boot-smoke/handoff/` in the build folder.

The development host compiled four of its internal shaders from source on first use after `xcrun` failed to locate its Metal toolchain for host compilation. All four compiled successfully. The four-slot dynamic-buffer workaround's recognizer found no matching lock in this build, so the game used its original three slots. The tested opening showed no missing game shaders or graphics pipeline failures.

Later single-player areas, co-op, add-on gameplay and the standalone base version remain untested. Final Mac and iOS builds and iPhone testing were skipped.
