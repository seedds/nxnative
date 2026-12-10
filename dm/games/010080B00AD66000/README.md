# Undertale (`010080B00AD66000`)

Switch update **1.11** (`v131072`) uses the GameMaker runner (`game.win`, `FORM/GEN8`) and Nintendo SDK **4.5.0**. It imports EGL and GL directly and opens an OpenGL ES 3.0 context. The host supplies those imports through its Metal backend.

## What it needs

| Profile input | Why |
|---|---|
| `modules main subsdk1 sdk` | `subsdk1` supplies NintendoSDK_movie. The host supplies the graphics imports, so NVIDIA's driver in `subsdk0` stays unloaded. |
| `romfs_marker game.win` | The RomFS holds the runner's data and Ogg audio. |
| `sys_resource 0x0` | The NPDM declares no system resource. Startup fits its 3.14 GiB heap in the 3.25 GiB heap region. |
| [`gl_capture.tsv`](gl_capture.tsv) | The runner compiles 24 vertex and 24 fragment stages at startup. The packer captures their GLSL and translates it into one Metal library. The stages are captured before the local-user picker. |

## Frame rate

The profile defaults to **60 fps**. The GameMaker runner uses one rate for its clock and its draws. At 60 the intro and other frame-counted events advance about twice as fast. Select **30 fps** in the launcher or set `DM_FPS_TARGET=30` before starting the game to restore original timing.

[`patches.py`](patches.py) matches the runner's complete GEN8 reader and its callees. At 60 it changes a startup rate of 30 to 60 before the reader caches it and sets the runner's clock. The same fingerprint finds one reader in 1.09 and 1.11.

## Mac check

On an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2), the original 30 fps development run drew the intro, title, name entry and the first room from a fresh save using the offline shader library. Standing still in the first room, it presented **29.98 fps** (600 frames in 20.014 s, zero merged-frame drops) at the game's 1920×1080 docked size. The host committed the initial save files, and Core Audio reported zero underruns during the run.

With the new default on the same Mac, the first room presented **60.01 fps** (300 frames in 4.999 s, zero merged-frame drops during the sample). The 30 fps override presented **29.90 fps** during the intro (300 frames in 10.034 s), and the intro reached the same pictures at the original pace.

Select the local user when prompted. Use J (A) to advance and confirm, and WASD or the arrow keys to navigate. The windowless shader capture cancels the picker after it has collected all 48 stages.

Two startup diagnostics had no observed effect on the opening. The runner disables dithering, which the GL backend already leaves off. The host also skipped a signal to a destroyed system event. [Service-event producers follow the binding lifetime](../../../docs/reference/threads.md#service-event-producers-follow-the-binding-lifetime)

## Open

The base version (1.09) has only been checked offline. Later gameplay and iOS remain unverified. Final Mac and iOS packaging was skipped.
