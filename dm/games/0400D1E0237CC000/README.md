# MONSTER HUNTER STORIES 3: TWISTED REFLECTION (`0400D1E0237CC000`)

Switch 2, display version 1.1.10 from the NUP's `v0` record (no updates or DLC). Capcom's RE Engine with Havok and Wwise on Nintendo SDK 20.5.15 (`Ounce`, the same `sdk` build ID as [Resident Evil Village Gold Edition](../0400B78024F7E000/README.md), [Resident Evil 7 Biohazard Gold Edition](../0400101024F7A000/README.md), and [Resident Evil Requiem](../0400A58024718000/README.md)) and NVN2 API 231.30. The [profile](game.tsv) uses the shared host and rewriter with no game-specific cuts or host patches.

## What it needs

| Setting | Why |
|---|---|
| `modules main sdk` | These modules and the host's hooks supply all 936 of `main`'s imports; `subsdk0` and `subsdk1` are unused. |
| `mem_reserve 0xA28000000`, `mem_alias 0xA00000000`, `mem_stack 0x10000000` | Startup reservations reach 38.71 GiB into the alias region: 32.00 GiB at `main+0x6ab5dd8` and 6.57 GiB at `main+0x7292e10`. The heap request was 0.12 GiB. |
| `app_pool 0x240000000`, `sys_resource 0x2800000` | The Switch 2 application pool is 9 GiB. The NPDM declares 40 MiB of system resource, enabling virtual address memory. |
| `romfs_marker re_chunk_000.pak`, `zip_store .pak:.metallib`, `shader_groups re_chunk=sdf` | The four RE Engine PAKs (27.40 GB) contain [SDF shader definitions](../../../docs/reference/shaders.md#sdf-definitions-in-re-engine-paks). |
| `depth_mode zero` | The boot log shows the game selecting near = 0 at NVN device initialization. |

## Mac validation

Tested on an Apple M6 (16 GB, macOS 27.x) with `DM_ALIAS_SIZE=0xA00000000`, audio enabled, MetalFX temporal scaling (`1458×822 → 1896×1068` and `1280×720 → 1920×1080`), and `DM_PSO_PREPARE=0` (with a focused 8,566-shader partial library covering the 678-row `pso_manifest.tsv.gz`).

From an empty save, the Mac host passed Initial Setup, System Save Data creation, the real-time 3D Title Screen, New Game → `Edit Ranger` character creation (full character hair verified after the sparse virtual vertex buffer prefix fix), Autosave creation and `Load Game` resume, opening H.264 60 fps and real-time cutscenes, and entered controllable 3D gameplay in Broadleaf Basin (`(L) Move`, `(L3) Dash`), where left-stick movement down the trail rendered cleanly with 0 audio underruns across >100,000 callbacks and no crashes.

- **Frame rate:**
  - Title screen (3D scene): **60.0 fps** locked (frame time p50 **16.67 ms**, p95 **16.71 ms**, NVN submit+present p50 **1.45–1.46 ms**, GPU p50 **6.54–6.60 ms**).
  - `Edit Ranger` (character creator): **60.0 fps** locked (frame time p50 **16.65–16.67 ms**, NVN submit+present p50 **2.32–3.63 ms**, GPU p50 **8.84–8.91 ms**).
  - Broadleaf Basin (playable 3D field, GPU-bound): **51.3–52.6 fps** across steady-state 300-frame windows (frames 24300–28200: frame time p50 **18.89–19.25 ms**, p95 **20.03–21.54 ms**, NVN submit+present p50 **4.96–5.34 ms**, GPU p50 **18.76–19.15 ms**).
- **Memory:** Title screen resident **4,090 MB**, GPU allocated **2,697 MB**; `Edit Ranger` resident **4,488 MB**, GPU allocated **4,059 MB** (0 residency commits per 300 frames); Broadleaf Basin resident **7,425–7,455 MB**, GPU allocated **6,074–6,081 MB**.

## Shaders

The split extracted 45,863 shaders (26,557 pixel, 9,667 vertex, 8,621 compute, 870 mesh, 77 domain, 41 hull, 30 geometry) and 49,533 variation pairs. All 673 unique shader keys in `pso_manifest.tsv.gz` (678 rows: 209 compute, 441 render, 28 mesh) matched `shader_map.tsv`.

On chain `8c76fb9e5c5b` (with `metalfe-32023.928.1` via `own_compilers.py`), the focused opening-route build compiled all 8,566 paired shaders with 0 failures (1 compute shader `14f10e5a2095db3d` reported an undecoded binding `img cp_i_cb24_44_`, resolved on chain `bb98d64bede3` via `img_push` / `NVN_RB_IMGQ`).

## Found on this game

- [Compute loop hit records](../../../docs/reference/shaders.md#compute-loops-that-outlive-the-process). In the previous run attached to [#4773](https://github.com/seedds/nxnative/issues/4773), 12 of 13 reported hits fell outside the kernels' one to three sites. Five words were zero and seven were `0x7e07e1f8` or `0x7e007e00`. The source of those values is open.
- [Indirect vertex streams bound over sparse virtual pools with unmapped tails](../../../docs/reference/rendering.md#indirect-vertex-streams-bound-over-sparse-virtual-pools-with-unmapped-tails): `Edit Ranger` hair meshes drew via `DrawElementsIndirect` from an 8 MiB sparse virtual pool with only 384 KiB mapped.
- [Task, mesh, or geometry-mesh shader triggering `tex_upgrade` mid-pass](../../../docs/reference/rendering.md#task-mesh-or-geometry-mesh-shader-triggering-tex_upgrade-mid-pass): transitioning past the opening cinematic upgraded a texture while binding an indirect task/mesh draw.
- [Images with their handle in NVN2 push constants (`c[24]`)](../../../docs/reference/shaders.md#images-with-their-handle-in-nvn2-push-constants-c24): compute shader `14f10e5a2095db3d` (`cs_sdf.bin#1466`, 6-mip RGB + log2-luma SPD downsample) passes its log-luma output image handle at `c[24] + 0x110` (`cp_i_cb24_44_`); resolved on chain `bb98d64bede3` (`img_push` / `NVN_RB_IMGQ`), verified loading and dispatching cleanly through startup with zero `[RED]` errors.

## Open

- On M4 (Apple9, `ae9510146dec`, chain `8343c3f326a3`), both runs in #4773 logged an unmapped `0x40000` at mesh shader `855b906aab72dab8_b`'s `c[24] + 0x218` and an in-range hit at site 1 of `c9946eed657d40bd_b`. The first failed submissions were 14442 and 15400. Neither observation establishes what caused the GPU page fault.
- Full 45,863-shader build (the focused Broadleaf Basin run requested ~330 additional scene shaders outside the 8,566-shader partial library), later gameplay beyond Broadleaf Basin, final Mac app / iOS IPA builds, and iOS device validation remain open (the 40 GiB alias reservation requires `com.apple.developer.kernel.extended-virtual-addressing` on iOS).
- The game enables [float blend clamp](../../../docs/reference/nvn-objects.md#float-blend-clamp-nvncommandbuffersetfloatblendclamp), which Metal cannot reproduce on floating-point overflow; the opening and Broadleaf Basin showed no visible artifact from it.
- Note for scripted automation (`DM_KBD`): `Enter your character's name.` dispatches `nn::swkbd::ShowKeyboard` on `AppletThread` before `GameThread` attaches its `OnClosed` delegate, so an instant-return `DM_KBD` completes before the delegate is registered and leaves the name dialog waiting; interactive native text input (`front_text_input`) is unaffected.
