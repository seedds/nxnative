# Another Code: Recollection (`0100CB9018F5A000`)

The [profile](game.tsv) registers the original Switch release, version 1.0.0 (`v0`). It uses Unity 2021.2.9f1 IL2CPP, Nintendo SDK 13.3.2 and NVN. `main` imports the NintendoSDK_movie module in `subsdk0`. The shared rewriter handles all three modules.

## Memory and shaders

The NPDM declares 16 MiB of system resources. The game requests 3.13 GiB for the SDK's StandardAllocator. The initial boot reached alias +4.27 GiB in the 4.375 GiB region and crashed. Capping that reservation at 1 GiB leaves room for Unity's own allocations. The same memory-only boot with the cap reached frame 300. Live reservations reached +2.90 GiB in the 15-second address-region check and +3.85 GiB on the first playable forest path. The game still sees the Switch application pool.

The full shader split found 16,761 stages in Unity assets and 11 in `main`. All 16,772 compiled for Mac on chain `25b5449adec0`. The game sets the NVN near plane to zero. The pipeline prebuild used that depth mode and built 8,332 of the 8,344 shader pairs ahead of time. It deferred 12 to draw time and reported zero failures.

The opening supplied 213 render pipelines for the bundled prewarm list. The next boot warmed all 213 and found every shader key. One additional tessellated draw uses a domain shader in the vertex slot. It ran during the opening and stays on demand.

## Mac testing

Run [the NSP script](../../../scripts/build_ipa_from_nsp.py) with the game folder and `--platform mac`, then use its printed launch command. From a fresh save, press **A** at the title and select **From the Beginning**. After the introductory scenes, confirm **Navigation Help** and **Puzzle Hints** to reach the forest on Blood Edward Island. The **Moving** prompt marks the point where Ashley can walk.

The windowed Mac development host ran through that route in about 4 minutes 20 seconds with the Metal HUD and audio enabled. The run used the profile's 4.375 GiB alias region and 256 MiB stack region. It logged zero red diagnostics and zero audio underruns across 50,000 reported callbacks. The test runner stopped the host six seconds into its final cache write. A 22-second boot retest allowed the full shutdown interval, loaded the bundled prewarm list, saved its pipeline cache and exited normally.

### Frame rate

Measured on an Apple M4 Pro MacBook Pro with 48 GB of memory, macOS 27.2.1 and Xcode 27.2. The game presented at its native interval of two refreshes, with a 1536×864 crop and a 2560×1440 drawable. Each sample counts displayed frames by their presentation timestamps and excludes screenshot capture.

| Scene | Sample | Displayed frames | Average FPS |
|---|---:|---:|---:|
| Title prompt | 8 s | 240 | 30.0 |
| Blood Edward Island opening cinematic | 10 s | 284 | 28.4 |
| Forest path, Ashley standing after the movement tutorial appears | 15 s | 450 | 30.0 |

Later areas, the second story and iOS gameplay are untested. Final Mac app and iOS IPA builds were skipped.
