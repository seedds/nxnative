# Mina the Hollower – Nintendo Switch 2 Edition (`0400DCD01F306000`)

The [profile](game.tsv) registers 1.0.5. The supplied NUP is labelled `v262144` and contains a base program (`v0`) and a licence-only add-on. The game loads `main` and `sdk` (Nintendo SDK 21.4.3, NVN2 API 231.39), sets near depth to zero and uses the standard rewriter without game-specific patches.

## Found on this game

- [NVN stages in YCD packs](../../../docs/reference/shaders.md#nvn-stages-in-ycd-packs). The existing reader extracted 17 unique vertex and 93 unique pixel shaders from `shaders.pak.yc`. All 110 built for the Mac.
- [Address regions](../../../docs/reference/memory.md#the-macs-alias-region-is-the-switchs-64-gb). StandardAllocator reserves 16 GiB. The engine reserves 14 more regions including two of 4 GiB each. The last ends at alias offset `0x614c00000` (24.32 GiB). The profile gives the alias region 26 GiB of virtual address space and keeps the 9 GiB Switch 2 application pool.
- [Extended swap interval with a 120 Hz base clock](../../../docs/reference/frame-rate.md#extended-swap-interval-with-a-120-hz-base-clock). The game recreates its window when the player changes the frame rate. The host now follows the game's 120 Hz request on a capable display.

## Mac testing

Build with the [NSP script](../../../scripts/build_ipa_from_nsp.py) using `--platform mac` and run the command it prints. To reproduce the profile's address layout, set `DM_ALIAS_SIZE=0x680000000 DM_STACK_SIZE=0x10000000`. Choose a new slot, enter a name, select Done and advance the letter to reach the ship deck in the Tenebrous Sea. Open the inventory with + and choose **Options → Video → Max Game Update FPS**.

On an Apple M6 (16 GB, macOS 27.2.1) with stereo audio and the Metal HUD, the game switched between 3840 × 2160 at 60 fps and 2560 × 1440 at 120 fps. The 60 fps setting measured 59.9 fps in the video menu. The saved 120 fps setting took effect on restart without host overrides.

On deck, the 120 fps setting previously ran at 59.8 fps. With the fix, the game submitted **120.0 fps** over 2,100 frames (median 8.33 ms, p95 8.38 ms). Metal displayed **119.1 fps** over 17.5 seconds, discarding 15 frames. The sample excludes screenshot captures.

The test wrote and reloaded `saveData.yc`, reported no audio underruns or `[RED]` lines and exited cleanly. macOS signalled memory pressure once. Resident memory on deck fell from 1,980 to 1,881 MB and GPU allocation held at 699 MB.

## Open

Later areas and iOS device behavior remain untested. The 26.625 GiB reservation needs a large virtual address space on iOS. Final Mac and iOS packages were skipped.
