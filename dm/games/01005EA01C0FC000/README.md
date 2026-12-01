# SONIC X SHADOW GENERATIONS (`01005EA01C0FC000`)

Original Switch release, update v131072, on Nintendo SDK 17.5.3 and NVN. The cartridge packs two programs. Program 0 displays version 1.10 and runs the game selection menu and Shadow Generations on Hedgehog Engine 2 with CRIWARE. [Sonic Generations](../01005EA01C0FC001/README.md) is program 1 and displays version 1.01. The [profile](game.tsv) packs them together with `programs 1=01005EA01C0FC001`. Both programs load `main`, `subsdk0` (`NintendoSDK_movie`) and `sdk`.

## Profile and shaders

- Shadow reserves 16 GiB of engine virtual address space at `main+0x1376820`. The first 15 seconds reached alias +17.99 GiB with about 0.44 GiB mapped in the 16 GiB region. The profile reserves a 24 GiB alias region and retains the measured 64 MiB heap within its existing 128 MiB heap region. On iOS this reservation needs a signing entitlement that permits it. [Guest address-space limits](../../../docs/reference/memory.md#partitioning-the-guest-block-between-alias-region-stacks-and-heap)
- Shadow sets NVN depth mode to near = 0. The split found 1,022 unique shader stages in `main` and 5,179 additional stages in `raw/NeedleShader.pac`. All 6,201 Mac libraries compiled on Xcode 27.2 (27B52).
- The four supplied add-ons were mounted during startup. Their content was not played.

## Found on this game

- [PACx 405 shader archives](../../../docs/reference/shaders.md#shaders-in-hedgehog-engine-2s-pacx-403-archives) need their LZ4 chunks decoded before the Needle reader looks for shader records.
- [Offline SSL finalization](../../../docs/reference/services.md#finalizing-an-offline-ssl-library-that-is-already-uninitialized) stopped the game before the title. The shared SDK hooks now return `0xca7b` after all initialization references are released.
- **Texture streaming, resolved on 1.10.** During the first-stage transition, Hedgehog Engine 2 passed virtual page indices as byte offsets to `nvnMemoryPoolMapVirtual`, ignored the rejection, and freed the physical allocation. The [function-matched patch](patches.py) multiplies the index by the same page size already used for the request length, in both texture mip release functions. The checked sites are `main+0x18090f8` and `+0x1809ec8` on 1.10, and `+0x1773388` and `+0x1774158` on 1.00. On 1.10, the same opening-stage route went from 215 rejected requests to zero. The 1.00 match was verified on the binary.

## Mac verification

On an Apple M6 with 16 GiB RAM and macOS 27.2.1 (26B131), the development host reached the title and both game-selection panels, played the opening movie, and rendered the start of Space Colony ARK Act 1 while the stage timer ran. Shadow used the profile's 24 GiB alias region. The first stage ran at about 30 fps after loading. The test window used the Metal HUD and `DM_FOCUS_KEEP=1` because the test launcher could otherwise put the game out of focus during movie playback.

At the combined title, press A and close the first-run add-on notices with B. For scripted input, `LRight+Right~0.65` selected Shadow. Press A to open its menu, then `LDown+Down~0.65` for New Game, A to open the save slots, and A to start the first slot. Hold A to skip the opening movie.

## Open

- Later stages and the iOS reservation and gameplay remain untested. The Mac app and iOS IPA were not built.
