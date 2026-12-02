# Trails in the Sky 1st Chapter (`01002C9022770000`)

Switch update 1.0.6 (`v327680`) and the Asian 1.0.6.1 (`v393216`, title `01001E9023920000`, Korean/Chinese; the same `subsdk0` and `sdk` builds, another `main` 6656ba1b…) use Nihon Falcom's SORA engine, Nintendo SDK 19.3.13 and NVN. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The merged extraction is 13.6 GiB. The supplied 98 DLC packages extract alongside it.

## What it needs

| Setting | Why |
|---|---|
| 16 MiB system resource and a 2.125 GiB heap region | The NPDM enables virtual address memory and the game requests a `0x81200000`-byte heap at boot. |
| 6 GiB guest block and 3.375 GiB alias region for iPhone | This gives the game's allocator room beside the SDK's address-region node area. |
| `depth_mode zero` | The game sets near depth to zero during NVN initialization. The offline archive uses the corresponding vertex entry point. |

## Allocator reservation

The allocator at `main+0x575d5c` reserves 11.27 GiB with `nn::os::AllocateAddressRegion` at `main+0x575e08`. It multiplies its 1.13 GiB capacity by ten and uses the result for both the SDK call and the end of its free address range. This fits the Switch's and Mac host's 64 GiB alias region. In the iPhone layout on Mac, the original code returned `0x1803` (out of address space) and then crashed at `sdk+0x147d90`.

The shared SDK rule already reduces the address-region node area to 62 MiB. The [function-matched cut](patches.py) changes the allocator multiplier to 2.75 for the small alias layout. The resulting 3.10 GiB region leaves about 220 MiB after its end. The capacity passed to the allocator's first partition stays at 1.13 GiB. With the smaller reservation, the same Mac boot reached `nnMain` and ran the full 20-second check, mapping about 0.39 GiB of the region.

**1.0.6.1** (`v393216`, the Asian release under title `01001E9023920000`): the same initializer moved to `main+0x57466c` (still 0x290 bytes, the `fmov d0,#10.0` at `+0x88` is the only 4-byte-aligned one in `main`), so 1.0.6's fingerprint does not match it. Its fingerprint was taken with `nso_match.py`'s `recipe()` on the build's `main` and added to the `MATCH_CUTS` list; `locate()` finds exactly that one function. The build row is registered without a `shader_versions` entry, so a folder holding 1.0.6.1 is packed from a profile derived from this one with its own shaders. On the Mac the iPhone-layout check passes with the same 3.10 GiB region (2026-12-02). The Mac loader restores the original instruction in its default layout. [SDK node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area) · [Original port report](https://github.com/seedds/nxnative/issues/877) · [Earlier allocator diagnosis](https://github.com/seedds/nxnative/pull/176)

## Shaders

The splitter found 6,600 keys (1,269 vertex, 5,294 pixel and 37 compute). There are 6,582 from `asset` and 18 from `main`. All 6,600 compiled for Mac and iOS. The current GLSLC section reader finds both compute keys (`f9def5d93748a39f` and `a370ad7eceb0897a`) reported missing on an older chain. The deferred outline shader (`567fcd0c97a29418`) uses the shared entry point that follows the pipeline's integer targets. [GLSLC section headers](../../../docs/reference/shaders.md#glslc-outputs-read-through-their-section-headers) · [Integer targets](../../../docs/reference/shaders.md#integer-outputs-told-by-the-pipelines-targets)

## Mac playtest

On an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2), a four-minute windowed run with the Metal HUD and the iPhone-sized alias region reached the house's navigation and event marker tutorials. The breakfast table, trees, character eyes and lighting rendered in the opening scenes. A steady 300-frame sample ran at 60 fps with a 16.97 ms p95 frame time. The allocator mapped about 0.55 GiB of its 3.10 GiB region by the end.

The run logged one 187 ms first-use GPU residency commit when the 1.5 GiB pool became resident and one audio callback sample with 35 ms of underruns. There were no shader, allocation or crash errors. [Shared GPU pool](../../../docs/reference/memory.md#unknown-length-lookups-made-a-chunk-at-every-stride)

Choose **New Game** and **Normal** at the title. Plus pauses each opening cutscene, and Y skips its remaining dialogue. A dismisses the tutorial cards.

The registered Mac host also rendered 1,000 frames with its default 64 GiB alias region and the restored 11.27 GiB reservation. It logged one 266 ms first-use residency commit for the same pool. The Mac app passed on-disk signature and resource checks. This Mac's execution policy blocked the ad-hoc launcher before it could start the host.

## iPhone playtest

**iPhone 18 Pro Max (A20 Pro, 8 GB, iOS 27.0.1), 2026-12-02, 1.0.6.1 (`v393216`)**, built with NX2Apple v1.5.3's shared shell (`DmGame01002C9022770000.framework`, `romfs.img` 16.0 GB pushed to `Documents/games/01002C9022770000/`), `DM_LANG=zh-Hans`, `DM_FPS_TARGET=30` set in `env.txt`. The game booted to the title, a new game was started, saves were written and reloaded (`save000`, `save015`), and the build's own shader chain (6,600) ran without a `[RED]` line. Frame 300: p50 16.67 ms (the title's 60 fps present), GPU 2.33 ms p50 / 4.71 ms p95, 1,081 MB resident, 2,424 MB GPU-allocated, thermal state 0, 7,110 MB of headroom under the memory limit. The allocator's region mapped 1.50 GB of 3.38 GB at that point. Long frames in the first seconds (one 105 ms pipeline build) are the usual first-use cost. Longer play, fights and later areas are not yet tested on the phone.

## iOS build

The unsigned iPhone and iPad IPA built with Xcode 27.2. Its arm64 payload contains the reduced allocator instruction, the shader library, the RomFS image and the 98 DLC images. The archive and payload checks ran on the Mac.

## Found on this game

- The rewriter's alias cut exposed a shared IPA build failure. [iOS embedding and the fixups table](../../../docs/reference/packing.md#ios-embedding-rejects-an-alias-cut-in-the-fixups-table)

## Open

- iPad and longer play on the iPhone (fights, later areas) in the reduced alias region still need testing.
- Only updates 1.0.6 and 1.0.6.1 are registered. The base game, later updates (1.0.7, 1.0.8) and DLC activation remain unchecked.
