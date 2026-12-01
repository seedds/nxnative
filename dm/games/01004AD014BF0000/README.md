# Sonic Frontiers (`01004AD014BF0000`)

Original Switch release, update 1.4.1 (`v458752`), Hedgehog Engine 2 with CRIWARE, Nintendo SDK 13.3.2 and NVN. The [profile](game.tsv) loads `main` and `sdk`. The base NSP is needed to extract the merged update. The standalone base version is untested.

## Profile and shaders

- The game requested a 3.14 GiB heap in its 3.25 GiB heap region. Its NPDM declares zero system resource.
- The game sets NVN near depth to zero at initialization. `depth_mode zero` gives future offline pipeline builds the same vertex entry point.
- The shared Needle reader found 6,587 unique shader stages, 2,314 in `main` and 4,273 in `raw/NeedleShader.pac`. The archive uses [PACx 403](../../../docs/reference/shaders.md#shaders-in-hedgehog-engine-2s-pacx-403-archives). All stages compiled with zero unresolved binding slots or kinds on Xcode 27.2 (27B52).
- The port uses the existing rewriter and SDK rules without a game-specific executable patch.

## Mac verification

The development host booted from a fresh save on an Apple M6 with macOS 27.2.1 (26B131). It rendered the startup logos, first-run notices, title menu and opening cutscene. It mounted all five supplied add-ons (indices 1, 2, 3, 8 and 9). Audio used the Mac's output device and the callback log reported zero underruns.

From the title menu, select New Game and Action style, then hold `A` at the cutscene's Skip prompt to reach Cyber Space 1-1. The smoke test used scripted menu input and checked the first stage while standing still. It ran at about 30 fps there (32.93 ms median and 34.31 ms p95 over 259 frames), logged no `[RED]` lines and exited cleanly. Use `DM_FOCUS_KEEP=1` for unattended windowed runs because the game pauses when the window loses focus.

Later stages and add-on gameplay are untested. The final Mac app and iOS packages were skipped.
