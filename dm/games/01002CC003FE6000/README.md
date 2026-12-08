# Starlink: Battle for Atlas (`01002CC003FE6000`)

Update 1.0.6 (`v393216`) over the supplied base NSP. Ubisoft's Snowdrop engine uses NVN, Havok and Wwise. The game loads `main` and SDK 6.4.0. The supplied 22 DLC packages carry licences for content in the merged 13.03 GiB RomFS.

## Memory

Snowdrop reserves a 12 GiB virtual address range through `nn::os::AllocateAddressRegion` during static initialization, returning to `main+0xf71e34`. The initial Mac check measured live regions reaching alias +13.78 GiB. The profile allows 16 GiB of alias space plus 640 MiB for the front, heap and stacks. This preserves the game's allocator and the Switch's application pool.

On iOS the 16.625 GiB guest reservation needs an entitlement that raises the address-space limit. The default Increased Memory Limit entitlement raised it to 64 GiB on the [devices tested with iOS and iPadOS 27.2.1](../../../docs/reference/memory.md#partitioning-the-guest-block-between-alias-region-stacks-and-heap).

## Graphics

The game reports NVN 53.310, sets depth near to zero and uses an upper-left origin. It starts with a 1600×900 swapchain and selects present interval 2 during boot.

The original split found zero shaders. The raw LZ4 reader matches an independent decode of all 18,540 binary index entries in the BERG v23 slices under `onward/sdf/nx`. One 71,305-byte compute cache file takes two LZ4 blocks. The full split found 19,382 unique shaders (16,064 vertex, 2,952 pixel and 366 compute).

## Frame rate

On 1.0.6, Snowdrop's present function reads the frame limit at `main+0x168cbe8`. The default limit (`FLT_MAX`) makes it request NVN present interval 2 and skip its frame limiter's sleep loop. The profile uses the host's [display pacing](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode) with a 60 fps target. The pacing setting is per title and uses no build-specific addresses. Set `DM_FPS_TARGET=30` to cap it at 30 fps.

With the ship idle at the **Welcome to Atlas** checkpoint, the Apple M6 Mac ran at 30 fps with the game's interval (33.33 ms median, 33.42 ms p95) and 60 fps with display pacing (16.67 ms median, 16.71 ms p95). Both runs loaded copies of the same save and reached the flight tutorial without red log lines. Sustained flight at 60 fps, later gameplay, co-op, the physical Starlink mount and iOS performance remain unverified.

## Mac testing

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`. The script prints the launch command. Add `DM_METAL_HUD=1` to show the Metal performance HUD. Extractions, shaders and logs stay in `01002CC003FE6000_build` beside the NSPs.

From a fresh save, press A at the title screen and choose **Start New Game**, a save slot and the difficulty. Choose **Play Digitally** at the mount prompt. Link a pilot and ship, then press B to resume from the loadout screen. The iOS profile selects the 3D touch layout with both sticks.

On 2026-12-02, the Apple M6 Mac running macOS 27.2.1 built all 19,382 development shader libraries with Xcode 27.2 (27B52). The 30-second headless check reached 600 frames with the 16 GiB alias layout and mounted the 22 supplied DLC images. The shader map contains all 16 shader keys requested during that check.

Two visible bring-up runs with the same alias layout, the Metal HUD and audio output enabled took 7 minutes 30 seconds total. The first created a save in digital mode and reached the campaign intro. **Continue** reopened that save on the second run, and the intro rendered through the briefing on the Equinox. The intro ran at about 30 fps (33.33 ms median and 33.59 ms p95 in the last 300-frame sample). Both runs exited cleanly with no missing shaders, failed pipelines or red log lines. The final Mac app and iOS builds were skipped.

## Found on this game

- [Shader records in Snowdrop SDF data slices](../../../docs/reference/shaders.md#shader-records-in-snowdrop-sdf-data-slices).
