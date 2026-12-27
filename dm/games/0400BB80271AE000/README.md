# Dragon’s Dogma 2: Dark Arisen (`0400BB80271AE000`)

Switch 2, display version 1.4.20 from the NUP's `v0` record (no updates or DLC). Capcom's RE Engine with Havok and Wwise on Nintendo SDK 22.2.0 (`Ounce`, sharing its `sdk` and `subsdk2` build IDs with [Fire Emblem Fortune's Weave](../04007EF01F8AE000/README.md)) and NVN2 API 231.40. The [profile](game.tsv) uses the shared host and rewriter with no game-specific cuts or host patches.

## What it needs

| Setting | Why |
|---|---|
| `modules main subsdk2 sdk` | `subsdk2` is `NintendoSDK_movie`. The host supplies the imports `main` needs from `subsdk0` (C / libc) and `subsdk1` (`NintendoSDK_DLSS`). |
| `mem_reserve 0xA28000000`, `mem_alias 0xA00000000`, `mem_stack 0x10000000` | Startup reservations reach 37.96 GiB into the alias region (32.00 GiB at `main+0x3dc2454` and 5.82 GiB at `main+0x3dc2984`), and active gameplay maps up to 5.00 GiB of physical alias memory. Testing the compact 4.375 GiB unentitled iPhone alias layout (`DM_ALIAS_SIZE=0x118000000`, where the engine-wide `alias_only` rule shrinks VA to 1.25 GiB and GPU budget to 2.75 GiB) aborted in `nn::diag::Abort` at `main+0x86204c8` once mapped memory reached 2.77 GiB on the title screen. The heap request was 0.12 GiB. |
| `app_pool 0x240000000`, `sys_resource 0x2800000` | The Switch 2 application pool is 9 GiB. The NPDM declares 40 MiB of system resource, enabling virtual address memory. |
| `romfs_marker re_chunk_000.pak`, `zip_store .pak:.metallib`, `shader_groups re_chunk=sdf` | The single 49.10 GiB RE Engine PAK (`re_chunk_000.pak`, alongside `/natives/NSW2/runtime.args`) contains [SDF shader definitions](../../../docs/reference/shaders.md#sdf-definitions-in-re-engine-paks). |
| `depth_mode zero` | The boot log shows the game selecting near = 0 at NVN2 device initialization (`depth mode: near=0`). |

## Mac validation

Tested on an Apple M6 (16 GB, macOS 27.3, Xcode 27.3 / `metalfe-32023.928.1`) with audio enabled, MetalFX temporal scaling (`960×540 → 1920×1080`), `DM_PSO_PREPARE=0`, and a focused 12,826-shader partial Mac development library built on chain `67e9d44ed5a0`.

From an empty save, the Mac host passed Initial Setup (Language Settings, Max/Min/Brightness, Age prompt, Data Processing consent, Online Communication set to No), the real-time 3D Vernworth town-square Title Screen, New Game (Normal Mode), the 1080p 30 fps VideoToolbox H.264 coronation opening movie, the 3D prisoner lineup and Character Creator (Fighter vocation, armor, skin, hair, and lighting rendered cleanly), Fiska's Gaol dialogue, autosave creation and reload, and controllable 3D gameplay in the Gaol / Excavation Site, with 0 audio underruns (52,000 callbacks in the reload gameplay run; 352,000 callbacks in the initial setup-to-creator run) and no crashes.

- **Frame rate:**
  - Real-time 3D Title Screen (Vernworth square): **60.0 fps** locked across steady-state 300-frame windows (frames 2700–3000: frame time p50 **16.65–16.66 ms**, p95 **17.25–17.28 ms**, on-screen p99 **16.67–25.00 ms**, NVN submit+present p50 **3.74–4.45 ms**, GPU p50 **12.88–13.01 ms**).
  - Gaol / Excavation Site controllable 3D gameplay: **59.7–60.0 fps** across five consecutive 300-frame windows (frames 9300–10500: frame time p50 **16.66–16.67 ms**, p95 **16.70–16.72 ms**, NVN submit+present p50 **7.64–7.75 ms**, GPU p50 **11.02–11.81 ms**).
- **Memory:** Title screen resident **7,992–7,996 MiB**, GPU allocated **6,711 MB**; Gaol gameplay steady-state resident **8,472–8,487 MiB**, GPU allocated **6,980–6,981 MB** (flat across 3,600 frames from F8100 to F11700).

## Shaders

The split extracted 150,945 shaders (76,261 pixel, 47,543 vertex, 16,802 compute, 10,234 mesh, 40 domain, 36 hull, 29 geometry) and 203,135 variation pairs from `re_chunk_000.pak` with zero `[RED]` errors. On chain `67e9d44ed5a0`, the focused 12,826-shader Mac development library (pair-expanded from 977 runtime-requested keys) compiled all 12,826 shaders with 0 failures, 0 undecoded bindings, and 0 unfillable driver reads. The committed `pso_manifest.tsv.gz` holds 1,379 prewarm entries (390 compute, 888 render, 101 mesh) recorded from the Mac development runs.

## Open

- Full 150,945-shader build (the 12,826-shader partial library left 24 additional shader load misses during the Gaol reload run), later gameplay beyond the Gaol / Excavation Site, final Mac app and iOS IPA builds, and iOS device validation remain open (the 40 GiB alias reservation requires `com.apple.developer.kernel.extended-virtual-addressing` on iOS, and 8.5 GiB resident memory exceeds 8 GB iOS devices).
- The game enables [float blend clamp](../../../docs/reference/nvn-objects.md#float-blend-clamp-nvncommandbuffersetfloatblendclamp), which Metal cannot reproduce on floating-point overflow; the checked scenes showed no visible artifact from it.
- Once per run during scene load (frame 1636 / 1649), shader `bbbce0c937bc65e3_b` pushed an unmapped buffer address `0x40000` at `c[24] + 0x508`, which the host bound to a dummy buffer; no visual artifact was observed.
