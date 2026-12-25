# Stellar Blade Complete Edition (`0400341027E14000`)

Switch 2 base `v0`, with 1.0.0 on the title screen. Unreal Engine 4.26.2, SDK 21.4.0 (Ounce), NVN2 and Bink 2. The development host loads `main`, `subsdk2` (NintendoSDK_movie) and `sdk`.

**Mac opening verified.** The M6 Mac mini with 16 GB on macOS 27.2.1 reached the title, started a Normal Mode new game, rendered the opening and responded to the ZR prompt in the pod. Continue restored the beach combat tutorial after a clean restart. Both gameplay samples were taken standing still.

## Frame rate

The development host used the game's default settings with 1920×1080 game output. Each sample lasted 20 seconds.

| Scene | Average FPS | 5-second averages |
|---|---:|---:|
| Title screen | 59.8 | 59.2–60.0 |
| Beach immediately after the pod, on the first run | 34.9 | 33.2–36.4 |
| Beach combat tutorial, after Continue with the expanded shader library | 53.4 | 50.8–55.2 |

The original figures count game submissions. The drawable callbacks supplied no usable display timestamps. The two beach samples have different camera positions and pipeline cache state.

After the signed-reduction fix, chain `67f09d413ea3` ran on the same M6 Mac mini at 1920×1080. The drawable callbacks measured 60.7 FPS on the title screen and 39.3 FPS in two 20-second windows. The beach sample began 52 seconds after Continue, while an enemy was attacking the player and no inputs were sent. The previous 53.4 FPS sample used a 60 Hz display link and a different pipeline archive. This run used a 120 Hz link.

After the [retired buffer-texture ownership and TextureBuffer pool-patching fix](../../../docs/reference/frame-rate.md#retired-buffer-textures-and-mtltexturetypetexturebuffer-pool-table-churn), an apples-to-apples standing-still comparison on the same M6 Mac mini (chain `09447fabad2b`, partial shader library and pipeline archive, 120 Hz link, `DM_METAL_HUD=1`, 20-second beach combat tutorial window after Continue) improved drawable average frame rate from 46.55 FPS (`21.48 ms` mean / `17.96 ms` p50; `46.80 FPS` submissions, `44.8–49.6` 5-second averages) to 57.58 FPS (`17.37 ms` mean / `16.67 ms` p50; `54.00 FPS` submissions, `46.0–60.4` 5-second averages), cutting rendered-frame replay CPU from `31.60 ms` to `11.05 ms` p50, whole `pool_walk` builds from `3.78` (`5.45 ms`) to `0.05` (`0.12 ms`) per present, and `g_ghost` from `9,419` entries (`961,272` puts) to `421` (`525` puts).

## Shaders

- The global and game archives in `SB/Content/Paks/pakchunk0-Sage.pak` contain 195,789 LZ4-compressed records. The split yields 98,352 keys, including eight ray-tracing modules in seven global records. The paired hit group contributes two independently keyed modules. See [LZ4-compressed Sage archives](../../../docs/reference/shaders.md#lz4-compressed-unreal-shader-archives-with-switch-2-records) and [Unreal LSLG ray-tracing hit groups](../../../docs/reference/shaders.md#unreal-lslg-ray-tracing-hit-groups).
- The game selects near-zero depth. The profile sets `depth_mode zero` so the offline pipeline bases use the same vertex entry point.
- The selected Mac build now has all 4,581 requested keys ready. It includes the 20 keys recorded during the first run's cinematic and beach. The build ran from a copy of the checkpoint save and requested no new shader keys through the beach sample.
- **Resolved.** Global compute keys `4f1e8ffd9d9d3bbd` and `2051349ea7ba3756` use [signed buffer image min and max](../../../docs/reference/shaders.md#signed-buffer-image-min-and-max-sureds32). Both compiled into Metal libraries with signed buffer image bindings. The checkpoint run did not establish execution of those kernels.
- The host's normal 1920×1080 DLSS substitute uses temporal MetalFX. It falls back to bilinear scaling for the separate 1920×2048 output for which MetalFX refuses a scaler.
- **Open.** Native RT execution remains unsupported: all eight stock UE4 global RT modules advertise 64 bytes at module scope and zero per-entry stack bytes, `4852fee9e18ea003` is a kind-5 any-hit callback (`RET.ABS.NODEC R6` at `+0xe0`, whereas the current scheduler's bodies return through `R4:R5`), and both ray-generation shaders load the scene address indirectly via `c[3][0x420]` with nonzero flags/SBT parameters in `R37`. Full shader builds now skip `rt_library_b` with `[RED]` instead of stopping on these modules ([Unsupported ray-tracing modules in full shader builds](../../../docs/reference/shaders.md#unsupported-ray-tracing-modules-in-full-shader-builds)). The opening test covers the selected raster and compute library.

## Character rendering

**Resolved on Mac.** On the beach after Continue, the face and upper arms were missing or displaced. The skin cache compute shaders `e2dfb15644f0ac70` and `8b77de98cdc53799` received changing bone transforms but wrote to the same dummy resource. With `retired_buffer_owner alias`, their R32F output buffers (72,870 and 192,663 elements) have distinct Metal resource IDs and the vertices follow the animation. Verified on M5 Pro at 1920×1080 with a checkpoint copy and chain `db333cfca3b9`. No upscaler or depth override is needed.

## Driving it on the Mac

Build the development host and the recorded opening shaders with `scripts/build_ipa_from_nsp.py <game folder> --platform mac --seen-shaders`, then use its printed run command. Accept the first-run settings with A and close the reward cards with B where indicated. At the title, choose New Game and a difficulty. Hold ZR when prompted in the pod.

## Address space

The SDK's existing constructor matcher reduces the node area to 62 MiB. On the Mac, the host opens a 128 GiB alias region for Switch 2 games; Unreal reserves 62 GiB at alias `+0.06 GiB` from `main+0x87cb254` (the first 15 seconds of the Mac boot before the `ue_malloc.py` fix mapped 1.85 GiB and opened up to `+38.65 GiB` with Unreal's own `FMallocBinned3`).

The shared `ue_region.py` matcher now locates the reservation (`main+0x87cb250` size store, `main+0x87cb254` `AllocateAddressRegion` in `nninitStartup`'s `0x87cade0`, reached via `-SageVirtualAddressSpaceSize=` and chained `b` linker veneer `0x4adcc0` → `0x7faac5c` → `0x87cade0`), and `ue_malloc.py` locates `FMallocBinned3` (constructor `main+0x87ed600`, called at `main+0x8862060`, vtable `main+0xd779bb8`, slot 19) after widening its `add` → `str` scan window to 128 bytes.

**Open.** A live 4.375 GiB alias-region boot, iOS build, and iOS device run remain unverified.

## Found on this game

- [Unreal's engine address region and its options](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options) (`dm/tools/ue_region.py` now follows chained `b` linker range-extension thunks in >128 MiB `.text` binaries)
- [Unreal's FMallocBinned3 replaced by the host allocator](../../../docs/reference/memory.md#unreals-fmallocbinned3-replaced-by-the-host-allocator) (`dm/tools/ue_malloc.py` now scans up to 128 bytes from `add` to `str`, stopping at `ret` / `retaa` / `retab`)
- [Skinning writes lost after a texture ownership resync](../../../docs/reference/rendering.md#skinning-writes-lost-after-a-texture-ownership-resync)
- [Retired buffer textures and `MTLTextureTypeTextureBuffer` pool-table churn](../../../docs/reference/frame-rate.md#retired-buffer-textures-and-mtltexturetypetexturebuffer-pool-table-churn)
- [Opposite-sign and identical-operand FMNMX folded to abs / -abs (AGX3 encode failure)](../../../docs/reference/shaders.md#opposite-sign-and-identical-operand-fmnmx-folded-to-abs---abs-agx3-encode-failure) (`5aff6c9ed93d145c`, `afbc89adfc1c32cd`, `fd957f00ebe9c361` `FDiaphragmDOFGatherCS` kernels on `applegpu_g17g`/`g17s`/`g18p`, verified offline with `metal-tt` `32023.922` and confirmed on M5 Pro in `a98bbe60b`)
- [Direct Metal 4 archive lookup aborts on concurrent compiler death and compute retry cap](../../../docs/reference/rendering.md#direct-metal-4-archive-lookup-aborts-on-concurrent-compiler-death-and-compute-retry-cap) (confirmed on M5 Pro in `a98bbe60b` with Metal 4 re-enabled)
- [Compute-only bundled archives excluded from render archive lookups](../../../docs/reference/rendering.md#compute-only-bundled-archives-excluded-from-render-archive-lookups)
- [Atomic integer views for non-integer buffer images](../../../docs/reference/rendering.md#atomic-integer-views-for-non-integer-buffer-images) (Eve's dark skin in #4093: UE4 `FRecomputeTangentsPerTrianglePassCS` `4e0b6ac184af5f03` running `atomic_fetch_add` on an `R32Float` buffer texture through a bindless `texture_buffer<uint>` image pool)
- [Steady-frame bindless compute pipelines missed prewarm and were swept from the archive](../../../docs/reference/rendering.md#steady-frame-bindless-compute-pipelines-missed-prewarm-and-were-swept-from-the-archive) (GitHub issue #4162)
