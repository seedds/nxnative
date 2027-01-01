# Tomb Raider: Definitive Edition (`0100092021C80000`)

Version 1.0.4 (`v262144`), Nintendo SDK 19.3.11, NVN. The Foundation Engine uses FMOD audio, Bink movies, and numbered Tiger archives. This is the Switch port of the 2013 game.

The Mac development build played through the opening on December 2, 2026 (Apple M6, 16 GB, macOS 27.2.1, Xcode 27.2). A fresh scratch save reached the title, first-run Aspyr license dialog, main menu, opening movie, and the first swing prompt in Scavenger's Den. Lara swung on left-stick input and the game created its first save slot. The 60 fps check reloaded that slot and reached the same tutorial. Both runs logged zero missing shaders. Later campaign sections and iPhone and iPad operation remain unverified.

## What it needs

- [`game.tsv`](game.tsv) loads `main` and `subsdk1`, which contains Nintendo's SDK and NVN. The normal rewriter also prepares the five registered RomFS NROs.
- The NPDM declares 80 MiB of system resource. At boot the game mapped 3.14 GiB at alias +1.00 GiB, reaching +4.14 GiB, within the profile's 4.375 GiB alias region.
- The game sets NVN's near plane to zero. `depth_mode zero` gives prebuilt pipelines the same depth convention the game selects at runtime.

## Shaders

The Mac development split found 15,958 distinct shaders (4,447 vertex, 11,494 pixel, 17 compute). The baseline split found 112 from `main` and the NROs, and the game presented a black picture. All eight additional keys from the baseline boot came from Tiger shader libraries.

## Frame rate and audio

**Current: 60 fps by default.** The game requests two 60 Hz ticks per frame in gameplay. `present_interval display` uses the host's presentation pacing, and `fps_target 60` sets the cap. The player's **Frame rate** setting or `DM_FPS_TARGET=30` selects 30 fps. The settings apply to the game profile and use the existing host path. [Display pacing](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode)

**Mac timing check (1.0.4, Apple M6).** With copies of the same save and the same menu inputs, screenshots one second apart showed about 40 seconds from the beach shot with the mooring ring to the first lantern-lit cave shot in both modes. The 60 fps run reached both shots about two seconds earlier. Median frame time was 33.33 ms at the stock interval and 16.67 ms at the 60 fps default, with p95 at 33.62 and 16.93 ms respectively in the scene. In the 60 fps cave tutorial, Lara responded to left-stick input at a median 16.67 ms per frame. The 30 fps setting also booted at 33.33 ms.

The opening movie uses a separate AudioRenderer stream. The initial 30 fps playtest logged one window with 55 ms of zero-filled samples. Subsequent windows showed zero underruns.

## Running on the Mac

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and use the launch command it prints. Press A to continue at the title and choose New Game after the first-run screens. At the first cave prompt, move the left stick to swing. On a keyboard, J is A, K is B, Return is Plus, and A and D are left-stick left and right.

## Found on this game

- [Foundation Engine Tiger shader libraries](../../../docs/reference/shaders.md#foundation-engine-tiger-shader-libraries).

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports a short check of unregistered build `v196608` on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main`: **60 fps** in the intro and start of the game. Longer play remains untested.
