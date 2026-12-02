# Tomb Raider: Definitive Edition (`0100092021C80000`)

Version 1.0.4 (`v262144`), Nintendo SDK 19.3.11, NVN. The Foundation Engine uses FMOD audio, Bink movies, and numbered Tiger archives. This is the Switch port of the 2013 game.

The Mac development build played through the opening on December 2, 2026 (Apple M6, 16 GB, macOS 27.2.1, Xcode 27.2). A fresh scratch save reached the title, first-run Aspyr license dialog, main menu, opening movie, and the first swing prompt in Scavenger's Den. Lara swung on left-stick input and the game created its first save slot. The run logged zero missing shaders. Later campaign sections, save reload, and iPhone and iPad operation remain unverified.

## What it needs

- [`game.tsv`](game.tsv) loads `main` and `subsdk1`, which contains Nintendo's SDK and NVN. The normal rewriter also prepares the five registered RomFS NROs.
- The NPDM declares 80 MiB of system resource. At boot the game mapped 3.14 GiB at alias +1.00 GiB, reaching +4.14 GiB, within the profile's 4.375 GiB alias region.
- The game sets NVN's near plane to zero. `depth_mode zero` gives prebuilt pipelines the same depth convention the game selects at runtime.

## Shaders

The Mac development split found 15,958 distinct shaders (4,447 vertex, 11,494 pixel, 17 compute). The baseline split found 112 from `main` and the NROs, and the game presented a black picture. All eight additional keys from the baseline boot came from Tiger shader libraries.

## Frame rate and audio

The game chooses a present interval of 2 at 60 Hz. In the cave, median frame time was 33.33–33.34 ms and p95 was 33.44–33.53 ms across the five 300-frame windows ending at frame 10,800. The opening movie used a separate AudioRenderer stream, which logged one window with 55 ms of zero-filled samples. Subsequent windows showed zero underruns.

## Running on the Mac

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and use the launch command it prints. Press A to continue at the title and choose New Game after the first-run screens. At the first cave prompt, move the left stick to swing. On a keyboard, J is A, K is B, Return is Plus, and A and D are left-stick left and right.

## Found on this game

- [Foundation Engine Tiger shader libraries](../../../docs/reference/shaders.md#foundation-engine-tiger-shader-libraries).
