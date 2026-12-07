# Curious Expedition (`010079500E0DA000`)

The [game profile](game.tsv) registers Switch update 1.0.4 (`v262144`) over the base NSP. It uses Unity 2018.4.11f1 IL2CPP and FMOD on NVN 53.313, with Nintendo SDK 9.3.1. The shared host and rewriter load `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## Profile and shaders

- The NPDM declares 16 MiB of system resource memory. During startup the game's allocator opened a 3.14 GiB span starting 64 MiB into the 4.375 GiB alias region. The startup check saw no `SetHeapSize` call.
- The game sets NVN near depth to zero. The profile selects the matching vertex entry point for prebuilt pipelines.
- The shared Unity reader found 577 shaders under `Data/`, and the shared GLSLC reader found five in `main`. All 582 compiled for macOS on chain `9f1cdf5c9517` with Metal `32023.922`. Every binding slot decoded, and all driver-bank reads were supported.

## On the Mac

On an Apple M6 with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52), the development build reached the title, explorer selection, the opening club dialogue and the first expedition's world map. The map cursor responded to the left stick. **Save and Exit** wrote the expedition to disk and **Continue** returned to the map. After restarting the host, the title again showed the saved expedition. Both runs exited cleanly with no runtime `[RED]` messages.

The opening run took about 90 seconds. Its final 300-frame sample had a 16.67 ms median and 16.76 ms p95. One 1.35 s frame gap on the map recovered on its own. The log showed no shader or pipeline builds during that gap. Stereo audio ran with zero logged underruns.

For a Mac development run, use `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and add `DM_METAL_HUD=1` to the command it prints. Choose **New Game**, press A to accept the selected explorer and advance the opening dialogue with A. On the world map, B saves and returns to the title. A on **Continue** reopens the expedition.

## Open

- The rewriter locates Unity's `Application.targetFrameRate` but does not recognize the `QualitySettings.vSyncCount` getter in this build. The profile uses the game's own pacing. A frame-rate override was outside the tested path.
- Testing stopped at the opening world map. Later expedition play and the base NSP alone remain untested. The final Mac app and iOS IPA were skipped, and iOS gameplay remains untested.
