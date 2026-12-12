# Trails in the Sky 1st Chapter (`01002C9022770000`)

Switch update 1.0.6 (`v327680`) uses Nihon Falcom's SORA engine, Nintendo SDK 19.3.13 and NVN. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The merged extraction is 13.6 GiB. The supplied 98 DLC packages extract alongside it.

## What it needs

| Setting | Why |
|---|---|
| 16 MiB system resource and a 2.125 GiB heap region | The NPDM enables virtual address memory and the game requests a `0x81200000`-byte heap at boot. |
| 6 GiB guest block and 3.375 GiB alias region for iPhone | This gives the game's allocator room beside the SDK's address-region node area. |
| `depth_mode zero` | The game sets near depth to zero during NVN initialization. The offline archive uses the corresponding vertex entry point. |

## Allocator reservation

The allocator at `main+0x575d5c` reserves 11.27 GiB with `nn::os::AllocateAddressRegion` at `main+0x575e08`. It multiplies its 1.13 GiB capacity by ten and uses the result for both the SDK call and the end of its free address range. This fits the Switch's and Mac host's 64 GiB alias region. In the iPhone layout on Mac, the original code returned `0x1803` (out of address space) and then crashed at `sdk+0x147d90`.

The shared SDK rule already reduces the address-region node area to 62 MiB. The [import-anchored cut](patches.py) (`sora_allocator_reservation` in [`dm/tools/engine_patches.py`](../../tools/engine_patches.py), shared with the [Asian release](../01001E9023920000/README.md)) locates the sole `nn::os::AllocateAddressRegion` caller, verifies the 64 KiB-aligned capacity multiplication, 2 MiB round-up and sole post-call tail-range subtraction, and changes the allocator multiplier to 2.75 for the small alias layout. It matches 1.0.0 (`main+0x465294`) and 1.0.6 (`main+0x575de4`, byte-identical to the earlier fingerprint cut) offline without per-build fingerprints. The resulting 3.10 GiB region leaves about 220 MiB after its end. The capacity passed to the allocator's first partition stays at 1.13 GiB. With the smaller reservation, the same Mac boot reached `nnMain` and ran the full 20-second check, mapping about 0.39 GiB of the region. The Mac loader restores the original instruction in its default layout. [SDK node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area) · [Original port report](https://github.com/seedds/nxnative/issues/877) · [Earlier allocator diagnosis](https://github.com/seedds/nxnative/pull/176)

## Shaders

The splitter found 6,600 keys (1,269 vertex, 5,294 pixel and 37 compute). There are 6,582 from `asset` and 18 from `main`. All 6,600 compiled for Mac and iOS. The current GLSLC section reader finds both compute keys (`f9def5d93748a39f` and `a370ad7eceb0897a`) reported missing on an older chain. The deferred outline shader (`567fcd0c97a29418`) uses the shared entry point that follows the pipeline's integer targets. [GLSLC section headers](../../../docs/reference/shaders.md#glslc-outputs-read-through-their-section-headers) · [Integer targets](../../../docs/reference/shaders.md#integer-outputs-told-by-the-pipelines-targets)

## Mac playtest

On an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2), a four-minute windowed run with the Metal HUD and the iPhone-sized alias region reached the house's navigation and event marker tutorials. The breakfast table, trees, character eyes and lighting rendered in the opening scenes. A steady 300-frame sample ran at 60 fps with a 16.97 ms p95 frame time. The allocator mapped about 0.55 GiB of its 3.10 GiB region by the end.

The run logged one 187 ms first-use GPU residency commit when the 1.5 GiB pool became resident and one audio callback sample with 35 ms of underruns. There were no shader, allocation or crash errors. [Shared GPU pool](../../../docs/reference/memory.md#unknown-length-lookups-made-a-chunk-at-every-stride)

Choose **New Game** and **Normal** at the title. Plus pauses each opening cutscene, and Y skips its remaining dialogue. A dismisses the tutorial cards.

The registered Mac host also rendered 1,000 frames with its default 64 GiB alias region and the restored 11.27 GiB reservation. It logged one 266 ms first-use residency commit for the same pool. The Mac app passed on-disk signature and resource checks. This Mac's execution policy blocked the ad-hoc launcher before it could start the host.

## Historical Mac coverage: updates 1.0.4 and 1.0.7

The international 1.0.4 (`v196608`) and 1.0.7 (`v393216`) module IDs were recorded for [PR #1002](https://github.com/seedds/nxnative/pull/1002). Update 1.0.6 remains the default package and the profile's declared shader version. The other two updates are not listed as covered by the 1.0.6 shaders; build their shaders from the selected update.

- **1.0.4:** historical owner play on Apple M1; the archived log reached frame 669,900 while saves were still completing. Its [recorded PSO manifest](https://github.com/jonareyess/nxnative/blob/51a70a1fa672de736d16b5a09ccc788b09972cab/dm/games/01002C9022770000/pso_manifest.tsv) came from that build and is not shipped as a seed for 1.0.6.
- **1.0.7:** the November 14, 2026 comparison on Apple M1 against `1df3182f88c0` built 6,602 shaders on each side. Both runs loaded the same indoor save for 70 seconds without a new error, hang or crash. The [recorded smoke route](https://github.com/jonareyess/nxnative/blob/51a70a1fa672de736d16b5a09ccc788b09972cab/dm/games/01002C9022770000/smoke.tsv) depends on a local copy of the save; it is not the default route for 1.0.6. The similar frame rates do not establish a GPU-time or peak-memory improvement.

These are historical Mac results, not validation against the current chain. The private-scratch pass is not part of this profile change. A fresh build and Mac run for each update, plus iPhone and iPad testing, remain open.

## iOS build

The unsigned iPhone and iPad IPA built with Xcode 27.2. Its arm64 payload contains the reduced allocator instruction, the shader library, the RomFS image and the 98 DLC images. The archive and payload checks ran on the Mac.

## Found on this game

- The rewriter's alias cut exposed a shared IPA build failure. [iOS embedding and the fixups table](../../../docs/reference/packing.md#ios-embedding-rejects-an-alias-cut-in-the-fixups-table)

## Open

- iPhone and iPad hardware testing of this international build still needs a run (the [Asian release](../01001E9023920000/README.md#iphone-playtest) 1.0.6.1 played through battles and areas past Rolent on an iPhone 18 Pro Max in the same 3.375 GiB alias layout).
- The base game (`v0`) and DLC activation on the 1.0.6 build remain unchecked.
