# Life is Strange: Before the Storm Remastered

## Build

Version 1.0 (v0) uses Unity 2019.4.36f1 with IL2CPP, NVN and SDK 13.3.5. The base package is sufficient. The profile loads main, subsdk0 (NintendoSDK_movie) and sdk. The Unity bundles under Data yielded 57,098 shaders.

## Profile

The NPDM requests 16 MB of system resource. The game selects zero near depth at startup. The first 15 seconds of nnMain reached 3.80 GiB into the alias region. In the small-layout test, mapped addresses reached 4.26 GiB into the 4.375 GiB region on the opening trail. Later areas still need testing.

## Mac gameplay

On an Apple M3, use a fresh local save, English, offline mode and audio output disabled. For the smaller memory layout set `DM_ALIAS_SIZE=4697620480 DM_STACK_SIZE=268435456 DM_KEEP_ALIAS_CUTS=1`. Dismiss the offline notice and select Episodes → Episode 1: Awake → Start Episode. The opening cinematic led to the playable trail. Walking, turning the camera, pausing and resuming worked. The prompts and scene rendered without major visible glitches or red log lines. The episode menu offered Continue on relaunch.

The fresh save ran near 60 fps. On both relaunches the game selected present interval 2 and ran near 30 fps. The profile leaves the game's timing intact.

On base `44cce21c1` with shader chain `78da4208e6ca`, a full Mac build prepared all 57,098 shaders. The retest on an Apple M3 running macOS 27.3 used the smaller memory layout above and a copy of the local save. Restarted Awake in the second slot and walked along the forest trail to the fence. The four-and-a-half-minute session included walking, camera movement, pause and resume. No major rendering problems or `[RED]` messages appeared. Double Exposure was compiling shaders in the background, so this run checks functionality only.

## Opening pipelines

The initial 66-entry list covered the title screen. Entering the episode with it built 188 pipelines in a 2.23 s frame. The 342-entry list retains the original rows and adds 276 render entries recorded through the opening, camera movement and pause menu.

Two Mac replays used separate copies of the same save, an empty per-run pipeline archive and Restart using Save Slot 2. The longest logged frame during the episode load was 2.43 s with 66 entries and 0.51 s with 342. Background prewarm took 0.72 s and 3.60 s respectively. These are individual runs. The system compiler cache was not cleared.

## iPhone gameplay

On an iPhone 17 running iOS 27.2.1, the Release build from Xcode 27.3 reached Episode 1 (Awake). The tester played for several minutes without noticing a problem. The log covers about 5 min 12 s from startup through the opening, including menus and loading. The median of 58 periodic frame-rate samples was 59.8 fps. No `[RED]` messages appeared. The first 2,000 audio callbacks included 1,318 underruns at startup. The next 29 reporting intervals had none.

The phone expanded the alias region to 16 GiB. Mapped addresses reached 4.26 GiB into that region.

The phone run used the profile on base `437a199d4de2` with shader chain `97f5972d0e85`. Later scenes and loading a checkpoint after restarting on iPhone remain unverified.
