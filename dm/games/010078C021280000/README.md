# Monument Valley 2 (`010078C021280000`)

Switch base build 1.0.385 (`v0`), Nintendo SDK 18.3.2, Unity 2022.3.53f1 IL2CPP with Wwise, NVN.

## What it needs

- The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The NPDM declares 16 MB of system resource. With the [shared SDK address-region rules](../../../docs/reference/memory.md#the-sdks-address-region-node-area), the compact Mac check reserved 3.14 GB for `StandardAllocator` and reached alias +3.89 GB in 15 seconds, within the 4.375 GB alias region.
- The Unity shader split found 3,333 stages under `Data/` and 11 in `main`. All 3,344 compiled with Xcode 27.2. The game sets NVN depth to near = 0, which the profile also uses for pipeline prebuild. The prebuild made 1,635 bases, left 13 pairs to the draws and reported zero failures.

## Mac validation

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`, then run the command it prints with `DM_METAL_HUD=1`. A fresh save reaches the opening puzzle after the intro. The tutorial shows left stick to move the cursor and A to walk.

On an Apple M6 Mac mini running macOS 27.2.1, a 47-second development run reached the opening puzzle and rendered it at 1920×1080 and about 60 fps. Host resident memory was 873 MB at frame 2400. The run produced stereo audio, reported zero underruns in the first 8,000 device callbacks, logged no `[RED]` lines or missing shaders, and exited cleanly.

## Open

- The smoke test stopped at the opening puzzle. Puzzle interactions and later chapters were outside its scope. The final Mac and iOS builds and iOS device testing were skipped.
