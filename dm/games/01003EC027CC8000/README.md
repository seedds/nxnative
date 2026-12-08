# Deep Rock Galactic: Survivor (`01003EC027CC8000`)

Switch update 1.0.3 (`v196608`) over the base game. It uses Unity 6000.4.12f1 IL2CPP with Addressables, FMOD, Nintendo SDK 21.4.11 and NVN 55.15. [Game profile](game.tsv)

## What it needs

- The NPDM declares 16 MiB of system resource. Unity reserves its own address regions. The boot check reached +1.67 GiB in the first 15 seconds of `nnMain`, within the profile's 4.375 GiB alias region. The highest live region ended at +2.14 GiB at the end of the Mac dive check. The existing SDK matcher handles the address-region node area. The optional Unity `ALLOC_BUCKET` matcher skipped the cut because it did not find the expected direct load of the name into `x1`. The original allocator reservation fit the profile's budget over the tested route. [SDK address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area)
- The profile loads `subsdk0` (NintendoSDK_movie) and selects `depth_mode zero` for pipeline prebuild, matching the depth mode set by the game. The standard shader split and translation built all 10,155 Mac shader libraries. Pipeline prebuild completed with zero failed pairs.

## Mac validation

On December 8, 2026, the development build booted from a fresh save on an Apple M6 Mac mini (16 GB, macOS 27.2.1 build `26B131`, Xcode 27.2 build `27B52`, shader chain `d593a9e54a01`). It reached the main menu, wrote a save and entered Crystalline Caverns. The brief stationary check showed the Scout's weapon firing and enemies spawning. Stereo output ran without underruns after startup. The runtime log had no `[RED]` lines.

On the Mac keyboard, J is A. Confirm the title screen, then choose **Play**, **Main Missions**, **Elimination**, **Sector 01**, **Crystalline Caverns**, **Scout**, **Classic**, and **Hazard 1**. Press J again when the dive finishes loading.

## Frame rate

The game requests one display tick per frame. Unity timestamps the SDK vblank notification after its thread wakes. Its NVN waiter requires both a fresh timestamp and at least 90% of the nominal frame period, so an early wake relative to the previous one makes it wait an extra refresh. A trace with the host's independent 60 Hz SDK timer recorded 62 fresh timestamps that Unity rejected at 9.85–14.99 ms since the last consumed timestamp.

The rewriter now recognizes the waiter in Unity 6000.4.12f1. At the profile's 60 fps target, the existing engine rule relies on the wait for a fresh vblank alone. The 30 fps override retains the elapsed-time check for the two-vblank period. [Unity's NVN vblank wait](../../../docs/reference/frame-rate.md#unitys-nvn-device-waits-for-its-own-vblank-period)

On the M6 Mac mini with a 1920 × 1080 game image in a 1280 × 720 drawable, the original development run delivered **55.1 fps** in the menu and **53.8–54.9 fps** standing still in the first dive. With the rewriter's new output and normal display pacing, the menu and opening dive both held **60.0 fps**, with every measured display interval at 16.67 ms across samples of 5 and 15 seconds. The 30 fps override held **30.0 fps** in the menu.

In the controlled test with the independent 60 Hz timer, the fix raised the menu from **47.3 to 60.0 fps** and the opening dive from **39.9 to 58.5 fps**. The dive's 95th-percentile display interval fell from 50.00 to 16.67 ms. One isolated 283 ms display interval remained in the corrected diagnostic run.

## Open

Final Mac and iOS packages were skipped. The base-only version, save reload, later dives and iOS runtime remain unverified.
