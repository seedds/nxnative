# Monument Valley 3 (`0100EC70226F0000`)

Switch update 1.5.20461 (`v393216`), Nintendo SDK 20.5.19, Unity 6000.0.54f1 IL2CPP with Wwise, NVN.

## What it needs

- The profile loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The NPDM declares 16 MB of system resource. With the shared SDK address-region rules, the compact Mac boot reached alias +1.53 GB in 15 seconds, within the 4.375 GB alias region. [Profile](game.tsv) · [SDK address-region rules](../../../docs/reference/memory.md#the-sdks-address-region-node-area)
- The rewriter's `ALLOC_BUCKET` warning comes from Unity passing the name in `x0` to a factory, which reads the allocator's settings before calling the constructor. The shipped `boot.config` leaves the compiled limits in effect. The block size is 4 MB and the limit is one block, so the allocator needs no reservation cut.
- The Unity split found 6,326 shader stages in `Data/` and 11 in `main`. All 6,337 compiled with Xcode 27.2. The game sets NVN depth to near = 0, which the profile also uses for the pipeline prebuild. That step built 3,099 bases, left 13 pairs to the draws and reported zero failures.
- The supplied base NSP's NCA hashes differ from their filenames. The merged update passed the extractor's filesystem integrity checks and the packer's file-format checks with the standard settings.

## Mac validation

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`, then run the command it prints with `DM_METAL_HUD=1`. A fresh save opens on the first puzzle after the intro. The tutorial shows left stick to move the cursor and A to walk.

On an Apple M6 Mac mini running macOS 27.2.1, a 34-second run with the prepared pipeline archive rendered the opening puzzle at 1920×1080 and about 60 fps. The run produced stereo audio with zero underruns across the first 6,000 device callbacks. It logged no runtime `[RED]` lines or missing shaders and exited cleanly.

A separate run with an empty archive had audio underruns while the host built the pipeline bases. Audio settled after the bases finished compiling.

## Open

- Puzzle interactions, later chapters and the standalone base version were outside the smoke test. The final Mac and iOS builds and iOS device testing were skipped.
