# Valiant Hearts: The Great War (`01006C70146A2002`)

Program 2 of the [collection](../01006C70146A2000/README.md), Switch 1.0 (`v0`), SDK 5.4.0. The game imports NintendoSDK_movie from `subsdk0` for its MP4 videos. Its Wwise packages are under `Sound/WwisePackage/NintendoSwitch/`.

The game requests a 3.14 GiB heap, which fits the same 3.25 GiB heap region as Child of Light. All 910 shaders come from loose effects in `enginedata/shaders/compiled/nx/`.

## Mac check

Select Play, press Down to highlight New Game, then press A. The [collection test](../01006C70146A2000/README.md#mac-checks) skipped the opening story with A and reached the training yard. At the first left-stick prompt the game ran at 60.0 FPS (frames 7,201–7,500, 16.77 ms p95).

Audio output 1 logged 104 underruns in the first ten seconds and none in the next 110 seconds. In a startup check with `DM_AUDIO_DUMP`, all 128 underruns on that output fell in the first ten seconds, while the first nonzero sample arrived 12.88 seconds into the stream. The logo movie played on a separate stereo output.

## Found on this game

- **Resolved.** The [extended version 7 IPK header](../../../docs/reference/shaders.md#glslc-outputs-in-ubiart-ipk-archives) caused the split to reject `bundle_nn.ipk` at entry zero. With the corrected offset, the table of 12,067 entries ends exactly at the data boundary. None are `.fxb` files, so the shader count stays the same.
- **Resolved.** The standalone release, `010099700B01A000`, has the same `main` build (`e1f89b546895f124`) and is packed from this profile. It got none of the prewarm rows its players recorded: [the build looked for a list only under this title ID](../../../docs/reference/packing.md#a-game-packed-under-another-title-id-starts-without-its-players-prewarm-list). Not run on the game.
