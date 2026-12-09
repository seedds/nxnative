# Cubic Cosmos (`01000500296CA000`)

The [profile](game.tsv) registers Switch update 1.3 (`v196608`) over the base NSP. It uses Unity 2022.3.62f3 IL2CPP, FMOD, Nintendo SDK 19.3.16 and NVN. `subsdk0` is NintendoSDK_movie. The rewriter matches the SDK's existing 62 MiB address-region node-area cut. [The SDK's address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area)

## Memory

The first 15 seconds in `nnMain` reached 4.17 GiB into the 4.375 GiB compact alias region. Starting a run could exhaust it. The Mac reproduced `AllocateAddressRegion` returning `0x1803` at `main+0x14e035c` for Unity's loading thread. The next buffer initializer passed a null pointer and a 10.05 MiB length from `main+0xd345e4` to `memset`, which crashed at `sdk+0x56e83c`. The normal Mac alias layout passed that transition.

The profile caps the SDK StandardAllocator's address reservation at 2.5 GiB instead of the game's 3.14 GiB request. The freed address space leaves room for Unity's later regions and keeps the Switch application pool intact. [Measuring address regions and commits](../../../docs/reference/memory.md#measuring-address-regions-and-commits)

## Graphics

The splitter found 2,784 stages in Unity assets and bundles under `Data/` and in GLSLC outputs in `main`. All compiled for the Mac development host with shader chain `2db0ddfb5c0c`. The game sets NVN near = 0, which the profile also uses for its offline pipeline bases. Pipeline prebuild produced 1,355 bases from 1,368 pairs with zero failures and left 13 pairs to the draws.

## Mac verification

The development host reached the Chapter 1 board and advanced its first tutorial prompt on an Apple M6 Mac mini with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52). With the compact layout and the 2.5 GiB cap, the sampled address regions reached 3.98 GiB. The opening runs ended without allocation errors, crashes, missing shaders or pipeline errors.

From a fresh save, press A to highlight **Enter the Cosmos**, then A again to enter. Select **New Run**, confirm the cycle prompt, select **Act I**, and press Y on the hero screen to start Chapter 1. On the default Mac key map, J is Switch A and I is Switch Y.

## Frame pacing

The game requests NVN present interval 2, aiming for 30 fps. Counting on-screen timestamps across discarded frames, the default Mac window averaged 27.2 displayed fps at the title (7.5 s) and 26.6 on the Chapter 1 board (8 s). The 95th-percentile display interval on the board was 53.5 ms, with a 5.4 ms median GPU time. The display-link trace shows the host frequently taking three callbacks to show the next frame at a two-tick hold and discarding older queued frames.

On the same route, direct presentation (`DM_PRESENT_LINK=0`) stopped discarding on the board and reached 27.1 fps with a 46.5 ms 95th-percentile interval. The 120 Hz link at latency 2 reached 28.8 fps at the title. `DM_PRESENT_DRAIN=0` selected the 30 Hz link and reached 30.1 fps over 7.5 s at the title with zero discards. Its 95th-percentile interval was still 44.7 ms, and the enqueue-to-target median increased by about 26 ms over the first 300 displayed frames. The 30 Hz link was checked at the title only.

## Open

- Uneven Mac presentation remains open. The profile uses the game's original 30 fps pacing.
- Later gameplay, the base package alone and iOS runtime are unverified. Final Mac app and iOS IPA packaging were skipped.
