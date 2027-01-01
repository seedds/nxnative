# Roots of Pacha (`010091801BF70000`)

Switch update 1.3.2.0 (`v1310720`) uses Unity 2021.3.26f1 IL2CPP, FMOD, Nintendo SDK 16.2.3 and NVN 55.15. The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The shared SDK rules handle the node area and region alignment. There are no game code patches.

## What it needs

- **Address space.** In the 4.375 GiB alias layout, StandardAllocator reserved 3.14 GiB at startup and Unity reached +4.25 GiB during the heap check. A 16 MiB allocation returned null (`x21 = 0`). Unity wrote the last 32 bytes of the block at `main+0x8c2910`, faulting at `0xffffe0`. The [shared allocator gate](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space) caps that reservation at 1 GiB while keeping the application memory pool intact. With the same alias limit on the Mac, live regions reached +4.02 GiB by the first playable morning.
- **Graphics.** Unity sets near depth to zero. The profile selects the same vertex entry for pipeline prebuild. The standard splitter found 1,906 stages in `Data/` and 11 in `main`. All 1,917 compiled for Mac with zero unresolved binding slots. Of 925 pairs, prebuild made 913 bases and left 12 to the draws, with zero failures.

## Mac testing

Use the command printed by `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` with `DM_METAL_HUD=1`. Press J (A) through the opening notice, New Game and Single Player. Press I (Y) to name the character and J to start. Advance New Year's Eve with J. Hold U (X) to skip each of the snowy mountain and wake-up scenes. Press K (B) to dismiss the controls outside the hut.

On 2026-12-16 an Apple M6 running macOS 27.2.1 presented **59.95 FPS** at 1920×1080 standing outside the hut on day one with “The First To Farm” active. Over 20 seconds, 1,199 frames reached the screen and one was discarded. Median and p95 display intervals were both 16.67 ms. The game used its own pacing.

The isolated test save started with an empty pipeline archive. Building the bases took 5.6 seconds and audio underruns were confined to the first 2,000 callbacks. A second boot with the development build's prebuilt archive logged zero underruns over 4,000 callbacks. Both runs exited cleanly.

## Open

Later gameplay, save reload, multiplayer, the base game alone and iOS device behavior are untested. Final Mac and iOS packages were skipped.
