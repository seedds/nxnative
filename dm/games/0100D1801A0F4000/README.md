# Risk of Rain Returns (`0100D1801A0F4000`)

The Mac development host runs Switch update **1.0.5** (`v196608`) from the opening movie and title menu into Desolate Forest (Ground Zero). The game uses **GameMaker Studio 2** (`game.win`, `FORM/GEN8`) and Nintendo SDK **15.3.2**.

## What it needs

| Profile input | Why |
|---|---|
| `modules main subsdk1 sdk` | The runner creates an OpenGL ES context through EGL. The host supplies EGL and OpenGL on Metal, so NVIDIA's OpenGL driver in `subsdk0` stays unloaded. `subsdk1` supplies NintendoSDK_movie. |
| `romfs_marker game.win` | The RomFS contains the runner's data, Ogg audio, MP4 movies and a registered extension (`nro/RORRNXExt.nro`). The standard packer collects and rewrites the extension, which the game loads at boot. |
| `sys_resource 0x0` | The NPDM declares no system resource. The runner requests a 3.14 GiB heap in the host's 3.25 GiB heap region. |
| [`gl_capture.tsv`](gl_capture.tsv) | The runner assembles its GLSL at boot. The packer captures 84 stages (33 vertex, 51 fragment) and translates them into one Mac Metal library with `gl_shaders.py`. |

## Mac check

On an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2), the development build drew its first frame in 1.8 s. The opening movie, menus and tutorial rendered with the offline shader library at the game's 1920×1080 docked size. Standing in Desolate Forest (Ground Zero), the Metal display link recorded **59.95 fps** (3,600 presents over 60.049 s, zero frames dropped by merging). The audio output reported zero underruns in its recorded callback intervals. Footprint settled at 1,453–1,457 MiB with 492 MiB of Metal allocations.

In the Mac window, use J (A) to confirm and WASD to move. Skip the intro, choose **Start Single Player**, then accept the tutorial to reach Ground Zero. [The smoke route](smoke.tsv) repeats those steps from a fresh save. Declining the tutorial also reached the regular single-player survivor selection.

## Found on this game

- [GL window surfaces zero-initialized at creation](../../../docs/reference/rendering.md#gl-window-surfaces-zero-initialized-at-creation)

## Open

- Two startup warnings had no observed gameplay effect. The runner calls `glDisable(GL_DITHER)`, which matches how the Metal GL backend already draws. The host also discarded a signal for an unbound system event. [Service-event producers follow the binding lifetime](../../../docs/reference/threads.md#service-event-producers-follow-the-binding-lifetime)
- The base build, later stages, multiplayer and iOS remain unverified. Final Mac and iOS packages were skipped.
