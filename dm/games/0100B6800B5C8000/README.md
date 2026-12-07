# Graveyard Keeper (`0100B6800B5C8000`)

Switch update 1.0.0.4633 (`v393216`, shown as 1.310 in the main menu). Unity 2018.3.6f1 IL2CPP, Nintendo SDK 7.3.2, NVN and FMOD. The profile loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk` through the shared rewriter and host.

## Profile

- The NPDM declares 16 MiB of system resource. The [existing SDK 7.3.2 address-region rules](../../../docs/reference/memory.md#the-sdks-address-region-node-area) match this SDK build. The startup check observed no heap request and reached 3.21 GiB into the 4.375 GiB alias region with the hardware application pool.
- The game selects near-zero NVN depth. The profile uses `depth_mode zero` for the offline pipeline bases.
- The shader split found 2,251 stages in Unity serialized assets and bundles under `Data/` and in `main`. All compiled for macOS and iOS.

## Mac playtest

Apple M4 Pro, macOS 27.2.1, Xcode 27.2 (27B52), 1920 × 1080 guest output. Build with `scripts/build_ipa_from_nsp.py --platform mac` and run the command it prints. Select a local user, press A at the title, wait for the menu, then choose **Play**. On a fresh save this starts the opening cutscene. Press A through the conversation in the fog to reach the keeper's house.

The main menu, opening conversation and first playable scene ran at about 30 fps with stock timing during the initial Mac bring-up. The host reported about 3.9 GB resident outside the house, with about 1.3 GB of Metal allocations. The run logged zero runtime errors, and the Mac audio device reported zero underruns in the sampled callbacks.

## Frame rate

The profile requests 60 fps. Stock timing asks for NVN present interval 2. At 60 fps the host sets Unity's active `vSyncCount` to 1. The shared Unity internal-call locator finds the setting in both the base `v0` and the update `v393216`, at different addresses. [Unity frame timing](../../../docs/reference/frame-rate.md#unitys-vsynccount-and-targetframerate-found-through-the-internal-call-table).

Measured on the M4 Pro in the first playable room, standing still.

| Renderer and mode | Sample | Frames per second | Median frame time | Dropped frames |
| --- | ---: | ---: | ---: | ---: |
| Previous renderer, docked 1080p, stock timing | 10 s | 30.0 | 33.34 ms | 0 |
| Previous renderer, docked 1080p, 60 fps target | 10 s | 46.4 | 21.49 ms | 131 |
| Previous renderer, handheld 720p, 60 fps target | 10 s | 60.0 | 16.66 ms | 0 |
| Shared renderer fix, docked 1080p, profile default | 20 s | 60.0 | 16.66 ms | 0 |

The display reported all 1,200 frames in the 1080p run with the fix. The median and 99th-percentile display intervals were both 16.67 ms.

## Found on this game

At 1080p, 792 of 798 buffer copies in one frame uploaded sprite vertices or indices to the same two destinations. The copies interrupted 394 render passes. Forwarding those uploads reduced the pass count from 399 to 32. The game still issued 399 draws per frame. Median GPU time fell from 21.41 ms to 9.01 ms. [Indexed geometry uploads inside a render pass](../../../docs/reference/rendering.md#indexed-geometry-uploads-inside-a-render-pass).

## Open

Later gameplay, save reload, and iPhone and iPad playtests remain open.
