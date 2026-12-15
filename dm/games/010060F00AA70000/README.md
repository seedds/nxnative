# The Walking Dead: The Final Season (`010060F00AA70000`)

Switch update 1.0.3 (`v196608` over `v0`) uses Telltale Tool, Nintendo SDK 4.5.0, NVN and FMOD. The shared host loads `main` and `sdk` without title-specific patches. The 3.14 GiB heap fits the standard 3.25 GiB heap region.

## Found on this game

- [Overlapping SDK allocator rules](../../../docs/reference/rewriter.md#overlapping-sdk-allocator-rules) stopped the SDK rewrite before boot.
- The game selects NVN depth near = 0. With the default GL depth, the host compiled 849 pipeline bases at launch. Setting `depth_mode zero` for a fresh archive reduced that count to zero and pipeline preparation from 5.15 to 1.08 seconds on the Mac below. Both runs used the original 991 prewarm entries.

## Mac validation

The [Telltale effect pack reader](../../../docs/reference/shaders.md#telltale-effect-packs-in-ttarch2-archives) found 13,568 unique shaders in the updated game and another 8,098 in the three add-ons. Chain `66275447bbe9` built all 1,227 vertex, 20,413 pixel and 26 compute shaders. The host mounted DLC indices 402, 403 and 404.

On an Apple M6 with macOS 27.2.1 (`26B131`) and Xcode 27.2 (`27B52`), the windowed development host reached the interactive recap with audio and the Metal HUD enabled. From a fresh save, press A at the title, choose **No** at **Import Save?** and confirm the brightness. At the first story choice, Right highlighted the second option and A advanced the scene.

The run logged no `[RED]` lines or crashes. The audio device reported 1.21 seconds of underruns in the first ten seconds and none in subsequent reports. The first 5.03 seconds of captured audio were silent.

## Frame rate

At 1280 × 720 with the game's original one-tick interval, the title screen averaged 60.0 fps (seconds 10–16). The recap averaged 59.3 fps over 66 seconds (54–120), including 226 and 186 ms frames with first-use pipeline work. The first choice averaged 59.8 fps over eight seconds (90–98). These are host present calls (`DM_NVN_TSV`, `@call_ms`). Metal supplied no on-screen timestamps.

The profile adds the five render pipelines recorded on this route to the existing prewarm list. A clean Metal prebuild processed all 996 entries without failures. The measurements above precede those additions.

## Open

Testing stopped after the first recap choice. The 3D scenes, later episodes, save import and reload, base-only release and iPhone remain untested. Final Mac and iOS packaging was skipped.
