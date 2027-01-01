# Mina the Hollower (`0100DCD01F306000`)

The [profile](game.tsv) registers Switch update 1.0.6 (`v327680`). It loads `main` and `sdk` (Nintendo SDK 21.4.3). The game uses NVN with near depth zero and sets a present interval of one. It needs no game code patches.

## Found on this game

- [NVN stages in YCD packs](../../../docs/reference/shaders.md#nvn-stages-in-ycd-packs). The 114 shader records in `shaders.pak.yc` yielded 17 unique vertex shaders and 93 unique pixel shaders. All 110 compiled for the Mac. The split covered every missing key from the initial boot.
- [Address regions](../../../docs/reference/memory.md#the-macs-alias-region-is-the-switchs-64-gb). The NPDM specifies 32 MiB of system resource. At startup, StandardAllocator reserves 16 GiB and the engine reserves 14 more regions, including two of 4 GiB each. The last ends at alias offset `0x614c00000` (24.32 GiB). With the provisional 4.375 GiB alias, the SDK limits StandardAllocator to 4.06 GiB and the engine runs out of space at its 64 MiB pool. It writes through a null pointer at `main+0xddc7c` before `nnMain`. Capping StandardAllocator alone cannot fit the two 4 GiB pools. The profile reserves 26 GiB for the alias region and leaves the application pool unchanged.

## Mac validation

Run the command printed by `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`. Add `DM_ALIAS_SIZE=0x680000000 DM_STACK_SIZE=0x10000000` to test the profile layout. After the intro, choose an empty slot with A. Enter a name, select Done and confirm the profile. Advance the letter to reach the ship deck in the Tenebrous Sea. Press + to open the inventory and B to return.

On an Apple M6 running macOS 27.2.1, the development host rendered at 1920×1080 with stereo audio and the Metal HUD enabled. Standing on the deck for 20 seconds gave **59.9 fps** (1,197 frames, 16.67 ms median, 16.72 ms p95, three discarded presents). The run wrote `saveData.yc`, opened and closed the inventory, and exited cleanly with no `[RED]` lines or reported audio underruns. macOS signalled memory pressure once. Resident memory on the deck held at 1,700–1,701 MB.

## Open

The base release, later gameplay and iOS remain untested. The 26.625 GiB guest reservation requires a large virtual address space on iOS. Final Mac and iOS packages were skipped.
