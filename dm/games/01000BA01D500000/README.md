# Touhou Mystia's Izakaya (`01000BA01D500000`)

Switch update 1.0.2 (`v131072`), Unity 2021.3.28f1 IL2CPP with FMOD, Nintendo SDK 16.2.4, and NVN 55.15. The [game profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie), and `sdk`. The base cartridge and update both contain the profile's `Data/StreamingAssets/LaunchMode.txt` RomFS marker.

## What it needs

- **Current.** The address-region boot check reaches 4.01 GiB within the 4.375 GiB alias region. Skipping the intro with that limit and the original 3.14 GiB StandardAllocator reservation leaves the title screen black while the game keeps presenting. The Mac's 64 GiB alias region lets the same build draw the title menu after reaching +4.76 GiB and load Sparrow Hut after reaching +5.00 GiB. The [existing allocator gate](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space) caps the reservation from `main+0xd685a0` at 2 GiB to work within the smaller address-space limit. With the cap and the 4.375 GiB limit, the title and Sparrow Hut render and the mapped high-water log reaches +3.77 GiB.
- The game sets NVN near = 0. The profile records that depth mode for the offline pipeline bases. The standard Unity split found 3,700 shader stages in RomFS and `main`. All compiled for Mac with zero unresolved binding slots. Pipeline prebuild produced 1,785 bases from 1,797 pairs and left 12 for the draws, with zero failures.

## Mac testing

On an Apple M6 Mac mini with macOS 27.2.1 and Xcode 27.2 (27B52), a fresh save played the intro, skipped to the title, started **New Game**, and advanced the opening dialogue in Sparrow Hut. The capped run at 1920×1080 logged no red diagnostics, crashes, or audio underruns, and exited cleanly. The cold run built the pipeline cache while the audio device was already running and recorded startup underruns. They cleared during the intro.

Over a 15-second stationary sample of the opening dialogue, the capped run presented 61.1 FPS on screen, with 16.67 ms median and 25.00 ms p95 intervals. The uncapped run with the Mac's 64 GiB alias region presented 60.6 FPS in the same scene (16.67 ms median, 25.00 ms p95). The capped title menu presented 60.5 FPS over nine seconds.

Press A (J on Mac) during the intro to skip it, then A for **New Game** and to advance dialogue.

## Open

- Restaurant service, later maps, save reload, and base-only gameplay are untested. Final Mac and iOS packages were skipped. iOS has no device run.
