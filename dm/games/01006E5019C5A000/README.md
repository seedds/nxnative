# PARANORMASIGHT: The Seven Mysteries of Honjo (`01006E5019C5A000`)

The [game profile](game.tsv) registers Switch update 1.2 (`v131072`) over the base NSP. The game uses Unity 2021.3.8f1 IL2CPP and FMOD on NVN 55.15, with Nintendo SDK 14.3.0. The shared host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## Profile and shaders

- The NPDM declares 16 MiB of system resource memory. Startup asks StandardAllocator for a 3.14 GiB virtual reservation and reaches +4.31 GiB in the 4.375 GiB alias region. The profile caps that reservation at 1 GiB through the existing SDK hook. The reported application pool stays at the Switch value. [StandardAllocator and the 1 GiB cap](../../../docs/reference/memory.md#the-heap-checks-1-gb-pool-picked-a-games-low-graphics)
- The game sets NVN near depth to zero. The profile selects the same depth mode for offline pipelines.
- All 3,604 shaders compiled for macOS on chain `cb83384d4e4b` with Metal `32023.922`. The shader tables are generated from the game files during packing.

## On the Mac

On an Apple M6 with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52), the development host rendered the title and the opening Storyteller scene in console and handheld modes. The runs used a visible Metal HUD and the profile's 4.375 GiB alias region. The console retest on chain `cb83384d4e4b` reached +2.77 GiB and its last 300-frame sample had a 33.33 ms median frame time and 33.36 ms p95. The fixed builds exited cleanly with no runtime `[RED]` messages. One earlier console run logged two early stereo audio underruns. Subsequent samples and the retest logged zero.

For a Mac development run, use `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and add `DM_METAL_HUD=1` to the printed command. Use the D-pad to select **Start Game** and A to confirm and advance the dialogue. In handheld mode (`DM_OPMODE=0`), touch also selects **Start Game**.

## Frame rate

The profile defaults to 60 fps. The launcher's **Frame rate** setting or `DM_FPS_TARGET=30` restores 30 fps. The shared matcher finds both settings through Unity's internal calls. The host changes `QualitySettings.vSyncCount` from 2 to 1 and `Application.targetFrameRate` from 30 to 60, and presents once per display tick. [Unity's frame limiter](../../../docs/reference/frame-rate.md#unitys-vsynccount-and-targetframerate-found-through-the-internal-call-table)

In the same 10-second title-screen window on the Apple M6, the stock and 60 fps runs presented 300 and 600 frames, with median frame times of 33.33 ms and 16.66 ms. In the opening Storyteller sequence from 31 to 40 seconds, the medians were 33.33 ms and 16.67 ms. The same timed inputs reached the same animation pose and dialogue line at 39 seconds, a few characters apart in the text reveal. Neither run logged a runtime `[RED]` message.

The rebuilt profile reached 60.0 fps on the title and 59.7 fps over the same Storyteller window, with zero audio underruns. The 30 fps option reached 30.0 fps on the title. Overriding only the presentation interval also reached about 60 fps, but left Unity's timing settings at their stock values and logged 153 underruns in its first 2,000 audio callbacks.

## Found on this game

- The 35 prefixed UnityFS bundles add 20 unique shaders. The opening's missing shader keys `2addcb788059941c` and `f32b45a1a5ddb02f` are both in `Data/StreamingAssets/a001` and other scene bundles. [UnityFS bundles with a short prefix](../../../docs/reference/shaders.md#unityfs-bundles-with-a-short-prefix)

## Open

- Testing stopped at the opening Storyteller scene. Later chapters, save reload and the base NSP alone remain untested. Final Mac and iOS packages were skipped, and gameplay on an iOS device remains untested.
