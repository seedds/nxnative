# Uncharted Waters IV with Power-Up Kit HD Version (`0100F0E0136BE000`)

Switch update 1.0.2 (`v131072`), Koei Tecmo's KTGL with KTSL2 audio, Nintendo SDK 10.4.1 and NVN. The game supports Japanese, Korean, Simplified Chinese and Traditional Chinese. The NSP script selects Japanese by default.

## Profile

- The [game profile](game.tsv) loads `main` and `sdk`. The existing collector finds all eight registered world modules in the RomFS. The Japanese `World0_JP.nro` loaded and unloaded during Rafael's setup.
- The NPDM declares zero system resource. The game's startup allocated a 3.14 GiB heap in the profile's 3.25 GiB heap region. The game sets NVN depth to near = 0, which the profile uses for offline pipeline bases.
- The existing shader splitter finds 17 GLSLC outputs, 12 in `main` and five under `res/`. All 17 compiled for the Mac. The registered profile generated the same shader map, facts and pair data as the development build.

## Mac testing

On Apple M6 with macOS 27.2.1 and Xcode 27.2 (27B52), a fresh save reached the title, the captain and skill selection screens, and Rafael Castor's opening dialogue in Lisbon. At the last dialogue screen, the final 300 frames had a median of 33.09 ms and a p95 of 33.13 ms. The audio renderer produced non-silent output, and the host reported no underruns, crashes, missing shaders or `[RED]` diagnostics on this route.

At the title, press A (J on the Mac), choose **New Game** with the D-pad, and select Rafael. Press X (U on the Mac) to keep the default name. Select three skills with A, confirm the selection, and advance the opening dialogue with A.

Free play in port, sailing, save and reload, other languages, the base-only package and iOS remain untested. Final Mac and iOS builds were skipped.
