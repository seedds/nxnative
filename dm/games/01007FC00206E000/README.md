# The LEGO NINJAGO Movie Video Game (`01007FC00206E000`)

Switch update 1.0.2 (`v131072`) uses Traveller's Tales' engine, Nintendo SDK 1.3.1 and NVN. The [profile](game.tsv) loads `main`, `sdk`, and the NVN, GLSLC, `nn::sf`, libcurl and movie modules. The 3.14 GiB boot heap fits in the 3.25 GiB region. The game selects NVN near depth zero.

## Mac verification

The Mac development build compiled all 7,716 stages with Xcode 27.2 (27B52), with zero unresolved binding slots. On an Apple M6 Mac mini running macOS 27.2.1 (26B131), the game booted, committed Slot 1, and reached the playable dojo tutorial, **The Art of the Striking Rabbit**. The run reported no missing shaders and shut down cleanly.

Press **Plus** at the title, confirm the safe zone, then choose **New Game**, an empty save slot, and **Yes**. Acknowledge the autosave notice to start the opening. On the Mac keyboard, Return is **Plus** and J is **A**.

SDK 1 asks for `nvnDeviceWaitForError` twice at boot and continues with the host's existing null response, as in [Rayman Legends](../01005FF002E2A000/README.md#rendering). Stereo audio runs with the existing service renderer, which leaves a requested voice biquad filter unapplied. See [AudioRenderer service rendering](../../../docs/reference/audio.md#sdk-1-the-renderer-is-the-audrenu-service).

## Frame rate

The game requests two display ticks per frame. In both 1.0.0 and 1.0.2, `NuFrameEnd` measures elapsed time and `GameFramework::Process` uses it to advance the simulation. The [profile](game.tsv) selects the shared [display pacing mode](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode) at 60 fps. It applies across builds and the launcher can still select 30 fps.

On the M6 Mac mini at 1920 × 1080, both 20-second samples were taken standing in the dojo in 1.0.2. Host frame rate went from **29.9 fps** with stock pacing to **61.1 fps** with the 60 fps target. Median host frame time fell from 33.33 to 16.64 ms and the 95th percentile from 33.66 to 19.39 ms. Metal reported 61.0 displayed fps and a 16.67 ms median interval at the 60 fps target. The stock sample had no usable presentation timestamps.

At the 60 fps target, the unpaused framework clock advanced 20.86 seconds in 20.82 seconds of wall time. The test reached the same tutorial with the HUD and audio running.

## Found on this game

- [TT Games CC4 layout -12 shader archives](../../../docs/reference/packing.md#tt-games-cc4-layout--12-shader-archives-are-unreadable).

## Open

- The base-only build, later gameplay, local co-op and iOS are untested. Final Mac and iOS builds were skipped.
