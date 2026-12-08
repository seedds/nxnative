# Rogue Legacy 2 (`01007DA0134C0000`)

Switch update 1.2.2 (`v196608`), Unity 2020.3.47f1 IL2CPP with FMOD, Nintendo SDK 16.2.0, and NVN. The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie), and `sdk`. The SDK and movie modules match [Two Point Campus](../0100D4A012FF2000/README.md).

## What it needs

- The existing `stdalloc_cap` profile key gives the SDK StandardAllocator 1 GiB of address space from its 3.14 GiB request. Without the cap on the 4.375 GiB compact layout, the alias region reached +4.25 GiB and Unity wrote allocator metadata at `0x1fffe0` (`main+0x8e9cd0`) after its allocator returned null. With the cap in place, the first 15 seconds of `nnMain` reserved up to alias +3.22 GiB and mapped about 0.29 GiB inside StandardAllocator. The guest application pool stays at 3.21 GiB. [StandardAllocator address space](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space)
- Unity selects NVN depth with near = 0. The profile applies that mode to the pipeline prebuild. The standard shader split and build compiled all 6,207 Mac stages with zero unresolved binding slots. The prebuild made 3,058 pipeline bases, with 12 left to the draws and zero failures.

## Mac verification

On an M6 Mac mini with macOS 27.2.1 and Xcode 27.2 (27B52), the development build booted on the compact alias layout. From a fresh save, press A at the title screen, choose **Start New Legacy**, and let the intro play. The HUD-enabled window reached the playable snowy shore with the movement tutorial. The alias reservations reached +3.58 GiB against the 4.375 GiB limit. FMOD produced stereo audio with no reported underruns. The run logged no `[RED]` lines and exited cleanly.

With the knight standing still at the shore, the game displayed 1,217 frames in 20 seconds (**60.9 fps**) at its stock frame pacing and a 1920×1080 output. The median on-screen interval was 16.67 ms, the 95th percentile was 25.77 ms, and one present was dropped.

## Open

- The base-only build, later gameplay, and iOS are untested. Final Mac and iOS packages were skipped.
