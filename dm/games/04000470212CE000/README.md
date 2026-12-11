# Kunitsu-Gami: Path of the Goddess (`04000470212CE000`)

A Switch 2 game: version 4.1.0 (`v0` NUP), SDK 20.5.1 built for the Switch 2 (`Ounce`), NVN2. Capcom's RE Engine, with Wwise. Modules `main` and `sdk`; `subsdk0` (C / libc) and `subsdk1` (DLSS / NGX) are not loaded. On an Apple M6 Mac (16 GB, macOS 27.2.1, Xcode 27.2), it boots cleanly to the title screen and loads into Mt. Kafuku Summit standing gameplay at a locked 60.0 fps with clean visuals (chain `a420e63915dd`).

## What it needs

| Setting | Where | Why |
|---|---|---|
| `mem_reserve 0x378000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0x240000000` | [`game.tsv`](game.tsv) | startup requests an 8.85 GiB heap (`SetHeapSize 0x236600000`) and reserves no alias regions through gameplay; keep a 9 GiB pool beside the 4.38 GiB alias region and 256 MiB stacks |
| `sys_resource 0x1400000` | `game.tsv` | the NPDM declares 20 MB, so virtual address memory is on |
| `modules main sdk` | `game.tsv` | `main` takes nothing from `subsdk0` or `subsdk1` that the host does not supply |
| `romfs_marker re_chunk_000.pak`, `zip_store .pak:.metallib` | `game.tsv` | the RomFS is RE Engine PAK archives (9.9 GiB) |
| `shader_groups re_chunk=sdf` | `game.tsv` | the shaders are [SDF definitions inside the PAKs](../../../docs/reference/shaders.md#sdf-definitions-in-re-engine-paks) |
| `depth_mode zero` | `game.tsv` | the game calls `nvnDeviceSetDepthMode` with near = 0 |

There is no game-specific patch and no rewriter cut.

## Shaders

39,280 in `shader_map.tsv` (41,793 variation pairs): 26,031 pixel, 7,726 vertex, 5,417 compute, 34 mesh, 27 geometry, 24 domain, 21 hull. On chain `a420e63915dd`, a focused Mac build of 15,815 shaders (including all 34 mesh shaders and every shader reached from boot through title and Mt. Kafuku Summit gameplay) built 15,815 of 15,815 with 0 failed and 0 lost. A full build of all 39,280 shaders has not been run yet.

## Mac validation

Measured on an Apple M6 (16 GB), macOS 27.2.1 (`26B131`), Xcode 27.2 (`27B52`), chain `a420e63915dd`, in a 2560×1440 drawable window (internal 1280×720 G-buffer upscaled to 1920×1080):

- **Title screen (`frame 2100`, 300-frame settled window):** **60.0 fps**; frame time p50 `16.65` / p95 `17.03` / max `17.63 ms`; GPU p50 `13.76` / p95 `14.43` / max `15.14 ms`; resident `5,555 MB`, GPU allocated `6,355 MB`.
- **Mt. Kafuku Summit standing gameplay (`frames 7500–8100`, 300-frame settled windows):** **60.0 fps** (`59.4–60.0 fps`); frame time p50 `16.65–16.67` / p95 `17.37–17.94 ms` (p99 `18.80–22.44 ms`); GPU p50 `13.46–13.72` / p95 `14.58–15.18 ms`; resident `6,023 MB`, GPU allocated `6,341 MB`; per-frame arena blocks `5` total (`16 MB`, 4 alive), `0` slow residency commits.
- **Visuals:** title Torii gate, volumetric mist, cobblestone road, and Mt. Kafuku Summit (Soh, stone pagoda, crescent-moon lanterns, Jizo statues, cobblestone path, foliage, terrain, shadows, HUD) render cleanly with no plaid artifacts and no stretched geometry.

## Driving it on the Mac

`python3 scripts/build_ipa_from_nsp.py <folder> --platform mac` extracts the NUP, splits shaders, builds the Mac shaders and host, and prints the run command. From the title screen, `A` opens the menu and a second `A` selects `Walk the Path` to continue into Mt. Kafuku Summit.

## Found on this game

- [SDF definitions in RE Engine PAKs](../../../docs/reference/shaders.md#sdf-definitions-in-re-engine-paks): fourth Switch 2 SDF layout `(0x10, 0x110, 8, 0x58)` with stage-match tie-breaking in `kpka.py`.
- [Compressed 2D array writes through an uncompressed 2D array alias, and `gsb_store` staging reuse](../../../docs/reference/rendering.md#compressed-2d-array-writes-through-an-uncompressed-2d-array-alias): four terrain clipmap BC1/BC3/BC4 2D arrays stayed zeroed (producing a triplanar plaid road), and enabling array-alias writebacks exposed per-call `arena_alloc` bloat in `gsb_store` (`2,498` arena blocks / `11.9 GB` → `5` blocks / `16 MB`).
- [Mesh shaders that also address their vertices as records](../../../docs/reference/shaders.md#mesh-shaders-that-also-address-their-vertices-as-records): Ampere control `+0x5c` sizes the non-skew (`0xb8`) ISBE shared area after the SoA output blocks; replacing `AosToSoa` fixed horizontally stretched/exploded meshlets (`3fe91d60f146f73e` and 16 other padded-struct mesh shaders) and out-of-bounds `groupshared` reads/writes (`53c9b74aa94e1ca8`, `278567d9138f02e8`, `47ae7c715644e2c1`), and dropped GPU p50 by ~2 ms.
- [Packed 32-bit big-endian primitive stores (`ISBEWR` mode `0x88`)](../../../docs/reference/shaders.md#packed-32-bit-big-endian-primitive-stores-isbewr-mode-0x88): shadow mesh shader `53c9b74aa94e1ca8` writes four packed index bytes per `0x88` store at `[lane * 12 + {7, 11, 15}]`.
- [Float blend clamp](../../../docs/reference/nvn-objects.md#float-blend-clamp-nvncommandbuffersetfloatblendclamp): the game sets 1.

## Open

- `[RED] nvnCommandBufferSetFloatBlendClamp 1 …: Metal stores infinity`, once: platform limit ([Float blend clamp](../../../docs/reference/nvn-objects.md#float-blend-clamp-nvncommandbuffersetfloatblendclamp)), same as PRAGMATA.
- Full build of all 39,280 shaders (only 15,815 focused shaders were compiled for this bring-up), final `.app` / `.ipa` packaging, iOS testing, and combat / later stages remain open.
