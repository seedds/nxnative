# Super Monkey Ball Banana Mania (`010001701248C000`)

Switch update 1.0.4 (`v262144`) uses Unity 2020.2.7f1 IL2CPP, CRIWARE, FMOD and NVN 53.313 from Nintendo SDK 10.4.1. The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## Build and boot

The Mac development build compiled all 50,522 shader stages. The shader split found 50,511 in Unity assets under `Data/` and 11 GLSLC stages in `main`. The game selects near-zero depth in NVN. Using that depth mode, pipeline prebuild made 25,197 bases, left 12 pairs to live draws, and reported zero failures. The development build extracted ten DLC packages for this title.

The NPDM declares 16 MiB of system resource. During the first 15 seconds in `nnMain`, the game's address reservations extended 4.18 GiB into the 4.38 GiB alias region. The shared SDK rules matched the `AddressRegionManager` node area and large-region alignment in SDK 10.4.1. The rewriter applied no cuts to `main` or `subsdk0`. [SDK address-region rules](../../../docs/reference/memory.md#the-sdks-address-region-node-area)

## Mac testing

On 2026-12-05, the development host booted from an empty save, rendered the title and DLC notices, played the start of the opening movie, and reached Jungle Island 1-1 (Simple) in Story Mode. The Apple M6 Mac mini ran macOS 27.2.1 with Xcode 27.2 (27B52). The game used its native frame pacing at 1600×900 in a window with the Metal HUD and audio enabled.

| Scene | Sample | On-screen FPS | Median frame interval |
|---|---:|---:|---:|
| Title screen | 7.0 s | 60.0 | 16.67 ms |
| Jungle Island 1-1, standing still | 10.0 s | 60.0 | 16.67 ms |

The samples had zero discarded presents. Both the default Mac run and a separate run with the profile's 4.375 GiB alias limit reached the course and exited cleanly with no runtime `[RED]` diagnostics. The smaller layout placed its live reservations within the limit and had 314 MiB of gaps between them on the course. The existing memory settings were sufficient for this route.

The standalone base version, later courses, online play, and iOS devices remain unverified. Final Mac and iOS packages were skipped.

## Running on the Mac

Use `--platform mac --title-id 010001701248C000` with the [NSP build script](../../../scripts/build_ipa_from_nsp.py), then run the command it prints. Choose No at the network prompt, dismiss the first-run notices, and select Main Game, Story Mode, Jungle Island, and Simple. Choose AiAi if prompted. Press A to skip the opening movie.
