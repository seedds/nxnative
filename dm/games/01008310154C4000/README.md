# Shadowrun: Dragonfall - Director's Cut (`01008310154C4000`)

The Switch update `v196608` displays version 1.3.0. It uses Unity 2020.3.25f1 IL2CPP, FMOD, Nintendo SDK 13.3.2 and NVN 55.15. The profile loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. [Game profile](game.tsv)

## What it needs

- The rewriter matched the shared SDK rules for the 62 MiB address-region node area and 2 MiB region alignment. The game module needs no game-specific cuts. [SDK node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area), [region alignment](../../../docs/reference/memory.md#1-gb-alignment-of-regions-of-1-gb-and-more)
- The NPDM declares 16 MiB of system resource for virtual address memory. In the heap check, `StandardAllocator` reserved 3.14 GiB and the alias region reached +4.25 GiB of its 4.375 GiB limit. The existing `stdalloc_cap` setting caps that reservation at 1 GiB to leave space for Unity's later reservations within the smaller iOS address layout. The application pool keeps its Switch size. With the cap, the address-region check reached +2.15 GiB in the first 15 seconds of `nnMain`. The visible Mac run with the 4.375 GiB limit reached +3.15 GiB by the opening dialogue. [Allocator cap](../../../docs/reference/memory.md#the-heap-checks-1-gb-pool-picked-a-games-low-graphics)
- The game selects near-zero NVN depth. The profile uses that mode for offline pipelines. The splitter found 5,058 shader stages in `Data/` and 11 in `main`. All 5,069 compiled for the Mac, with zero unresolved binding slots. The pipeline prebuild compiled 2,486 bases and deferred 12 pairs to first use, with zero failures.

## Mac check

On an Apple M6 Mac mini with macOS 27.2.1 and Xcode 27.2 (27B52), the development host displayed a 1920×1080 game image in a 2560×1440 drawable with the Metal HUD enabled. It ran through campaign selection and character creation, wrote an autosave, and rendered the opening dialogue in **The Harfeld Manor Run**. The run took a little over two minutes and exited cleanly with zero red diagnostics. Audio underruns stopped after startup.

The game requested a present every two refreshes on its 60 Hz timing grid. Nine-second samples from Metal's on-screen timestamps averaged **30.0 FPS** at the title menu and **29.9 FPS** during the opening dialogue. Each sample contained 269 shown frames. The 95th-percentile display intervals were 33.33 ms and 41.67 ms, respectively. The profile keeps the game's original pacing.

Combat, later maps, the base release and iOS remain unverified. The final Mac app and iOS IPA were skipped.

## Running on the Mac

Pass the NSP folder to `scripts/build_ipa_from_nsp.py` with `--platform mac`. Add `DM_METAL_HUD=1` to the printed launch command to show the Metal HUD. Choose **New Game**, launch the campaign and finish character creation. Press **A** (**J** on the Mac keyboard) at **The Harfeld Manor Run** introduction to enter the manor grounds. [NSP build script](../../../scripts/build_ipa_from_nsp.py)
