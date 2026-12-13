# Killer Queen Black (`0100F2900B3E2000`)

The [profile](game.tsv) registers Switch update 1.67 (`v851968`) over the base game. It uses Unity 2019.4.17f1 IL2CPP, FMOD, Nintendo SDK 10.4.1 and NVN. The movie library is in `subsdk0`.

## Memory and shaders

The NPDM declares 16 MiB of system resources. The shared SDK rewriter matched both the address-region node area and the large-region alignment rule. The first 15 seconds in `nnMain` reached +3.29 GiB in the 4.375 GiB alias region, including Unity's 3.14 GiB StandardAllocator reservation. The stock application pool fits.

The split found 681 shader stages in `Data/` and 11 in `main`. The game sets near-zero depth at startup, so the profile selects the same mode for pipeline preparation.

## Mac verification

All 692 stages compiled for Mac. Two windowed runs reached the first tutorial with no `[RED]` lines and exited cleanly. The loading screen reported “Unable to connect to platform” and continued to the title. Press A, choose **Local → Tutorial**, then press A on **Episode 1 — Fill Your Hive**. After the countdown the worker appears at bottom left with the jump prompt. Both runs recorded the same 16 distinct render pipelines for the [prewarm list](pso_manifest.tsv.gz).

On an Apple M4 Pro running macOS 27.2.1, the visible window showed **598 frames in 10 seconds (59.8 fps)** standing still at the jump prompt. Game frame time was 16.67 ms median and 16.76 ms at the 95th percentile. One display interval lasted 25 ms and two lasted 33.33 ms. The measurement used seconds 46–56 of the second run with audio, the Metal HUD and `DM_WINDOW_TOP=1`. Another window covered the first run during gameplay, so its frame timings do not measure display rate.

The base game alone, later tutorials, matches, multiplayer and iOS runtime remain unverified. Final Mac app and IPA builds were skipped.
