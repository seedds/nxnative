# Virtua Fighter 5 R.E.V.O. World Stage (`0400322024480000`)

The [profile](game.tsv) registers Switch 2 version `1.12` (`v0` NUP with 7 licence-only DLC entries `0400322024481001`–`0400322024481007`). The game uses Ryu Ga Gotoku Studio's Dragon Engine, Nintendo SDK `20.5.14` (Ounce), NVN2, DLSS (handled by MetalFX's temporal scaler), and CRIWARE. `subsdk2` supplies `NintendoSDK_movie`, and both `subsdk2` and `sdk` share the exact build IDs of [Yakuza 0 Director's Cut](../0400BBB020FF0000/README.md), [Yakuza Kiwami (Switch 2)](../0400F65024266000/README.md), and [Yakuza Kiwami 2](../04007D1024268000/README.md). `subsdk0` and `subsdk1` are not loaded (the host supplies libc). The RomFS registers two NRO modules (`20.3 MB` total: `vf5fs/eossdk-switch2-shipping.nro` and `vf5fs/vf5fs-pxd-noz-retail.nro`), which the build collects and rewrites automatically (`vf5fs-pxd-noz-retail.nro` loads during startup via `nn::ro::LoadModule`). The shared rewriter and host run `main`, `subsdk2`, `sdk`, and both NROs with no game-specific patches.

## Address space and shaders

The NPDM declares 64 MiB of system resource on the Switch 2's 9 GiB application pool (`app_pool 0x240000000`), and the game maps its virtual address regions directly. At boot it reserves 1.00 GiB at alias `+0.06 GiB` through `nn::mem::StandardAllocator::Initialize` (`main+0x1c15754`), 1.35 GiB at alias `+1.06 GiB` (`main+0x1bc2fc0`), and 32.00 GiB at alias `+2.42 GiB` (`main+0x1bc33b8`), reaching alias `+34.52 GiB` in its first 15 seconds. On macOS the host automatically uses the 128 GiB Switch 2 alias floor, so no alias override is needed; iOS virtual address space compatibility remains unverified.

`shader_split.py` extracts **1,140** shader stages (`1,061` from `data` PARC archives, `70` from `main`, and `9` from `vf5fs`: `267` vertex, `604` pixel, `33` geometry, `236` compute), `373` graphics variation pairs (`+ 104` single-stage covers), and `36` vertex–geometry pairs. All 1,140 stages compiled for the Mac on chain `0c0b849997aa` with zero failures, using `depth_mode zero` (matching the near = 0 depth mode selected at boot). [`pso_manifest.tsv.gz`](pso_manifest.tsv.gz) merges the prior inbox seed list (`342` entries) with the Arcade playtest captures (`15` new render entries) for `357` unique pipeline entries (`329` render, `28` compute).

## Mac playtest

On 2026-12-31, a windowed development run (`DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`) on an Apple M6 (16 GB, macOS 27.3.1, Xcode 27.3 build 27C47, chain `0c0b849997aa`) booted cleanly from a fresh save through the opening movie, title screen (`Ver.1.12`), attract-mode fight (Akira vs. Brad), Main Menu, Arcade settings, Character Select (Akira Yuki), and live Stage 1 combat (Akira vs. Goh Hinogami):

- Press **A** / **+** to advance past the opening movie and title screen into the Main Menu, confirm **ARCADE** (**A**), confirm default settings (**A**), and select Akira Yuki (**A**) to start Stage 1.
- Verified sharp 3D Dragon Engine rendering across menus, attract mode, character select, and Stage 1 combat (lighting, cloth, reflections, hit effects, portraits, HUD), responsive fighter controls (movement and attacks), all 7 DLC indices reported, zero missing shaders across `34,489+` frames, and clean shutdown (`SIGTERM`, exit `0`).
- Audio ran 6-channel guest `AudioOut` mixed to stereo at 48 kHz across `118,000` callbacks with **0 underruns** (`0.0 ms` zero-padded).

### Frame rate

The game creates a `1920 × 1080` swapchain with DLSS temporal upscaling (`942 × 530` → `1600 × 900`, handled by MetalFX's temporal scaler) and runs natively at 60 fps (`present interval 1`; briefly switching to interval `2` during initial boot before returning to `1`), requiring no frame-rate patch.

Measured during live Arcade Stage 1 combat (Akira vs. Goh, seven consecutive settled 300-frame windows, frames `30,601`–`32,700`, on Apple M6 16 GB, macOS 27.3.1, Xcode 27.3 build 27C47, chain `0c0b849997aa`):

| Scene | Settled FPS | Frame time p50 / p95 / p99 | Submit+present p50 / p95 | GPU p50 / p95 | CPU / Energy |
|---|---:|---:|---:|---:|---:|
| Arcade Stage 1 (frames `30,601`–`32,700`) | 59.8–60.0 | 16.66–16.67 / 17.04–17.45 / 17.52–19.45 ms | 1.35–1.47 / 1.61–1.92 ms | 5.95–6.51 / 8.98–9.90 ms | 52–58%, 1.26–1.66 W |

Across the broader Stage 1 run (`30,001`–`34,200`), frame rate held 59.8–60.0 fps in 12 of 14 windows (one dip to 58.6 fps on a single 46.3 ms GPU frame at `33,001`–`33,300` and one 59.4 fps window at `30,001`–`30,300`). Resident memory stabilized at `4,003`–`4,085 MB` with `992`–`1,068 MB` GPU allocated.

Free Training on Aurora (Akira vs. Jacky, 842 draws/frame, 132 encoders / 121 render passes, 50.6 MB load / 135.6 MB store, Apple M6 16 GB, macOS 27.3.1, 60 fps) before vs. after the general [async MetalFX DLSS submission and replay hot-path optimizations](../../../docs/reference/frame-rate.md#async-metalfx-dlss-submission-computegraphics-driver-segment-slot-patching-ub_padded-caching-and-pass-bounded-trst_prescan) (medians across 6 baseline windows vs. 9 candidate windows; visual parity `MAE 4.07/255`):

| Metric | Baseline (`155bc624b`) | Optimized | Delta |
|---|---:|---:|---:|
| Replay instructions / draw | `23,183` (`19.52 M`/frame) | `21,474` (`18.08 M`/frame) | `-7.4%` |
| Replay cycles / CPU time | `4.68 Mcyc` / `1.50 ms` (`3.14 GHz`) | `4.50 Mcyc` / `1.48 ms` (`3.13 GHz`) | `-3.8%` cycles |
| Encode thread (`dm-encode`) | `3.32 Mcyc` / `1.04 ms` (`3.19 GHz`) | `2.51 Mcyc` / `0.81 ms` (`3.13 GHz`) | `-24.4%` cycles (`-22.1%` ms) |
| GPU p50 (DVFS-dependent at 60 fps) | `8.48–10.12 ms` (med `9.69 ms`) | `6.25–10.57 ms` (`6.39–10.36 ms` by P-state) | DVFS-bound (`~6.4–10.4 ms`) |

### Found on this game

- [Async MetalFX DLSS submission, compute/graphics driver-segment slot patching, `ub_padded` caching, and pass-bounded `trst_prescan`](../../../docs/reference/frame-rate.md#async-metalfx-dlss-submission-computegraphics-driver-segment-slot-patching-ub_padded-caching-and-pass-bounded-trst_prescan): offloaded MetalFX temporal scaler commit off `dm-encode` / `g_res_commit_mu` onto a dedicated serial queue with local residency sets, enabled direct compute `drv0`/`drv2`/`sblen` and inline texture-fit slot patching with incremental `drv0`/`drv0_cs`/`drv2` caches, cached `ub_padded` per submission across prepare and bind, sped up `lc_resolve_stage_ex`, and bounded `trst_prescan` to the current pass when no GPU primitive assembly is needed.

### Known notes and remaining validation

- **Known `[RED]` lines (no visible defect observed):**
  - Two Dragon Engine particle compute shaders (`cs_particle_vs_m_lt` `18c109ac04b569db`, `cs_particle_vs_m_lx` `712c4f6670c36c26`) issue Ampere `TLD.MS` fetches (`texture2d_ms<float>`) on slots 129 and 130 while the game binds regular 1-sample `NVN_TEXTURE_TARGET_2D` textures, logging `texture type mismatch ... declares slot ... as Metal type 4, texture ID 256 is type 2 ...; bound as is` once per shader/slot (same pattern as [Yakuza Kiwami 2](../04007D1024268000/README.md)). Particles rendered without visible artifacts.
  - Initial startup logged one `nvnSyncWait` 1.0 s timeout and six `slow residency commit` lines (`108`–`832 ms`) during initial pipeline/asset loading; none recurred in settled gameplay.
- World Stage, Training, Offline Versus, further Arcade stages, two-player controls, online modes, and iPhone/iPad remain untested. Final Mac `.app` and iOS `.ipa` builds were skipped.

## Running on the Mac

Run the [build script](../../../scripts/build_ipa_from_nsp.py) on the NUP folder with `--platform mac`, then launch the `dmhost` command it prints. On the keyboard, press **J** for **A**, **Return** for **+**, and **WASD** for movement.
