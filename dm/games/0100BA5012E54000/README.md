# Quake (`0100BA5012E54000`)

Switch update 1.9 (`v589824`), SDK 20.5.28, Nightdive's KEX Engine. The game uses NVN 55.15. The base campaign lives in `id1/`, with shared assets in `QuakeEX.kpf`.

## What it needs

- The survey sees Vulkan and OpenGL symbols. After extraction the packer recognizes the NVN shaders in `switch.kpf`. All 77 shader keys compiled for Mac (15 vertex, 60 pixel, 2 compute).
- Load `main subsdk2 sdk` for the game, GLSLC and Nintendo SDK. The host covers the imports from the two omitted graphics drivers. The rewriter also picks up the registered `nro/Party.nro`.
- The 3 GiB heap region fits the game's 2.91 GiB startup request. The NPDM declares zero system resource memory.
- The game sets an upper-left window origin and zero-to-one depth. `depth_mode zero` selects the same vertex entry for offline pipeline preparation. The prewarm list covers boot, the first demo, menus and the campaign opening (22 render pipelines and one compute pipeline).

## Mac verification

Windowed development host on Apple M6, macOS 27.2.1, Metal HUD enabled. Press A during the demo, complete the first-run accessibility prompt, then choose Single Player, New Game and Quake. The Introduction map (`start`) rendered the hall and HUD. Plus opened the pause menu and Save Game wrote a save slot. The audio trace contained non-silent stereo samples.

At the default frame rate, standing still in Introduction averaged **59.9 fps** (898 frames in 15 seconds, median 16.69 ms, no dropped presents). This sample excludes loading and the pause menu.

The first built-in demo averaged **59.8 fps** with the recorded pipelines loaded (2,393 frames, one dropped present, seconds 15–55 from launch). The recording run averaged 59.5 fps over the same window with 70 dropped presents, 63 of them in seconds 42–44. That burst did not recur. The runs also differed in screenshot and audio capture, so the cause is unknown. Neither run logged a crash, a missing shader or a `[RED]` line.

The game reported an offline connection and failed to obtain a Nintendo account token. Single-player continued. Save reload, later levels, expansions, multiplayer, the stand-alone base version and iOS are untested. Final Mac and iOS packaging was skipped.
