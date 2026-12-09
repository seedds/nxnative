# OPUS: The Day We Found Earth (`010049C0075F0000`)

Switch update 3.1.0 (`v196608`) over the base NSP. The game uses Unity 2017.4.27f1 IL2CPP with FMOD, Nintendo SDK 8.2.1 and NVN 53.312. [Game profile](game.tsv)

## What it needs

- The host loads `main`, `subsdk0` (`NintendoSDK_movie`) and `sdk`. The NPDM declares no system resource. The game uses the shared Unity, NVN and SDK paths without a title-specific code patch.
- The existing shader splitter found 376 unique shaders (182 vertex, 182 pixel and 12 compute), including four in `main`. All 376 compiled for the Mac. The game selects near clip depth zero, so the profile uses that mode for offline pipeline prebuilds.

## Mac controls

Use `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and run the printed command with `DM_METAL_HUD=1`. Press A to confirm menu choices and advance dialogue. Move the left stick to aim the telescope.

## Frame rate

Measured on an Apple M6 Mac mini with 1920 × 1080 game output and a 1280 × 720 drawable. The game requested one display tick per frame using its original pacing.

| Scene | Sample | Submitted FPS | Frame time p95 |
|---|---:|---:|---:|
| Title screen | 8 s | 59.75 | 16.86 ms |
| Opening dialogue | 10 s | 59.90 | 16.88 ms |
| Opening telescope tutorial | 10 s | 59.90 | 16.84 ms |

Metal supplied no usable drawable presentation timestamps for these samples.

## Mac validation

December 8, 2026, macOS 27.2.1 (26B131), Xcode 27.2 (27B52), shader chain `d593a9e54a01`. The development build booted to the title screen, completed first-run setup, committed a new save, advanced through opening dialogue and responded to left-stick input in the telescope tutorial. The run logged zero `[RED]` lines and zero audio underruns.

## Open

Later chapters, the standalone base version and iOS remain untested. Final Mac and iOS builds were skipped.
