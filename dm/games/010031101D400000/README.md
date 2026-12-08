# Shantae Advance: Risky Revolution (`010031101D400000`)

Switch update 1.0.925387 (`v131072`) uses Unity 2022.3.61f1 IL2CPP, FMOD, Nintendo SDK 19.3.13 and NVN. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

| Setting | Why |
|---|---|
| 5 GiB guest reservation, 4.375 GiB alias region, 16 MiB system resource | The NPDM declares the system resource. The boot requested no SVC heap. StandardAllocator reserved 3.14 GiB and the address regions reached alias +3.86 GiB in the first 15 seconds of `nnMain`. |
| `depth_mode zero` | The game calls `nvnDeviceSetDepthMode` with near depth zero. The offline pipeline archive uses the matching vertex entry point. |
| `romfs_marker Data/resources.assets.resS` | This Unity asset stream identifies the bundled RomFS. |

The shared rewriter matches the address-region node area rule on this SDK build. No title-specific patches are required. [The SDK's address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area)

The splitter found 818 shaders across Unity's `Data` assets and `main` (388 vertex, 392 pixel, 37 compute and one geometry). All 818 compiled for Mac and iOS. The Mac build reported zero unresolved bindings.

## Mac playtest

On an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2), the host rendered the publisher intro, title, file selection and Story Mode through standing gameplay outside the lighthouse. The game used stereo AudioOut and requested one refresh per frame at 60 Hz. At the lighthouse the final 300-frame sample had a median frame time of 16.67 ms and p95 of 16.71 ms. The runtime log had no `[RED]` lines. The run recovered from one 4.67-second frame interval while the iOS build was running. Its GPU time was 3.78 ms and the cause of the gap is unknown.

Select **Story Mode**, then **New Game**. Let the opening narration finish and press J (A) to advance the lighthouse dialogue. Press K (B) to go back in the menu. `DM_METAL_HUD=1` enables the performance overlay for a Mac host run.

The Mac app passed signature and resource checks. The unsigned iOS IPA passed archive and resource checks.

## Open

- Later areas, save reload, Classic Mode, Battle Mode and gameplay on iPhone and iPad still need validation. The base Switch build was not tested.
- The rewriter reports that it did not decode Unity's `vSyncCount` getter. The profile uses the game's frame pacing and sets no frame rate override.
