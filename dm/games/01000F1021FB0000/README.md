# DRAGON QUEST MONSTERS: The Withered World (`01000F1021FB0000`)

Switch update 1.0.1 (`v65536`) uses Unreal Engine 5, Nintendo SDK 21.4.4, NVN and CRIWARE. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## Build and boot

The game keeps its shaders in two encrypted IoStore libraries. The NSP script decoded 26,828 shader records and compiled all 26,397 unique shaders for the Mac development build. The full extraction also produced images for the 20 supplied add-on packages.

The NPDM declares 20 MiB of system resource. The 15-second diagnostic boot saw the game map 0.47 GiB within the first 1.53 GiB of Unreal's 62 GiB region. With the profile's 4.375 GiB alias size, the shared Unreal region gate would give the engine 4.06 GiB. The game sets NVN near depth to zero.

All 414 vertex shaders with dynamic buffer-texture arrays use the separate texture slots 0–10 and sampler slots 0–3 in c2, which the translator proves per shader for the host's slot-array bindings. See [Texture slots picked at run time](../../../docs/reference/shaders.md#texture-slots-picked-at-run-time).

## Mac playtest

The development host reached the title, name entry, the VP9 opening movie, character selection and Fluffy's dialogue in the first canyon. The game recognized the supplied add-ons at the title screen. The tests used a visible window with the Metal HUD and isolated saves. They exercised four dynamic buffer-texture shaders and logged no crash, missing shader or `[RED]` line.

On first launch, select English, choose Yes and dismiss the autosave notice. Press + to dismiss the add-on list. Start a new game, confirm the name and use + to confirm the default settings. Hold Y to skip the opening narration and canyon cutscenes, then select a character and confirm the choice.

## Frame rate

The profile defaults to 60 fps. The shared Unreal limiter sets both thread copies of `t.MaxFPS` to 60 and `rhi.SyncInterval` to one display tick. The rewriter found both names in the 1.0.0 and 1.0.1 executables at different addresses. The launcher's **Frame rate** setting offers 30 fps. Direct host runs can select the game's original timing with `DM_FPS_TARGET=0`. [Shared Unreal frame limiter](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name)

The 1.0.1 development build resumed the same canyon autosave and took a short walk at each rate. Both walks ended at the same spot by visual comparison. The engine had fixed frame stepping disabled. Both runs exited cleanly with no `[RED]` lines. Each measurement covers 10 seconds of standing still after the walk, using the host's game frame counter.

| Timing | Game fps | Median frame time | 95th percentile |
| --- | ---: | ---: | ---: |
| Stock (`DM_FPS_TARGET=0`) | 30.0 | 33.35 ms | 34.13 ms |
| 60 fps (`DM_FPS_TARGET=60`) | 59.9 | 16.66 ms | 16.99 ms |

The test ran on an Apple M6 Mac with macOS 27.2.1. The game output was 1920 × 1080 in a 1280 × 720 window drawable. The development host was based on `041c0d837` with shader chain `70e34f20fce1`. Its shaders were compiled with Xcode 27.2 (Metal 32023.922) using `--allow-other-metal` because that checkout's lock had no Metal compiler fingerprint.

## Found on this game

- [Encrypted IoStore shader libraries](../../../docs/reference/shaders.md#encrypted-iostore-shader-libraries).

## Open

- Runtime validation of 1.0.0, combat, later areas, add-on gameplay and iPhone testing remain open. Final Mac and iOS builds were skipped.
