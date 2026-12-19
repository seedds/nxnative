# Ken Follett's The Pillars of the Earth (`010000C013C42000`)

The base release 1.2.13170 (`v0`) runs Visionaire on Nintendo SDK 14.3.0 and NVN. The [profile](game.tsv) loads the SDK in `subsdk0`, the shader compiler in `subsdk1` and the movie module in `subsdk3`. The game supplies an OpenGL driver in `subsdk2` but the renderer uses NVN.

## Found on this game

- **Resolved.** The first shader split found no shaders. Visionaire keeps GLSL in `lua/utilities/Shader/MainShaderScript095.lua` and the version directive in `main`. [Detecting GLSL in Lua](../../../docs/reference/shaders.md#glsl-embedded-in-lua-scripts) enabled the standard Mac capture. All 31 shaders compiled for Metal (14 vertex and 17 pixel), with all bindings decoded.

## Mac testing

Build with [the NSP script](../../../scripts/build_ipa_from_nsp.py) and `--platform mac`, then run the command it prints. Press **A** at the title and autosave notice. In Book One, **From the Ashes**, select **Start Book**, confirm and choose **Yes** for the tutorial.

The Mac development host reached the Cathedral movement prompt on a fresh save and wrote `Savegames/bookmark00.dat`. The opening movies, title and tutorial rendered at 1920×1080. The game logged a codec warning for the video-only title clip `video.vv139`, but the movie decoder delivered frames and the title appeared. The host reported no missing shaders or audio underruns.

Standing still at the prompt on an Apple M6 running macOS 27.2.1, the host recorded 1,199 frames in 20 seconds (**59.95 fps**) at the game's own interval. Frame time was 16.67 ms at the median and 16.75 ms at the 95th percentile. The timing window excluded screenshot readbacks.

Movement, later chapters, save reload and iOS remain unverified.

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports **60 fps** on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main` (title, menu or intro only; gameplay remains untested).
