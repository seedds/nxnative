# River City Girls 2 (`0100026016320000`)

The [profile](game.tsv) registers Switch update 1.1.2 (`v458752`). It uses Unity 2019.4.39f1 IL2CPP, FMOD, Nintendo SDK 14.3.0 and NVN 55.15. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The supplied add-on is a license for index 1. The game detected and mounted it during startup.

## What it needs

- The NPDM declares 16 MiB of system resource. Unity uses virtual address regions. The SDK matched the shared [node-area](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space) and [region-alignment](../../../docs/reference/memory.md#size-class-alignment-doubles-unitys-regions) rules. The opening ran with the profile's 4.375 GiB alias region and full application pool. The live region table still had about 404 MiB free during play.
- The game selects near-zero NVN depth. The shader splitter found 2,588 stages in `Data/` and 11 in `main`. All 2,599 compiled for Mac with zero unresolved binding slots.

## Mac playtest

On an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2), a fresh save reached the opening school tutorial with input, audio output and save writes. The four-minute development run included the intro and exited cleanly at the test timeout. The gameplay log contained no `[RED]` lines. Audio callback reports showed zero underruns.

The school tutorial averaged **62.2 fps** on screen over 10.1 seconds with a 2560×1440 drawable and the Metal HUD. The median interval was 14.89 ms and the 95th percentile was 26.19 ms. The profile leaves frame-rate control to the game.

Use the command printed by `scripts/build_ipa_from_nsp.py --platform mac`. Press J (A) to confirm menu choices and start a new game. In the school, use WASD to move, K (B) to jump and I (Y) to interact.

## Open

Later areas, co-op, playing with the add-on content, save reload and the base version remain untested. The Mac opening was checked visually. A side-by-side comparison with Switch remains open. The final Mac app and iOS IPA were skipped.
