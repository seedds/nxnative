# The Elder Scrolls IV: Oblivion Remastered (`0400A71024D16000`)

Switch 2 base `v0` (display version `0.1`). Unreal Engine 5 layered over Oblivion's Creation/Gamebryo data (`.esm`, `.esp`, `.bsa`), Havok, Wwise, Bink 2, `NintendoSDK_movie`, Nintendo SDK 21.4.2 (Ounce), and NVN2. The host loads `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk` (supplying `NintendoSDK_DLSS` via MetalFX and `C / libc` on the host), and mounts the supplied license-only add-on (`0400A71024D17001`, index 1).

**Mac opening, character creation, save reload, and 60 fps Imperial Prison cell verified.** On 2026-12-11, the Mac development build (`Xcode 27.2` / `27B52`, Apple M6 Mac mini 16 GB, macOS 27.2.1, `1920×1080` game output with MetalFX temporal upscaling from `960×540` substituting for DLSS) booted cleanly from a fresh save through Brightness Settings onboarding, the title screen, EULA acceptance, live 3D character creation, and first-person gameplay in the Imperial Prison cell (camera look, walking, torchlight/chain shadows, HUD, subtitles, Emperor Uriel Septim VII and Blades arrival, 7 transactional save commits, and Continue save reload at 60 fps), with zero engine/graphics/audio `[RED]` lines, zero crashes, and clean audio across `audren` (`audio #0`, 0 underruns), Wwise (`audio #2`), and Bink 2's 32 kHz `OutputStream` (`audio #3`, 0 underruns). Resident memory settled around `5.41–5.64 GB` (`3.07–3.10 GB` GPU allocated) on save reload in the Imperial Prison cell (`5.94–6.00 GB` / `3.24–3.29 GB` GPU allocated with the Emperor and Blades present). Sewer escape, Cyrodiil overworld, combat, final Mac app and iOS IPA builds, and iOS device runs remain unverified.

## Frame rate

The game caps itself at 30 fps via Unreal's `t.MaxFPS` (`main+0x8225678`). The profile sets `fps_target 60`, which uses the shared engine-wide Unreal CVar matcher (`dm/tools/ue_cvar.py` and `dm/host/hle_fpslock.c`) to raise both the game-thread and render-thread copies of `t.MaxFPS` from `30` to `60` with no game-specific code or build-ID addresses. Camera rotation and animation remain at normal 1× speed; no secondary cap (`rhi.SyncInterval` or `UEngine::FixedFrameRate`) limits 3D gameplay.

Measured in the Mac development host on an Apple M6 Mac mini (16 GB, macOS 27.2.1, `1920×1080` game output via MetalFX temporal upscaling from `960×540`, `DM_WINDOW=1 DM_METAL_HUD=1 DM_AUDIO=1`):

| Scene | Mode / sample | Reported FPS | Frame p50 / p95 | GPU p50 / p95 |
|---|---|---:|---:|---:|
| Title screen | `fps_target 60`, 4 × 300-frame windows (frames 1,800–2,700) | 59.8 | 16.72–16.73 / 16.98–17.08 ms | 6.05–6.21 / 7.13–7.22 ms |
| Imperial Prison cell (save reload, wall view) | `fps_target 60`, 10 × 300-frame windows (frames 19,200–21,900) | 59.8 | 16.65–16.73 / 17.22–17.39 ms | 8.90–9.20 / 9.45–9.65 ms |
| Imperial Prison cell (torchlight & chains) | `fps_target 60`, 7 × 300-frame windows (frames 25,500–27,300) | 59.1–59.9 | 16.66–16.73 / 17.31–17.51 ms | 9.32–9.64 / 9.90–10.51 ms |
| Onboarding / title screen (baseline) | Native 30 fps, 2 × 300-frame windows (frames 301–900) | 29.9–30.0 | 33.39 / 33.81–34.03 ms | 7.00–7.16 / 7.84–7.85 ms |
| 3D character creation (baseline) | Native 30 fps, 9 × 300-frame windows (frames 20,101–22,500) | 29.9–30.0 | 33.32–33.47 / 35.64–41.25 ms | 12.43–13.54 / 13.80–16.16 ms |
| Imperial Prison cell with Emperor & Blades (baseline) | Native 30 fps, 3 × 300-frame windows (frames 27,301–27,900) | 29.8–29.9 | 33.36–33.49 / 37.46–46.08 ms | 11.50–11.62 / 13.53–14.78 ms |

## Shaders

- The Unreal shader decode extracted `69,608` unique shaders from the IoStore shader code archives (`65,026` game material shaders and `4,582` global shaders: `8,269` vertex, `53,890` pixel, `7,444` compute, `5` geometry).
- All `69,608` of `69,608` shaders translated and compiled cleanly for the Mac on chain `7fed9400d216` (`4,072` shadow-input, `48,115` alpha/logic-op, and `7,636` pulling side libraries, `0` translation or Metal compile failures; `73,015` cached Metal outputs reused and only the `16` newly translated `0x355`/`0x356` global compute shaders compiled).
- The bundled prewarm seed list (`pso_manifest.tsv.gz`) prewarmed `714` lines (`670` shaders, `446` render pipelines, `268` compute pipelines) in `8.61 s` with `0` shader keys missing from the shader map, and offline pipeline prebuild finished in `23 s`.
- The game selects near-zero depth via `nvnDeviceSetDepthMode` at boot; the profile sets `depth_mode zero` so prebuilt pipeline bases match.

## Address space

- The NPDM declares 40 MiB of system resource (`sys_resource 0x2800000`). The shared SDK matcher shrinks the `AddressRegionManager` node area to fit the profile's 5 GiB guest block (`mem_reserve 0x140000000`, `mem_alias 0x118000000`).
- The shared Unreal matchers locate the 62 GiB engine reservation (`nninitStartup` at `main+0x914cbc` → `main+0x914cc0` → helper `main+0x914c7c`, size store `main+0x914ca0`, `AllocateAddressRegion` at `main+0x914ca4`), `FMallocBinned3` (constructor `main+0x913b6c` called at `main+0x914f68`, vtable `main+0x614d1a0`, running on a host malloc zone up to `1.75 GB` in use), and the frame-rate console variables (`t.MaxFPS` at `main+0x8225678`, `rhi.SyncInterval` at `main+0x8104a38`, `r.Streaming.PoolSize` at `main+0x8224050`, `UEngine::FixedFrameRate` at `[main+0x8225a10]+0xa80`).
- During the opening, character creation, and Imperial Prison cell run, mapped alias memory reached `+2.50 GB` (`2.00 GB` mapped), within the profile's `4.375 GiB` (`0x118000000`) alias budget. A 20-second headless boot under `DM_ALIAS_SIZE=0x118000000` confirmed `[mem] Unreal's engine region: 62.00 GB asked, 4.06 GB of address space, what the alias region has room for` and reached frame 300 cleanly.

## Found on this game

- [Unreal's engine address region and its options](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options): `ue_region.py` now follows one level of `bl` callees from the `nninitStartup` branch target to gate the reservation helper (`main+0x914c7c`).
- [OutputStream sample rates below 48 kHz](../../../docs/reference/audio.md#outputstream-sample-rates-below-48-khz): `hle_audio.c` now supports standard PCM sample rates (8–48 kHz, including Bink 2's 32 kHz stereo tracks) on SDK 21 `OutputStream`s and raises `AOMAX` to 16.
- [64-bit image max and min (SURED.MAX.U64)](../../../docs/reference/shaders.md#64-bit-image-max-and-min-suredmaxu64): added Switch 2 / NVN2 format `0xA2` (`NVN_FORMAT_R64UI`, UE5 `PF_R64_UINT`, 8 bytes/texel) mapped to `MTLPixelFormatRG32Uint` in `nvn.h`, `nvn_tex.c`, and `nvn_fmt_mtl.c`.
- [Barrier moves around warp shuffles](../../../docs/reference/shaders.md#barrier-moves-around-warp-shuffles): added Ampere general-register `BMOV` opcodes `0x355` (`BMOV.32.CLEAR Rd, B#`) and `0x356` (`BMOV.32 B#, Rb`) as no-ops in `InstEmitAmpere.cs` (and rejected in `RayTracingControlFlow.cs`), translating all 16 previously failing global compute shaders (`bc0ba9935ea9a856`, etc., chain `7fed9400d216`).
- [Coherent global loads and stores (LDG / STG .STRONG.GPU / .STRONG.SYS)](../../../docs/reference/shaders.md#coherent-global-loads-and-stores-ldg--stg-stronggpu--strongsys): preserved Ampere `.STRONG.GPU`/`.STRONG.SYS` memory scope bits (`77..80 = 0x7 / 0xa`) as SPIR-V `Decoration.Coherent` → MSL 3.2 `coherent device` on the resolved storage buffers (`61` global compute shaders including the six UE5 Nanite persistent culling kernels reported in [GitHub issue #4581](https://github.com/seedds/nxnative/issues/4581); confirmed fixed on M1 Pro with `0` loop-cap hits or GPU timeouts past `4,200` frames, while Apple7/M1 hardware still lacks 64-bit texture atomics required by the `SURED.MAX.U64` Nanite rasterization pipelines, leaving world geometry/materials incomplete on M1).

## Driving it on the Mac

Build the development host and Mac shaders with `scripts/build_ipa_from_nsp.py <NUP folder> --platform mac`, then run the printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). Hold `X` on Brightness Settings to skip onboarding, press `A` on the title screen, scroll the EULA to the bottom with the left stick and press `A` to accept, start a new game, tab across character creation with `R` to Overview, and press `Y` to enter the Imperial Prison cell.
