# Persona 5 Royal (`01005CA01580E000`)

Update 1.0.2 (`v65536`) over the base game, SDK 13.3.2. Atlus GFD / Needle on NVN, with CRI middleware. Modules `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

**Current:** update 1.0.2 runs at 60 fps through the opening casino on Mac and on an M5 iPad Pro (Asian edition, NX2Apple shell). The existing unsigned 1.0.2 IPA predates the 60 fps setting. Later battles remain untested.

The base game (1.0.0, `v0`) is also playable: on 2026-11-12 a self-contained Mac app was built from `P5R [01005ca01580e000].nsp`, the only NSP, through a profile derived from this one (which registers 1.0.2 alone). Boot, the Thieves Guild network prompt, the opening movie, the title screen, the main menu, the load screen's existing saves, New Game with English voices and the opening casino cutscene rendered at 30 fps with no red line; movement in the casino was not exercised. Its 30,646 shader keys match 1.0.2's, and its shaders were compiled for the Mac with Xcode 27.3's Metal (`--allow-other-metal`, not the chain's tested 27.2).

## What it needs

| Setting | Where | Why |
|---|---|---|
| `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000` | [`game.tsv`](game.tsv) | the NPDM declares no system resource; the game sets a heap in the existing 4 GB layout |
| `mem_used 0x4c00000` | `game.tsv` | the rewritten modules require 76 MB, exceeding the default 64 MB deducted from the pool |
| `depth_mode zero` | `game.tsv` | the game sets near = 0, so the offline archive and Mac prebuild use the near-zero vertex entries ([iPhone evidence](#found-on-this-game)) |
| `pad_layout full` | `game.tsv` | movement and camera use both sticks |
| Native 60 fps | [`boot_config.xml`](romfs_defaults/app_config/boot_config.xml) | selects the game's frame rate at startup, see [Frame rate](#frame-rate) |

## Frame rate

The packer supplies `app_config/boot_config.xml` with `fps` set to 60 when the game's RomFS omits that optional file. A dump with its own boot config keeps it. The setting depends on Persona 5 Royal's XML schema and can carry across builds that support it. The same file can also be loaded through `DM_ROMFS_OVERLAY` on Mac.

In 1.0.2, the XML reader at `main+0x10a3a50` dispatches `fps` to `main+0x10a41b0`. Startup passes the parsed value to `main+0xf73940`, which updates the native rate used for game timing. The renderer calls its getter at `main+0xf73930` and requests an NVN present interval of `60 / fps` (`main+0xfd431c`), so the host's normal display pacing follows the same setting. With stock files the rate is 30 and the interval is 2. Disassembly confirmed the same option in 1.0.0. Both supplied US RomFS indexes omit the file. Catherine: Full Body also uses GFD, and its executable has no reference to this boot configuration path.

## Rendering

- **Resolved:** the first boot trapped in `SetupSurfaceInfoMemoryInside`, at `main+0x1028fbc`, asserting `ctx.memorySize <= localmemsetupinfo.memorySize`. A 16x16 RGBA8 texture with flags `0x44` (`IMAGE | LINEAR_RENDER_TARGET`) and stride 128 received only 1 KB from the host; the game independently calculated 2 KB. The general fix is linked below. No executable cut is needed.

- **Resolved:** the casino clears only alpha on a 1920x1080 RGBA8 texture (`mask 0x8`). The general partial-channel texture clear implementation preserves RGB and supports explicit regions; no game-specific override is needed.

## Files and builds

- `CPK/ALL_USEU.CPK` contains 94,631 files, 74,521 CRILAYLA-compressed; `CPK/PATCH1.CPK` contains one USM movie. The host reads the archives through the game's own CRI file system.
- The available release supports English, French, German, Spanish and Italian language codes. The build defaults to American English.
- The profile registers the merged update. Fixed addresses in this note refer to `main` build `d4b150b29a931cd381e2a30318fc299f`.
- The Asian title `01004B10157F2000` v65536 (1.0.2) has the same `main` build but ships `CPK/ALL_ASIA.CPK` instead of `CPK/ALL_USEU.CPK`, and packs from a profile derived under its own title ID, whose marker is taken from its own RomFS ([the finding](../../../docs/reference/packing.md#another-editions-files-lack-the-profiles-romfs-marker)). Its Mac app packed and passed its codesign check. The iPad gameplay check is below.

## Shaders

- **Resolved:** the initial split found no shaders. NEEDLE `HNSHV002` containers hold 228 shader records in `main` and 30,418 in nine GSC files inside `ALL_USEU.CPK`. The descriptor-based reader extracts 30,646 unique keys: 29,526 pixel, 1,114 vertex and 6 compute, with 3,342 single-stage cover pairs.
- All 13 shader control/code pairs captured during startup match the extracted package bytes and keys (8 from `main`, 5 from GSC files).
- **Resolved:** all 30,646 keys translated successfully for both Mac and iOS, producing 27,501 variants. The full libraries use chain `dec5ee141a9f` and profile-input stamp `f53e8a12f4ad`; there are no unfillable driver reads or undecoded bindings. Final Mac gameplay validation loaded this full stamped library on base `7a3b958`. The port was subsequently integrated onto `c3a0880`, whose upstream image-atomic changes advance the chain to `467efdfd0b62`; the affected Metal regression tests were rebuilt and passed there, but a full game shader rebuild and gameplay replay on that chain have not been performed. The existing IPA remains the validated earlier-chain build.

## Testing and running

The packed app's first launch took about four minutes ([A Mac app](../../../docs/development.md#a-mac-app), signing).

On 2026-10-25, update 1.0.2 was tested on an M4 Pro Mac with Metal API validation enabled. Boot, startup movies, title and language menus, opening dialogue, and casino gameplay rendered. Movement, camera control and the first two platform jumps were exercised. The full-library run exceeded 35 minutes without a crash, missing shader or Metal validation error. Recent casino frame-time windows measured p50 33.33 ms and p95 33.36 ms (about 30 fps); occasional longer frames occurred during the run. Resident memory was about 1.9 GB and GPU allocations about 1.75 GB. This is an opening-sequence check, not a full playthrough.

On 2026-12-03, US 1.0.2 ran at 1920×1080 on an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2), with all 30,646 shader keys rebuilt for Mac on chain `76c93812c3a8`. With the same host and shader libraries, 300-frame title-screen samples went from p50 33.34 ms and p95 33.83 ms with stock RomFS to p50 16.66 ms and p95 17.02 ms with the packed default. Standing gameplay in the opening casino ran at 60.0 fps (p50 16.66 ms and p95 17.07 ms in a 300-frame sample). The native timing probe changed from 30 fps and divisor 2 to 60 fps and divisor 1. The two opening movies played at about 30 source pictures per second in both runs. Both runs reached the 3D casino without a red line.

On 2026-12-29 and 2026-12-30, Asian 1.0.2 ran on an M5 iPad Pro in the NX2Apple shell with prewarmed shaders, docked mode and frame generation off. Two runs per configuration followed the same route through the first two casino jumps. The title screen and casino ran at 30.0 fps (interval 2) with the original image and 60.0 fps (interval 1) with this profile's XML supplied through `DM_ROMFS_OVERLAY`. Over the same minute of movement, camera control and a jump in each run, pooled frame times went from p50 33.35 ms and p95 34.39 ms to p50 16.67 ms and p95 17.60 ms, with no dropped frames in those windows. The opening movie still delivered about 30 pictures per second.

Build with `scripts/build_ipa_from_nsp.py` pointed at the NSP folder and the local keys file. The unsigned iOS output is `Persona5Royal.ipa`. For Mac testing build with `--platform mac` and use the command the script prints. It selects `extract/v65536/RomFS.defaults.img` when the packer supplied the boot config. See the [control-file recipe](../../../docs/agents/05-debugging.md) for `DM_CTL`.

Choose offline mode at the network prompt, then New Game and English voices. Advance the opening dialogue; Plus shows and confirms movie skipping. In the casino, the left stick moves, the right stick controls the camera, and A jumps at marked platform edges.

## Found on this game

- **Resolved.** On NX18's iPhone 18 Pro Max, the game selected near = 0 and the host rejected the bundled archive stamped near = −w. The device's own cache covered that run. The corrected 63 MB archive held 3,342 bases, and the same phone found 16 of 16 probed bases at startup. Fresh-install startup time is unknown. [Offline pipeline archive and profile depth disagree](../../../docs/reference/shaders.md#offline-pipeline-archive-and-profile-depth-disagree) · [NX18 iPhone results](https://github.com/kencalx/NX18/commit/4b1a2621ab735ff18882a62c510e2a8b702599c2)
- [Linear render-target storage without the LINEAR flag](../../../docs/reference/nvn-objects.md#linear-render-target-storage-without-the-linear-flag): sizing, row pitch and deswizzle eligibility must all recognize `LINEAR_RENDER_TARGET` independently.
- [Needle shader containers in main and GFD archives](../../../docs/reference/shaders.md#needle-shader-containers-in-main-and-gfd-archives): descriptor-based extraction of NVN control/code sections.

- [Texture clears with partial channel masks or regions](../../../docs/reference/rendering.md#texture-clears-with-partial-channel-masks-or-regions): a load/store draw applies the requested write mask and rectangle.
- [Another edition's files lack the profile's RomFS marker](../../../docs/reference/packing.md#another-editions-files-lack-the-profiles-romfs-marker): the Asian title's derived profile takes its marker from its own RomFS, and its extraction is reused.
- [Another edition misses the profile's native RomFS defaults](../../../docs/reference/packing.md#another-edition-misses-the-profiles-native-romfs-defaults): the Asian 1.0.2 image has `app_config/region_asia.txt` and `fiber_version.txt` but no boot config; the packer now falls back to the matched profile's directory for `romfs_defaults/` and `*_defaults.tsv`.

## Open

- Test the 60 fps setting at runtime on the 1.0.0 base game.
- Test battles, later story scenes and save/load over a longer playthrough.
- `SetRenderEnableConditional` still reports that the host draws unconditionally. No visual failure was identified in the tested opening; conditional rendering remains unvalidated.
- Test a newly packed standalone IPA on device. The iPad check used the shell's RomFS overlay.
