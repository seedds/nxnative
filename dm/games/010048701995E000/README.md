# Luigi's Mansion 2 HD (`010048701995E000`)

Base 1.0.0 (`v0`), SDK 16.2.4. Next Level Games' engine, 32-bit ARM translated ahead of time. The game uses NVN at 1920×1080. The profile loads `main`, `subsdk0` (GLSLC), `subsdk1` (NintendoSDK movie) and `sdk`. No game code patches.

## Frame rate

The game requests present interval 2 (30 fps at 60 Hz). The profile sets `present_interval display` and `fps_target 60` to present every tick. Select 30 fps in the launcher or set `DM_FPS_TARGET=30` to restore the original cadence. This choice applies across builds of this game. Interval 2 alone cannot tell the host whether another game counts frames, and Luigi's Mansion 3 also has a separate engine limiter.

On the M4 Pro, the A-1 arrival sequence from the first exterior draw to the transition into gameplay took 24.00 s at 30 fps (711 frame intervals) and 23.83 s at 60 (1,421). The runtime overrides used for the comparison select the same presentation path as the profile. With the window, Metal HUD and audio enabled, standing outside Gloomy Manor at 1080p averaged 59.7 fps over 40 s including screenshot stalls (frames 6600–9000). The final 13.3 s without captures held 60.0 fps. No audio underruns or runtime red lines occurred.

## Found on this game

- **Resolved.** The notification thread at `main+0x6be708` called the SDK's blocking pop, which aborted in `TryWaitSystemEvent` before the first frame. See [the notification queue](../../../docs/reference/threads.md#the-oe-notification-event-and-its-queue).
- **Resolved.** The mixer reached unsupported `VFMA.F32`, `VCVT.S32.F32 #15` and `VLD2.16` instructions at `main+0x775724`, `+0x78d6a0` and `+0x777b64`. Reloading the save also reached `VLD4.16` at `+0x777efc`. See [vector audio operations](../../../docs/reference/rewriter.md#vector-audio-operations).
- **Resolved.** The archive at `materials/material_new.dict` indexes 491 programs in the matching `.data` file. The [HSOG reader](../../../docs/reference/shaders.md#next-level-games-hsog-programs) extracts 985 stages across 491 vertex/pixel pairs, three of them with a geometry shader. The GLSLC boot probe captured no runtime compilations. All 112 observed shader code and control pairs matched the archive.

## Mac verification

The M4 Pro development host reached the title screen, created a save, loaded it on a later boot and entered A-1, Poltergust 5000. Press A to start, choose the first file and confirm Gloomy Manor and A-1. Use A through the briefing and Plus to skip when offered.

At the original 30 fps setting, the windowed run with audio and Metal HUD averaged 29.8 fps over 3,600 positive on-screen intervals including the menus and opening scenes. Outside Gloomy Manor, standing still with the flashlight and minimap visible, frames 3538–3598 held 30.0 fps (33.33 ms). Including the two screenshot stalls at 3537 and 3599 gives 28.5 fps. This is a two-second sample. No runtime red lines or audio underruns occurred in the verified run. Combat, later rooms, online play and iOS remain untested.

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports **60 fps** on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main` (title, menu or intro only; gameplay remains untested).
