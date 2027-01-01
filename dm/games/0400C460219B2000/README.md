# EA SPORTS FC 26 — Nintendo Switch 2 (`0400C460219B2000`)

The supplied base package (`v0`, display version 1.8b.4f9d) contains both Data and Patch bundles. It uses Frostbite 2024.1.2 and Nintendo SDK 20.5.8. The host loads `main` and `sdk` and collects `Engine.Render.Core2.PlatformNvn2.nro` from the RomFS. The [original Switch release](../01004FF021942000/README.md) has a different title ID and renderer.

## Found on this game

[Frostbite superbundles](../../../docs/reference/shaders.md#compiledbytecode-resources-in-frostbite-superbundles) use the `Sprout` directory on Switch 2. A scan of 72,827 bundles found 18,458 compiled shader resources with `2NVN` version 28 records. The NVN2 checks accepted 8,700 compute, 4,964 vertex, 4,762 pixel, 21 domain and 11 hull stages before deduplication.

The renderer uses all six [NVN2 graphics and compute debug annotations](../../../docs/reference/nvn-objects.md#nvn2-graphics-and-compute-debug-annotations) during startup.

The [Frostbite simulation rate](../../../docs/reference/frame-rate.md#frostbites-simulation-rate-found-by-name) uses an indirect type-info load in this build.

The [final unlock during a Mac quit](../../../docs/reference/services.md#final-unlock-during-a-mac-quit) ends guest execution on the releasing thread.

## Memory and graphics

The Mac uses [`mem_39bit on`](../../../docs/reference/memory.md#the-macs-alias-region-is-the-switchs-64-gb). Frostbite looks up the allocator for the frame array at `main+0xcff7888` using address bits 16–38 (`main+0xbc10dc` through `main+0xbc1118`). In the failing layout, the field at `0x120807888` shared its lookup with `0x8120807888` in the title arena. The array was already there at frame zero. Advancing to the menu unmapped it and `main+0x89132ac` faulted reading the array count at `0x812c693474`. Six short replays at the original guest base reproduced the fault across 30 and 60 FPS. A 32-minute replay at another base passed.

The NPDM declares 20 MiB of system resource. The game requests a 1.79 GiB heap. With the SDK's [compact address-region layout](../../../docs/reference/memory.md#the-sdks-address-region-node-area), reservations reached alias +5.25 GiB at Accessibility Settings and +9.62 GiB during a match on the Mac's 128 GiB alias region (`DM_KEEP_ALIAS_CUTS=1`). The profile reserves 11 GiB for alias regions, 1.875 GiB for the heap and 256 MiB each for stacks and the prefix. The 13.375 GiB total exceeds the usual unentitled iOS reservation. The 11 GiB layout passed a separate boot check. Match play on that smaller layout remains unverified.

The renderer sets near depth to zero. The split produced 15,449 unique shaders. All 93 keys observed during the initial diagnostic boot matched the map without the original Switch profile's key exclusion. The existing 1.8 prewarm seed list matched no shaders on this build. The first match encountered long frames compiling pipelines. The list now also includes 1,033 render and 327 compute records from startup through Kick Off. The Mac pipeline prebuild reported zero failures with the recorded list.

## Frame rate

The profile defaults to 60 FPS. `DM_FPS_TARGET=0` restores the original 30 FPS. The game selects interval 2 and sets both `ForceSimRate` and `MaxSimFps` to 30. The constructor at `main+0xf302cc` registers the type. Readers such as `main+0xf900` load its address through a relocated slot and pass the shared instance cache to the lookup. The original direct lookup missed them. The host now recognizes these readers and updates both settings. The existing present cap handles the interval. No paired 30.0 regulator store or build-specific patch is needed.

On an Apple M6, frames 301–900 at startup averaged 60.0 FPS (median 16.68 ms) headless with the default and 29.9 FPS (33.33 ms) with `DM_FPS_TARGET=0`.

With the HUD and audio on, Atlanta United vs Orlando City at Mercedes-Benz Stadium (1920 × 1080 render, 1280 × 720 drawable) advanced from 1:39 to 2:54 in 10.02 real seconds, consistent with six-minute halves. Frames 10,125–10,718 averaged 59.2 submitted FPS (median 16.63 ms, p95 18.70 ms). The preceding five seconds included three pipeline compilation stalls of 532–665 ms. Including them, the 15-second sample averaged 52.4 FPS. On-screen frame timestamps were unavailable.

## Mac testing

On 2026-12-16 an Apple M6 rendered Accessibility Settings at 1920 × 1080 with the compact layout. The 63-second run reached frame 1,650 without shader misses or a crash. The initial timing lookup failure is resolved.

The registered profile built all 15,449 Mac shader libraries. At the original rate with the Metal HUD and audio enabled, Accessibility Settings ran at 29.9–30.0 FPS (frames 600–1,800, 1280 × 720 drawable). The first 2,000 audio callbacks needed 26.7 ms of padding across seven underruns. A later batch needed 68.3 ms across 28 underruns.

The player reached 0:57 in the original 30 FPS match without shader misses. The player reported possible darkening. The original captures show the pause overlay. Active play was captured at 60 FPS and the Mac present tests preserved all 64 sRGB sample pixels. Brightness remains open pending a comparison with the same stadium, lighting, camera and display mode on Switch 2. A full match and iOS remain unverified.

Before the quit fix, returning to FC 26 after the final exit unlock let its front-end thread destroy an object during unregistration and then call through the freed object's cleared vtable at `main+0x1ba4f88`. A normal AppKit quit reproduced this at both rates even with the 39-bit layout. SIGTERM bypasses that path. Check the log for a fault even if the process exits with status zero.

Both crashes are resolved in the Mac tests on 2026-12-16. The rebuilt host reached the main menu and completed an AppKit quit at the default 60 FPS (16 GiB alias), at 30 FPS (11 GiB alias) and at 60 FPS with the profile minimum (11 GiB alias and 256 MiB stack). All three runs logged the final unlock and finished writing the pipeline archive without a fault.

Build with `scripts/build_ipa_from_nsp.py "<game folder>" --platform mac` and run the printed command with `DM_METAL_HUD=1`. On the default keyboard map, J confirms, K goes back and the arrow keys navigate. Use offline Kick Off for a match test.
