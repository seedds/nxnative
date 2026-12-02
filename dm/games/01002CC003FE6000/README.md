# Starlink: Battle for Atlas (`01002CC003FE6000`)

Update 1.0.6 (`v393216`) over the supplied base NSP. Ubisoft's Snowdrop engine uses NVN, Havok and Wwise. The game loads `main` and SDK 6.4.0. The supplied 22 DLC packages carry licences for content in the merged 13.03 GiB RomFS.

## Memory

Snowdrop reserves a 12 GiB virtual address range through `nn::os::AllocateAddressRegion` during static initialization, returning to `main+0xf71e34`. The initial Mac check measured live regions reaching alias +13.78 GiB. The profile allows 16 GiB of alias space plus 640 MiB for the front, heap and stacks. This preserves the game's allocator and the Switch's application pool.

On iOS the 16.625 GiB guest reservation needs an entitlement that raises the address-space limit. The default Increased Memory Limit entitlement raised it to 64 GiB on the [devices tested with iOS and iPadOS 27.2.1](../../../docs/reference/memory.md#partitioning-the-guest-block-between-alias-region-stacks-and-heap).

## Graphics

The game reports NVN 53.310, sets depth near to zero and uses an upper-left origin. It starts with a 1600×900 swapchain and selects present interval 2 during boot.

The original split found zero shaders. The raw LZ4 reader matches an independent decode of all 18,540 binary index entries in the BERG v23 slices under `onward/sdf/nx`. One 71,305-byte compute cache file takes two LZ4 blocks. The full split found 19,382 unique shaders (16,064 vertex, 2,952 pixel and 366 compute).

## Mac testing

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`. The script prints the launch command. Add `DM_METAL_HUD=1` to show the Metal performance HUD. Extractions, shaders and logs stay in `01002CC003FE6000_build` beside the NSPs.

From a fresh save, press A at the title screen and choose **Start New Game**, a save slot and the difficulty. Choose **Play Digitally** at the mount prompt. Link a pilot and ship, then press B to resume from the loadout screen. The iOS profile selects the 3D touch layout with both sticks.

On 2026-12-02, the Apple M6 Mac running macOS 27.2.1 built all 19,382 development shader libraries with Xcode 27.2 (27B52). The 30-second headless check reached 600 frames with the 16 GiB alias layout and mounted the 22 supplied DLC images. The shader map contains all 16 shader keys requested during that check.

Two visible runs with the same alias layout, the Metal HUD and audio output enabled took 7 minutes 30 seconds total. The first created a save in digital mode and reached the campaign intro. **Continue** reopened that save on the second run, and the intro rendered through the briefing on the Equinox. The intro ran at about 30 fps (33.33 ms median and 33.59 ms p95 in the last 300-frame sample). Both runs exited cleanly with no missing shaders, failed pipelines or red log lines. Controllable flight, later gameplay, co-op and the physical Starlink mount remain untested. The final Mac app and iOS builds were skipped.

## Found on this game

- [Shader records in Snowdrop SDF data slices](../../../docs/reference/shaders.md#shader-records-in-snowdrop-sdf-data-slices).
