# Curious Expedition 2 (`010033500E0DC000`)

Switch update 3.3.2 (`v786432`) over the base NSP. Unity 2020.3.14f1 IL2CPP uses NVN with Nintendo SDK 12.3.6 and FMOD. The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## Profile and shaders

- The NPDM declares 16 MiB of system resource memory. Startup requests a 3.14 GiB StandardAllocator reservation and uses address regions without setting a separate heap. With the profile's 1 GiB allocator cap, the regions reach +2.35 GiB in the 15-second startup check and +3.50 GiB by the opening, inside the 4.375 GiB alias region. The application pool remains at the Switch's hardware value.
- The rewriter's SDK-wide rules match both [the node-area reduction and 2 MiB alignment](../../../docs/reference/memory.md#the-sdks-address-region-node-area) in this SDK. The game selects near-zero NVN depth, which the profile uses for offline pipeline creation.
- The shader split reads the Unity serialized files and Addressables bundles under `Data/` and 11 player shaders in `main`. All 4,812 shaders compiled for the Mac on chain `9f1cdf5c9517` with Metal 32023.922. Pipeline prebuild made 2,343 of 2,355 bases, leaving 12 to the draw path, with zero failures.
- The game reported and mounted DLC indices 1, 2 and 3 after user selection.

## On the Mac

On an Apple M6 with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52), the development host rendered the title, the New Game menu and the ship prologue through the **Explore the island** objective. Confirm input advanced the dialogue. The run used the profile's 4.375 GiB alias region and exited cleanly with no `[RED]` lines. The last 300 frames had a 16.58 ms median and 19.99 ms p95. The host started stereo audio and reported zero underruns in the sampled callback intervals.

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and run the printed command with `DM_METAL_HUD=1`. Press A at the title, choose the existing local user in the native picker, choose **New Game** and confirm it. A advances the prologue.

## Open

- If the local-user picker stays open for about two minutes, the guest's `SetThreadActivity` call waits on `NINTENDO:JOBS` inside the native picker and logs a thread-suspend warning. The host's [pause path](../../../docs/reference/threads.md#pausing-threads-and-reading-their-context-for-garbage-collectors) waits for the worker to return to guest code or enter an SVC. Selecting the user releases the wait and the game continues. Prompt selection reached the opening without this warning.
- Save reload, exploration beyond the opening, DLC gameplay, the base NSP alone and iOS are untested. The final Mac app and iOS IPA builds were skipped.
