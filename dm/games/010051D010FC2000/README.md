# Yo-kai Gakuen Y: Waiwai Gakuen Seikatsu

The [profile](game.tsv) registers Switch update 4.0.0 (`v655360`) over the base game. Level-5's engine uses NVN through Nintendo SDK 10.4.1 and CRIWARE for files, audio and movies. The NSP build includes 11 license-only DLC entries. The game offers Japanese, Simplified Chinese and Traditional Chinese.

## Shaders

The game keeps shader stages in `data/nx/shader/0.06.35/0.06.35.cpk` and in loose files beside it. The original scan found zero shaders. The splitter now recovers 1,608 distinct stages (771 vertex, 792 pixel, 16 geometry and 29 compute), including matching code and key bytes for the 28 stages captured during startup. All 1,608 compiled for the Mac on shader chain `ee10145eebd7`. The game sets NVN depth to near = 0 at startup.

## Frame rate

The game sets its present interval to two vertical blanks. The windowed Mac development host on an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2) submitted frames at 30.0 fps at 1920×1080 in the title menu and the opening courtyard. A 10-second warm sample standing near the courtyard steps recorded 300 submissions, with 33.35 ms median and 34.40 ms p95 frame time. macOS presentation callbacks provided no usable timestamps. The first launch had a hitch of about one second while the host compiled pipelines and loaded shader libraries for the opening scene.

## Mac verification

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and use its printed run command. Press A (J on the Mac keyboard) to confirm the autosave notice, advance to the title menu and choose the top item for New Game. Press A through the opening dialogue, then use the left stick to move toward the courtyard steps.

The HUD-enabled checks covered the introduction, title menu, opening cutscene and player movement in the courtyard. The game wrote its system save and its first autosave. Both checks ended cleanly, with zero audio underruns, missing shaders or runtime `[RED]` lines.

## Open

Final Mac app and iOS IPA builds were skipped. The base game by itself, later gameplay, DLC gameplay, multiplayer and iOS runtime remain unchecked.

## Found on this game

- [Level-5 HBH1 shader files](../../../docs/reference/shaders.md#level-5-hbh1-shader-files)
