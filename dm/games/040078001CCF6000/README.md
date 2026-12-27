# STREET FIGHTER 6 (`040078001CCF6000`)

Switch 2, display version 1.0.17 (in-game `Ver.2.0510.000`) from the NUP's `v0` record with 9 licence-only DLCs (`040078001CCF7001`–`040078001CCF7009`). Capcom's RE Engine with Havok and Wwise on Nintendo SDK 20.5.15 (`Ounce`, the same `sdk` build ID `820cd7d096aac448693f504400cc2375` as [Resident Evil Village Gold Edition](../0400B78024F7E000/README.md), [Resident Evil 7 Biohazard Gold Edition](../0400101024F7A000/README.md), [Resident Evil Requiem](../0400A58024718000/README.md), and [MONSTER HUNTER STORIES 3: TWISTED REFLECTION](../0400D1E0237CC000/README.md)) and NVN2 API 231.30. The [profile](game.tsv) uses the shared host and rewriter with no game-specific cuts or host patches.

## What it needs

| Setting | Why |
|---|---|
| `modules main sdk` | These modules, the host's hooks, and `/nro/Party.nro` (PlayFab Party, registered by `/.nrr/Party.nrr` and collected automatically by `nro_collect.py`) supply `main`'s imports; `subsdk0` (CUDA) and `subsdk1` (NGX / DLSS) are unused. |
| `mem_reserve 0xA28000000`, `mem_alias 0xA00000000`, `mem_stack 0x10000000` | Startup reservations reach 37.91 GiB into the alias region: 32.00 GiB at `main+0x8b097c8` (1.72 GiB mapped at startup, exceeding the compact 1.25 GiB iPhone VA cut) and 5.77 GiB at `main+0xaaf03a4`. The heap check measured 0.07 GiB. |
| `app_pool 0x240000000`, `sys_resource 0x1400000` | The Switch 2 application pool is 9 GiB. The NPDM declares 20 MiB of system resource, enabling virtual address memory. |
| `romfs_marker re_chunk_000.pak`, `zip_store .nro:.pak:.metallib`, `shader_groups re_chunk=sdf` | The 18 RE Engine PAKs (65.66 GB, base plus `patch_001`–`patch_017`) contain [SDF shader definitions](../../../docs/reference/shaders.md#sdf-definitions-in-re-engine-paks) using 0x108-byte entries at `+0x10` with 0x58-byte NVN2 stage headers. |
| `depth_mode zero` | The boot log shows the game selecting near = 0 at NVN device initialization. |

## Mac validation

Tested on an Apple M6 (16 GB, macOS 27.3, Xcode 27.3 / `metalfe-32023.928.1`) with audio enabled, MetalFX temporal scaling (`960×540 → 1920×1080`), and a focused 9,574-shader partial Mac library built on chain `b3d20dccbc53`.

From an empty save, the Mac host passed the Health Warning, RE Engine 1080p H.264 intro movie (VideoToolbox), middleware splash, Language selection, Autosave notice, EULA, Analytics consent, Title Screen (`Ver.2.0510.000`), Offline Mode prompts, 1080p opening intro movie, Main Mode Selection (`World Tour` / `Battle Hub` / `Fighting Ground`), Fighting Ground preview and mode menu (all 9 DLC licences mounted and full 26-character roster present), Fighting Ground Luke vs Ryu tutorial intro, Versus One-on-One Match Settings, 3D Stage Select, 3D Character Select (full 3D Luke model), and Versus match entry, with 0 non-partial-library `[RED]` lines and 0 audio underruns across 24,000 callbacks.

- **Frame rate:**
  - Title Screen & Offline prompts: **60.0 fps** locked (frame time p50 **16.67 ms**, p95 **16.70 ms**, NVN submit+present p50 **0.27 ms**, GPU p50 **3.64 ms**).
  - Fighting Ground preview & mode menu: **59.4–60.0 fps** (frame time p50 **16.65–16.67 ms**, p95 **16.71–16.96 ms**, NVN submit+present p50 **0.52–0.74 ms**, GPU p50 **6.59–6.74 ms**).
  - Versus One-on-One Settings & 3D Stage / Character Select: **59.2–60.0 fps** steady-state (frame time p50 **16.66–16.67 ms**, p95 **16.72–17.02 ms**, NVN submit+present p50 **0.69–1.18 ms**, GPU p50 **4.02–6.82 ms**; 54.9–58.1 fps during match asset streaming / transition frames).
- **Memory:** Title screen resident **3,112–3,280 MB**, GPU allocated **778–994 MB**; Fighting Ground steady-state resident **5,193–5,217 MB**, GPU allocated **2,144–2,181 MB** (flat across 2,100 frames); 3D Character Select / Versus match load resident **6,275–7,203 MB**, GPU allocated **2,895–3,463 MB**.

## Shaders

The split extracted 78,835 shaders (37,404 pixel, 31,201 vertex, 10,131 compute, 64 geometry, 20 domain, 15 hull) and 152,601 variation pairs from 1,586 SDF entries (28 non-empty, 0 OCIO) across the 18 PAKs with zero `[RED]` errors. On chain `b3d20dccbc53`, the focused 9,574-shader Mac development library compiled all 9,574 shaders with 0 failures. The committed `pso_manifest.tsv.gz` holds 332 prewarm entries (69 compute, 263 render) recorded from the Mac development runs.

## Found on this game

- [SDF definitions in RE Engine PAKs](../../../docs/reference/shaders.md#sdf-definitions-in-re-engine-paks): 28 non-empty SDF files combine Monster Hunter Rise's 0x108-byte entries at `+0x10` with PRAGMATA's 0x58-byte NVN2 stage record headers (`(0x10, 0x108, 8, 0x58)`), added as the fifth layout in `dm/gfx/tools/kpka.py` with `n == 1` tie-breaking when layouts share `(base, lens, at)`.
- [Unread and fullscreen-triangle attachment load elision](../../../docs/reference/rendering.md#unread-and-fullscreen-triangle-attachment-load-elision), [Exact sparse virtual-pool backing overlap and O(log M) interval table](../../../docs/reference/rendering.md#exact-sparse-virtual-pool-backing-overlap-and-olog-m-interval-table), and [NVN2 argument-block reuse and slot patching](../../../docs/reference/rendering.md#nvn2-argument-block-reuse-and-slot-patching): in steady-state Fighting Ground (Apple M6, 1920×1080, 1,201 frames `F3300–F4500`, 265 draws/frame, 9,574-shader library on chain `7b495cefded7`), `@rt_load_mb` p50 fell from **431.25 to 182.26 MB/frame** (−57.7%, −14.9 GB/s at 60 fps), `@rt_store_mb` p50 from **396.03 to 388.12 MB/frame** (−2.0%), `@pass_full_rw` from **68 to 20** (−70.6%), `@passes` from **86 to 82**, `@sub_instr` p50 from **13.38M to 11.08M** (−17.2%), `@sub_cpu_ms` p50/p95 from **0.93/1.08 to 0.90/0.96 ms** (−3.1%/−11.1%), `[cpuprof] arguments` from **74.03 to 47.74 ms** per 5 s (−35.5%), and `[cpuprof] pipeline` from **10.40 to 6.62 ms** (−36.3%). Because SF6 runs VSync-capped at 60.0 fps using ~38% of the M6 GPU, macOS DVFS scales GPU clocks down after the 57.7% attachment-load drop (`@gpu_ms` p50 `6.39 → 6.72 ms` while holding 60.0 fps).

## Open

- Full 78,835-shader build (the 9,574-shader partial library left 205 additional character/stage shaders unbuilt on Versus match entry), extended live match combat and World Tour gameplay, final Mac app and iOS IPA builds, and iOS device validation remain open (the 40 GiB alias reservation requires `com.apple.developer.kernel.extended-virtual-addressing` on iOS).
