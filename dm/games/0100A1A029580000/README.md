# SONIC PICO PARK (`0100A1A029580000`)

The [profile](game.tsv) registers Switch update 1.0.1a (`v131072`) over the base game. The title screen shows 1.0.1. The game uses Unity 6.3 IL2CPP, FMOD, and NVN with Nintendo SDK 22.2.8. The host loads `main`, `subsdk0` (NintendoSDK_movie), and `sdk`.

## Profile and shaders

- The NPDM declares 16 MiB of system resources. Unity takes virtual address regions, reaching +1.04 GiB in the first 15 seconds of `nnMain` against the profile's 4.375 GiB alias region. The existing SDK-wide matcher applies the address-region node-area rule. [Unity 6 address regions](../../../docs/reference/memory.md#unity-6-takes-its-memory-with-no-standardallocator-and-no-heap)
- Unity selects near-zero NVN depth, so the offline pipeline bases use the matching vertex entry. The standard shader split found 832 programs. All 832 built on the Mac with chain `0097adfa5125`. Pipeline prebuild built 364 bases, deferred 13 pairs to the draws, and reported zero failures.

## Mac route

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and run the printed command with `DM_METAL_HUD=1`. At the title press **+**, confirm Local Play Mode and 2 Player Game, and use the left stick to select Yes. With two controllers connected, select both characters, press **+**, and confirm Yes again. Select World, the first world, and level 1-1. The smoke runs used the host's scripted controllers for the two-player session.

## Mac validation and frame rate

Both Mac development boots reached level 1-1, rendered both characters, and wrote a local save. The HUD-enabled run on an Apple M6 Mac mini with macOS 27.2.1 used a 1920 × 1080 game surface and a 2560 × 1440 drawable. Over 15 seconds standing still, it averaged **49.2 displayed FPS** with 16.67 ms median and 38.70 ms p95 display intervals. The title requests one tick at 60 Hz. No pipelines were created in the sample.

The repeat used the prebuilt pipeline cache. macOS reported the window covered, so its **49.7 game frames per second** over 15 seconds measures game output only. Both runs finished without crashes or `[RED]` lines. The first logged audio underruns during startup. The repeat and both gameplay samples logged zero underruns.

## Open

Later levels, other modes, physical multiplayer controllers, standalone `v0`, and iPhone and iPad remain untested. Final Mac and iOS packages were skipped.
