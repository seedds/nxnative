# GO VACATION (`0100C1800A9B6000`)

The [profile](game.tsv) registers Switch base `1.0.0` (`v0`). It uses Bandai Namco Studios' engine with NintendoWare (`Atk`, `Font`, `G3d`, `Ui2d`, `Vfx`), Havok, Nintendo SDK `3.7.0`, and NVN. `subsdk0` is `GLSLC` and `subsdk1` is `NintendoSDK_movie`.

## What it needs

- **Address space**: `main.npdm` declares `0 MB` of system resource (`sys_resource 0x0`). The game allocates a `3.11 GB` heap in the `3.25 GB` heap region (`mem_reserve 0x100000000`).
- **Graphics**: uses NVN's default GL depth mode (`near = -w`) and lower-left window origin (`nvnDeviceSetWindowOriginMode`). No game-specific code patches or host overrides are needed.
- **Native frame rate**: runs at 60 fps (`present interval 1`) in menus, the title screen, and attract movies, and switches to 30 fps (`present interval 2`) in Marine Resort gameplay. No frame-rate override is configured.

## Shaders

`shader_split.py` extracts `9,981` unique shader stages (14 compute, 1 geometry, 7,247 pixel, 2,719 vertex: 8,381 from `Shaders/`, 765 from `DISC.DAT`, 549 from `Bec/`, 130 from `SHD/SHD.DAT`, 116 from `RIZ/RIZ.DAT`, and 40 from `main`) and `28,585` variation pairs in `16 s`. With Apple Metal `32023.928` (`metalfe-32023.928.1`) and shader chain `4d893c1265da`, `dmsh_build.py` compiled all `9,981` of `9,981` Mac shader libraries with zero failures, zero undecoded bindings, and zero unfillable driver-bank reads (`31,525` bounded uniform slots across `9,872` shaders in `cb_extent.tsv`). [pso_manifest.tsv.gz](pso_manifest.tsv.gz) holds `565` prewarm rows (`561` existing inbox captures from `1.0.0` plus `4` recorded during the Mac playtest).

## Mac validation

Tested on 2026-12-23 on an Apple M4 Pro (`Mac16,7`, 48 GB, macOS `27.3.1` build `26C91`, Xcode `27.3` build `27C47`, `1280 × 720` swapchain) with `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1`:

- Booted cleanly through the Bandai Namco logo, Joy-Con strap screen, 3D Kawawii Island title screen, three 1280×720 H.264/AAC attract movies (`1,550`, `602`, and `2,443` frames at `30 fps`, `20.00 s` of pictures in `19.62 s`), Single-Player mode, Avatar registration, Lily's introduction, and free-roaming 3D gameplay in Marine Resort (left-stick movement around the plaza and fountain).
- Transactional save data (`save:`) created, committed (`animal0..47.bin` and player profile), and reloaded cleanly back into Marine Resort on a second boot.
- Zero `[RED]` lines, zero `UNIMPL` calls, zero missing shaders (`DM_NVN_SHDUMP` empty), and zero crashes across the final 95-second Marine Resort run and 5-minute attract-movie run.
- Frame rate: **59.8–60.0 fps** on the title screen, menus, and attract movies (`frame time p50 16.66–16.68 ms`, `GPU p50 0.67–2.19 ms`), and **29.9–30.0 fps** in Marine Resort 3D gameplay (`1,260–1,631` draws/frame, `frame time p50 33.35–33.40 ms`, `GPU p50 3.47–3.65 ms`).
- Audio: 48 kHz stereo via `AudioRenderer` (SDK 3/4 DeviceSink ID `0xf`) ran with `0` underruns (`0.0 ms` zero-padded) across `18,000` device callbacks in the Marine Resort run (and `0` underruns across `16,000` movie `AudioOut` callbacks).
- Memory settled at `2,950–2,960 MB` resident (`655–680 MB` GPU allocated) in Marine Resort and remained flat across 1,200+ frames.

On the Mac keyboard (`J` = A, `K` = B, `Q` + `E` = L + R, arrows / WASD = left stick), wait for the Joy-Con strap screen to clear to the title screen, press `L + R`, choose **Single-Player**, select **(New Registration)**, move right to **Avatar** (the host's Mii database has no user-created Miis by default), and confirm with `A` to enter Marine Resort.

Other resorts (City, Snow, Mountain), minigames, multiplayer, and iOS remain untested.

## Found on this game

- [SDK 3 `movie::Decoder::GetOutputBuffer` ignores `Buffer::Capacity()`](../../../docs/reference/movies.md#sdk-3-moviedecodergetoutputbuffer-ignores-buffercapacity): GO VACATION allocates the full `GetOutputBufferSize()` NV12 buffer (`1,382,400` bytes) but passes `width × height` (`921,600`) to `Buffer::SetDataAndCapacity`.
- [Bandai Namco sector-aligned `.DAT` archives](../../../docs/reference/shaders.md#bandai-namco-sector-aligned-dat-archives): `DISC.DAT`, `RIZ/RIZ.DAT`, and `SHD/SHD.DAT` store right-aligned zlib-compressed entries indexed by 40-byte sector tables in `main`, adding `871` shaders (including the 4 Marine Resort VFX shaders missing before).
