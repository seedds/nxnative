# Pokémon Scarlet (`0100A3D008C5C000`)

Base game 1.0.0 (v0), SDK 13.3.5, Game Freak's Trinity engine on NVN.
Playable on the Mac: language and character selection, the academy opening,
the native Bink movie, getting up in the bedroom, walking downstairs and
through the living room and kitchen, camera control, dialogue and save/reload.
The unsigned 1.0.0 IPA is built (~7.0 GB); iPhone testing is pending.
Only 1.0.0 is registered. Build it with
`scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> -p v0` (add
`--platform mac` for a Mac build). The builder otherwise selects the newest
supplied version and derives a profile for an unregistered update. A verified
copy of 4.0.0 is available on S790 (see [Files and builds](#files-and-builds)).
[Pokémon Violet](../01008F6008C5E000/README.md) is its twin: the same `sdk`
and `subsdk0` builds and the same shader tables, with a `main` of its own.

## Frame rate

The Scarlet profile selects Trinity's native 60 fps default. The shared
rewriter rule matches one configuration reader in each of 1.0.0 and 4.0.0
and changes the fallback for `refreshRate` from `FPS30` to `FPS60`.
The same value sets the NVN present interval and the engine clock. An explicit
configuration value still takes precedence. The two reader implementations
are shared with [Violet](../01008F6008C5E000/README.md#frame-rate).

On an Apple M6 Mac mini (macOS 27.2.1), 20-second headless timing checks
of both versions with an empty shader library measured 30.0 fps (33.33 ms
p50) stock and 60.0 fps (16.67 ms p50) with the new default. The stock runs
set the NVN present interval to two refreshes. The patched runs kept one.
A probe on 4.0.0's engine clock setter (`main+0x92dd2c`) confirmed its period
changed from 33,333,334 ns to 16,666,667 ns.

With the full 4.0.0 Metal libraries on the same Mac, 20 seconds at the
1920×1080 language screen measured 30.0 fps stock and 60.0 fps patched.
Displayed intervals were 33.33 ms and 16.67 ms at both p50 and p95, with
zero dropped frames in either run.

Walking indoors at 60 fps made the room and player shift unevenly as the
camera followed, even while the game presented near 60 fps. Two game Lua
loops still compared and subtracted a fixed 1/30 s step. On 4.0.0, consecutive
bedroom frames showed the room moving mostly on alternate frames while the
player animated every frame. Changing just the two steps to 1/60 s made
motion even across adjacent frames during the same walking and camera
route. The player confirmed the flicker was gone in a live Mac test.

The packer finds the two typed constants in the main Lua script on 1.0.0
and 4.0.0. Their neighboring constants identify the loops across both
releases. For the native 60 fps default, it places the corrected script
in the packed RomFS and removes the archive lookup for that file so Trinity
loads it from the normal loose path.

Koraidon's jump timing at 60 fps remains open on 4.0.0. Its bundled Lua
bytecode initializes the script clock to 1/30 s and uses it in the update
loop. The corresponding 1.0.0 loop refreshes that value through native
calls. PokeV-Recomp measured shorter jumps at 60 fps while the script clock
stayed at 1/30 s. [PokeV-Recomp #48](https://github.com/didslima/PokeV-Recomp/pull/48)
Scarlet's jump has yet to be measured on nxnative.

## Memory

- **Resolved: startup aborted in `StandardAllocator::Initialize`.**
  `nninitStartup` (`main+0x12ded10`) calls the helper at `main+0x12df040`,
  which initializes the allocator at `main+0x43853d0` with
  `(nullptr, 0x300000000, true)`. A probe on `sdk+0x324aa8` confirmed the
  12 GB request; the abort's backtrace ends at `sdk+0x324b7c`,
  `main+0x12ded4c`. This is the same compact-address-space limit as
  [Legends: Z-A](../0100F43008C44000/README.md#memory).
  A build-gated cut at `main+0x12df074` first reduced the virtual reservation
  to 4 GB. **Current: the host supplies the StandardAllocator cap**
  ([StandardAllocators over 12 to 62 GB](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space)):
  the gate gives the 12 GB request 4.06 GB at alias +0.06 GB. Checked
  2026-10-30 on 1.0.0 without the cut, headless from a fresh save with the
  route below for 480 s, to frame 9,900 in the opening (the get-up prompt comes
  at about 10,000; screenshots of the Paldea narration and the flyover): the alias region was
  used up to +4.12 GB of 4.38 GB, no region failed, and the only `[RED]` line
  was the conservative-raster diagnostic. Physical commits remain bounded by
  the application pool.
- **Resolved: the 4 GB request still failed with 1 GB placement alignment.**
  The existing 62 MB node-area cuts apply because SDK build `3644a676…` is
  nirvanA Initiative's. Its allocation helper (`sdk+0x37c2d0`) rounds regions
  of at least 1 GB up to a 1 GB boundary, losing enough space to prevent the
  4 GB reservation from fitting. The additional cut at `sdk+0x37c33c` used
  32 MB alignment, as for the equivalent SDK build in Sparks of Hope; the
  SDK-wide rules now give it 2 MB, as below.
  Decompilation confirms region size and page guards are unchanged. The same
  startup check fails with only the main cut and reaches `nnMain` with both.
  Since Subnautica: Below Zero ([010014C011146000](../010014C011146000/README.md))
  the build aligns its 4 MB, 32 MB and 1 GB classes to 2 MB, as SDK 20 does:
  since 2026-10-30 from the SDK-wide alignment rule (the row was removed).
- **Resolved: freed startup pages stayed mapped past the application pool.**
  Startup probes all allocatable memory, frees it, and leaves those pages in
  the SDK's cache. Without `mem_map_limit`, a physical-map census reaches
  `0xd1f41000` bytes in 8 seconds, above the `0xCD500000` pool even before
  other process memory is counted. With the existing limit enabled, one
  512 KB map fails at a full pool, the SDK unmaps its `0xc8a40000`-byte cached
  block and retries. The official rewriter outputs and rebuilt host pass the
  startup check with this setting.

## Shaders

The base game's Trinity packs and `main` contain 30,142 unique shaders:
14,999 vertex, 15,057 pixel and 86 compute, with 24,487 variation pairs.
There are 40 shaders embedded in `main`. The existing Trinity reader and the
game's own Oodle decoder extract them. Chain `157e1b96c8da`, profile inputs
`6b273274b0eb`: all 30,142 compile for Mac and iPhone, with no undecoded
bindings. The complete build supplies the stamped `c1_full.tsv` and
`cb_extent.tsv`; no shader override is needed.

The verified 4.0.0 copy splits and compiles all 35,937 Mac shaders on chain
`6cd714702b19` with input digest `d0816955e720`. An earlier split of the
damaged copy described [below](#files-and-builds) stopped on 195 malformed
Trinity packs.

### Pipeline preparation depth

**Resolved:** the game calls `nvnDeviceSetDepthMode` with near = 0 and uses
`main0_z` vertex entries. The profile's `depth_mode zero` makes the offline
prebuild prepare those same bases. The first full regression exposed the
missing setting: its tool prebuild compiled 24,481 bases for near = -w with
zero failures, then the game opened those archives but rebuilt the pairs for
near = 0 before presenting a frame, missing the route's deadline. The corrected
profile then passes the unchanged 180-second route: first frame in 1.9 seconds,
frame 5,324, 29.9 fps, p50/p99 33.28/38.54 ms and no dropped frames under Metal
API validation. The shader input digest is unchanged. This is the
existing [per-depth-mode entry-point mechanism](../../../docs/reference/shaders.md#depth-mode-near--0-needs-the-per-mode-entry-points).

## Mac routes and validation

- A fresh save reaches the bedroom with `DM_KBD=Taylor` and
  `DM_KEYS="f300:A,f600:LUp+LLeft~0.3,f660:A,f1000:A,f1300:A*90/90"`.
  This selects English and the blonde girl, enters the name, confirms the
  character and advances the academy text. Let the opening movie finish.
  The get-up prompt appears around frame 10,000; `LDown~2` starts getting up.
- The bedroom save continues with `DM_KEYS="f300:A*5/150"`. The final presses
  can open the bag-and-hat dialogue; close it with A before walking. The left
  stick moves, the right stick turns the camera, and A interacts. The iOS
  profile starts with the full 3D control layout for these controls.
- [`smoke.tsv`](smoke.tsv) uses an isolated, fixed copy of the save just after
  getting up at `<NSP folder>/0100A3D008C5C000-work/smoke-save`. Make that
  copy before running the regression harness; the save stays outside the repo.
  `regress.py capture` records its frame 3000 for `regress.py replay`: 1 of 8
  replays equals the live frame, noise 7 pixels (2026-10-30, chain
  `f3ceca86cac5`; 4 of 8 and 20 pixels, 7 of 8 and 18 in earlier captures). The capture
  takes 53 s ([a frame capture runs under the standard thread
  policy](../../../docs/reference/nvn-objects.md#a-frame-capture-runs-under-the-standard-thread-policy),
  resolved; 1,178 s before). The first
  captures aborted the replay ([a replay's own objects take serials above a
  capture's](../../../docs/reference/nvn-objects.md#a-replays-own-objects-take-serials-above-a-captures), resolved).
  Texture IDs 1726 to 1786 in the bedroom stay registered after the game
  finalizes their textures' memory pools (each texture has a pool of its own)
  and reuses the pool objects' memory. The capture read texture data there as
  pool addresses and once stopped incomplete ([a captured texture ID whose memory
  pool was finalized](../../../docs/reference/nvn-objects.md#a-captured-texture-id-whose-memory-pool-was-finalized),
  resolved).
- **Initial gameplay validation, 2026-10-27, chain `7fbca6dd477d`:**
  the complete Mac shaders render the character,
  academy, movie and bedroom. A fresh 10-minute run and a 20-minute reload
  run under Metal API validation reached gameplay without a GPU fault,
  missing shader or validation error. The reload exercised walking, camera
  rotation and dialogue. A further reload walks down the stairs and around
  the lower-floor living room. Its longer run met the compiler-cache error
  below; a fresh 230-second replay reaches the kitchen and renders Mom with
  only the conservative-raster diagnostic.
  In the stationary bedroom, frame times stay around 33.3 ms (30 fps),
  resident memory settles around 3.0 GB and GPU allocations around 1.37 GB;
  this is an indoor smoke observation, not an outdoor benchmark.
- **Release route, chain `157e1b96c8da`:** all 30,142 Mac shaders compile;
  the full bedroom route passes under Metal API validation with the numbers
  [above](#pipeline-preparation-depth). The repeat using current main's RomFS
  image mount also passes: first frame in 1.6 seconds, frame 5,345, 29.9 fps,
  p50/p99 33.26/39.02 ms, peak footprint 4,329 MB and no dropped frames.
  [`usage.tsv`](usage.tsv) combines this full run with the shader features.
  Its two stationary screenshots show
  the character, room and bag-and-hat dialogue. The sole red diagnostic is
  conservative raster dilation. A preceding run had repeated display-link
  stalls and missed the frame gate; the unchanged repeat passed. The cause
  of that run's display-link stalls was not isolated.
- **Build and checks:** the unsigned IPA contains 30,142 primary iOS shader
  libraries (41,025 including variants), a 6,678,553,818-byte RomFS image and
  the expected main/SDK cuts. All ZIP CRCs pass. The Python suite passes
  449 tests (3 skipped), as do the host and full Metal graphics suites;
  pinned lint/types report no new findings.
  The final comparison of `75065df74762` against `7b00b952abc1` covers
  14 available local builds: 13 pass, with 192,870 shader records, unchanged
  MSL and no new shader or interface failures. ANIMAL WELL's full runtime
  comparison holds 59.9 fps, with screenshots and frame times within the
  harness tolerances.
  Balatro is an unsupported OpenGL `ERROR`, so the whole report is not
  labelled PASS. BotW's static checks pass; its unavailable fixed Zora save
  was explicitly skipped for runtime. Final Fantasy Tactics passed the
  earlier static comparison (`78cb26d91373` against `987759c2a218`), but its
  local build is no longer available for the final sweep. Detailed logs and
  the exact coverage record stay in
  `<NSP folder>/0100A3D008C5C000-work/release-1.0.0/`; the final report is
  `reports/full-final-2/report.md` there. All four pre-push CI jobs pass on
  the tested production source. The subsequent frontend, Mac-launcher and
  split-progress integration leaves runtime, shader-chain and iOS sources
  unchanged; 86 affected tests and pinned lint pass, and the generated iOS
  launcher settings exactly match the verified IPA.

## Pipeline cache ownership

- **Current:** a longer indoor run reported 20 pipeline/transform-feedback
  creation or archive-write failures naming a missing
  `com.apple.gpuarchiver/gpuarchiver-db9690/PersistentState`. The log does
  not identify the process that removed it. The subsequent 230-second
  replay with folder-attribution probes reaches the kitchen without this
  error; new-library and live-base-after-flush single-process checks also
  pass. These results do not prove the original failure cannot recur.
- **Resolved: compiler-cache ownership defect.** The investigation reproduces
  deletion of a foreign `PersistentState` in both an isolated fixture and
  the real-Metal archive test. The latter fails before the shared fix and
  passes 73 checks plus separate-process compaction/restart checks afterward.
  See [Metal's build folders](../../../docs/reference/shaders.md#metals-build-folders-left-by-pipeline-archive-flushes)
  for the mechanism and fix; these tests do not identify the original run's
  deleting process.
  The initial chain's rebuilt host's 450-second replay (frame 13,200) reaches Mom's kitchen dialogue
  and commits two saves under Metal API validation, with no missing-cache
  or pipeline-creation error; conservative raster dilation remains the
  sole red diagnostic. It ends at the harness's intentional deadline.

## Files and builds

- **Current:** the base NSP passes extraction integrity checks: 24 RomFS files,
  6,369.2 MB. Modules are `main` (`ca44e7dd…`) and `sdk` (`3644a676…`).
  The host supplies the imports from Nintendo's movie module `subsdk0`.
- The complete, CRC-checked 1.0.0 IPA remains preserved at
  `<NSP folder>/PokemonScarlet-1.0.0.ipa`.
- **Verified replacement for 4.0.0 (v786432).** The S790 copy checked on
  2026-12-07 matches the original expected SHA-256 (`7e5b9bbf…`) of the whole
  program NCA and extracts all 30 merged RomFS files with hash checks enabled.
- **Earlier 4.0.0 copy had erased payload bytes.**
  Independent checks trace 2,633 invalid 16 KB data blocks to three all-zero
  ciphertext ranges in the original NSP: 2,629 blocks in `arc/data.trpfs`
  and four in `audio/wwise/bin/Switch/DEMO.bnk`. The ranges below use absolute
  NSP offsets, with exclusive ends; they total 41,615,360 bytes (39.6875 MiB).

  | Start | End | Bytes |
  |---|---|---:|
  | `0x12c220000` | `0x12d000000` | 14,548,992 |
  | `0x12d300000` | `0x12e000000` | 13,631,488 |
  | `0x12e330000` | `0x12f000000` | 13,434,880 |

  The program NCA's signed CNMT expects SHA-256 `7e5b9bbf…`; its actual hash
  is `8ccebbb9…`. The metadata and program NCA header signatures are valid.
  The existing external checker's `SignaturePassed` result covers those
  signatures, not a recomputation of the payload hashes: signed headers and
  their hash declarations can survive while the ciphertext they describe is
  erased. Expected data-block hashes are nonzero, neighboring valid blocks
  match independently, and relocation reconstruction reproduces all 2,633
  failures. This proves source-content damage rather than an extractor-only
  failure; the event that erased the bytes remains unknown.

  The damage intersects 318 active Trinity packs, with 195 malformed pack
  metadata records aborting the full shader split. Base data reproduces the
  signed expected hash for only three blocks; 2,630 remain unrecovered. No
  original or extracted game bytes were changed. The two affected files were
  scanned completely at data-block level; the other files passed the earlier
  extractor checks. Full shader content cannot be certified from this copy.
  Detailed evidence is in the work folder's `update4/integrity/final-evidence.json`.

  User-authorized `--allow-damaged` extraction writes all five ExeFS and
  30 merged RomFS files (9,465.4 MiB of RomFS) under
  `extract-4.0.0-retry-*/unverified/`, retaining `UNVERIFIED.txt` and extraction
  results. Its code builds, `main` `421c5411…` and `sdk` `bb560bdf…`
  (SDK 13.3.13), were probed with experimental cuts and a Bluetooth LE adapter
  outside this release. That partial startup reached the language screen
  through frame 3,475 using base shaders; it was not gameplay validation.
  The investigation is preserved under the work folder's `update4/` and
  `release-1.0.0/before-scope-trim/`.
- The supplied DLC is a licence-only NSP, with no data to extract.

## Frame pacing

- **Resolved: present snapshots hold 30 fps.** The swap chain is 2 textures at
  interval 1 (`WindowInitialize swap chain 2 textures, interval 1`), so the game
  gets a texture back only once the display link has taken the previous present.
  Three hitch dumps had `RenderWorker` parked in `nvnWindowAcquireTexture` ->
  `mtl_present_wait` for 50-64 ms on frames whose GPU work was 13-18 ms, with
  main and both job threads queued behind it: a frame that missed a tick waited
  a whole extra one
  ([the mechanism](../../../docs/reference/frame-rate.md#present-snapshots-the-games-swapchain-texture-free-at-once)).
  `present_snap on` copies each present at once, so the swapchain texture frees
  immediately. Over 143,100 frames (80 minutes, varied play) every one of 481
  timing windows reads 33.33 ms p50, where before the change 30,000-frame blocks
  ran at 42.8 dropped per 300. The wait moves to the ring's own acquire, 2.69 ms
  per frame (p95 2.97, max 3.17), and no dump fell in the acquire path again.
- **Current: about 70 render encoders a frame draw nothing.** Over 246 profiled
  frames (`DM_NVN_GPUPROF=every:600`, `dm/tools/gpuprof.py`) the frame holds 339
  passes and 12.27 ms, of which the `0x0 0c` shape - no attachments, no draws -
  is 70.4 passes and 1.33 ms, 10.9 % of GPU time, 18.9 us each; the 160
  compute/copy encoders add 1.21 ms at 7.5 us each and roughly half of those
  encode neither a copy nor a dispatch. They come in a strict cycle of one copy,
  one empty compute encoder and one empty render pass, all reporting the same
  host pass number, so they are not the game's own draw passes. Creating them
  also costs on the CPU: of the 13 hitch dumps that caught a busy thread, 3 were
  in `FPMTLMetricsServiceInternal metalAddEncoder:` and 1 in `AGX`
  `beginRenderPass` -> `DataBufferAllocator::newCommand`, all four under the same
  guest render call. The guest call that produces them is not yet named; a
  `DM_NVN_PASSDUMP` run is needed, and its own timings are worthless because it
  writes from the render thread through stdio.
- 128 long frames in 143,100 (one every ~37 s, median 61.6 ms) survive the
  snapshot change. Only 5 involve a pipeline build (worst 52.4 ms at frame
  120,384) and 6 a texture upload; 117 are neither. Besides the encoder
  creation above, the dumps caught our own `pool_find` -> `pidx_sort` ->
  `_qsort` under `bind_vbufs`, and `pkg_edges_take` -> `tex_mtl_` blocked in
  `malloc`.

## Threads

- **Current: the picture stops while audio plays** ([issue #1250](https://github.com/seedds/nxnative/issues/1250)):
  seven reproductions on 4.0.0, frame 3,000 to 51,300, in Trinity's per-frame
  rendezvous. Addresses in 1.0.0: the submit loop reads the release flag at
  `main+0x9a41a4`, the park is `main+0x9a4604`, and the completer at
  `main+0x28f872c` sets the flag (+0x14) and reads the state word (+0x28). The
  rewriter now puts a barrier between those two
  ([the mechanism](../../../docs/reference/threads.md#trinitys-rendezvous-loses-its-release-on-apple-cores)).
  Checked by disassembly and a standalone test, not in the game: no base NSP or
  4.0.0 files are on the drive. Open until long clean runs of a build that froze.

## Rendering

- **Current: transform feedback captures share passes** ([Transform feedback captures, a pass and a dispatch each](../../../docs/reference/rendering.md#transform-feedback-captures-a-pass-and-a-dispatch-each), PR #2114). Scarlet and Violet skin each mesh with a begin, one array capture and an end with a control buffer, 73 to 182 a frame. On an iPad Pro 13" M4 before the change (display asleep, so a low GPU clock), Scarlet in the player's house had 300 encoders a frame and the GPU busy 17 ms of a 34 ms span; Violet's opening 666 encoders, busy 13 of 58 ms. On the PR author's fork (an older main, M4 Max, Scarlet in the player's house, `DM_NVN_TF_CPU=0` against the default): 80 captures a frame in 80 passes → 3, 325 → 89 encoders a frame, submit 22.85 → 17.64 M instructions a frame; GPU p50 9.07 → 4.18 and 9.28 → 7.54 ms in two pairs (the game is capped at 30 fps there, so the Mac's GPU clock follows the load and these say little); screenshots at the same frame match. Those runs predate the barriers inside the pass; how many barriers Scarlet's captures get, a run on a device, and gameplay on the landed code are open.

## Open

- [Conservative rasterization](../../../docs/reference/rendering.md#conservative-rasterization-remains-unimplemented)
  is unimplemented. The enable setter is ignored and the dilation setter
  reports `[RED] NVN unimplemented function called`. Its visual contribution
  has not been isolated; the diagnostic has not been suppressed.
- Outdoor exploration, battles, an event and a Poké Center battle play on the
  Mac; the overworld past the opening area is not validated.
- iPhone gameplay, device memory and touch controls are untested. Audio runs
  through both Wwise output queues on the Mac without sustained underruns;
  listening on the iPhone is pending.

## Found on this game

- [The split shader tables differ from a game profile's](../../../docs/reference/packing.md#the-split-shader-tables-differ-from-a-game-profiles): the `main` duplicate-selection mismatch is resolved, 2026-11-17, with the registered shader identities preserved.

- [StandardAllocators over 12 to 62 GB of address space](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space).
- [1 GB alignment of regions of 1 GB and more](../../../docs/reference/memory.md#1-gb-alignment-of-regions-of-1-gb-and-more).
- [Maps past the application pool fail as on Horizon](../../../docs/reference/memory.md#maps-past-the-application-pool-fail-as-on-horizon).
- [Unmapped guest memory stays resident](../../../docs/reference/memory.md#unmapped-guest-memory-stays-resident).
- [A replay's own objects take serials above a capture's](../../../docs/reference/nvn-objects.md#a-replays-own-objects-take-serials-above-a-captures).
- [A captured texture ID whose memory pool was finalized](../../../docs/reference/nvn-objects.md#a-captured-texture-id-whose-memory-pool-was-finalized).
- [A frame capture runs under the standard thread policy](../../../docs/reference/nvn-objects.md#a-frame-capture-runs-under-the-standard-thread-policy).
- [A capture refused after a change to the reflection structs](../../../docs/reference/nvn-objects.md#a-capture-refused-after-a-change-to-the-reflection-structs).
- [Conservative rasterization remains unimplemented](../../../docs/reference/rendering.md#conservative-rasterization-remains-unimplemented).
- [Transform feedback captures, a pass and a dispatch each](../../../docs/reference/rendering.md#transform-feedback-captures-a-pass-and-a-dispatch-each).
- [Trinity's rendezvous loses its release on Apple cores](../../../docs/reference/threads.md#trinitys-rendezvous-loses-its-release-on-apple-cores).
- [Metal's build folders left by pipeline archive flushes](../../../docs/reference/shaders.md#metals-build-folders-left-by-pipeline-archive-flushes).
- [Local wireless (`nn::ldn`) over `DM_NETWORK=lan`](../../../docs/reference/services.md#local-wireless-nnldn-over-dm_networklan): Scarlet and Violet are reported to list the same `LocalCommunicationId` first in their control data (issue #3807). The host resolved `AutoLocalCommunicationId` to each game's own title ID, so neither saw the other's room, and Wi-Fi discovery paired only copies of one title, so an iPhone, which cannot broadcast, found the other game only through `DM_LAN_PEERS`. Both now use the control data's IDs (resolved on the host; the shared ID and a two-device retest are open).
