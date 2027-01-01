# The Adventures of Elliot: The Millennium Tales (`0400B6302227E000`)

Switch 2 update `v196608` (the NUP carries no display-version metadata; inbox prewarm captures report `1.0`). Unreal Engine 5.6, CRIWARE (`CRI Base` / `Mana`), `NintendoSDK_movie`, Nintendo SDK 20.5.17 (Ounce), and NVN2. The host loads `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk`, and mounts the two supplied license-only add-ons (`0400B6302227F001` and `0400B6302227F002`, indices 1 and 2).

**Mac opening and Eastern Hucarea gameplay verified.** On 2026-12-11, the Mac development build (`Xcode 27.2` / `27B52`, Apple M6 Mac mini 16 GB, macOS 27.2.1, `1920×1080` game output in a `1280×720` window drawable) booted cleanly from a fresh save through the autosave notice, the title screen, difficulty selection, the opening movie, the throne-room and outdoor prologue cutscenes, and live player control in Eastern Hucarea (movement, HUD, and transactional autosave commit of `Game0` and `System`), with zero `[RED]` lines, zero crashes, and zero underruns on both audio outputs (`audio #1` stereo and `audio #2` 6-channel, 258,000 callbacks each). Resident memory settled around `6.14–6.39 GB` (`6,211 MB` resident and `3,298 MB` GPU allocated at frame 75,900; one macOS memory-pressure `warn` event occurred during the outdoor transition with zero critical events and zero trims, and memory stayed flat afterward). Combat, later zones, save reload, final Mac app and iOS IPA builds, and iOS device runs remain unverified.

## Frame rate

Measured in the Mac development host on an Apple M6 Mac mini (16 GB, macOS 27.2.1, `1920×1080` game output, `DM_WINDOW=1 DM_METAL_HUD=1 DM_AUDIO=1`, native 60 FPS pacing with present interval 1 and no frame-rate patch):

| Scene | Sample | Reported FPS | Frame p50 / p95 | GPU p50 / p95 | Merged drops |
|---|---|---:|---:|---:|---:|
| Title screen | 4 × 300-frame windows (frames 6,301–7,500) | 60.0 | 16.64–16.68 / 17.14–17.35 ms | 3.58–3.66 / 4.21–4.47 ms | 0 |
| Eastern Hucarea (standing still) | 8 × 300-frame windows (frames 75,001–77,400, ~40 s) | 59.8–60.0 (mean 59.93) | 16.66–16.69 / 17.13–17.29 ms | 9.84–10.01 / 10.31–10.75 ms | 0 |

## Shaders

- The Unreal shader decode extracted `101,934` shaders from the IoStore shader code archives (`97,357` in `ShaderArchive-Elliot-SF_GLSL_SWITCH2-SP_GLSL_SWITCH2.ushaderbytecode` and `4,577` in `ShaderArchive-Global-SF_GLSL_SWITCH2-SP_GLSL_SWITCH2.ushaderbytecode`), splitting into `51,501` unique shaders (`8,875` vertex, `35,662` pixel, `6,960` compute, `4` geometry).
- All `51,501` shaders translated and compiled cleanly for the Mac (`51,500` shader libraries, `0` failures), and offline pipeline prebuild finished in `42 s`.
- The bundled inbox prewarm list (`pso_manifest.tsv.gz`) prewarmed `3,176` lines (`3,283` shaders, `2,295` render pipelines, `881` compute pipelines) in `6.55 s` with `0` shader keys missing from the shader map; only `2` additional render pipelines were recorded during the opening run.
- The game selects near-zero depth via `nvnDeviceSetDepthMode` at boot; the profile sets `depth_mode zero` so prebuilt pipeline bases match.

## Address space

- The NPDM declares 64 MiB of system resource (`sys_resource 0x4000000`). The shared SDK matcher shrinks the `AddressRegionManager` node area to 62 MiB (`sdk+0x14df18`, `sdk+0x14dfa4`).
- The shared Unreal matchers locate the 62 GiB engine reservation (`main+0x13cac`, returning to `main+0x13cb4`), `FMallocBinned3` (constructor `main+0xafda0` called at `main+0x13cd0`, vtable `main+0x6b85ae8`, running on a host malloc zone up to `2.00 GB` in use), and the frame-rate console variables (`t.MaxFPS`, `rhi.SyncInterval`, `GEngine->FixedFrameRate`).
- On the Mac host's 128 GiB alias region, mapped alias memory reached `+3.75 GB` during the opening and Eastern Hucarea gameplay, within the profile's `4.375 GiB` (`0x118000000`) alias budget.

## Driving it on the Mac

Build the development host and Mac shaders with `scripts/build_ipa_from_nsp.py <NUP folder> --platform mac`, then run the printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). Dismiss the autosave notice (`A`), press any button on the title screen (`A`), select New Game (`A`) and difficulty (`A`), hold `+` to skip the opening movie, advance through the throne-room and outdoor prologue dialogue (`A`), and close the two-page tutorial card (`Right`, `B`) to reach player control in Eastern Hucarea.

## Found on this game

- [Corrupted textures after more than 64 texture stores in one command buffer](../../../docs/reference/nvn-objects.md#corrupted-textures-after-more-than-64-texture-stores-in-one-command-buffer): UE5.6 mip streaming writes up to 315–394 texture storages in one command buffer, overflowing `gsb_hold`'s old 64-slot limit and suppressing CPU re-uploads before texture copies ([#4394](https://github.com/seedds/nxnative/issues/4394)).
