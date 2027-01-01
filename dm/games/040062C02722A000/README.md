# Super Meat Boy 3D (`040062C02722A000`)

Switch 2 base `v0` (display version `1.5.3`, shipped as `.nup` `v327680`). Unreal Engine 5.6.1 (`SDK MW+EpicGames+UnrealEngine-5_6_1`, `FMallocBinned3`), FMOD 2.03.09 (`SDK MW+Firelight Technologies+FMOD-2_03_09`), Bink 2, `NintendoSDK_movie`, DLSS, Nintendo SDK 20.5.21 (Ounce), and NVN2. The host loads `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk` (supplying DLSS from `subsdk1` and CUDA from `subsdk2` on the host).

**Mac Level 1 gameplay verified.** On 2026-12-26, the Mac development build (`Xcode 27.3` / `27C47`, Apple M6 16 GB, macOS 27.3, `1920×1080` native output, `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_ALIAS_SIZE=0x118000000`) booted cleanly from a fresh save through the Bink 2 intro splash, animated 3D title screen and main menu, save-slot selection (`GAME 1`), tutorial popup, World 1 Forest overworld (`WORLD 1 - THE FOREST`), and live 3D platforming in Level 1 (`EASY START`, including running, jumping, camera tracking, and meat-trail decals), with zero `[RED]` lines, zero crashes, persisted save files (`GameUserSettings.ini`, `MiscSavegame`, `SG_Achievements`, `SG_SaveSlotData_Slot0`, `Settings`), and clean audio across `audren` (`audio #0`, 8 channels), FMOD `OutputStream` (`audio #1`, 6 channels), and Bink (`audio #3`, 2 channels) with 0 underruns across 88,000 callbacks on all three streams. Resident memory settled around `2.83–3.06 GB` (`0.94–1.03 GB` GPU allocated) in World 1 and Level 1 gameplay. Later worlds and levels, Dark World, final Mac app and iOS IPA builds, and iOS device runs remain unverified.

## Frame rate

The game runs natively at 60 fps (`FrameRateLimit=60.000000`, NVN swap interval `1`), so the profile needs no `fps_target` override or game-specific patches.

Measured in the Mac development host on an Apple M6 (16 GB, macOS 27.3, `1920×1080` output, `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_ALIAS_SIZE=0x118000000`):

| Scene | Mode / sample | Reported FPS | Frame p50 / p95 | GPU p50 / p95 |
|---|---|---:|---:|---:|
| Title screen / main menu | Native 60 fps, 10 × 300-frame windows (frames 1,200–3,900) | 59.3–60.0 | 16.66–16.73 / 16.93–17.13 ms | 5.65–6.39 / 7.26–9.20 ms |
| World 1 overworld (`THE FOREST`) | Native 60 fps, 22 × 300-frame windows (frames 13,800–20,100) | 59.4–60.0 | 16.66–16.73 / 16.79–17.12 ms | 6.41–7.53 / 9.60–11.47 ms |
| Level 1 (`EASY START`, live 3D gameplay) | Native 60 fps, 17 × 300-frame windows (frames 20,700–25,800) | 59.6–60.0 | 16.66–16.72 / 16.94–17.28 ms | 6.86–7.18 / 7.92–9.81 ms |

One level-load window entering Level 1 (frame 20,400) dipped to `38.0 fps` during initial pipeline compilation, and one window when triggering meat-trail decals on movement (frame 24,300) briefly dipped to `57.3 fps` before settling back to `59.6–60.0 fps`.

## Shaders

- The Unreal shader decode extracted `24,546` shader entries from the two IoStore shader code archives (`ShaderArchive-Global` `4,588` and `ShaderArchive-SMB` `19,958`), which deduplicated to `16,803` unique NVN2 shaders (`12,424` game material shaders and `4,379` global shaders: `2,249` vertex, `11,686` pixel, `2,864` compute, `4` geometry).
- All `16,803` of `16,803` shaders translated and compiled cleanly for the Mac on chain `a0c0ae340c91` (`1,812` shadow-input, `11,322` alpha/logic-op, `2,159` pulling, and `2,249` bias-clamp side libraries; `0` translation or Metal compile failures).
- The bundled prewarm seed list (`pso_manifest.tsv.gz`, `468` pipeline lines: `392` render and `76` compute) was recorded from the Mac development boot and Level 1 playtest of 1.5.3; offline pipeline prebuild (`DM_PSO_PREBUILD=tool`) compiled `358` render bases and `76` compute pipelines in `4.5 s` (`0` failed, `0` missing shader keys).
- The game selects near-zero depth via `nvnDeviceSetDepthMode` at boot; the profile sets `depth_mode zero` so prebuilt pipeline bases match.

## Address space

- The NPDM declares 20 MiB of system resource (`sys_resource 0x1400000`). The shared SDK matcher shrinks the `AddressRegionManager` node area (`sdk+0x14df78`, `sdk+0x14e004`) to fit the profile's 5 GiB guest block (`mem_reserve 0x140000000`, `mem_alias 0x118000000`).
- The shared Unreal matchers locate the 62 GiB engine reservation (`nninitStartup` helper `main+0x242a00`, size store `main+0x242e70`, `AllocateAddressRegion` at `main+0x242e74`), `FMallocBinned3` (constructor `main+0x8d640` called at `main+0x242e94`, vtable `main+0x72a40e8`, running on a host malloc zone up to `0.50 GB` in use), and the Unreal console variables (`t.MaxFPS` at `main+0x8e33290`, `rhi.SyncInterval` at `main+0x8ce2b40`, `r.Streaming.PoolSize` at `main+0x8e29a38`).
- Under `DM_ALIAS_SIZE=0x118000000`, the host clamps Unreal's 62 GiB engine reservation to `4.06 GB` (`[mem] Unreal's engine region: 62.00 GB asked, 4.06 GB of address space, what the alias region has room for`), and mapped alias memory reached `+2.26 GB` (`1.00 GB` mapped) through World 1 and Level 1, comfortably within the profile's `4.375 GiB` (`0x118000000`) alias budget.

## Driving it on the Mac

Build the development host and Mac shaders with `scripts/build_ipa_from_nsp.py <NUP folder> --platform mac`, then run the printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). Press `A` on `START GAME`, pick `GAME 1` with `A`, confirm the tutorial prompt with `A`, push up on the left stick onto `1 EASY START`, and press `A` to enter Level 1.
