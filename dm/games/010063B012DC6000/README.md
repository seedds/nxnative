# SHIN MEGAMI TENSEI V (`010063B012DC6000`)

Atlus, version 1.0.2 (`v131072` over `v0`), Unreal Engine 4.23 (`++UE4+Release-4.23`), SDK 9.3.1, NVN 53.313 and CRIWARE. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. [Vengeance](../010069C01AB82000/README.md) has a separate profile.

## Memory

The NPDM declares 80 MiB of system resource. The shared rewriter recognizes the slot-17 [FMallocBinned3 allocator](../../../docs/reference/memory.md#unreals-fmallocbinned3-replaced-by-the-host-allocator) at `main+0x1714c60`. The SDK rules match the node area and large-region alignment. The Mac heap check with the profile’s 4.375 GiB alias region gave Unreal 4.06 GiB. With the full 64 GiB alias region, Unreal reserved 62 GiB and mapped 0.66 GiB in the first 15 seconds.

## Frame rate

The Switch profile enables vsync and sets `rhi.SyncInterval=2` in `BaseSwitchDeviceProfiles.ini`. The rewriter finds `rhi.SyncInterval` at `main+0x7523648` and `t.MaxFPS` at `main+0x7621d60`. This version has no `Project.FrameRateLimit` registration.

The profile targets 60 fps. With `DM_FPS_TARGET=60` the host changed both threads' copies of the interval from 2 to 1 and, at New Game, the frame limit from 30 to 60. Use `DM_FPS_TARGET=0` for the game's own settings.

On Apple M4 Pro (macOS 27.3, windowed, Metal HUD), the title screen ran at 30.0 fps with the game's settings and 60.0 fps with the target. Both samples had five seconds of confirmed presents. The first New Game load included a 1.50 s frame with 55 new pipelines and 329 first texture uploads.

Standing still in Jouin High School 2F after the tutorials, the host rendered 593 frames in 10 seconds (59.3 fps, median 16.67 ms, p95 16.85 ms, maximum 68.05 ms). That window included screenshot requests and four reported drops. In the last five seconds, with no screenshot requests, all 300 frames were presented (60.0 fps, median GPU time 6.97 ms). These are opening-area measurements only.

## Files

The version 8 pak at `Project/Content/Paks/pakchunk0-Switch.pak` has 136,713 entries and uses Zlib. The split found 18,558 unique shaders in cooked packages (6,440 vertex, 11,608 pixel, 478 compute and 32 geometry). NVN sets near depth to zero, so the profile selects the same mode for offline pipelines. The supplied DLC includes eight licences and a 3.5 GiB image at index 100.

## Mac checks

Use `--platform mac` with the NSP script. On first launch dismiss the DLC messages with B, select New Game with A, close the difficulty explanation with B and advance the prompt with A. Choose Normal, advance the confirmation text, then Up and A for Yes. Plus opens the skip prompt in skippable scenes.

On 2026-12-15 the Mac development build reached the classroom with the minimap and NPC markers visible. The run used the profile's alias and stack sizes, English and a scratch save. Both name fields accepted `DM_KBD=Player`. The name prompt defaults to Yes. Confirm with A, skip the following scene with Plus, Up and A, then dismiss the tutorials. The test stopped at player control. Movement, combat, later areas and iOS remain untested.

All 18,558 shaders built for Mac. The prewarm list retains the 44 existing entries and adds 179 from this opening (205 render and 18 compute pipelines in total). The parser accepted the list and all 280 shader keys were in the map. The expanded list was not timed.

### Diagnostics

- The rewriter kept three copies of dynamic buffers. At `main+0x3bfc59c` a `tbnz` branches to the count load sequence at `+0x3bfc684`. The [fourth-copy workaround](../../../docs/reference/rendering.md#black-shapes-on-sprites-when-unreals-gpu-work-runs-late) checks the fall-through of a `tbz`. No black shapes were seen in the opening.
- The translator flagged a SAM/RAM region in one shader and Metal warned about potentially uninitialized locals. The opening showed no missing shader or failed draw. Coverage of other scenes is unknown.
- The compiler reported a missing macOS 27.2 SDK path late in shader compilation. Xcode 27.3 (27C47) then reported no Metal toolchain. The host compiled its deswizzle, clear and presentation helpers from source at launch. One menu run logged a 216 ms audio callback gap and a successful AudioUnit restart. The classroom run had no such gap.

## Found on this game

- [Unreal's engine address region](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options). The size lives apart from the base. A nonzero size skips the reservation at `main+0x1886e40`. The shared rule finds the store at `+0x1886e3c` and adjusts both the saved size and the request.
- [Unreal's frame limit and present interval](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name). The registration at `main+0xc7bae4` calls through the returned object before storing the value pointer. A lookup at `+0x1850fc0` caches its result directly at `+0x6ac2010`. Counting that cache as another registration made the rewriter reject the real one.
