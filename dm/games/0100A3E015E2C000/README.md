# MIYAMOTO (`0100A3E015E2C000`)

Switch base release 1.0.0 uses Unity 2021.3.34f1 IL2CPP, FMOD and NVN 55.15 from Nintendo SDK 17.5.8. The [game profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk` through the shared host and rewriter.

## Build and boot

The NSP script built all 6,706 shader stages for the Mac. It found 6,695 under `Data` and 11 in `main`. Pipeline prebuild made 3,290 bases with zero failures and left 12 pairs for the draws. The profile matches the game's near-zero depth mode. In the compact startup check with the 1 GiB StandardAllocator reservation, the first 15 seconds of `nnMain` reached alias +2.39 GiB of the 4.375 GiB region.

## Mac testing

On 2026-12-05, the development host booted from an empty save, opened the lid, played the opening, drafted four cards and reached the first player turn. The Apple M6 Mac mini ran macOS 27.2.1 with Xcode 27.2 (27B52), a 1920×1080 game window, the Metal HUD, and the game's original 60 Hz pacing. The gameplay run and three short repeat runs exited cleanly without `[RED]` lines.

| Scene | Sample | FPS at the display link |
| --- | ---: | ---: |
| Title menu | 10 s | 59.9 |
| First battle, idle on the player turn | 10 s | 60.0 |

The display link accepted 599 and 600 frames in the respective samples. Metal supplied no valid on-screen presentation timestamps. Median game frame time was 16.67 ms in both samples, and resident memory held around 1.5 GB after entering the opening.

The isolated gameplay run rebuilt its pipeline archive for 21.2 s after audio opened. Three short runs using the prebuilt archive logged 0–130 ms of startup silence from audio underruns. No underruns were logged after the audio queue settled. Two runs that wrote per-frame timings to the external drive showed isolated 292–421 ms frame intervals. Three of those intervals began while the host was recording timing data, with the display link still ticking at 60 Hz. The same 33-second opening route with the timing file on the internal disk had a longest frame of 88 ms at startup. This comparison points to timing output as a contributor to the long intervals, with the exact cause unconfirmed.

Later battles and iOS remain unverified. Final Mac and iOS builds were skipped.

## Running on the Mac

Use `--platform mac` with the [NSP build script](../../../scripts/build_ipa_from_nsp.py) and run the command it prints. Press A at **Open the lid**, then at **Draft your cards**. Press A to pick the highlighted card in each of the four rounds.
