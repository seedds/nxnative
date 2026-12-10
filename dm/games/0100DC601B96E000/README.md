# Dungeons of Dreadrock - The Dead King's Secret (`0100DC601B96E000`)

Switch update 1.07 (`v196608`) over the base game. It uses Unity 6000.3.24f1 IL2CPP, FMOD, Nintendo SDK 22.2.10 and NVN. [Game profile](game.tsv)

## What it needs

- The NPDM declares 16 MiB of system resource. Unity reserves its own virtual address regions. In the first 15 seconds of `nnMain`, they reached +1.43 GiB in the 4.375 GiB alias layout. The existing SDK-wide matcher applied the address-region node-area rule. [Unity 6 address regions](../../../docs/reference/memory.md#unity-6-takes-its-memory-with-no-standardallocator-and-no-heap)
- The rewriter left Unity's `ALLOC_BUCKET` allocator alone after its name reference failed the constructor matcher. The largest recorded startup reservation was 34.25 MiB, and `boot.config` has no bucket-size overrides. [Bucket allocator](../../../docs/reference/memory.md#unity-2019s-bucket-allocator-reserves-1-gb-at-once)
- The game sets NVN depth to near zero, which the profile uses for offline pipeline bases. The standard shader split found 5,127 shaders, including 92 compute shaders and one geometry shader. All 5,127 compiled for the Mac development run. Pipeline prebuild compiled 2,499 bases and deferred 13 pairs to the draws with zero failures.

## Mac controls

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and run the printed command with `DM_METAL_HUD=1`. The arrow keys map to the D-pad. Right moved the character in the opening room.

## Frame rate

The game requests one display tick per frame. A 15-second stationary sample in the opening room averaged **60.0 displayed fps** on an Apple M6 Mac mini with a 1920 × 1080 game picture and a 2560 × 1440 drawable. The median and 95th-percentile display intervals were both 16.67 ms.

## Mac validation

December 8, 2026, macOS 27.2.1 (26B131), Xcode 27.2 (27B52), shader chain `678ec29da40b`. The Mac development run reached the title and opening room, responded to D-pad input, and wrote `MySaveData` to a fresh save directory. Resident memory settled near 1,857 MiB in the opening room. The smoke run showed no game errors or missing shaders.

Starting with an empty pipeline archive caused startup audio underruns while the host spent 14.9 seconds building the bases. Both fresh-save boots using the prebuilt archive showed zero underruns. Audio also ran without underruns in the opening room. The prebuilt runs recorded 0.44 s and 0.81 s startup frames when draws first loaded another set of shaders. A separate 2.1 s startup hitch from the first prebuilt run did not recur.

## Open

The standalone base version, later rooms and iOS remain untested. Final Mac and iOS builds were skipped.
