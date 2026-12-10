# Xenoblade Chronicles 3 – Nintendo Switch 2 Edition

Program `040074F013262001`, version 3.0.0 (`v786432`), SDK 21.4.4 for Switch 2
(`Ounce`), Monolith's engine, NVN2 API 231.39 and Wwise audio. The loaded modules
are `main`, `subsdk0` and `subsdk3` (NintendoSDK_movie), and `sdk`. Those modules and
the host supply the imports from `subsdk1` (NintendoSDK_DLSS) and `subsdk2` (the C library).
The [Switch 1 release](../010074F013262000/README.md) has its own profile.

## Mac verification

Tested on 2026-12-07 on an Apple M6 Mac mini (16 GB, macOS 27.2.1, Xcode 27.2).
The development host opened the title and menus from a fresh save, decoded the
4K VP9 opening movie, and reached the first battle on Normal with audio active.
The default docked mode uses a 3840×2160 swapchain. The title submitted 59.98 fps
over nine seconds (16.65 ms median). Standing in battle after closing the auto-attack
tutorial submitted 59.96 fps over ten seconds (16.63 ms median, 16.95 ms p95).
These are host frame timings. The window supplied no usable scanout timestamps.

The full development build produced 48,643 Mac shader libraries and 27,606 pipeline
bases. The opening initially skipped geometry feedback from the blade effect.
A replay with the four rebuilt geometry readers overlaid on that development build
removed the missing-entry warning and recorded up to eight feedback captures per
frame in the battle. The existing CPU conversion for a vertex attribute was also
logged. The final Mac app and iOS IPA were skipped, and the new chain was checked
with the four affected Mac shaders. Further story, save/reload and add-on gameplay
remain untested.

On a fresh save, confirm the initial notices, select New Game and Normal, then
acknowledge the difficulty notice. During the opening movie, press Plus then hold
X to skip. In the first battle, R advances the auto-attack tip and A closes it.

## Files and shaders

- The supplied NUP contains the standalone Switch 2 update and five add-ons. The
  program's own RomFS has only `dummy.bin`. It mounts `aoc9:` for the upgrade
  (`010074F013263009`), which holds 351 files and 25.52 GiB, including `bf3.arh`,
  `bf3.ard`, movies and sound. The standalone container has one program. The
  four expansion add-ons mount at indexes 1–4.
- The shared Monolith shader reader finds 48,643 stages, including 209 from `main`.
  The split lists 14,972 vertex, 33,139 pixel, 491 geometry and 41 compute shaders.
  The map covers all 131 shader keys requested during the address region probe.
  The splitter found no code area for six `main` control sections, from
  `0x14eb348` to `0x14eb758` in steps of `0xd0`.

## Address space

The NPDM declares 96 MiB of system resource, and Switch 2 gets its 9 GiB
application pool. The address region probe with add-ons mounted reported a 60 GiB
Monolith reservation returning to `main+0x1435d44`. The reserved regions reached
60.13 GiB into the Mac host's 128 GiB alias region. The profile uses shared
rewriter rules, including the SDK's function-matched `AddressRegionManager` cut
and the engine-wide `OBS_MONOLITH_REGION` gate (`dm/tools/monolith_region.py`,
matched at `main+0x148b0c0`, 1 call site). On Mac (128 GiB alias), the host keeps
the untouched 60 GiB reservation. On entitled iOS (`increased-memory-limit`,
where the host probes and expands the alias region to 16 GiB), `OBS_MONOLITH_REGION`
sizes the container to `alias_room()` (15.69 GiB), exceeding the 9 GiB Switch 2
physical probe, keeping the 4 GiB first arena untouched, and leaving 256 MiB
headroom for the separate 64 MiB region ([issue #3924](https://github.com/seedds/nxnative/issues/3924)).
iOS device retesting and later-game VA peaks remain open.

## Found on this game

- [A NUP leaves its indexed program's RomFS unindexed](../../../docs/reference/packing.md#a-nup-leaves-its-indexed-programs-romfs-unindexed).
- [The address region check starts without the game's add-ons](../../../docs/reference/memory.md#the-address-region-check-starts-without-the-games-add-ons).
- [An NVN2 geometry reader has no feedback capture entry](../../../docs/reference/shaders.md#an-nvn2-geometry-reader-has-no-feedback-capture-entry).
- [Monolith's 60 GB allocator on iOS](../../../docs/reference/memory.md#monoliths-60-gb-allocator-on-ios).
