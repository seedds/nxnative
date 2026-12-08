# Xenoblade Chronicles 3

Base title ID `010074F013262000`, update 2.2.1 (`v720896`), SDK 12.3.9,
Monolith's engine, NVN. Modules: `main`, `subsdk0` (NintendoSDK_movie), `sdk`.
The build IDs are in [game.tsv](game.tsv).

## Current status

Opening gameplay tested on an Apple-silicon Mac (2026-10-27). The compact layout
renders the title, terrain, characters, lighting and effects. New-game setup,
opening movies, the first enemy defeat, destination tutorials, walking and the
engagement-area collision boundary work. All 27,055 base/update shaders compile
for Mac and iOS. The unsigned IPA is built and its archive checks pass.

An iPhone 15 Pro also reaches the real-time opening and completes the
first battle at fixed 720p. DLC gameplay and later-game allocation peaks
remain open. The supplied four DLC packs are included; their additional
shaders have not been integrated into the base/update shader census.

## Profile and memory

- The NPDM declares a 32 MB system resource. Memory is committed through address
  regions, without `SetHeapSize`. The profile uses a 5 GB guest block, including
  a 4.375 GB alias region, and the Switch application pool of `0xCD500000` bytes.
- `mem_map_limit on`: startup attempts 1 MB physical commits until allocation
  fails, then frees its probe. An unlimited host lets it map all 60 GB; enforcing
  the hardware pool makes that probe stop at the expected physical limit.
- **Address-space adaptation:** `nninitStartup` calls `main+0x128e58c`, reserving 60 GB.
  Its first arena reserves 4 GB + 128 KB (`main+0x1241860`), so reducing only the
  containing region cannot work. [patches.py](patches.py) changes that arena's
  bump increment, subtraction and capacity together, to 512 MB + 128 KB, and its
  containing region to 4 GB. All changes are gated by main build ID `82d187fe9ef9be921b8e1b1cddf7bd28`,
  also reported for 2.2.0 below, and listed in `ALIAS_CUTS`.
  The SDK build takes the existing node-area and large-region alignment cuts.
- **Resolved on Mac, compact layout exhaustion** ([GitHub issue #3149](https://github.com/seedds/nxnative/issues/3149),
  [ALIAS_CUTS](../../../docs/reference/memory.md#cuts-that-only-fit-an-iphones-alias-region)):
  with the 4 GB / 512 MB compact cuts applied on the Mac, the cutscene after the
  first chapter's mid-scene battle returned null for a 0x217a0-byte allocation
  (`sig=11 addr=0x8` at `main+0x43060` ← `main+0xbaa58c`); `DM_SVC=1` on M3 Max
  measured about 4.23 GB of virtual address space used in that region (241–243 MB
  first arena, 3,924 MB in subsequent windows, and a 64 MB top block). The Mac
  loader now restores all six `ALIAS_CUTS` at load when the alias region is at
  least 64 GB, keeping Monolith's 60 GB layout (clearing that cutscene on M3 Max);
  iOS and smaller `DM_ALIAS_SIZE` runs keep the compact layout.
  **Open:** the separate handheld-mode Zstd worker crash in issue #3149
  (`pc=main+0x1266910 lr=main+0x1257cd4 addr=0x7174 x0=0`) still needs a rerun
  with the restored 60 GB layout before associating it with the same cause.
- A 40-second diagnostic run with the original arenas had 2,092.4 MB committed:
  about 203 MB in the first arena, about 1.8 GB in subsequent windows, and a 64 MB
  allocation near the end of the reservation. Original-layout opening battle
  (`boot29wide`) commits 225.44 MB in the first arena. That leaves about 286 MB
  of capacity in the compact first arena; later-game peaks remain unvalidated.
- Compact runs stayed at the title for over ten minutes without an allocator
  failure. This validates the title allocation pattern, not later gameplay peaks.
- `pad_layout full` supplies both sticks and the D-pad.

### Update 2.2.0 and address-space evidence

[Issue #847](https://github.com/seedds/nxnative/issues/847) reports update 2.2.0
(`v655360`) with the same main build ID `82d187fe9ef9be921b8e1b1cddf7bd28`
and matching original bytes at all six allocator cut sites. Its running title
screen says 2.2.1. The existing build-ID gate therefore covers that main too;
the package version alone does not select these cuts. The report supplies no
SDK or movie-module build IDs, so the registered package and shader version in
`game.tsv` remain 2.2.1 pending a complete build survey.

The same reporter tested `mmap(PROT_NONE)` in a minimal app on an iPad mini
(A17 Pro, iPadOS 27.2), with no extended virtual-address entitlement: 60 GiB
failed with `ENOMEM`, while 5, 4 and 3 GiB reservations succeeded. Sizes between
5 and 60 GiB were not probed. This supports the address-space adaptation; the
full game's compact layout has not been tested on that iPad.

On an M2 Mac with 8 GB RAM and macOS 27.2, the reporter restored the original
six instructions and used `DM_ALIAS_SIZE=0x1000000000` (64 GiB). Title, opening,
first battle, character/camera movement and Expansion Pass menus ran for
1,173.6 seconds without an allocation failure (2,690 MB footprint, 2,734 MB peak).
This extends the evidence for the original layout on Mac. Later-game peaks,
iPad gameplay and DLC content beyond those menus remain unvalidated.

## Files and shaders

- The merged RomFS is 14.15 GB: 238 WebM movies, nine Wwise PCKs, and `bf3.arh` /
  `bf3.ard`. The ARH1 index has 76,445 files; the ARD is 9.05 GB. Archive entries
  and model/map streams use XBC1 (zlib and zstd).
- The full base/update split finds 27,055 shader keys: 8,201 vertex, 18,533 pixel,
  308 geometry and 13 compute, with 17,648 variation pairs. `main` supplies 204;
  archive assets supply 26,851. All compile for Mac and iOS with feedback entries
  (chain `7fbca6dd477d`, profile inputs `2342f43192c3`, after integration with main).
- **Resolved, extraction:** six boot shader stages live in one standalone SLCT
  at `main+0x14e01c0`, without an HCPS header. Control and code offsets are relative
  to the SLCT itself. Its control sections include assembly text and are aligned
  to eight bytes. The first pair's keys, `58e2e00d24c6f3ea` and
  `5d36d4144f49ec9a`, match runtime dumps exactly.
- Twelve more keys captured during startup match the extracted archive programs.
  Equal code can have different compiler identity bytes at control +0x7d0; all
  such keys are retained, with their original control bytes.
- **Resolved, extraction:** `/effect/cmn_assets.wipac` contains complete GLSLC
  outputs alongside HCPS programs. Reading them adds 914 base-game keys. Captured
  `6babc936d58fcd8f` (vertex), `7a7eb30dfb6187b5` (geometry) and
  `b540e3f8e28bd41e` (pixel) match these outputs exactly.
- **Resolved, translation:** vertex `4b98320a0f512efe` reads `SubgroupLtMask`
  through a component pointer; the general one-lane lowering now covers that form.
- **Resolved, title rendering:** the black foreground model had valid G-buffer
  colour and normals, but the separate IMAGE stencil descriptor read empty
  storage. The general sharing fix restores lighting (`boot17shared`, frame 1200).
- **Resolved, opening deadlock:** the output thread held the host decoder mutex
  while signalling the higher-priority input thread; the handoff waited for that
  input thread, which was blocked on the same native mutex. Annotating contended
  native waits restores playback (`boot18movie`, `mv01005100.webm`, 140 seconds).
- **Current, native audio setup:** a later real-audio run (`boot25full`) stopped
  presenting while `AKEventManager` joined the Apple audio-unit setup helper.
  A native join must release the guest core, just like a contended codec lock;
  `dm_host_thread_join` now preserves that scheduler accounting. Gated join,
  nesting and audio-cycle regressions pass. The sample does not establish that
  Apple audio-unit construction itself would remain blocked indefinitely.
  The corrected compact run continues for over ten minutes with real output
  `#0`, without the diagnostic watchdog or reported audio underruns. It does
  not reopen the output, so the earlier construction stall is not isolated.
- **Resolved, nested effect compression:** those four geometry/pixel keys, and
  vertex `d021f6a3763a9327` / pixel `1c6c6a015f6f3acf`, match GLSLC programs inside
  `/effect/fld/ma01a.wipac` after its additional `cmp\0zlib` layer is decoded.
  The expanded base/update census is 27,055 keys (8,201 vertex, 18,533 pixel,
  308 geometry, 13 compute), with 17,648 variation pairs.
- **Resolved, vertex work under discard:** `cf66cef403c57845` and
  `36710e69a07e849d` write bone palettes through storage buffers. Running their
  vertex work restores geometry (`boot21discard`), initially with large distorted
  surfaces. `boot22full` reproduced this with the complete shader set. A native
  post-vertex capture of the first `4f6b050575d4de0b` draw gives 2,080 finite
  vertices inside the clip volume. The remaining corruption was the primitive
  ordering failure below.
- **Resolved, feedback:** effect geometry `c01e3ade8e15a842` captures eleven
  interleaved generic outputs (172 bytes per vertex). The general feedback path
  now decodes these byte component counts, captures geometry output and saves
  GPU draw counts. Native regression checks pass; `boot23feedback` runs this path
  without missing feedback calls or capture-entry errors.
- **Resolved, exploding meshes:** the game orders bone-palette work with
  `ORDER_PRIMITIVES` barriers (`0x21`). The host only split render encoders for
  fragment barriers after storage writes. Enforcing primitive ordering removes
  the exploding model parts (`boot24barrier`).
- **Resolved, terrain allocation:** `boot27draw` frame 4000 replays every
  recorded program bind/draw, with no map shader or rejected draw. CPU probes
  (`boot28cpu`) find the map owner rejected before visibility because its core
  buffer at `+0xd18` is null. The 390 MB allocation (`boot30alloc`) needs a
  512 MB virtual window. `boot32region` at `main+0x12429a4` records bump
  `0xe46c0000` → `0x1046c0000`, beyond the compact 4 GB container, before any
  physical mapping. The heap's byte limit is disabled (`heap31.bin`). Reducing
  the first arena's reservation from 1 GB to 512 MB frees that window; this
  retains the Switch physical-memory pool and all map work. The original-layout
  battle's reservation sequence predicts 159.56 MB of remaining outer space;
  corrected compact gameplay (`boot33compact512`) confirms bump `0xf6070000`,
  a 512 MB + 128 KB first-arena capacity and about 225 MB committed there.

## Frame rate

The profile selects 60 fps through [Monolith's native frame interval](../../../docs/reference/frame-rate.md#monoliths-native-frame-interval).
The launcher offers 30 and 60 fps. `DM_FPS_TARGET=30` requests the original
two-vsync interval, and `DM_FPS_TARGET=0` leaves the interval to the game. The
existing engine matcher finds the interval in the 1.0.0 base and 2.2.1 update.
The world update uses that same interval to compute its nominal step and clamp
its elapsed time. The host continues to use the game's engine clock.

The game's event player checks completion in two places, both against the
authored timeline end plus a fixed 1/30 s margin. At the one-vsync step the
clamped timeline can stop short of that margin and leave an event waiting
forever. The [matched correction](patches.py) uses 1/60 s in one-vsync mode
and keeps 1/30 s otherwise. Both complete functions and the engine interval
setter must match before the rewriter installs either site or enables native
frame targets. Both builds resolve without fixed offsets. The two check
sequences are absent from Xenoblade Chronicles 2 2.1.0 and Xenoblade Chronicles:
Definitive Edition 1.1.2, so this correction belongs to XC3's event player.
The event diagnosis comes from [imforever89-create and the XC3 Recomp verification](https://github.com/jmars125/xc3-recomp/pull/116).

On an Apple M6 (macOS 27.2.1, docked at 1920×1080), the median displayed
frame interval at the startup notice went from 33.33 ms at 30 fps to 16.67 ms
at 60. Both opening movies completed at their original 30 pictures per second.
The following event moved into the auto-attack tutorial and the first battle.
Standing in that battle after closing the tutorial gave 16.67 ms median and
95th-percentile displayed intervals, with about 58 game frames per second
over 20 seconds including hitches. The playtest used the full shader library
and disabled the pipeline archive after Apple's Metal serializer stalled on
startup. The base executable was checked offline. Later gameplay and iOS
remain untested at 60 fps.

## Mac validation and remaining work

`boot33compact512` uses the complete shader set, the corrected compact modules
and real audio for over ten minutes. It defeats the first enemy, advances through
the destination and tips tutorials, then walks across Everblight Plain to the
engagement boundary.
`run/compact33_terrain.png`, `compact33_move.png` and `compact33_walk.png` retain
these milestones. Alias mappings settle near 2,653–2,655 MB during this sequence.
Later areas, saves/reloads and DLC have not been exercised.

The earlier unsigned iOS app compiles with signing disabled. That IPA is 20,629,976,490
bytes (19.21 GiB), contains all 27,055 base/update shader libraries and four
mounted DLC directories, and passes every ZIP CRC. It has no code signature or
provisioning profile. No device installation or runtime test was performed.
The delivered IPA is the original validated `bab889ccd129` build; integration
with main rebuilt both platforms' libraries but did not replace that artifact.

After integrating main at `6f58a7d`, `boot34main` repeats the first enemy defeat
and destination tutorial with the combined host and shader chain. The full Metal
suite, all 48 Python test files, all 178 iOS source compile checks and the pinned
lint/type ratchet pass. A fresh launch after shader metadata generation accepts
the new library/table stamps. The all-local-game regression harness was started
but stopped during its first baseline compilation, before any comparison
completed; no cross-game comparison coverage is claimed for that sweep.

### Send-off particles (GitHub issue #1011, resolved)

A soldier's remains in Everblight Plain, A to send off. The steering field is a 10x10x10 RGBA8 3D texture
(format `0x25`, flags 0, pool flags `0x64`) whose 4,000 bytes of texels the CPU wrote before first use. It is
now taken from its storage ([entry](../../../docs/reference/nvn-objects.md#block-compressed-storage-the-cpu-wrote-before-first-use)).
A/B on two Mac hosts that differ only by that change, the same save, 120-frame screenshot bursts from the
press of A, spark pixels counted against the frame before it:
- before: no sparks on the remains before A (3 pixels in the box), and none rise after it; they sink out of
  sight at once;
- after: sparks sit on the remains before A (1,281 pixels), then rise up the rock. Over the second burst their
  centroid moves up by 153 px and their top edge from y 709 to 418, while the ground band empties
  (1,358 to 81 pixels).

The issue also names a 10x10x10 RGBA16F field; it did not appear in this scene.

## Native 720p world resolution

**Game's own** preserves the game's render and DRS settings, including a
substitute `lib_nx.bin`. **720p** selects the normal non-checkerboard world
layout (1280x720). Leave **Dynamic resolution** off to hold that size, or
turn it on to keep the game's controller within the chosen limits. At 80–100%,
the 720p target spans 1024x576 to 1280x720. The lower edge rounds up and the
upper edge rounds down to the game's 8-pixel grid; if an axis has no aligned
size in the interval, use its first aligned size at or above the lower edge.

The preset sizes the 3D world, not the UI, swapchain or screen. **Upscaling**
still selects Standard or MetalFX independently and works on the presented
rectangle. No DLC is needed. A Wave 4 INIB can still supply other quality
settings: the native preset substitutes the checkerboard flag and DRS
parameters where the game applies them, without writing back to the INIB.

**Mac (M4, macOS 27.2, 2.2.1 with four DLC):** fixed 720p used 1280x720
for the world viewport, scissor, color and depth attachments. At 80–85%,
the capped world reached 1088x608. Without a resolution patch, a docked
Colony 9 sample measured 672x384 for those same 3D dimensions. A fixed-720p
run loaded an existing Colony 9 save and drew the terrain, characters and HUD. During the same
movement sequence from that save, the world briefly appeared streaked in
both fixed 720p and a run with no resolution patches; the HUD stayed intact.
Both runs used Standard presentation. The unpatched guest also showed
world-only corruption through both Standard and MetalFX in an offscreen A/B
at 2560x1440 ([#3296](https://github.com/seedds/nxnative/issues/3296)).

**iPhone 15 Pro (iOS 27.0.1, 2.2.1 with four DLC):** fixed 720p was
measured at the title with Standard. With MetalFX it completed the first
battle, scaling the presented 1280x720 crop into a 2096x1179 drawable.
One battle capture showed dark patches in the world; their cause remains
open. In handheld mode at 80–85% of 720p, the world went from 1088x608 at
the title to 1024x576 in the real-time opening while MetalFX kept the same
input crop.

In handheld mode with a modified Wave 4 image, the host logged an open of
`aoc4:/monolib/shader/lib_nx.bin`. With identical 80% bounds, the title
draw used 776x440 under **Game's own**, and 1024x576 under **720p**.
The latter holds the selected endpoint even though the INIB disables DRS.

The sites in `patches.py` are gated by main Build ID
`82d187fe9ef9be921b8e1b1cddf7bd28` and checked against the original 2.2.1
instructions. The controller reads upper X/Y from `+0x1c/+0x20` and lower
X/Y from `+0x24/+0x28`; the enable byte is at `+0x00`. The signed step
at `+0x40` and hysteresis at `+0x44` remain engine-owned. The two limit
hooks supply the selected bounds after the original mode factors.

## Mac development files

The supplied folder is `/Volumes/S790/nsp/Xenoblade Chronicles 3/`. Extraction,
the shader packages and isolated hosts are in `010074F013262000_build/`; analysis,
private keys, Python tools and isolated runs are in `010074F013262000-work/`.
`run/boot.py` accepts a log name, duration and environment assignments. Diagnostic
logs `boot01` / `boot02` show the original allocator failure; `boot03wide` through
`boot07wide` retain the wider-reservation experiments. `boot07wide` ends cleanly
after 40 seconds; it uses an empty shader map and is not a visual test.

Use `patched_512/` with `tools/dmhost_512` and `shader/fx_cache/` for the validated
Mac layout; the earlier `patched_compact/` has the insufficient 1 GB first-arena
reservation. `DM_NVN_SHMAP` points to this profile's `shader_map.tsv`.
On the title/new-game screens press A. The auto-attack tip advances with R and
closes with A; stand near an enemy to auto-attack and use the left stick to walk.
During a movie, Plus then a held X skips it. The diagnostic watchdog is off when
`DM_WATCH` is absent; setting it to `0` still enables its default stall threshold.

## Found on this game

- [Archive members of mod folders](../../../docs/reference/services.md#archive-members-of-mod-folders): its file mods replace members of `bf3.arh` and of each add-on's archive.
- [Same-pass feedback through a read-only image](../../../docs/reference/rendering.md#same-pass-feedback-read-through-a-snapshot): lighting shader `15816d836842bfb5` reads its R32Uint zone mask between barriers. Reading the previous frame’s mask made the Colony Sigma cutscene alternate in brightness. Resolved ([#1009](https://github.com/seedds/nxnative/issues/1009)): measured on an Apple M2 in Events Theater chapter 1's Colony Sigma battle, 8 of 10 bursts flipped brightness every frame before (sign-flip fraction 0.83–1.00), at most 0.28 of 11 after. The extra snapshots cost GPU time there: p50 50.4 → 53.0 ms, 18.3 → 17.2 fps. Open: if the shader loads the mask at its own pixel, a tile read (as sampled textures have) would avoid that cost; it needs the translator to record image loads' coordinates.
- [Integer attachments are not read from the tile](../../../docs/reference/rendering.md#integer-attachments-are-not-read-from-the-tile): nine community prewarm rows read the R32Uint zone mask from the tile; Apple's compiler service died on them and every start that read the list aborted (resolved, [#3741](https://github.com/seedds/nxnative/issues/3741); rows pruned from `pso_manifest.tsv.gz`).
- [Monolith ARH1, XBC1 and HCPS/SLCT shader containers](../../../docs/reference/shaders.md#monolith-arh1-xbc1-and-hcpsslct-shader-containers).
- [Subgroup operations rewritten for a one-lane subgroup](../../../docs/reference/shaders.md#subgroup-operations-rewritten-for-a-one-lane-subgroup).
- [IMAGE usage does not split texture storage](../../../docs/reference/rendering.md#image-usage-does-not-split-texture-storage).
- [Rasterizer discard preserves vertex storage writes](../../../docs/reference/rendering.md#rasterizer-discard-preserves-vertex-storage-writes).
- [Primitive barriers order vertex storage writes](../../../docs/reference/rendering.md#primitive-barriers-order-vertex-storage-writes).
- [Transform feedback captured by a vertex entry point](../../../docs/reference/rendering.md#transform-feedback-captured-by-a-vertex-entry-point): interleaved outputs and geometry capture.
- [A host lock held across a same-core handoff](../../../docs/reference/threads.md#a-host-lock-held-across-a-same-core-handoff): contended native decoder waits must release a handoff.
- [oe calls answered without an applet proxy](../../../docs/reference/services.md#oe-calls-answered-without-an-applet-proxy): enabling album-image notifications dereferenced the absent SelfController.
- [Cuts that only fit an iPhone's alias region](../../../docs/reference/memory.md#cuts-that-only-fit-an-iphones-alias-region): the Mac loader restores the six allocator cuts at load when the alias region is at least 64 GB.
- [The SDK's address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area) and [1 GB alignment of regions of 1 GB and more](../../../docs/reference/memory.md#1-gb-alignment-of-regions-of-1-gb-and-more).
- [Block-compressed storage the CPU wrote before first use](../../../docs/reference/nvn-objects.md#block-compressed-storage-the-cpu-wrote-before-first-use): uncompressed 3D particle steering fields, taken from their storage too (GitHub issue #1011).
- [Default language from control data](../../../docs/reference/services.md#default-language-from-control-data): lists British English without American English; direct host runs without `DM_LANG` crashed 2.5 s into boot at `main+0x10141ac` (PR #3147).
- [Build anyway with matching shader tables](../../../docs/reference/packing.md#build-anyway-stops-on-an-unreadable-archive-despite-matching-shader-tables): an explicit damaged-package build still checks every registered shader table.
