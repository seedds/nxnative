# The Case of the Golden Idol (`0100D1C01B5B6000`)

The [profile](game.tsv) registers Switch update 1.0.4 (`v262144`) over the base NSP. Godot 3.5 (`78793b2e3`) reads `project.pck` and uses Nintendo SDK 14.3.1. The host supplies EGL and OpenGL ES 3.0, so only `main` and `sdk` load. The NPDM declares no system resource. The 3.14 GiB startup heap fits the 3.25 GiB heap region.

## Found on this game

- [GLSL ES helper names and explicit texture levels](../../../docs/reference/shaders.md#glsl-es-helper-names-and-explicit-texture-levels) resolved the blank screen. All six vertex and seven fragment stages in the [capture list](gl_capture.tsv) compile for Mac. The prologue used the same set as startup.
- [GL attribute names sharing locations](../../../docs/reference/rendering.md#gl-attribute-names-sharing-locations) resolved the binding warning during shader setup.
- The only remaining red line is the expected [44.1 kHz AudioOut refusal](../../../docs/reference/audio.md#an-audioout-opened-at-a-rate-other-than-48-khz) at `main+0x906c`. Godot opens the default stereo output at `main+0x9088` and starts it at 48 kHz. The first 30,000 device callbacks had zero underruns. Godot also warns about a missing GLES3 shader compilation setting while using its GLES2 renderer.

## Mac verification

Use [the NSP script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac` and run the printed command. Press A (J on the default keyboard map) on the controls screen, on **New Game** and after the prologue title finishes appearing. In **An Abrupt Termination of Contract**, move the pointer with the left stick (WASD), then press A over the bags beside the tent to inspect their contents. X switches between Exploring and Thinking.

The windowed development run used a fresh save and the profile's 256 MiB alias region. It reached both panels, opened the bags, committed the save and exited cleanly after 160 seconds with no missing shaders or dropped draws. Both DLC entitlements appeared. Later cases, DLC gameplay, save reload, the standalone base game and iOS are unverified. Final Mac and iOS packages were skipped.

## Frame rate

Apple M6, macOS 27.2.1 (26B131), Xcode 27.2 (27B52), 1920 × 1080 game image and 2560 × 1440 drawable, with audio and Metal HUD enabled. The host logged **59.8 FPS** in the prologue while Exploring (1,200 EGL swaps in 20.084 seconds, frames 2,700–3,900) and **59.8 FPS** at the main menu (300 swaps in 5.017 seconds). The display link reported zero merged frames.
