# DOOM Eternal (`0100B1A00D8CE000`)

Switch update 1.15 (`v983040`) over the base NSP uses id Tech 7, Havok, Wwise, Bink 2 and NVN from Nintendo SDK 12.3.1. The host loads `main` and `sdk`. The shared NRO collector finds `nro/Party.nro` from its registration in `Ghost.nrr` and rewrites it with the other modules.

## Build and boot

Three of the 96 IDCL archives contain render programs. The shared reader decodes their 6,008 Oodle Kraken members using the game's decoder and extracts 8,422 distinct stages (3,916 vertex, 3,798 pixel, 506 compute and 202 geometry). All 8,422 compiled for the Mac with no unresolved binding slots. The game sets NVN depth to near zero before its first present. Pipeline prebuild checked 3,798 pairs with 2,916 archived, 882 left to the draws and no failures.

The NPDM declares 8 MiB of system resource. In the first 15 seconds of `nnMain` the game reserved addresses up to 9.11 GiB into the Mac host's alias region. This exceeds the 4.375 GiB fallback. On iOS the existing auto-expansion to 16 GiB can supply the virtual address space when the device and signing allow it. Address space and resident memory are separate limits.

## Mac testing

The development host rendered the startup videos and title screen, loaded an offline campaign, displayed the opening cinematic with subtitles, and reached the first controllable room in Hell on Earth. On first boot, confirm the offline notice, choose Campaign, then choose a save slot and difficulty. Hold Y during the opening cinematic to reach the room. The checks used a scratch save. Final Mac and iOS packages were skipped, and iOS remains untested.

On an Apple M6 Mac mini with 16 GB and macOS 27.2.1, at 1280×720 with the game's 30 fps target, the title screen ran at 29.9 fps. With chain `40b078f18919` and the default combined binning, the normal profile launch gave 29.61 fps standing still in the first room on Hurt Me Plenty. Median GPU time was 11.16 ms, the 95th percentile was 14.06 ms and all 117 sampled frames were below 16.7 ms (15.76 ms maximum). The rebased combined-binning control with the floor seams ran at 29.61 fps and 12.75 ms median GPU time. The earlier separate-binning workaround ran at 29.74 fps and 12.76 ms. The median pass count fell from 513 to 157 since the 29.10 fps, 22.47 ms run. The room ran at 22.5 fps and 32.6 ms before restart batching and at 5.0 fps and 197 ms before the depth-only mesh changes. FPS uses display-link target times because the drawable callbacks supplied no positive presentation timestamps.

Two gameplay frames traced after the final sample had zero restart-compaction pass splits. The startup warning about unavailable compaction was resolved when the draw retained its prepared indices through a pool registration.

The floor used to show rectangular seams on the 256-pixel lighting cluster boundaries. The combined binning shader (`4e9b052eaace9c96`) read a polygon vertex from the wrong buffer, excluding light 17 from the nearest 11 of 24 depth slices in two floor clusters. The [translator fix](../../../docs/reference/shaders.md#global-loads-through-unsized-uniform-buffer-pointers) restores the vertex load. The profile uses the game's default binning and no longer forces separate passes. A two-vertex reuse in the shipped combined shader was also isolated during the comparison. Correcting the load alone restored the lighting, so the port keeps the shipped edge walk. Gameplay testing stopped in the first room. No physical Switch comparison was run.

## Frame rate

The profile passes `+set r_swapInterval 1 +set com_adaptiveTickMaxHz 90` to id Tech 7. The swap interval targets 60 fps on a 60 Hz display. The adaptive tick ceiling leaves room for the engine to follow elapsed time between short frames. The arguments use CVar names across builds.

On the same M6 Mac mini at 1280×720, an 11-second sample while standing in the first Hell on Earth room measured 59.36 fps from display-link targets, up from 29.86 fps with the original timing on the development host. GPU time was 10.15 ms median, 11.61 ms at the 95th percentile and 13.70 ms maximum. The floor showed no lighting seams. Between two successful autosaves, the engine clock advanced 14.291 seconds over 14.270 seconds of wall time.

## Found on this game

- [id Tech render programs in IDCL archives](../../../docs/reference/shaders.md#id-tech-render-programs-in-idcl-archives).
- [A separate sampler ID in a uniform buffer](../../../docs/reference/shaders.md#a-separate-sampler-id-in-a-uniform-buffer-handle-type-2). The game's texture word and raw sampler ID both come from its uniforms.
- [Global loads through unsized uniform-buffer pointers](../../../docs/reference/shaders.md#global-loads-through-unsized-uniform-buffer-pointers). Combined light binning used a second pointer as the first buffer's size.
- [A declared uniform bank larger than its pool allocation](../../../docs/reference/rendering.md#a-declared-uniform-bank-larger-than-its-pool-allocation). The Bink vertex shader reads 4,112 bytes of a bank bound over an 8 KiB allocation.
- [An image initialized from mapped virtual pages](../../../docs/reference/nvn-objects.md#an-image-initialized-from-mapped-virtual-pages). The font atlas supplies the title prompt, menu text and subtitles.
- [Restart markers in direct triangle lists](../../../docs/reference/rendering.md#restart-markers-in-direct-triangle-lists). Unrelated sparse mappings sent ordinary index buffers through GPU compaction.
- [CPU reads after a drain wait only for later writes](../../../docs/reference/rendering.md#cpu-reads-after-a-drain-wait-only-for-later-writes). Uniform buffer copies invalidated the drained index snapshot even when they wrote outside the sparse indices' backing.
- [Depth-only geometry draws use mesh replay](../../../docs/reference/shaders.md#depth-only-geometry-draws-use-mesh-replay). Eligible draws in the depth prepass now use their compiled mesh shaders and pull vertex streams directly.
- [Visibility reports and indexed mesh replay](../../../docs/reference/rendering.md#visibility-reports-and-indexed-mesh-replay). Counter checks and single-draw mesh runs held back the 60 fps mode.
- [A duplicate save mount loses its name during a write](../../../docs/reference/services.md#a-duplicate-save-mount-loses-its-name-during-a-write). The campaign and profile saves sometimes overlapped at the higher rate.
- [Inline uniform updates inside a render pass](../../../docs/reference/rendering.md#inline-uniform-updates-inside-a-render-pass). Virtual storage bindings used to force unrelated deferred updates to end the pass.
- [Vertex streams at addresses that are not 4-byte aligned](../../../docs/reference/rendering.md#vertex-streams-at-addresses-that-are-not-4-byte-aligned). The G-buffer and shadow passes fetch compatible unaligned streams directly.
