# Resident Evil Village Gold Edition (`0400B78024F7E000`)

Switch 2, display version 1.1.0 from the NUP's `v0` record (with licence-only DLC `0400B78024F7F001`). Capcom's RE Engine with Havok and Wwise on Nintendo SDK 20.5.15 (`Ounce`, the same `sdk` build ID as [Resident Evil 7 Biohazard Gold Edition](../0400101024F7A000/README.md) and [Resident Evil Requiem](../0400A58024718000/README.md)) and NVN2 API 231.30. The [profile](game.tsv) uses the shared host and rewriter with no game-specific cuts or host patches.

## What it needs

| Setting | Why |
|---|---|
| `modules main sdk` | These modules and the host's hooks supply all 935 of `main`'s imports; `subsdk0` and `subsdk1` are unused. |
| `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000` | Unpatched startup reservations reach 39.06 GiB into the alias region (32.00 GiB at `main+0x7779b74` and 6.92 GiB at `main+0x8889a9c`). The engine-wide `alias_only` rule in `dm/tools/engine_patches.py` ([RE Engine's 32 GiB virtual allocator and 6.9 GiB GPU pool on Switch 2](../../../docs/reference/memory.md#re-engines-32-gib-virtual-allocator-and-69-gib-gpu-pool-on-switch-2)) shrinks them to 1.25 GiB and 2.75 GiB on iOS (`+4.14 GiB` reach inside the standard 4.375 GiB unentitled free-signed iPhone alias region); Mac restores the original 32 GiB / 6.92 GiB layout automatically under its 128 GiB alias region. The heap request was 0.12 GiB. |
| `app_pool 0x240000000`, `sys_resource 0x1400000` | The Switch 2 application pool is 9 GiB. The NPDM declares 20 MiB of system resource, enabling virtual address memory. |
| `romfs_marker re_chunk_000.pak`, `zip_store .pak:.metallib`, `shader_groups re_chunk=sdf` | The two RE Engine PAKs (24.16 GB) contain [SDF shader definitions](../../../docs/reference/shaders.md#sdf-definitions-in-re-engine-paks). |
| `depth_mode zero` | The boot log shows the game selecting near = 0 at NVN device initialization. |

## Mac validation

Tested on an Apple M6 (16 GB, macOS 27.3, Xcode 27.3) with audio enabled, MetalFX temporal scaling (`960×540` / `1280×720` → `1920×1080`, presented at `3840×2160`), and `DM_PSO_PREPARE=0` (background prewarm of the 2,670-row `pso_manifest.tsv.gz`).

From an empty save, the Mac host (`DM_ALIAS_SIZE=0xA00000000`) passed Initial Settings, the typewriter loading screen, and the opening storybook intro directly into controllable first-person gameplay in Ethan's house (`(R) Look`), where right-stick camera look and movement into the dining room rendered cleanly with 0 audio underruns and no crashes or unexpected `[RED]` lines.

- **Frame rate:** **60.0 fps** locked in Ethan's house across steady-state 300-frame windows (frames 12000–14400: **59.8–60.4 fps**, frame time p50 **16.66–16.68 ms**, p95 **16.83–17.63 ms**, NVN submit+present p50 **2.55–2.69 ms**, GPU p50 **7.85–8.80 ms**).
- **Memory:** stable across >1 minute in Ethan's house (frames 12300–16200: resident **6,317–6,424 MB**, GPU allocated **3,964–3,980 MB**, residency set **3,443 MB** / 1,924 allocations with 0 residency commits per 300 frames).
- **Free-signed iPhone 4.375 GiB alias layout (`DM_ALIAS_SIZE=0x118000000`):** with the engine-wide `alias_only` rule (`main+0x775b104` 32 GiB → 1.25 GiB, `main+0x775cd38` and `main+0x89c0f44` 16 GiB → 2.75 GiB), the rewritten binary booted through the title screen, loaded the Ethan's house autosave, and rendered controllable 3D gameplay in Ethan's house (`(L) Walk`) at **60.0 fps** (frames 4800–5400: frame time p50 **16.67 ms**, p95 **16.77–16.78 ms**, GPU p50 **6.90–7.22 ms**) with total alias reach **`+4.14 GiB`** inside `4.375 GiB` (240 MiB alias headroom; virtual allocator mapped `0x3b4c0000` / end `0x43a00000` = 1.06 GiB inside 1.25 GiB; GPU pool 2.75 GiB; total mapped physical memory 3.74–3.78 GiB; resident 5,822 MB, GPU allocated 3,619 MB). Under the default 128 GiB Mac alias region, `loader.c` restores the original 32.00 GiB + 6.92 GiB layout (`+39.06 GiB`).

## Shaders

The split extracted 84,973 shaders (37,910 pixel, 32,466 vertex, 12,637 compute, 1,780 mesh, 94 domain, 46 hull, 40 geometry) and 135,879 variation pairs. All 2,299 unique shader keys in `pso_manifest.tsv.gz` matched `shader_map.tsv`.

On chain `8c76fb9e5c5b` (with `metalfe-32023.928.1` via `own_compilers.py`), the focused build compiled all 11,103 paired shaders expanded from the 2,299 manifest keys with 0 failures (pixel shader `72fcce04571d9973` initially reported an undecoded texture binding `fp_t_cb65560_30410007`). The opening run requested 4 additional tessellation stage keys (`9a3244648b404ba4`, `588d68b6e775f1a6`, `64f759b5ac81815`, `e0c89a57d4ab36b4`); a follow-up build compiled all 440 shaders expanded from those 4 keys with 0 failures. Background prewarm completed all 2,670 manifest rows (2,411 render, 259 compute; 0 skipped or missing).

- Resolved (chain `71fc1596962d`): pixel shader `72fcce04571d9973`'s undecoded `fp_t_cb65560_30410007` binding came from a register-reused push-constant float (`c[24][0x1c]`) merging with a `@P6` handle (`c[2][0x1b0] | 0x10400000`) read past `BRA.!P6` ([Handles built under a guard](../../../docs/reference/shaders.md#handles-built-under-a-guard-the-reads-guard-cannot-be-tied-to)). Canonical guard matching in `Utils.BlockConditionsMatch` and handle-bank filtering in `BindlessElimination.TryTableHandle` resolved `72fcce04571d9973` and 347 of 357 RE Village phi-handle shaders statically (0 undecoded bindings, 0 runtime `c2` reads in `72fcce04571d9973`).

## Found on this game

- [RE Engine's 32 GiB virtual allocator and 6.9 GiB GPU pool on Switch 2](../../../docs/reference/memory.md#re-engines-32-gib-virtual-allocator-and-69-gib-gpu-pool-on-switch-2): engine-wide `alias_only` rule (`dm/tools/engine_patches.py`) shrinks the 32 GiB virtual allocator and 16 GiB GPU pool cap to 1.25 GiB / 2.75 GiB on iOS so the game fits the standard 4.375 GiB free-signed iPhone alias region without `extended-virtual-addressing`.

## Open

- Full 84,973-shader build, later gameplay beyond Ethan's house, final Mac app / iOS IPA builds, and on-device iPhone testing remain open.
- The game enables [float blend clamp](../../../docs/reference/nvn-objects.md#float-blend-clamp-nvncommandbuffersetfloatblendclamp), which Metal cannot reproduce on floating-point overflow; the opening showed no visible artifact from it.

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports a short check of build 1.1.0 on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main`: **38–60 fps** through the prologue and house with no OOM. Without an offline GPU pipeline archive (`--gpu` / `PSO_GPUS`), first-launch prebuild of all 135,879 variation pairs takes hours on-device; `DM_PSO_PREBUILD=0` skipped it and played cleanly. Longer play remains untested.
