# Hogwarts Legacy (`04009570209F8000`)

Nintendo Switch 2 release (base `v0`, in-game Build Version `1484050`). Unreal Engine 4.27.2 (`SDK MW+EpicGames+UnrealEngine-4_27_2`), Nintendo SDK 20.5.7 (`nnSdk-Generic_20_5_7-Release`, `spec: Ounce`), NVN2 API 231.30, Wwise audio, Bink 2 movies and Oodle compression. Unlike most titles, `nnSdk` ships in `subsdk0` rather than `sdk` (no `sdk` NSO in ExeFS); `subsdk1` (`dlss.nss`) and `subsdk2` (`cuda.nss`) have no imports from `main` and are not loaded. **Plays on the Mac** at 60 fps from first-run setup through language/accessibility/EULA/DLC claims, character creation, saving and reloading, the opening carriage cutscene, healing, and the first playable cave scene (movement and camera). No final Mac `.app` or iOS `.ipa` has been built.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `modules main subsdk0` | [`game.tsv`](game.tsv) | `nnSdk` is packaged as `subsdk0`; `subsdk1` (`dlss.nss`) and `subsdk2` (`cuda.nss`) are unused |
| `mem_reserve 0x140000000`, `mem_alias 0x118000000` | `game.tsv` | 5 GiB block with 4.375 GiB alias region; `ue_region.py` caps Unreal's 62 GiB engine region (`main+0x1b76e50`) and `ue_malloc.py` replaces `FMallocBinned3` (`main+0xf041f0`) |
| Node area cut 1 GB → 62 MB (`subsdk0+0x14de78` / `+0x14df04`) | [`dm/tools/sdk_patches.py`](../../../dm/tools/sdk_patches.py) SDK-wide rule | `patch_nso.py` applies SDK-wide `sdk` rules when `subsdk<N>` carries `nnSdk`, so the engine region starts at alias `+0.06 GB` |
| `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x1000000` | `game.tsv` | Switch 2's 9 GiB pool (`spec: Ounce` in `subsdk0`) and 16 MiB NPDM system resource |
| `depth_mode zero`, `fps_target 60` | `game.tsv` | Near-zero depth (`main0_z`) and 60 fps via shared Unreal `rhi.SyncInterval` (`main+0xa7c92a8`) and `t.MaxFPS` (`main+0xa96fcf8`) |
| `pad_layout full` | `game.tsv` | Full dual-stick controller for movement and camera |

## Files

- One [NUP container](../../../docs/development.md#the-packing-script-in-detail) of 24.6 GB (`v0`, `RomFS.img` 22.79 GB, 238 entries) plus one license-only add-on (`04009570209F9001`, `aoc/1.img`).
- RomFS holds Unreal IoStore containers (`.utoc` / `.ucas`, up to 8.83 GB) and `.pak` files (up to 3.10 GB) under `Phoenix/Content/Paks/`.

## Shaders

- Four Oodle-compressed shader archives (`ShaderArchive-Global`, `Chunk0`, `Chunk9`, `Chunk10`, 78,178 records decoded via `DM_OODLE_JOB` with 0 failures) split into 61,403 distinct shaders (`25,165` vertex, `30,232` pixel, `5,790` compute, `216` geometry; `2,652` global and `58,751` game).
- The Mac playtests ran with a partial shader library of the 3,580 keys listed in [`shader_seen.tsv`](shader_seen.tsv) (`scripts/build_ipa_from_nsp.py --seen-shaders`): all 3,580 compiled with 0 failures and 0 translator losses on chain `90bfe05da20b`. A full 61,403-shader build has not been run yet.

## Frame rate

The profile defaults to 60 fps (`fps_target 60`). The game's stock present interval is two refreshes (30 fps); the shared Unreal console-variable hooks (`ue_cvar.py`) change both `rhi.SyncInterval` copies from 2 to 1 and set `t.MaxFPS`.

Measured on an Apple M6 (16 GB, macOS 27.2.1) at 1920×1080 from the same copied gameplay checkpoint (`HL-00-11`, first playable cave scene after healing, with all 3,580 seen shaders compiled and zero missing shaders):

| Target | Settled fps (300-frame samples) | Frame time p50 / p95 / max | NVN submit+present p50 | GPU p50 / p95 | CPU (100% = 1 core) / energy | Resident / GPU allocated |
|---|---|---|---|---|---|---|
| Stock (`DM_FPS_TARGET=0`) | 30.0 fps | 33.48 / 37.18 / 43.47 ms | 12.38 ms | 8.55 / 11.07 ms | 69% / 2.83 W | 4,007 MB / 3,007 MB |
| `fps_target 60` (`DM_FPS_TARGET=60`) | 59.9–60.1 fps (5 consecutive samples) | 16.41–16.61 / 20.11–21.33 / 24.41–35.95 ms | 10.89–12.84 ms | 7.30–7.74 / 8.12–9.29 ms | 131–150% / 5.27–5.71 W | 4,046 MB / 3,023 MB |

Game speed during healing and standing up matched the stock 30 fps run.

## Memory

- `nninitStartup` reserves a 62 GiB engine region at alias `+0.06 GB` after the SDK-wide node-area cut; `ue_region.py` caps it to fit the 5 GiB block and `ue_malloc.py` runs `FMallocBinned3` on the host malloc zone.
- Standing gameplay in the first playable cave scene uses ~4.0 GB resident and ~3.0 GB GPU allocated.

## Driving it on the Mac

- First run: the menus use left-stick cursor movement and `A` to confirm (display language → audio language → `Y` past accessibility → Accept EULA → Skip WB Games sign-in → Claim Reward for each DLC popup → `Y` brightness → `Y` Hogwarts acceptance letter → `R` five times to Finalise character → `DM_KBD` for first/last name → Start Your Journey).
- From the saved character or cave checkpoint (`HL-00-11`): press `A` on the title screen, move cursor to the save slot (`LLeft+LUp~0.85`) and press `A`. In the cave scene, press `Down` to heal, `R` to look around and `L` to move.

## Found on this game

- [A Mac app from a NUP without artwork has a blank icon](../../../docs/reference/packing.md#a-mac-app-from-a-nup-without-artwork-has-a-blank-icon) (reported on 1.0.8, fixed in the build script and checked with synthetic data).
- [Hardware Opus decoder manager count getters](../../../docs/reference/audio.md#hardware-opus-decoder-manager-count-getters): boot crashed at `subsdk0+0x2d7b24` reading `x0=0x4d55545a` when `GetHardwareOpusDecoderManagerUsingIoBufferCount` fell through to SDK code.
- [SDK-wide rules when nnSdk is packaged in subsdk](../../../docs/reference/rewriter.md#sdk-wide-rules-when-nnsdk-is-packaged-in-subsdk): `patch_nso.py` and `profile_guess.py` only checked module name `sdk`, missing the node-area cut and Switch 2 `spec: Ounce` pool when `nnSdk` shipped in `subsdk0`.
- [Non-inline Unreal .ucas and .pak files scanned whole in shader_split.py](../../../docs/reference/shaders.md#non-inline-unreal-ucas-and-pak-files-scanned-whole-in-shader_splitpy): `shader_split.py` was OOM-killed reading multi-GB `.ucas` and `.pak` containers as loose files.
- [DLSS motion vectors at the output's size](../../../docs/reference/rendering.md#dlss-motion-vectors-at-the-outputs-size): its DLSS takes NVIDIA's dilated 1920x1080 motion vectors (no `MVLowRes` flag) beside 960x540 colour and depth; handed to MetalFX as input-size vectors, they left trails behind the scenery while walking forward.
- [The default display resolution docked](../../../docs/reference/services.md#the-default-display-resolution-docked): `oe::GetDefaultDisplayResolution` answered 1920x1080 docked, so it rendered 960x540 at every TV resolution; it now follows the TV tier (1440p: 1280x720 into 2560x1440, about 43 fps on an M4 MacBook Pro; 1080p: about 59 fps).
- [Unheld buffer textures accumulating in `g_alias` and `O(n × cell_size)` takeover scans](../../../docs/reference/memory.md#unheld-buffer-textures-accumulating-in-g_alias-and-on--cell_size-takeover-scans): 2-hour sessions accumulated 85,984 unheld `buf` views in `g_alias` (137,786 residency-set allocations) and spiked the submit thread to 27–38 ms during 36k–54k takeover bursts.

## Open

- Startup logs two unimplemented NVN2 window-builder calls (`nvnWindowBuilderSetHdrDisplayMetadata` and `nvnWindowBuilderSetHdrContentMetadata`, called once with `x1=0` on the SDR swap chain); HDR metadata is not implemented.
- Full 61,403-shader build, areas beyond the first playable cave scene, final Mac `.app` packaging, and iOS build/device gameplay remain unverified.
