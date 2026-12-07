# Uncharted Waters IV with Power-Up Kit HD Version (`0100F0E0136BE000`)

Switch update 1.0.2 (`v131072`), Koei Tecmo's KTGL with KTSL2 audio, Nintendo SDK 10.4.1 and NVN. The game supports Japanese, Korean, Simplified Chinese and Traditional Chinese. The NSP script selects Japanese by default.

## Profile

- The [game profile](game.tsv) loads `main` and `sdk`. The existing collector finds all eight registered world modules in the RomFS. The Japanese `World0_JP.nro` loaded and unloaded during Rafael's setup.
- The NPDM declares zero system resource. The game's startup allocated a 3.14 GiB heap in the profile's 3.25 GiB heap region. The game sets NVN depth to near = 0, which the profile uses for offline pipeline bases.
- The existing shader splitter finds 17 GLSLC outputs, 12 in `main` and five under `res/`. All 17 compiled for the Mac. The registered profile generated the same shader map, facts and pair data as the development build.

## Frame rate

The original game presents with NVN interval 1. Its own frame update (`main+0x171a00` on 1.0.2) sleeps until 33 ms have elapsed and advances the game clock at `+0x98` in its timing object by 33 ms. Five scripted scene loops and a sequence exit loop poll for the same interval and advance the same clock. Setting `DM_FPS_TARGET=60` and `DM_PRESENT_INTERVAL=display` in the unpatched game still gave 33.13 ms median frames on Apple M6. The main thread sampled in the game's sleep.

[The patch](patches.py) sets the main wait to 16 ms and alternates 16 and 17 ms advances so two updates cover the original 33 ms. A runtime probe confirmed both the original 33 ms advance and the patched alternation. The rewriter matches the complete timing function and its direct callees, with the same fingerprint in base 1.0.0 (`main+0x171330`) and update 1.0.2. This is the game's clock, and Taiko Risshiden V DX's KTGL limiter uses a different timing path.

Several scripted opening scenes retain their roughly 30 fps cadence. In a trial that also halved the sequence polling intervals and clock advances, those scenes went from about 33 ms to about 32 ms per frame. The patch keeps their native timing.

## Mac testing

On Apple M6 with macOS 27.2.1 and Xcode 27.2 (27B52), a fresh game reached Rafael Castor's opening and the market in Lisbon. In the opening menus, the displayed rate rose from 30.0 to 60.9 fps and median frame time fell from 33.12 to 16.10 ms. The Lisbon market sustained 60.5 displayed fps over eight seconds (16.30 ms median, 18.14 ms p95). The audio renderer produced non-silent output, and the host reported no underruns, crashes, missing shaders or `[RED]` diagnostics on this route.

At the title, press A (J on the Mac), choose **New Game** with the D-pad, and select Rafael. Press X (U on the Mac) to keep the default name. Select three skills with A, confirm the selection, and advance the opening dialogue with A.

Sailing, save and reload, other languages, runtime on the base-only package, and iOS remain untested. Final Mac and iOS builds were skipped.
