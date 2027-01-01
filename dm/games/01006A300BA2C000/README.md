# Umineko When They Cry Saku: Symphony of Catbox and Dreams (`01006A300BA2C000`)

The [profile](game.tsv) registers Switch update `1.0.3` (`v196608`) over the base NSP (`v0`). It runs on Entergram's `shin::ADV` engine with `NintendoSDK_movie` and Nintendo SDK `9.3.1`, rendering through NVN (`1920 × 1080` swapchain, upper-left window origin, default GL `near = -w` depth mode, Japanese-only `ja` language).

## What it needs

- **Module layout (`main subsdk0 sdk`)**: `subsdk0` is `NintendoSDK_movie` (`9.3.1`), which demuxes the 1080p H.264 + 48 kHz stereo AAC opening movie while the host decodes video via VideoToolbox and audio via AudioToolbox. RomFS holds two `ROM2` archives (`data.rom`, `patch.rom`) and `copyright.bmp`.
- **Memory (`mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `sys_resource 0x0`)**: `main.npdm` declares `0 MiB` of system resource (`IsVirtualAddressMemoryEnabled` is false), and `nninitStartup` requests a `3.14 GiB` heap inside the `3.25 GiB` heap region.
- **No game-specific code patches**: no `patches.py` or host overrides are needed.

## Shaders and pipelines

- **GLSLC outputs in `main`**: `shader_split.py` extracts `60` shaders (`11` vertex, `49` pixel) from `main` (`0` in RomFS). All `60/60` translated and compiled cleanly for macOS with shader chain `266fe5e2ddd4` (`0` failures).
- **Prewarm pipelines ([`pso_manifest.tsv.gz`](pso_manifest.tsv.gz))**: holds `35` render pipelines (`28` unique bases, `26` shaders), prebuilding in `0.2 s` (`0` failures). Across the opening movie, title screen, Scenario Select, 3D curtain transition, Episode 1 dialogue, Message Browser, Pause menu, and Save screen, `0` missing shaders and `0` new pipelines were recorded (`pso_user.tsv` stayed empty).

## Mac validation

Tested on 2026-12-28 on an Apple M6 (`Mac18,5`, macOS `27.3` build `26C62`, Xcode `27.3` build `27C47`, `1280 × 720` window drawable, `1920 × 1080` NVN swapchain) with `DM_LANG=ja DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1`:

- Booted cleanly from a fresh save through the 1080p opening movie (`2,140` H.264 video packets / `2,138` frames decoded via VideoToolbox at `30` pictures/s, `20.02 s` in `19.93–20.03 s`; `3,348/3,348` 48 kHz stereo AAC frames, avg `0.03 ms/packet`), title screen (`Start / Load / Config / Manual`), Scenario Select (`Episode 1: Legend of the golden witch`), 3D curtain transition, Episode 1 opening scene in Kinzo's study (Nanjo sprite expressions, crisp Japanese dialogue and furigana, alpha text box), Message Browser (`X`), Pause menu with background blur (`Y`), and Save screen.
- Rendered cleanly across `21,900` frames with **0 `[RED]` lines**, **0 `UNIMPL` calls**, **0 missing shaders**, and **0 new pipelines**.
- Audio (`audio #0`, `AudioOut` 48 kHz stereo, `240` frames/callback, plus `nn::codec::OpusDecoder` for in-game audio) ran cleanly across `72,000` device callbacks with **0 underruns** and **0.0 ms zero-padded**.
- Save data (`savedata:`) committed atomically (`SAVEDATA`, `7,172` bytes) with a live scene thumbnail and calendar timestamp (`nn::time`).
- Resident memory stayed flat during gameplay (`748 MB` resident / `358 MB` GPU at frame `12,600`, `717 MB` at `15,600`, `742 MB` at `18,600`, `742 MB` at `21,600`).
- Clean `SIGTERM` graceful exit (`rc=0`, `0.001 s`).

Run the command printed by `scripts/build_ipa_from_nsp.py --platform mac` (`DM_LANG=ja`). Press `Plus` to skip the opening movie to the title screen, `A` on **Start**, `A` on **Episode 1** to begin reading, `X` for the Message Browser, and `Y` for the Pause/Save menu.

## Frame rate

The game runs natively at 60 fps (`present interval 1`; no frame-rate patch needed). Measured windowed on an Apple M6 Mac (`1280 × 720` drawable, `1920 × 1080` swapchain, `DM_LANG=ja DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1`):

- **Opening movie (`NintendoSDK_movie`, 30 fps video)**: decoded at `30` pictures/s (`20.02 s` of pictures in `19.93–20.03 s`), presented at `60.0 fps` (`GPU p50 0.33 ms`).
- **Title screen, menus, Episode 1 gameplay, and Save screen (NVN)**: locked **60.0 fps** across `21,900` frames (`frame time p50 16.67 ms`, `p95 16.69–16.71 ms`; `NVN submit+present p50 0.10–0.16 ms`; `GPU p50 0.28–0.68 ms`, `p95 0.28–0.81 ms`; steady display-link windows `300/300` ticks, `0` empty ticks, `0` dropped frames; CPU energy `0.24 W`).

## Open

- Final Mac app (`--platform mac-app`) and iOS IPA (`--platform ios`) builds were skipped.
- Later episodes, standalone base (`v0`), and iOS runtime remain unverified.
