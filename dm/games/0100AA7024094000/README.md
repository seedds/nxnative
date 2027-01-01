# MLB The Show 26 (`0100AA7024094000`)

The [profile](game.tsv) registers the Switch update **1.0.20** (`v1310720`). Keep the base (`v65536`) and update NSPs together. The base has a sparse program and cannot be extracted on its own.

## Profile

- The game imports only `sdk` (Nintendo SDK 19.3.11). The shared rewriter handles both modules, including the SDK's [address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area). There are no game-specific cuts.
- The NPDM declares no system resource. The 4 GiB reservation leaves a 3.25 GiB heap region.
- The standard GLSLC reader finds 7,720 shader records in `NSW/SHADERS/BANK_STANDARD` and `BANK_DEFERRED`. Of 456 `.FXBNVN` files, 18 have no shader payload. The other 438 account for the entire shader map after deduplication, with 1,444 vertex, 1,757 pixel and 244 compute shaders.
- The game sets near = 0, so `depth_mode zero` selects the same entry points for pipeline preparation. All 3,445 stages compiled on Mac with chain `c59c1f994e00`. The [existing prewarm list](pso_manifest.tsv.gz) supplied 494 render and 42 compute pipelines for this update, with no failures.

## Mac Exhibition

Run the [NSP script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac` and use the printed command. On a fresh save choose **Casual**, leave Arizona as the favorite team and select **Finish Setup**. Dismiss the offline network error and decline Options Explorer.

From the main menu go down twice to **Exhibition → Classic**. Move P1 right to the home team. Confirm the Blue Jays at the Diamondbacks, Chase Field and the starting pitcher. Press **+** at the lineup to advance. At pitch selection, **−** dismisses the pitching tutorials.

## Frame rate

The windowed Mac development host averaged **60.0 fps** with Zac Gallen facing George Springer in the top of the first, standing still before the first pitch. The sample covered 1,200 frames in 20 seconds with the tutorials closed, audio and Metal HUD enabled and original timing. Median frame time was 16.67 ms, p95 was 16.70 ms and the maximum was 17.56 ms. All 1,200 frames were shown, with 24 display intervals of 25 ms. Apple M6, macOS 27.3, Xcode 27.3, 1920×1080 game output and a 2560×1440 drawable.

## Found on this game

- [Multiple driver arrays in one argument buffer](../../../docs/reference/shaders.md#multiple-driver-arrays-in-one-argument-buffer) and [unused sampler combinations](../../../docs/reference/shaders.md#unused-driver-array-sampler-combinations) in the crowd shaders. The FPS sample preceded the sampler diagnostic fix, checked separately with `t_rect_tex`.
- [Packed unsigned vertex input](../../../docs/reference/rendering.md#packed-unsigned-1010102-vertex-input) during prewarm.
- [AudioOut format queries during open](../../../docs/reference/audio.md#audioout-format-queries-during-open) and [AudioOut buffer ownership](../../../docs/reference/audio.md#audioout-buffer-ownership) during headset initialization. The offline headset output ran empty. The two other outputs reported no underruns during the Exhibition run.

## Open

One diagnostic repeat paused for 11.6 seconds while loading the front end, then reached the stadium. The cause is unknown. The measured run did not reproduce it. A full game, online play, headset audio and iOS remain untested. No Mac app or IPA was packaged.
