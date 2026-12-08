# The LEGO NINJAGO Movie Video Game (`01007FC00206E000`)

Switch update 1.0.2 (`v131072`) uses Traveller's Tales' engine, Nintendo SDK 1.3.1 and NVN. The [profile](game.tsv) loads `main`, `sdk`, and the NVN, GLSLC, `nn::sf`, libcurl and movie modules. The 3.14 GiB boot heap fits in the 3.25 GiB region. The game selects NVN near depth zero.

## Mac verification

The Mac development build compiled all 7,716 stages with Xcode 27.2 (27B52), with zero unresolved binding slots. On an Apple M6 Mac mini running macOS 27.2.1 (26B131), the game booted, committed Slot 1, and reached the playable dojo tutorial, **The Art of the Striking Rabbit**. The run reported no missing shaders and shut down cleanly.

Press **Plus** at the title, confirm the safe zone, then choose **New Game**, an empty save slot, and **Yes**. Acknowledge the autosave notice to start the opening. On the Mac keyboard, Return is **Plus** and J is **A**.

SDK 1 asks for `nvnDeviceWaitForError` twice at boot and continues with the host's existing null response, as in [Rayman Legends](../01005FF002E2A000/README.md#rendering). Stereo audio runs with the existing service renderer, which leaves a requested voice biquad filter unapplied. See [AudioRenderer service rendering](../../../docs/reference/audio.md#sdk-1-the-renderer-is-the-audrenu-service).

## Frame rate

Standing still in the dojo at 1920 × 1080 and the game's stock two-tick pacing, the host counted 598 frames over 20 seconds (**29.9 fps**). Frame time was 33.33 ms at the median and 33.66 ms at the 95th percentile. Metal returned no usable on-screen timestamps for the sample.

## Found on this game

- [TT Games CC4 layout -12 shader archives](../../../docs/reference/packing.md#tt-games-cc4-layout--12-shader-archives-are-unreadable).

## Open

- The base-only build, later gameplay, local co-op and iOS are untested. Final Mac and iOS builds were skipped.
