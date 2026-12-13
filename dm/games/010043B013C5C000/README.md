# NEO: The World Ends with You (`010043B013C5C000`)

[Profile](game.tsv) for version 1.03 (`v196608`), Unity 2019.4.16f1 IL2CPP, Nintendo SDK 10.4.1 and NVN. The host loads `main`, NintendoSDK_movie (`subsdk0`) and `sdk`. The two DLC packages supply licences. The game needs no game-code patches for startup.

## Memory and rendering

The NPDM requests 16 MiB of system resources. Unity reserved 3.14 GiB through the SDK's StandardAllocator. During the first 15 seconds of `nnMain`, reservations reached 3.37 GiB into the 4.375 GiB alias region.

The shader split found 25,532 stages in Unity's Data directory and 11 in the player executable. The game sets NVN's near depth to zero, so the profile uses `depth_mode zero` when preparing pipelines. The [prewarm list](pso_manifest.tsv.gz) was already in the repository.

## Mac verification

Build with `scripts/build_ipa_from_nsp.py` and `--platform mac`, then run the printed command with `DM_METAL_HUD=1`. Press A to acknowledge the DLC notices, start a new game and advance the opening dialogue. The opening movie played and the game reached Scramble Crossing with the objective **Meet up with Fret outside 104**.

All 25,543 Mac shader libraries compiled and the host prepared all 272 render pipelines on the prewarm list. The play log had no `[RED]` or `UNIMPL` entries and the host exited cleanly.

### Frame rate

On an Apple M4 Pro, standing still at Scramble Crossing with pedestrians moving, the game showed 900 frames in 15.07 seconds (59.7 fps from presentation timestamps, frames 17,100–18,000). The game controls its own frame rate. Combat, later areas and iOS remain untested.
