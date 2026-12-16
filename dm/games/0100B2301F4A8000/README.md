# Life is Strange: Double Exposure

## Build

Version 1.0.3 (v196608) needs the base package and the update. It uses Unreal Engine 5 with NVN, Wwise and SDK 18.3.2. The profile loads main, subsdk0 (NintendoSDK_movie) and sdk. Splitting the global and game shader archives yielded 22,352 shaders.

## Profile

The NPDM requests 20 MB of system resource. On the Mac the engine reserved 62 GiB of virtual address space. The rewriter identified the Unreal engine region and FMallocBinned3. The shared host logic limited the engine region to 4.06 GiB in the smaller layout. The game selects zero near depth at startup.

## Mac gameplay

On an Apple M3, use a fresh local save, English, offline mode and audio output disabled. For the smaller memory layout set `DM_ALIAS_SIZE=4697620480 DM_STACK_SIZE=268435456 DM_KEEP_ALIAS_CUTS=1`. Dismiss the offline notice, use Plus to continue from brightness setup and select New Game. If nothing is highlighted, press Down to focus New Game. Choose an empty slot and press B at the wardrobe to start Chapter 1: Still Life.

The opening led to the playable bowling alley entrance. Walking, turning the camera, pausing and resuming worked. The scene, lighting, prompts and subtitles rendered without major visible glitches or red log lines. Gameplay sampled near 30 fps. The menu offered Continue on relaunch.

On base `44cce21c1` with shader chain `78da4208e6ca`, a full Mac build prepared all 22,352 shaders. The retest on an Apple M3 running macOS 27.3 used the smaller memory layout above and a copy of the local save. Started Still Life in the second slot and reached the bowling alley entrance. The five-minute session included walking, camera movement, pause and resume. No major rendering problems or `[RED]` messages appeared. After resuming, examining the fallen shelf played the interaction and unlocked the Lift prompt.

## Opening pipelines

The first run had 7.10 s and 5.87 s frames when loading the wardrobe and chapter. The profile retains the existing 30 entries and adds 347 recorded through the opening and pause menu, for 356 render and 21 compute entries.

Two Mac replays used separate copies of the same save, an empty per-run pipeline archive and New Game in slot 2. The longest logged frame across the wardrobe and chapter loads was 3.63 s with 30 entries and 1.49 s with 377. Background prewarm took 0.18 s and 4.17 s respectively. These are individual runs. The system compiler cache was not cleared.

## iPhone gameplay

On an iPhone 17 running iOS 27.2.1, the Release build from Xcode 27.3 reached Chapter 1 (Still Life). The tester played for several minutes without noticing a problem. The log covers about 9 min 49 s from startup through the opening, including menus and loading. The median of 56 periodic frame-rate samples was 30.0 fps. No `[RED]` messages appeared. All 58 audio callback reports recorded zero underruns.

The phone expanded the alias region to 16 GiB. Unreal received 15.69 GiB of virtual address space for its engine region.

The phone run used the profile on base `437a199d4de2` with shader chain `97f5972d0e85`. Later scenes and loading a checkpoint after restarting on iPhone remain unverified.
