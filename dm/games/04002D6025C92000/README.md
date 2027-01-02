# Order of the Sinking Star (`04002D6025C92000`)

A Switch 2 game: NUP `v327680` (display version 1.0.1), Nintendo SDK 22.2.10 (`Ounce`), NVN2, Thekla's custom engine (`simp` package archives), Wwise audio. Modules `main`, `subsdk0` (GLSLC), `sdk`. **Plays on the Mac** (Apple M4 Pro, 48 GB, macOS 26.6+, Xcode metalfe-32023.928.1): boots straight into playable 3D gameplay on frame 30, with the opening corridor, pause/title menu, sunlit archway courtyard, cast shadows, volumetric fog, audio output, and transactional save commits verified at locked **60.0 fps** (1920×1080). Final Mac app and iOS IPA builds were skipped on request.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `mem_alias 0xA00000000`, `mem_reserve 0xA28000000`, `mem_stack 0x10000000`, `app_pool 0x240000000` | [`game.tsv`](game.tsv) | Switch 2's 9 GiB pool; `nn::mem::StandardAllocator::Initialize` (`main+0x52e330`) reserves a 60 GiB virtual region at alias `+0.06 GiB` (reaching `+68.12 GiB` within the Mac's 128 GiB alias region) and opening gameplay maps up to 6.29 GiB physical alias memory (5.65 GiB resident, 2.26 GiB GPU allocated) |
| `sys_resource 0x4000000` | `game.tsv` | the NPDM declares 64 MiB of system resource (virtual address memory on; `main` never sets a heap) |
| `modules main subsdk0 sdk` | `game.tsv` | `main` imports from `subsdk0` (GLSLC) and `sdk` |
| `romfs_marker data/levels.package` | `game.tsv` | top-level package identifying the RomFS |
| `zip_store .all_lightmap_data:.all_paint_data:.bnk:.otf:.package:.metallib` | `game.tsv` | large binary and compressed assets stored uncompressed in zip bundles |
| `shader_groups /data/shaders.package=shader` | `game.tsv` | all shaders live in `/data/shaders.package` |
| `depth_mode zero` | `game.tsv` | the game calls `nvnDeviceSetDepthMode` with near = 0 during startup |

There is no game-specific patch (`patches.py`) and no host workaround.

## Files and shaders

- RomFS (`12.42 GB`, 18,096 files): four `simp` packages under `/data/` (`levels.package`, `animation.package`, `materials.package`, `shaders.package`), Wwise `.wem`/`.bnk` audio, lightmap/paint data under `/data-common/`, and textures/meshes under `/data-switch2/`.
- `/data/shaders.package` (2.84 MB) holds 261 LZ4-compressed `.shader` members (177 graphics `ps`+`vs`, 71 compute `cs`, 10 vertex-only `vs`, and 3 header-only include stubs), yielding **435** NVN2 stages (**317 unique**) and **159** graphics pipeline pairs.
- All **317 / 317** shaders translate and compile cleanly on Mac (`lost without failing: nothing`, 0 decoding/binding errors), and **159 / 159** pipeline bases prebuild in 8.2 s with 0 failures. All 75 runtime shader keys observed during boot match `/data/shaders.package`.

## Mac validation

Tested with the Mac development build (`dmhost`, 1920×1080, Apple M4 Pro, Metal 4):

- **Opening corridor (standing, frames 601–900):** **60.0 fps** — frame time `p50 16.67 / p95 16.68 / p99 16.68 / max 16.70 ms`, NVN submit+present `p50 2.17 / p95 2.32 ms`, GPU `p50 8.98 / p95 11.50 / max 14.69 ms`, resident `3,765 MB`, GPU allocated `2,031 MB`.
- **Opening corridor through archway into courtyard (movement, frames 301–900 without screenshot overhead):** **60.0 fps** — frame time `p50 16.67 / p95 16.69 / p99 16.70–16.71 / max 16.72 ms`, NVN submit+present `p50 3.96–4.02 / p95 4.18 ms`, GPU `p50 11.48–11.61 / p95 13.75–13.86 / max 15.74 ms`, resident `5,649 MB`, GPU allocated `2,264 MB`, 0 deferred-release buildup, 0 texture re-uploads.
- **Pause/title menu (`Plus`):** clean rendering over live 3D courtyard; movement, camera, Wwise stereo audio output, and atomic save commits (`save commit #1`/`#2`) verified with zero shader or graphics `[RED]` lines.

## Found on this game

- [Thekla `simp` package shader archives](../../../docs/reference/shaders.md#thekla-simp-package-shader-archives): `/data/shaders.package` stores 261 LZ4-packed `.shader` members with contiguous NVN2 control/code stages (`dm/gfx/tools/simp_pack.py`).

## Open

- Later areas and puzzles, final `--platform mac-app` and iOS IPA builds, and iPhone/iPad testing remain unverified.
- Startup logs one `[RED]` line: `nvnDeviceGetInteger item 0x7d` (used only to print `[NVN] Device chip type:` at `main+0x13f33c`; harmless).
