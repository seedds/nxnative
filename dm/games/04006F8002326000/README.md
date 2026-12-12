# Animal Crossing: New Horizons – Nintendo Switch 2 Edition (`04006F8002326000`)

The supplied NUP contains version 3.0.3 (`v2228224`) as its base package, so the profile selects `v0`. Nintendo EPD's Park engine (sead, agl and gsys) uses NVN2 API 231.30 on SDK 20.5.4 (Ounce). The host loads `main`, `subsdk0` (NintendoSDK_movie), and `sdk`. The NUP contains a single program and no add-on content. The [original Switch edition](../01006F8002326000/README.md) has its own profile.

## Mac verification

The Mac development host started from an empty save and went through the Nook Inc. check-in, character creation, and the flight movie to the island dock. The VP9 decoder produced all 1,960 pictures and Vorbis audio played. The run logged no crashes or `[RED]` diagnostics. Saving, later island gameplay, multiplayer, and iOS device testing remain open. Final Mac and iOS packages were skipped.

The game requested a two-refresh present interval at 60 Hz (30 fps). Measurements used 15-second windows on an Apple M6 Mac mini with 16 GB of memory and macOS 27.2.1. The Mac drawable was 2560×1440. The game set a 1920×1080 crop on its 3840×2160 swap chain.

| Scene | FPS | Median frame time | p95 frame time |
|---|---:|---:|---:|
| Nook Inc. check-in counter | 29.7 | 33.34 ms | 33.76 ms |
| Standing at the island dock | 29.9 | 33.34 ms | 33.84 ms |

## Memory and shaders

- The NPDM declares no system resource. On the Mac, `nninitStartup` sets an 8.94 GiB heap in the 9 GiB heap region. This edition uses the shared Switch 2 host and rewriter without any game-specific code patches.
- The shader split found 16,652 shaders across the game's shader archives, effects, system resources, models, layouts, software keyboard and executable. All 16,652 built for the Mac on chain `7fed9400d216` with Xcode 27.2 (`27B52`). The visible development run prepared all 12,663 shader-pair pipeline bases without failures and used the repository's existing prewarm list.

## Driving it on the Mac

Run `scripts/build_ipa_from_nsp.py <NUP folder> --platform mac` for a development build and use the command it prints. A fresh save starts at the Nook Inc. check-in counter.
