# Onimusha: Way of the Sword (`0400D940263CC000`)

Switch 2, display version `1.0.1` from the NUP's `v0` record (`.nup` `[v131072]`, `31.72 GB`, no separate updates or DLC). Capcom's RE Engine with Havok and Wwise on Nintendo SDK `21.4.3` (`Ounce`, sharing its `sdk` and `subsdk2` build IDs with [Devil May Cry 5](../0400CA902660C000/README.md) and [Resident Evil 4](../0400569027BF4000/README.md)) and NVN2 API `231.39`. The [profile](game.tsv) uses the shared host and rewriter with no game-specific cuts or host patches.

## What it needs

| Setting | Why |
|---|---|
| `modules main subsdk2 sdk` | `subsdk2` is `NintendoSDK_movie`. The host supplies the imports `main` needs from `subsdk0` (C / libc) and `subsdk1` (`NintendoSDK_DLSS`). |
| `mem_reserve 0xA28000000`, `mem_alias 0xA00000000`, `mem_stack 0x10000000` | Startup reservations reach `37.79 GiB` into the alias region (`32.00 GiB` at `main+0x1961a64` and `5.65 GiB` at `main+0xc98af4`), and Rendaino gameplay maps up to `4.00 GiB` of physical alias memory. Under `DM_ALIAS_SIZE=0x118000000` (`4.375 GiB` unentitled iPhone alias layout), the shared `OBS_RE_ENGINE_REGION` observation gates (`main+0x19614cc`, `main+0x196253c`, `main+0x1961398`) shrank VA to `1.25 GiB` and the GPU cap to `2.75 GiB` (`+4.14 GiB` reach), which ran the Title Screen cleanly at `60.0 fps` (`2.51 GiB` mapped) and then aborted in `nn::diag::Abort` at `main+0x743f14c` while loading Rendaino once mapped alias memory reached `3.50 GiB`. The heap request was `0.12 GiB`. |
| `app_pool 0x240000000`, `sys_resource 0x2800000` | The Switch 2 application pool is `9 GiB`. The NPDM declares `40 MiB` of system resource, enabling virtual address memory. |
| `romfs_marker re_chunk_000.pak`, `zip_store .pak:.metallib`, `shader_groups re_chunk=sdf` | The two RE Engine PAKs (`re_chunk_000.pak` `31.82 GB` and `re_chunk_000.pak.patch_002.pak` `2.08 GB`, alongside `/natives/NSW2/runtime.args`) contain [SDF shader definitions](../../../docs/reference/shaders.md#sdf-definitions-in-re-engine-paks). |
| `depth_mode zero` | The boot log shows the game selecting `near = 0` at NVN2 device initialization (`depth mode: near=0`). |

The shared RE Engine `MaxFps` matcher (`fps_target.py`) also locates `MaxFps` at `[main+0xc80cea8]+0x43c` (`main+0x196372c`), and `OBS_RE_ENGINE_REGION` matches all three Switch 2 RE Engine allocator sites cleanly. The Switch 2 build runs natively at `60 fps` on the title screen, opening cutscene, and Rendaino gameplay, so no `fps_target` override is set.

## Shaders and pipeline prewarm

- `shader_split.py` extracted `151,693` shaders (`73,096` pixel, `57,166` vertex, `17,887` compute, `3,375` mesh, `98` domain, `41` hull, `30` geometry) and `250,513` variation pairs from the two RE Engine PAKs with zero `[RED]` errors.
- On chain `6fb7777ce1a5`, a focused `909`-shader Mac development library (seeded from the `872` keys in the inbox prewarm manifest plus `37` additional keys seen during the Rendaino cutscene and gameplay) compiled all `909` shaders with `0` failures, `0` undecoded bindings, `0` unfillable driver reads, and `0` lost without failing.
- The committed [prewarm seed](pso_manifest.tsv.gz) holds `984` rows (`313` compute, `581` render, `90` mesh), merging `153` new entries recorded on the Mac development host with the `831` existing inbox rows.

## Mac validation

Tested on 2027-01-02 on an Apple M6 (`16 GB`, macOS `27.3.1` build `26C91`, Xcode `27.3` build `27C47` / `metalfe-32023.928.1`, `1920 × 1080` NVN swapchain with MetalFX temporal scaling `960 × 540 → 1920 × 1080`) with `DM_LANG=en-US DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_PSO_PREPARE=0`:

- **Fresh-save boot through Rendaino gameplay:** booted cleanly through the Health Warning, `1920 × 1080` `30 fps` VideoToolbox H.264 intro movie, new saved data creation (`data001Slot.bin`), Initial Settings (`+` to close), autosave notice, Title Screen (`Ver. 01.000.001`), real-time 3D Main Menu (Oni Gauntlet & sword), New Game (Action difficulty), Rendaino opening cutscene (`Hold +` to skip), autosave reload via **Continue**, and controllable 3D combat/lock-on gameplay in Rendaino.
- **Audio:** `audio #1` (`OutputStream`, Wwise, `48 kHz` stereo) logged `0` underruns (`0.0 ms` zero-padded) across `100,000` callbacks in the fresh-save run and `30,000` callbacks in the Continue reload run.
- **Memory:** Title Screen / 3D Main Menu settled at `3,358–3,544 MiB` footprint (`3,240 MiB` resident, `2,486 MB` GPU allocated); Rendaino 3D gameplay settled flat at `7,787 MiB` footprint (`7,789 MB` resident, `7,198 MB` GPU allocated) across consecutive steady-state windows (`frames 5,700–6,600`) in the Continue run (`7,890–7,921 MiB` across `frames 18,000–19,500` in the fresh-save run).

## Frame rate

Measured windowed (`1920 × 1080` NVN swapchain, `2560 × 1440` drawable, MetalFX temporal scaling `960 × 540 → 1920 × 1080`, `DM_PSO_PREPARE=0`) on an Apple M6 (`16 GB`, macOS `27.3.1`), settled 300-frame host timing/power windows:

| Scene | Frame window | FPS | Frame time p50 / p95 (ms) | NVN submit+present p50 / p95 (ms) | GPU p50 / p95 (ms) |
|---|---|---:|---:|---:|---:|
| Logo / intro video (`1920 × 1080` H.264) | Frames 300–600 | 29.9 (native 30 fps) | 33.33 / 33.42 | 0.51 / 1.37 | 6.65 / 7.81 |
| Title screen & 3D Main Menu | Frames 6,600–9,000 | 60.0 | 16.66–16.67 / 16.71–16.74 | 0.53–0.55 / 0.61–0.64 | 5.24–6.21 / 7.64–9.98 |
| Rendaino opening cutscene (3D) | Frames 12,300–12,600 | 60.0 | 16.63 / 18.23 | 2.16 / 4.00 | 16.11 / 17.61 |
| Rendaino controllable 3D gameplay (Continue reload, baseline `6fb7777ce1a5`) | Frames 5,700–6,600 | 60.0 | 16.67 / 16.85–16.87 | 2.45–2.52 / 3.00–3.25 | 9.75–9.78 / 10.99–11.19 |
| Rendaino controllable 3D gameplay (Continue reload, chain `3b1e5fc405ec`) | Frames 6,300–6,900 | 60.0 | 16.66–16.67 / 16.82–16.83 | 2.58–2.76 / 3.12–3.28 (`7.84–8.17 M` cycles at `2.98–3.27 GHz`, `1.51–1.65 W`) | 9.25–9.29 / 10.11–10.61 |
| Rendaino controllable 3D gameplay (fresh-save run) | Frames 18,000–19,500 | 60.0 | 16.66–16.67 / 16.83–17.13 | 2.32–2.46 / 2.87–5.05 | 9.79–11.39 / 11.70–13.61 |

## Found on this game

- [Out-of-order `vtex` sequence fast path, `pool_seen_scan` delta skipping, sparse slot caches, boolean/ternary fullscreen-triangle reflection, and pre-pass lazy-clear batching](../../../docs/reference/frame-rate.md#out-of-order-vtex-sequence-fast-path-pool_seen_scan-delta-skipping-sparse-slot-caches-booleanternary-fullscreen-triangle-reflection-and-pre-pass-lazy-clear-batching) — cut Rendaino attachment loads `233–234 → 190 MB/frame`, GPU p50 `9.74–9.78 → 9.25–9.29 ms`, `NVN queue replay` `9.69–9.89 M → 7.84–8.17 M` cycles/frame (`−19%`), and CPU energy `2.03–2.30 W → 1.51–1.65 W` (`−25%`).

## Open

- Full `151,693`-shader build (the focused `909`-shader partial development library left `8` additional shader load misses during the Rendaino Continue run), extended combat and later areas beyond Rendaino, final Mac app (`--platform mac-app`) and iOS IPA (`--platform ios`) builds, and on-device iOS validation remain open (the `40 GiB` alias reservation requires `com.apple.developer.kernel.extended-virtual-addressing` on iOS, and `7.8 GiB` resident memory exceeds `8 GB` iOS devices).
- The game enables [float blend clamp](../../../docs/reference/nvn-objects.md#float-blend-clamp-nvncommandbuffersetfloatblendclamp), which Metal cannot reproduce on floating-point overflow; the checked scenes showed no visible artifact from it.
