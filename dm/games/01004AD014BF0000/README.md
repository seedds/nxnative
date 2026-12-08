# Sonic Frontiers (`01004AD014BF0000`)

Original Switch release, update 1.4.1 (`v458752`), Hedgehog Engine 2 with CRIWARE, Nintendo SDK 13.3.2 and NVN. The [profile](game.tsv) loads `main` and `sdk`. The base NSP is needed to extract the merged update. The standalone base version is untested.

## Profile and shaders

- The game requested a 3.14 GiB heap in its 3.25 GiB heap region. Its NPDM declares zero system resource.
- The game sets NVN near depth to zero at initialization. `depth_mode zero` gives future offline pipeline builds the same vertex entry point.
- The shared Needle reader found 6,587 unique shader stages, 2,314 in `main` and 4,273 in `raw/NeedleShader.pac`. The archive uses [PACx 403](../../../docs/reference/shaders.md#shaders-in-hedgehog-engine-2s-pacx-403-archives). All stages compiled with zero unresolved binding slots or kinds on Xcode 27.2 (27B52).
- The port uses the shared rewriter and SDK rules.

## Frame rate

The profile targets 60 fps through the [Hedgehog Engine 2 frame clock](../../../docs/reference/frame-rate.md#hedgehog-engine-2s-frame-clock-and-resolution-budget). The 1.4.1 executable's wait and step routine starts at `main+0x16352e4`. It reads the clock's float at `+0x14`, which the game sets to 30 fps by default. The settings reset and the resolution budget independently resolve the same clock pointer slot (`main+0x4ca3f20` on 1.4.1 and `main+0x474d4a0` on the base build). The rewriter recognizes both builds. `DM_FPS_TARGET=30` selects 30 fps and `DM_FPS_TARGET=0` leaves the game's target alone.

The public FPSLocker configuration identified the clock field and its use in the resolution budget. [FPSLocker Warehouse](https://github.com/masagrator/FPSLocker-Warehouse/blob/v4/SaltySD/plugins/FPSLocker/patches/01004AD014BF0000/D7A05D106FF46FC0.yaml)

On the Apple M6 in Cyber Space 1-1 at 1280×720, the stock-to-default comparison reduced frame time from 32.84 to 16.67 ms median and from 34.12 to 17.06 ms p95. Over seven seconds, GPU time summed across frames rose from 1.45 to 2.60 seconds and process CPU time from 2.99 to 3.63 seconds. The stage timer advanced 7.13 seconds at stock and 7.06 seconds at 60 fps. The engine's sampled update step went from 33.33 ms to 16.68–16.90 ms. Both runs exited cleanly with no `[RED]` lines.

## Mac verification

The development host booted from a fresh save on an Apple M6 with macOS 27.2.1 (26B131). It rendered the startup logos, first-run notices, title menu and opening cutscene. It mounted all five supplied add-ons (indices 1, 2, 3, 8 and 9). Audio used the Mac's output device and the callback log reported zero underruns.

From the title menu, select New Game and Action style, then hold `A` at the cutscene's Skip prompt to reach Cyber Space 1-1. The smoke test used scripted menu input and checked the first stage while standing still. Use `DM_FOCUS_KEEP=1` for unattended windowed runs because the game pauses when the window loses focus.

Later stages and add-on gameplay are untested. The final Mac app and iOS packages were skipped.
