# FANTASY LIFE i: The Girl Who Steals Time (`0100755017EE0000`)

Update `v786432` displays version 2.1.2 over the base package (`v0`). The game uses Unreal Engine 5, Nintendo SDK 18.3.7, NVN 55.15, CRIWARE audio and movies, and Epic Online Services / KITT (`nro/EOSSDK-Switch-Shipping.nro` and four `kitt*` NROs registered by `.nrr` files). The [profile](game.tsv) loads `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk`.

## Memory

The NPDM declares 80 MiB of system resource (`sys_resource 0x5000000`). The shared [SDK address-region cuts](../../../docs/reference/memory.md#the-sdks-address-region-node-area) match `sdk` automatically (`AddressRegionManager` node area 1 GiB → 62 MiB and 2 MiB large-region alignment). The shared [Unreal engine-region gate](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options) scales the 62 GiB `nninitStartup` reservation down to the 4.06 GiB available in the 4.375 GiB alias region, and the shared [Unreal allocator rule](../../../docs/reference/memory.md#unreals-fmallocbinned3-replaced-by-the-host-allocator) runs `FMallocBinned3` on a host malloc zone.

Under `DM_ALIAS_SIZE=0x118000000` (unentitled iPhone alias ceiling), alias reach peaked at `+2.79 GiB` (30 fps run) and `+2.76 GiB` (60 fps run), with `1.00–1.01 GiB` mapped of the `3.21 GiB` application pool and up to `1.00 GiB` in use on the host Unreal heap.

## Shaders

All 17,399 unique NVN stages (2,471 vertex, 9,937 pixel, 4,987 compute, 4 geometry) extract from the Unreal IoStore / pak containers using the game's own Oodle decoder and compile cleanly for the Mac development host with shader chain `392958dc9115` (0 failures, 0 lost accesses). The game sets `nvnDeviceSetDepthMode` with `near = 0`, recorded as `depth_mode zero` so offline pipeline bases use `main0_z`. The prewarm seed list in `pso_manifest.tsv.gz` prebuilds 2,161 lines (926 render pipelines / 851 bases and 1,200 compute pipelines, 0 failed) in 22.3 s.

## Frame rate

Native Switch timing targets 30 fps (`t.MaxFPS 30`, `rhi.SyncInterval 2`, and `GEngine->FixedFrameRate 30` during the 3D opening sequence). The profile sets `fps_target 60`. The shared [Unreal frame-rate control](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name) locates `t.MaxFPS` (`main+0xafa0928`), `rhi.SyncInterval` (`main+0xae61c68`), and `UEngine::FixedFrameRate` (`[main+0xaf9f3e0]+0xaa8`) by name/reflection and raises them to 60 fps and interval 1. `DM_FPS_TARGET=0` (or `30`) restores native 30 fps pacing.

In a matched 26-second `DM_NVN_REGLUM` boot trace through the splash/logo sequence to the Auto-Saving screen (`DM_FPS_TARGET=0` vs `DM_FPS_TARGET=60`, `DM_ALIAS_SIZE=0x118000000`), displayed rate rose from **30.0 fps** (frame time p50 33.33 ms, p95 34.04 ms) to **59.8–60.0 fps** (frame time p50 16.66–16.72 ms, p95 16.87–16.94 ms) at a fitted playback-speed ratio of **1.000** (correlation 0.994 across the unskipped logo transitions). Both runs logged zero `[RED]` diagnostics.

## Mac testing

Tested on an Apple M4 Pro MacBook Pro running macOS 27.2.1 (26B131) with Xcode 27.2 (27B52) at a 2560×1440 drawable (`1920×1080` game swap chain) with `DM_WINDOW=1 DM_METAL_HUD=1 DM_AUDIO=1 DM_ALIAS_SIZE=0x118000000`:

- **Native 30 fps (`DM_FPS_TARGET=0`):** Booted cleanly from a fresh save through Language Settings, LEVEL-5/middleware logos, Title Screen (`Ver.2.1.2`), Update Announcement, New Game, software keyboard avatar name entry (`DM_KBD=Hero`), 3D Avatar Creator, Opening Narration, and the 3D opening ship cutscene across 19,800+ frames. Zero `[RED]` diagnostics, zero audio underruns across 66 callback reports, and 4 atomic save commits. Settled menus ran at **30.0 fps** (frame time p50 33.33–33.39 ms, NVN submit+present p50 0.45–0.63 ms, GPU p50 2.98–3.41 ms); the 3D opening scene ran at **29.8–30.0 fps** (frame time p50 33.33–33.42 ms, NVN submit+present p50 0.75–1.47 ms, GPU p50 4.87–7.71 ms, footprint ~4,235–4,382 MiB).
- **Default 60 fps (`fps_target 60`):** Ran from Auto-Saving through Title Screen, New Game, Avatar Creator, Opening Narration, and the 3D opening ship cutscene across 20,400+ frames with zero `[RED]` diagnostics and zero audio underruns across 34 callback reports. Settled menus ran at **59.8–59.9 fps** (frame time p50 16.67–16.71 ms, p95 16.96–17.04 ms, NVN submit+present p50 0.58–0.62 ms, GPU p50 3.05–3.07 ms); the 3D opening ship scene ran at **59.4–60.0 fps** (frame time p50 16.66–16.72 ms, p95 16.85–17.32 ms, NVN submit+present p50 0.65–1.33 ms, GPU p50 5.72–7.54 ms, footprint ~4,278–4,342 MiB).

## Running on the Mac

Run [`scripts/build_ipa_from_nsp.py`](../../../scripts/build_ipa_from_nsp.py) with `--platform mac` on the NSP folder, then start the printed launch command with `DM_WINDOW=1 DM_METAL_HUD=1 DM_AUDIO=1`. On a fresh save, confirm Language Settings (`Down`, `Down`, `A`, then `A` on OK), press `A` at the title screen, dismiss the update notice with `B`, select **New Game** (`A`), enter a name (`DM_KBD=<name>` or the native input box), press `Plus` → `Up` → `A` to start.

## Open

- Free exploration, combat/Life switching, multiplayer/EOS features, save reload past the opening sequence, the base package alone (`v0`), final Mac app and iOS IPA builds, and on-device iOS testing remain untested.
