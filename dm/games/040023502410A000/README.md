# Cronos: The New Dawn (`040023502410A000`)

Switch 2 update `v655360` (no NACP display version in the `.nup`; in-game version `0629_1846_v10-416154`). Unreal Engine 5 (5.5 / 5.6 `FMallocBinned3`), Wwise, Bink 2, Oodle, DLSS, `NintendoSDK_movie`, Nintendo SDK 20.5.7 (Ounce), and NVN2. The host loads `main`, `subsdk2` (`NintendoSDK_movie`), and `sdk` (supplying DLSS from `subsdk0` via MetalFX and CUDA / libc from `subsdk1` on the host), and mounts the supplied license-only add-on (`040023502410B001`, index 1).

**Mac opening, calibration sequence, and third-person gameplay verified.** On 2026-12-22, the Mac development build (`Xcode 27.3` / `27C47`, Apple M6 16 GB, macOS 27.3, `1920×1080` game output with MetalFX temporal upscaling from `1400×788` substituting for DLSS) booted cleanly from a fresh save through the intro warnings, title screen, EULA scroll and acceptance, language/subtitle and gamma onboarding, DLC unlock popups (*Iron Rider*, *Vanguard*, and *Deluxe Edition* packs), main menu, Bink 2 opening movie, interactive calibration sequence, and live third-person gameplay (camera look, walking, volumetric red/cyan lighting, reflections, 36 transactional save commits, and restart with persisted profile/settings), with zero `[RED]` lines, zero crashes, and clean audio across `audren` (`audio #0`) and `OutputStream` (`audio #1`, 0 underruns across 282,000 callbacks). Resident memory settled around `5.13–5.43 GB` (`2.77–3.01 GB` GPU allocated) in third-person gameplay. Later areas, combat, final Mac app and iOS IPA builds, and iOS device runs remain unverified.

## Frame rate

The game caps itself at 30 fps via Unreal's `rhi.SyncInterval` (`2` → NVN present interval `2`). The profile sets `fps_target 60`, which uses the shared engine-wide Unreal CVar matcher (`dm/tools/ue_cvar.py` and `dm/host/hle_fpslock.c`) to lower both the game-thread and render-thread copies of `rhi.SyncInterval` from `2` to `1` with no game-specific code or build-ID addresses.

Measured in the Mac development host on an Apple M6 (16 GB, macOS 27.3, `1920×1080` game output via MetalFX temporal upscaling from `1400×788`, `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1`):

| Scene | Mode / sample | Reported FPS | Frame p50 / p95 | GPU p50 / p95 |
|---|---|---:|---:|---:|
| Main menu (3D background) | `fps_target 60`, 5 × 300-frame windows (frames 1,200–2,400) | 60.0 | 16.66–16.67 / 18.58–18.90 ms | 4.78–4.97 / 5.68–5.97 ms |
| 3D opening pod sequence | `fps_target 60`, 2 × 300-frame windows (frames 9,000–9,300) | 59.8–60.0 | 16.66 / 19.22–19.23 ms | 8.70–8.92 / 9.87–10.05 ms |
| 3D calibration sequence (baseline) | Native 30 fps, 5 × 300-frame windows (frames 33,900–35,100) | 29.6–30.0 | 33.24–33.39 / 37.99–39.55 ms | 9.37–9.90 / 13.80–14.89 ms |
| Third-person gameplay (baseline) | Native 30 fps, 4 × 300-frame windows (frames 41,400–42,300) | 29.6–30.0 | 33.34–33.40 / 35.72–37.86 ms | 9.08–10.64 / 14.10–15.25 ms |

## Shaders

- The Unreal shader decode extracted `167,075` shader entries from the four IoStore shader code archives (`ShaderArchive-Global` and `ShaderArchive-Cronos_Chunk0..2`), which deduplicated to `37,107` unique NVN2 shaders (`31,671` game material shaders and `5,436` global shaders: `6,130` vertex, `24,925` pixel, `6,044` compute, `8` geometry).
- All `37,107` of `37,107` shaders translated and compiled cleanly for the Mac on chain `03ac5fcb11a4` (`0` translation or Metal compile failures).
- The bundled prewarm seed list (`pso_manifest.tsv.gz`, `1,842` pipeline lines at test time) prewarmed `1,939` shaders (`1,544` render pipelines and `298` compute pipelines) with `0` shader keys missing from `shader_map.tsv`, and offline pipeline prebuild finished in `22 s`.
- The game selects near-zero depth via `nvnDeviceSetDepthMode` at boot; the profile sets `depth_mode zero` so prebuilt pipeline bases match.

## Address space

- The NPDM declares 50 MiB of system resource (`sys_resource 0x3200000`). The shared SDK matcher shrinks the `AddressRegionManager` node area (`sdk+0x14de78`, `sdk+0x14df04`) to fit the profile's 5 GiB guest block (`mem_reserve 0x140000000`, `mem_alias 0x118000000`).
- The shared Unreal matchers locate the 62 GiB engine reservation (`nninitStartup` helper `main+0x116e0`, size store `main+0x11b64`, `AllocateAddressRegion` at `main+0x11b68`), `FMallocBinned3` (constructor `main+0xa1ca0` called at `main+0x11b84`, vtable `main+0x7318568`, running on a host malloc zone up to `1.25 GB` in use), and the frame-rate console variables (`t.MaxFPS` at `main+0x92382d8`, `rhi.SyncInterval` at `main+0x90f8c08`, `r.Streaming.PoolSize` at `main+0x9235f28`, `UEngine::FixedFrameRate` at `[main+0x9236db8]+0xbf8`).
- During the opening sequence and third-person gameplay, mapped alias memory reached `+3.01 GB` (`1.75 GB` mapped), within the profile's `4.375 GiB` (`0x118000000`) alias budget. A 20-second headless boot under `DM_ALIAS_SIZE=0x118000000` confirmed `[mem] Unreal's engine region: 62.00 GB asked, 4.06 GB of address space, what the alias region has room for` and reached frame 900 at 60 fps with zero `[RED]` lines.

## Driving it on the Mac

Build the development host and Mac shaders with `scripts/build_ipa_from_nsp.py <NUP folder> --platform mac`, then run the printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). Press `A` on the title screen, scroll the EULA to the bottom with the left stick and press `Y` to agree, press `Y` through the language and gamma setup screens, dismiss the DLC unlock notices with `A`, choose `New Game` and a difficulty, and answer the opening calibration prompts with `A` to enter third-person gameplay.
