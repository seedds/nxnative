# eFootball Kick-Off! (`0400984020BE8000`)

Switch 2 base `v0` (the NUP carries no display-version metadata; inbox prewarm captures report `1.0`). Unreal Engine 5.4.2, CRIWARE (`CRI Atom` / `File System` / `Mana` / `Movie`), Nintendo SDK 20.5.24 (Ounce), and NVN2. The host loads `main`, `subsdk2` (`NintendoSDK_movie`), and `sdk`, and mounts the supplied license-only add-on (`0400984020BE9001`, index 1).

**Mac opening and training pitch verified.** On 2026-12-10, the Mac development build (`Xcode 27.2`, Apple M6 Mac mini 16 GB, macOS 27.2.1, `1920×1080` game output with MetalFX temporal upscaling from `1400×788` substituting for DLSS) booted through language selection, the title screen, the embedded 1536×864 VP9 tutorial video (`NintendoSDK_movie` via `libvpx`), and live 3D training pitch gameplay with Castolo, with zero `[RED]` lines, zero crashes, and zero underruns on the primary stereo output (`audio #1`, 16,000 callbacks). Resident memory settled around `5.84 GB` (`3.82 GB` GPU allocated) with no growth across steady frames. A full 11v11 match, save persistence after skipping/completing the tutorial, final Mac app and iOS IPA builds, and iOS device runs remain unverified.

## Frame rate

Measured in the Mac development host on an Apple M6 Mac mini (16 GB, macOS 27.2.1, `1920×1080` output, `DM_WINDOW=1 DM_METAL_HUD=1 DM_AUDIO=1`, native 60 FPS pacing with no frame-rate patch):

| Scene | Window | Submitted FPS | Displayed FPS | Frame p50 / p95 | GPU p50 / p95 |
|---|---|---:|---:|---:|---:|
| Title screen / opening | 20.1 s (1,201 frames) | 59.82 | 59.82 | 16.69 / 17.08 ms | 6.39 / 7.01 ms |
| 3D training pitch (standing still) | 14.3 s (844 frames) | 59.16 | 59.16 | 16.67 / 17.47 ms | 6.45 / 7.44 ms |

## Shaders

- The shader split decoded the Unreal shader code archives through the game's Oodle decoder and extracted `19,415` shaders (`3,614` compute, `4` geometry, `11,655` pixel, `4,142` vertex).
- All `19,415` shaders translated and compiled cleanly into `19,414` Mac shader libraries (`0` failures; `2,533` shadow-input, `10,521` alpha/logic-op, and `4,078` pulling side libraries), and pipeline prebuild completed cleanly in 8 s.
- The game calls `nvnDeviceSetDepthMode` with near = 0 at boot; the profile sets `depth_mode zero` so prebuilt pipeline bases match.

## Address space

- The NPDM declares 80 MiB of system resource (`sys_resource 0x5000000`). The shared SDK matcher shrinks the `AddressRegionManager` node area to 62 MiB (`sdk+0x14df78`, `sdk+0x14e004`).
- The shared Unreal matchers locate the 62 GiB engine reservation (`main+0x2133ec` in `nninitStartup`'s `0x212f80`), `FMallocBinned3` (constructor `main+0x7c6e0`, vtable `main+0xa089660`, running on a host malloc zone up to `1.01 GB` in use), and the frame-rate console variables (`t.MaxFPS`, `rhi.SyncInterval`, `r.Streaming.PoolSize`, `UEngine::FixedFrameRate`).
- On the Mac host's 128 GiB alias region, mapped alias memory reached `2.25 GB` up to `+3.25 GB` during the title and training pitch runs, within the profile's `4.375 GiB` (`0x118000000`) alias budget.

## Driving it on the Mac

Build the development host and Mac shaders with `scripts/build_ipa_from_nsp.py <game folder> --platform mac`, then run the printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). Confirm Text Language (`A`), press Start on the title screen (`A`), and dismiss the Easy Controls tutorial prompt (`A`) to reach the 3D training pitch (`+` skips the tutorial).
