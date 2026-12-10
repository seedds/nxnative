# Resident Evil Requiem (`0400A58024718000`)

Switch 2, Capcom's RE Engine, Havok and Wwise. SDK 20.5.15 (`Ounce`, the same `sdk` build ID as [Resident Evil 7 Biohazard Gold Edition](../0400101024F7A000/README.md)), NVN2 API 231.30. The tested NUP stores its complete build as `v0` with no display version metadata and one DLC (`0400A58024719002`, `re_dlc_000.pak`).

## What it needs

| Setting | Why |
|---|---|
| `modules main sdk` | These modules and the host's hooks supply the game's imports. `subsdk0` and `subsdk1` (C / libc) are unused. |
| `mem_reserve 0xA28000000`, `mem_alias 0xA00000000`, `mem_stack 0x10000000` | Startup reservations reach 39.02 GiB into the alias region: 32.00 GiB at `main+0x38a67fc` and 6.88 GiB at `main+0x3c0eefc`. The heap check measured 0.12 GiB. |
| `app_pool 0x240000000`, `sys_resource 0x2800000` | The Switch 2 application pool is 9 GiB. The NPDM declares 40 MiB of system resource, enabling virtual address memory. |
| `romfs_marker re_chunk_000.pak`, `zip_store .pak:.metallib`, `shader_groups re_chunk=sdf` | Six RE Engine PAKs (28.32 GB) plus DLC `re_dlc_000.pak` hold [SDF and OCIO shader definitions](../../../docs/reference/shaders.md#sdf-definitions-in-re-engine-paks). Patch PAKs `patch_002`–`patch_006` use KPKA 4.2 feature `0x60` (`KPKA_BLOCKS \| KPKA_HASH_TABLE`). |
| `depth_mode zero` | The game selects near = 0 at NVN device initialization. |

The profile uses the shared host and rewriter, with no game-specific cuts or host patches. [Game profile](game.tsv)

## Mac validation

Tested on an Apple M6 (16 GB, macOS 27.2.1, Xcode 27.2) in a 1920×1080 window with MetalFX temporal scaling (`960×540` → `1920×1080`), audio enabled, and the prebuilt Metal 4 pipeline archive (`DM_PSO_PREPARE=0`).

- **Cold first start through title and opening cutscenes:** reached Initial Settings, the title screen (**60.0–61.1 fps**, frame time p50 16.64–16.67 ms, GPU p50 6.05–8.09 ms, residency set ~4.28–4.40 GB), New Game (Standard Modern), the opening dossier cutscene (**57.3 fps**), the rainy street cutscene (**55.2–60.0 fps**, GPU p50 12.6–16.3 ms), and the first controllable Wrenwood Street scene ("Move (L)").
- **Controllable Wrenwood Street gameplay (continued from autosave):** stood and walked down the rainy street with camera rotation, subtitles, and Pause menu (`Plus`), with clean 1080p rendering and zero `[RED]` lines during gameplay. On chain `d6f20c636b91`, walking across nine 300-frame windows averaged **52.1 fps** (**48.3–56.9 fps**, frame time p50 **17.33–19.89 ms**, GPU p50 **17.22–19.70 ms**, residency set 9.15–9.74 GB, guest alias mapped 5.50 GB); standing at the autosave start (`ab2.log`, 7 windows) averaged **57.3 fps** (**53.4–59.7 fps**, GPU p50 **16.71 ms** avg / **15.89–17.85 ms**, `5c+d` G-buffer **4.43 ms** avg / **8.92 ms** max). After fixing [uncoalesced raw global loads](../../../docs/reference/shaders.md#uncoalesced-raw-global-loads-from-alignment-masked-offsets-sibling-guards-and-trailing-zero-carries) (chain `2f92375343cc`, 14,004 Wrenwood Street + paired shaders rebuilt, 0 failed), the same standing autosave (`after2.log` / warm-archive `after3.log`) dropped `5c+d` G-buffer to **3.36 ms** avg / **5.44 ms** max (**2.58 ms** avg warm) and GPU p50 to **15.64 ms** avg (**14.83–16.80 ms**; **15.17 ms** warm), reaching **16.57 ms** median frame time and **59.4–59.8 fps** on warm windows with identical visuals.

## Shaders

The split extracted 74,956 shaders (35,096 pixel, 27,401 vertex, 10,942 compute, 1,411 mesh, 41 domain, 35 hull, 30 geometry) and 118,864 variation pairs, matching all 908 unique shader keys in `pso_manifest.tsv.gz`. On chain `d6f20c636b91`, 74,952 of 74,956 shaders compiled for Mac, and the pipeline prebuild compiled 116,322 of 118,864 variation pairs (0 failed) plus all 1,019 prewarm manifest lines (699 render, 242 compute, 78 mesh; 0 failed).

Four domain shaders (`206fe7b9cf850198`, `367e59da4ff9e01d`, `45d00484d7b857e6`, `faac697e6b9500e2`, all from `re_chunk_000.pak.patch_005.pak#1c1050915a04f972`) failed Metal compilation with `use of undeclared identifier '_0'` on `uint gl_PatchVerticesIn = _0.gl_in.size();` (SPIRV-Cross emits `BuiltInPatchVertices` via `patch_stage_in_var_id` even when that ID is 0). None of the four was requested in the tested runs.

## Found on this game

- [SDF definitions in RE Engine PAKs](../../../docs/reference/shaders.md#sdf-definitions-in-re-engine-paks): patch PAKs `re_chunk_000.pak.patch_002.pak` through `patch_006.pak` set KPKA 4.2 feature bit `0x40` (`KPKA_HASH_TABLE`, combined as `0x60` with `KPKA_BLOCKS`), placing `{u32 count, u32 pad}` and `count` 16-byte entries between the entry table and the `0x20` block table (verified at `main+0x46f5b84` / `0x46f6420`).
- [Uncoalesced raw global loads from alignment-masked offsets, sibling guards, and trailing zero carries](../../../docs/reference/shaders.md#uncoalesced-raw-global-loads-from-alignment-masked-offsets-sibling-guards-and-trailing-zero-carries): 81 of 150 G-buffer pixel shaders (1,076 binds/frame, e.g. `acee113d1dc7611a` with 462 uncoalesced raw loads and a 435 KB metallib) failed `BuildRawCoalesceGroups` due to `ALdcBindless`'s `((Rb + off) & -4) + 4*k` offset form, sequential `if (cb_size >= k + 4)` sibling blocks, and trailing `x <u 0u` zero-carry terms; coalescing cut `acee113d1dc7611a` to 0 uncoalesced loads (117 KB metallib) and reduced Wrenwood Street GPU p50 by ~1.1–2.6 ms.

## Open

- **16 GB Mac residency pressure across long cutscene-to-gameplay transitions:** running straight from a cold New Game through the dossier and street cutscenes into Wrenwood Street pushed the Metal residency set past this 16 GB Mac's 12,124 MB recommended working set (`12,456 MB` / `kIOGPUCommandBufferCallbackErrorOutOfMemory` in run 1; `10,991 MB` followed by a MetalFX dedicated-queue GPU timeout in run 2), even though total mapped guest RAM was only 5.25 GB. The OOM census showed 6,880 MB of shared buffers (3,034 MB direct, 2,901 MB `gmem_map-only` virtual pool runs, and 945 MB deferred-release duplicates such as an 832 MB predecessor alongside its 837 MB successor as a sparse virtual pool grew) plus 37.8 GB of residency-set churn in 300 frames at `gmem_map` (`nvn_mtl.m`). Loading directly into the Wrenwood Street autosave stayed below the ceiling (9.74 GB) with no errors.
- **Four domain shaders (`gl_PatchVerticesIn`):** see [Shaders](#shaders); unencountered in the opening.
- **Eight FSR3 compute shaders with `c[24]` image handles:** same as [Resident Evil 7](../0400101024F7A000/README.md#open); `553260b1942d12f3` logged `B binding cp_i_cb24_44_ has no resolved slot number` at startup before MetalFX took over, with no visible artifact.
- **Float blend clamp:** the game enables [float blend clamp](../../../docs/reference/nvn-objects.md#float-blend-clamp-nvncommandbuffersetfloatblendclamp), which Metal cannot reproduce on floating-point overflow; no artifact seen in the opening.
- **Later gameplay, Mac app / iOS IPA builds, and iOS device validation:** not run; the 40 GiB alias reservation requires `com.apple.developer.kernel.extended-virtual-addressing` on iOS (as on [PRAGMATA](../0400C76024710000/README.md#reported-ios-runs)).
