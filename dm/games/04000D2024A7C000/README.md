# Monster Hunter Wilds (`04000D2024A7C000`)

Switch 2, display version 1.0.3 (in-game `Ver. 1.043.00.02`) from the NUP's `v0` record (no updates or DLC). Capcom's RE Engine with Havok and Wwise on Nintendo SDK 21.4.3 (`Ounce`, sharing its `sdk` and `subsdk2` build IDs with [Devil May Cry 5](../0400CA902660C000/README.md) and [Resident Evil 4](../0400569027BF4000/README.md)) and NVN2 API 231.39. The [profile](game.tsv) uses the shared host and rewriter with no game-specific cuts or host patches.

## What it needs

| Setting | Why |
|---|---|
| `modules main subsdk2 sdk` | `subsdk2` is `NintendoSDK_movie`. The host supplies the imports `main` needs from `subsdk0` (C / libc) and `subsdk1` (`NintendoSDK_DLSS`). RomFS also carries `nro/Party.nro` (registered by `.nrr/Party.nrr` and loaded through `nn::ro`). |
| `mem_reserve 0xA28000000`, `mem_alias 0xA00000000`, `mem_stack 0x10000000` | Startup reservations reach 37.97 GiB into the alias region (32.00 GiB at `main+0x60e0614` and 5.83 GiB at `main+0x60df9f4`), and active gameplay maps up to 7.25 GiB of physical alias memory (cannot fit the 4.375 GiB unentitled iPhone alias region). The heap request was 0.12 GiB. |
| `app_pool 0x240000000`, `sys_resource 0x2800000` | The Switch 2 application pool is 9 GiB. The NPDM declares 40 MiB of system resource, enabling virtual address memory. |
| `romfs_marker re_chunk_000.pak`, `zip_store .nro:.pak:.metallib`, `shader_groups re_chunk=sdf` | The RE Engine PAK (`re_chunk_000.pak`, 35.86 GiB RomFS) contains [SDF shader definitions](../../../docs/reference/shaders.md#sdf-definitions-in-re-engine-paks) using the 6th layout (`0x110`-byte entries at `+0x10`, `0x90`-byte stage headers, task shaders in the domain slot) and `0x90`-byte OCIO headers. |
| `depth_mode zero` | The boot log shows the game selecting near = 0 at NVN2 device initialization (`depth mode: near=0`). |
| `fps_target 60`, `present_interval display` | The game caps 3D scenes at 30 fps via both `nvnWindowSetPresentInterval(2)` and per-frame writes to `via.Application.MaxFps`. The shared RE Engine matcher (`dm/tools/fps_target.py`) locates `[main+0x16baf780]+0x43c` and its `GameThread` loop read (`main+0x5800b98`) structurally, lifting `MaxFps` to 60 while leaving `BaseFps` (60.0) as the real-time step unit (`DM_FPS_TARGET=30` or `0` restores 30 fps). |

## Mac validation

Tested on an Apple M6 (16 GB, macOS 27.3.1, Xcode 27.3 / `metalfe-32023.928.1`) in headless Metal offscreen mode with `DM_PSO_PREPARE=0`, MetalFX temporal scaling (`1162×656 → 1680×946`, swapchain `2240×1260`), and a focused 2,093-shader partial Mac development library built on chain `e0152b317579`.

From an empty save, the Mac host played the 4K 30 fps VideoToolbox H.264 CAPCOM / RE Engine intro movies, created save data, passed Initial Setup (Text/Voice Language, EULA scroll and Accept, Offline Mode, Brightness 1–3, Audio Mixing, Automatic Settings, Accessibility, Autosave), reached the real-time 3D Windward Plains Title Screen, played the 1080p 30 fps opening movie and real-time blizzard cutscene, completed Character Creation for both Hunter and Palico (naming both through `nn::swkbd::ModelessKeyboard` + `nn::imf`), transitioned through the Sandship intro into controllable 3D Windward Plains gameplay (`Desert Trotters — Follow the girl`, riding the Seikret across sand dunes with dust, shadows, rock archways, Balahara, HUD, and subtitles), and reloaded cleanly from autosave back into Windward Plains with no crashes.

- **Frame rate & performance (chain `e0152b317579`, `fps_target 60`, `present_interval display`):**
  - Initial Setup / UI menus: **60.0 fps** locked (frame time p50 **16.66–16.67 ms**, NVN submit+present p50 **0.27–0.32 ms**, GPU p50 **2.54–2.66 ms**).
  - Real-time 3D Title Screen (Windward Plains cliff): **60.0 fps** locked (F9600–F9900: frame time p50 **16.67 ms** / p95 **16.90–16.96 ms** / max **17.50–18.94 ms**, NVN submit+present p50 **2.42–2.43 ms**, submit CPU **2.37 ms** / wall **2.45 ms** / **29.38 M** insns/frame, GPU p50 **14.06–14.08 ms** / p95 **15.05–15.28 ms**, residency commits **5–11** / **0.1–0.3 ms** with `0` sparse index rebuilds; improved from baseline `14.1–14.3 fps`, GPU p50 `68.83–69.60 ms`, submit CPU `9.03 ms` / `168.4 M` insns, `5,276` residency commits / `6,407 MB` on chain `1298f53d4886`).
  - Windward Plains Sandship / Intro Gameplay (`Desert Trotters`, F14400–F15000): **56.0–58.9 fps** (frame time p50 **16.62–16.67 ms**, NVN submit+present p50 **2.06–2.30 ms**, submit CPU **2.72–2.78 ms** / wall **3.24 ms**, GPU p50 **10.78–12.69 ms**, `0` sparse index rebuilds; improved from baseline `14.2–16.6 fps`, GPU p50 `63.76 ms`, submit CPU `7.20 ms` / wall `14.78 ms`, `3,153` residency commits on chain `1298f53d4886`).
  - Heavy volumetric sandstorm / Balahara chase cutscene (F15600–F16200): **23.3–38.0 fps** (GPU p50 **25.07–29.79 ms** during heavy volumetric fog and streaming texture uploads, with zero GPU OOM).
  - Character Creation (earlier chain `1298f53d4886`, native 30 fps cap): **30.0 fps** locked (GPU p50 **7.81–8.00 ms**).
- **Memory:** Initial Setup / Menus resident **4,050–4,329 MB**; Title Screen resident **6,572–6,825 MB**; Windward Plains gameplay resident **8,797–9,058 MB** (residency set **8,267–8,780 MB**).

## Found on this game

- [SDF definitions in RE Engine PAKs](../../../docs/reference/shaders.md#sdf-definitions-in-re-engine-paks): added the 6th SDF layout `(0x10, 0x110, 8, 0x90)`, NVN2 task shader (`ts`) acceptance in the SDF `ds` slot, and `0x90`-byte OCIO header / NVN2 validation in `dm/gfx/tools/kpka.py`.
- [Modeless keyboard (`nn::swkbd::ModelessKeyboard`) and `nn::imf`](../../../docs/reference/services.md#modeless-keyboard-nnswkbdmodelesskeyboard-and-nnimf): Switch 2 SDK 21+ HLE implementation for `nn::swkbd::ModelessKeyboard` and `nn::imf` in `dm/host/hle_swkbd.c` so character and Palico naming work without launching the missing library applet.
- [Identity RMW atomics in spin-waiting compute shaders (`noop_rmw_atomics`)](../../../docs/reference/shaders.md#identity-rmw-atomics-in-spin-waiting-compute-shaders-noop_rmw_atomics): rewrites 32-bit integer relaxed identity RMW atomics (`atomic_fetch_{or,add,xor}_explicit(..., 0u)` / `and(..., 0xffffffffu)`) to `atomic_load_explicit`, cutting RE Engine's three persistent culling compute shaders by `408×` to `>1,000×` (`~40–55 ms → <0.1 ms`) and Windward Plains GPU p50 by `4.9–5.9×`.
- [Pool-keyed sparse indirect index page tables and read-only `ib_is_sparse`](../../../docs/reference/frame-rate.md#pool-keyed-sparse-indirect-index-page-tables-and-read-only-ib_is_sparse): shares one page table per sparse virtual pool across all index-buffer offsets (isolated by per-pool `map_gen` and `g_phys_pool_gen`) and makes `ib_is_sparse` read-only via `mtl_pool_span`, dropping Title Screen sparse index rebuilds from `4,856 / 6,363 MB` to `0`, cutting submit CPU `9.03 → 2.37 ms`, and preventing unused 316 MB `REACH_SPAN` allocation OOMs during Windward Plains streaming.
- [RE Engine's MaxFps in the application loop](../../../docs/reference/frame-rate.md#re-engines-maxfps-in-the-application-loop): extended `fps_target.py` to match Switch 2 RE Engine scheduling and 32-byte-aligned direct `adrp+add` accessors (`[main+0x16baf780]+0x43c`) and added the `TIMING_PAGE` trampoline at `main+0x5800b98` (`RE_ENGINE_FPS_TARGET`) so per-frame game writes back to `30.0f` do not override `fps_target 60`.

## Shaders

The split extracted 221,845 shaders (107,337 vertex, 101,294 pixel, 9,661 compute, 3,358 mesh, 61 geometry, 60 domain, 60 hull, 14 task) and 101,228 variation pairs from `re_chunk_000.pak` with zero `[RED]` errors and zero unmapped runtime shader keys. On chain `e0152b317579`, the focused 2,094-shader Mac development library compiled 2,093 shaders with 0 undecoded bindings and 0 unfillable driver reads; 1 compute shader (`bff5b79c11b11774`) failed Ampere translation (`SURED form 0010e800`). The committed `pso_manifest.tsv.gz` holds 1,763 prewarm entries (490 compute, 1,114 render, 159 mesh) recorded from the Mac development runs.

## Open

- Full 221,845-shader build (the focused 2,093-shader partial library left 58 additional shader misses deeper into the Windward Plains chase), later gameplay beyond `Desert Trotters`, final Mac app and iOS IPA builds, and iOS device validation remain open (the 40 GiB alias reservation requires `com.apple.developer.kernel.extended-virtual-addressing` on iOS, and ~9 GiB resident memory exceeds 8 GB iOS devices).
- 1 compute shader (`bff5b79c11b11774`) fails Ampere translation (`NotSupportedException: Ampere 59f at 0x12c0: SURED form 0010e800`).
- 7 render pipelines failed Metal function compilation on Xcode 27.3 (`metalfe-32023.928.1`, `Internal error during function compilation`), and 5 draws hit `user(locn1/2)` mismatches on pairs outside the partial build.
- Heavy volumetric sandstorm cutscenes (e.g. the Balahara eruption at F15900–F16200) still reach 25–30 ms GPU (~23–38 fps) on Apple M6.
- Known host/Metal notes: the game enables [float blend clamp](../../../docs/reference/nvn-objects.md#float-blend-clamp-nvncommandbuffersetfloatblendclamp), calls `DrawTexture` with blending enabled (`targets 0x1`), once pushed an unmapped buffer address `0x40000` at `c[24] + 0x118` in `c0e4155343e950ba_b` (frame 858, bound to a dummy buffer), and hit a short uniform fallback on `a02d0e2dbc731308_b`.
