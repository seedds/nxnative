# Persona 3 Reload (`040091C0232EE000`)

Switch 2 update `v262144` (the NUP carries no display-version metadata; 14 license-only DLC addons are bundled). Unreal Engine 4.27.2, Nintendo SDK 19.3.5 (Ounce), NVN2 231.16, CRIWARE audio, Oodle, and `NintendoSDK_movie` (`subsdk0`).

**Mac opening verified.** Tested on an Apple M6 Mac (16 GB, macOS 27.2.1) with the development host and the 1,957-key `--seen-shaders` Mac library (`DM_AUDIO=1`, 1920×1080): first-run online prompt, ATLUS / Unreal logos, H.264 opening movie (`[movie]`), 3D title screen, main menu, New Game (Normal), 14 DLC notices, opening anime cutscene, and playable 3D Iwatodai Station during the Dark Hour (character movement and camera rotation verified, 0 non-library `[RED]` lines, 0 audio underruns across 60,000 callbacks, 0 missing shaders). No final Mac `.app`, full 32,293-shader library, or iOS `.ipa` build was made yet.

## Frame rate

The game ships capped at 30 fps (`t.MaxFPS = 30`, `rhi.SyncInterval = 2`). The shared Unreal console-variable matcher (`ue_cvar`) unlocks it to 60 fps (`t.MaxFPS 30 → 60`, `rhi.SyncInterval 2 → 1`), so the profile sets `fps_target 60`.

Measured on Apple M6 (16 GB, macOS 27.2.1, 1920×1080, partial 1,957-shader library, Iwatodai Station):

| Mode | Settled FPS | Frame time p50 / p95 | Submit+present p50 | GPU p50 / p95 | CPU |
|---|---:|---:|---:|---:|---:|
| Stock (`DM_FPS_TARGET=0`) | 30.0 | 33.4 ms / — | — | 6.9–7.3 ms / — | — |
| `fps_target 60` (`DM_AUDIO=1`, full station geometry) | 60.0 | 16.62–16.76 / 17.56–17.86 ms | 1.54–1.64 ms | 6.45–6.60 / 7.74–8.62 ms | 43–45% (1.08–1.23 W) |

In playable Iwatodai Station at 60 fps, the Metal residency set reached 3,255 MB (`GPU allocated` ~2.7–3.3 GB).

## Shaders

- `xrd777/Content/Paks/` stores inline Unreal Engine 4.27 shaders inside IoStore `.utoc`/`.ucas` packages and `pakchunk0-Sage.pak#Engine/GlobalShaderCache-SF_GLSL_SAGE.bin` using `LSLG`-prefixed NVN2 Sage records (including 8 ray-tracing modules in `S1`/`S2`/`S3` records with the older SDK 19 RTCore 56-byte outer header).
- `shader_split.py` extracts **32,293** unique shaders (4,373 vertex, 26,580 pixel, 1,261 compute, 71 geometry, 8 raytracing) with 0 unreadable files.
- The game sets near-zero depth (`depth_mode zero`).
- `shader_seen.tsv` records the 1,957 shader keys requested from launch through playable Iwatodai Station (all 1,957 compiled cleanly with 0 failures).
- **Open.** A full 32,293-shader library (and its stamped `c1_full.tsv` / `cb_extent.tsv`) has not been built yet; the partial library emits the expected unstamped-library warnings at startup. Its 8 stock UE4 global ray-tracing modules include kind-5 any-hit `DefaultOpaqueAHS_20` (`f2e2752c2005ca2e`, `RET.ABS.NODEC R6` at `+0xe0`) and ray-generation modules with indirect scene loads, outside the current RT runtime subset; full builds now skip `rt_library_b` with `[RED]` instead of aborting ordinary shaders.

## Driving it on the Mac

Build the development host and the recorded opening shaders with `scripts/build_ipa_from_nsp.py "<game folder>" --platform mac --seen-shaders`, then run its printed `dmhost` command. At the first-run online prompt press `B` then `A`; skip the opening movie with `Plus`, pick New Game and a difficulty with `A`, dismiss the DLC notices with `A`, and skip the intro cutscene with `Plus` to enter Iwatodai Station.

## Address space

On the Mac, the host opens a 128 GiB alias region; Unreal reserves 62 GiB at alias `+0.06 GiB` from `main+0x1825f04` and maps ~2.26 GiB in Iwatodai Station. The shared `ue_region` (via `SageVirtualAddressSpaceSize`: size store `main+0x1825efc`, `AllocateAddressRegion` at `main+0x1825f00` in `nninitStartup`'s `0x1825a40`), `ue_malloc` (`FMallocBinned3`), and `ue_cvar` matchers match automatically.

**Resolved (iOS launch exit, [#4043](https://github.com/seedds/nxnative/issues/4043)).** `ue_region.py` previously only looked for `SwitchVirtualAddressSpaceSize`, missing this Switch 2 `Sage` build's `SageVirtualAddressSpaceSize` option and causing iOS builds to exit in `nninitStartup` on the 62 GiB reservation. With `SageVirtualAddressSpaceSize` recognized, the reporter confirmed the game boots and runs on an iPad Pro M4 (`--romfs separate`). **Open:** deeper iOS gameplay and performance measurements remain unverified.

## Found on this game

- [Unreal's engine address region and its options](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options) (`dm/tools/ue_region.py` now recognizes Switch 2 `Sage`'s `SageVirtualAddressSpaceSize` option)
- [Inline Switch 2 LSLG shaders and SDK 19 RTCore outer metadata](../../../docs/reference/shaders.md#inline-switch-2-lslg-shaders-and-sdk-19-rtcore-outer-metadata)
- [Unsupported ray-tracing modules in full shader builds](../../../docs/reference/shaders.md#unsupported-ray-tracing-modules-in-full-shader-builds)
- [Shader-code pools wired by the raw pool table](../../../docs/reference/memory.md#shader-code-pools-wired-by-the-raw-pool-table) (unified `0xe2` `SHADER_CODE | COMPRESSIBLE` pools must still be admitted into `gmem_map` on `nvnMemoryPoolGetBufferAddress`, otherwise UE 4.27's GPUScene upload compute shader `b9363f8b98d7e3ca` drops all writes to `PrimitiveSceneData` and static-mesh environment geometry disappears)
