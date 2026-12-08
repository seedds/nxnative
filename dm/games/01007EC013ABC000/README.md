# Spelunky 2 (`01007EC013ABC000`)

The [game profile](game.tsv) registers Switch update 1.28.0 (`v524288`) over the base package. It uses Mossmouth's engine, FMOD, Nintendo SDK 13.3.0 and NVN 55.15. The host loads the rewritten `main` and `sdk`.

## Profile and shaders

- The NPDM declares 2 MiB of system resource memory. The game requests a 2.97 GiB heap and sets NVN near depth to zero.
- RomFS holds only `.gitkeep`. The shader reader resolves all 107 named stages from the [asset archive in `main`](../../../docs/reference/shaders.md#spelunky-2-shaders-in-the-embedded-asset-archive). The Mac shader library contains 14 vertex and 93 pixel stages. The rewriter leaves the packed bytes untouched.
- The game's five heap windows are spaced 4 GiB apart. The [aligned alias base](../../../docs/reference/memory.md#an-allocator-needs-a-fixed-alias-base-alignment) ensures that its first 20 GiB region contains the whole span and preserves the engine's heap layout. The profile's iOS layout reserves 23.75 GiB of address space, plus up to 4 GiB of temporary alignment padding. A device needs sufficient virtual address space through the memory-limit entitlement.

## On the Mac

Three cold boots on an Apple M6 with macOS 27.2.1 (26B131), Xcode 27.2 (27B52) and shader chain `a234b4066d33` initialized all five heaps. Two used the standard 64 GiB Mac alias region. One used the profile's 20.25 GiB layout and reached the opening tutorial cave with the Metal HUD and audio enabled. It wrote a fresh save and exited cleanly with no runtime `[RED]` lines or logged audio underruns. The 300-frame sample ending at frame 3,000 measured 16.66 ms median and 16.74 ms p95.

Press J (Switch A) at the title prompt. Choose **Play**, then **Adventure**. Press J to join, ready the adventurer and start the tutorial. `DM_METAL_HUD=1` shows the Metal HUD during a development run.

## Open

- Final Mac app and iOS IPA packaging were skipped. The iOS build and gameplay still need on-device validation.
- The base package alone, 1.22.2a, is outside the registered profile. Its embedded index did not resolve the shader paths with the update's reader. Later levels and online play are untested.
