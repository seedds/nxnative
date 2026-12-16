# EA SPORTS FC 26 — Nintendo Switch 2 (`0400C460219B2000`)

The supplied base package (`v0`, display version 1.8b.4f9d) contains both Data and Patch bundles. It uses Frostbite 2024.1.2 and Nintendo SDK 20.5.8. The host loads `main` and `sdk` and collects `Engine.Render.Core2.PlatformNvn2.nro` from the RomFS. The [original Switch release](../01004FF021942000/README.md) has a different title ID and renderer.

## Found on this game

[Frostbite superbundles](../../../docs/reference/shaders.md#compiledbytecode-resources-in-frostbite-superbundles) use the `Sprout` directory on Switch 2. A scan of 72,827 bundles found 18,458 compiled shader resources with `2NVN` version 28 records. The NVN2 checks accepted 8,700 compute, 4,964 vertex, 4,762 pixel, 21 domain and 11 hull stages before deduplication.

The renderer uses all six [NVN2 graphics and compute debug annotations](../../../docs/reference/nvn-objects.md#nvn2-graphics-and-compute-debug-annotations) during startup.

## Memory and graphics

The NPDM declares 20 MiB of system resource. The game requests a 1.79 GiB heap. With the SDK's [compact address-region layout](../../../docs/reference/memory.md#the-sdks-address-region-node-area), reservations reached alias +5.25 GiB at Accessibility Settings and +9.62 GiB during a match on the Mac's 128 GiB alias region (`DM_KEEP_ALIAS_CUTS=1`). The profile reserves 11 GiB for alias regions, 1.875 GiB for the heap and 256 MiB each for stacks and the prefix. The 13.375 GiB total exceeds the usual unentitled iOS reservation. The 11 GiB layout passed a separate boot check. Match play on that smaller layout remains unverified.

The renderer sets near depth to zero. The split produced 15,449 unique shaders. All 93 keys observed during the initial diagnostic boot matched the map without the original Switch profile's key exclusion. The existing 1.8 prewarm seed list matched no shaders on this build. The first match encountered long frames compiling pipelines. The list now also includes 1,033 render and 327 compute records from startup through Kick Off. The Mac pipeline prebuild reported zero failures with the recorded list.

## Frame rate

The game selects present interval 2. The [Frostbite timing lookup](../../../docs/reference/frame-rate.md#frostbites-simulation-rate-found-by-name) reports `no settings lookup found` and leaves the simulation rate unchanged. This build passes the reflected record into a constructor at `main+0xf302cc` and lacks the paired 30.0 constant used to find the regulator. The profile keeps native timing.

## Mac testing

On 2026-12-16 an Apple M6 rendered Accessibility Settings at 1920 × 1080 with the compact layout. The 63-second run reached frame 1,650 without shader misses or a crash. The only red line was the timing lookup above.

The registered profile built all 15,449 Mac shader libraries. With the Metal HUD and audio enabled, Accessibility Settings ran at 29.9–30.0 FPS (frames 600–1,800, 1280 × 720 drawable). The first 2,000 audio callbacks needed 26.7 ms of padding across seven underruns. A later batch needed 68.3 ms across 28 underruns.

The player reached 0:57 in Atlanta United vs Orlando City at Mercedes-Benz Stadium without shader misses or a crash. The player reported possible darkening. The match captures show the pause overlay, and the Mac present tests preserved all 64 sRGB sample pixels. Brightness during active play remains open pending a comparison with the same stadium, lighting and camera on Switch 2. A full match and iOS remain unverified.

Build with `scripts/build_ipa_from_nsp.py "<game folder>" --platform mac` and run the printed command with `DM_METAL_HUD=1`. On the default keyboard map, J confirms, K goes back and the arrow keys navigate. Use offline Kick Off for a match test.
