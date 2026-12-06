# Yo-kai Gakuen Y: Waiwai Gakuen Seikatsu

The [profile](game.tsv) registers Switch update 4.0.0 (`v655360`) over the base game. Level-5's engine uses NVN through Nintendo SDK 10.4.1 and CRIWARE for files, audio and movies. The NSP build includes 11 license-only DLC entries. The game offers Japanese, Simplified Chinese and Traditional Chinese.

## Shaders

The game keeps shader stages in `data/nx/shader/0.06.35/0.06.35.cpk` and in loose files beside it. The original scan found zero shaders. The splitter now recovers 1,608 distinct stages (771 vertex, 792 pixel, 16 geometry and 29 compute), including matching code and key bytes for the 28 stages captured during startup. All 1,608 compiled for the Mac on shader chain `ee10145eebd7`. The game sets NVN depth to near = 0 at startup.

## Frame rate

Update 4.0.0 defaults to a 60 fps target through the [live Level-5 frame interval](../../../docs/reference/frame-rate.md#level-5s-live-frame-interval). The engine's original setting is two vblanks. The host selects one, and the game applies it to both its CPU wait and NVN presentation. Use `DM_FPS_TARGET=30` to select two vblanks or `DM_FPS_TARGET=0` to keep the game's own setting. The base release caches its frame budget at startup and keeps its own pacing.

At 1920×1080 on an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2), the windowed development host submitted 30.0 versus 60.0 fps in 10-second warm samples after walking to the same part of the opening courtyard. Median frame time was 33.32 versus 16.66 ms, and p95 was 33.93 versus 17.34 ms. The samples before the walk averaged 29.9 and 59.5 fps. macOS presentation callbacks provided no usable timestamps. Identical 1.5-second stick inputs from copies of the same save shifted the same courtyard landmark by about 95 pixels at 30 fps and 91 at 60 fps.

## Mac verification

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and use its printed run command. Press A (J on the Mac keyboard) to confirm the autosave notice, advance to the title menu and choose the top item for New Game. Press A through the opening dialogue, then use the left stick to move toward the courtyard steps.

The HUD-enabled checks covered the introduction, title menu, opening cutscene and player movement in the courtyard. The game wrote its system save and its first autosave. Both checks ended cleanly, with zero audio underruns, missing shaders or runtime `[RED]` lines.

The 60 fps development build used shader chain `33d1260f1d50` and compiled all 1,608 stages. The 30 and 60 fps comparison used the same rewritten game and host and showed no missing shaders, audio underruns or runtime `[RED]` lines.

## Open

Final Mac app and iOS IPA builds were skipped. The base game by itself, later gameplay, DLC gameplay, multiplayer and iOS runtime remain unchecked.

## Found on this game

- [Level-5 HBH1 shader files](../../../docs/reference/shaders.md#level-5-hbh1-shader-files)
- [Level-5's live frame interval](../../../docs/reference/frame-rate.md#level-5s-live-frame-interval)
