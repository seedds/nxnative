# The Game of Life for Nintendo Switch (`010012B020FDA000`)

Cartridge `v0` displays version 1.1.1. The game uses Unity 2021.3.16f1 IL2CPP, FMOD, Nintendo SDK 14.3.1, and NVN 55.15. The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie), and `sdk`. The supplied `v851968` update targets `0100FF1017F76000` and requires that release's base game.

## What it needs

- The NPDM declares 16 MiB of system resource. The existing [SDK address-region rules](../../../docs/reference/memory.md#the-sdks-address-region-node-area) matched. Startup used alias addresses up to +4.23 GiB within the profile's 4.375 GiB alias region.
- Board loading needed more address space. With the original 3.14 GiB `StandardAllocator` reservation, the alias region reached +4.35 GiB before Unity received a null allocation for a 2 MiB pool. Its footer write at `main+0xbfba90` hit `0x1fffe0`. The profile uses the [existing allocator gate](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space) to reserve 2 GiB for the SDK heap, leaving room for Unity's pools under the smaller alias limit. This works around the unentitled iOS address-space limit.
- The game sets NVN depth to near = 0, which the profile records for offline pipeline bases. The standard shader split and translator built all 41,921 stages from Unity data and `main` for Mac, with zero unresolved binding slots.

## Mac testing

On an Apple M6 Mac mini running macOS 27.2.1 with Xcode 27.2 (27B52), the initial development build reloaded the system save and started a single-player Main Mode game with one CPU player. With the 4.375 GiB alias limit enforced, the capped profile reached the first 3D intro, committed the game save, and stayed within +4.01 GiB. The run had zero red diagnostics or crashes. At the stock two-refresh interval, settled intro and menu samples averaged 30.0 fps.

The checkout's compiler lock had no Metal fingerprint, so the development build used `--allow-other-metal`. The smoke test used the compiled shader library and built the pipelines it needed at runtime. Full matches, Board Game Mode, multiplayer, and iOS remain untested. Final Mac and iOS builds were skipped.

## Frame rate

The profile defaults to 60 fps. The rewriter finds `Application.targetFrameRate` and `QualitySettings.vSyncCount` through Unity's internal calls. The host sets the quality level to one refresh per frame and applies the matching NVN interval. `DM_FPS_TARGET=0` restores the game's own cadence. [Unity's frame-rate controls](../../../docs/reference/frame-rate.md#unitys-vsynccount-and-targetframerate-found-through-the-internal-call-table)

On the same Mac and save, at 1920×1080, the display link averaged 28.1 fps at stock settings and 58.8 fps at the new default over the same 13-second intro window, including transitions. Median frame time went from 33.33 to 16.67 ms. The 60 fps run played the first turn, resolved a board event, and saved. It averaged 56.4 fps while entering the board and compiling pipelines on first use, then 59.75 fps over eight seconds during the first turn. Unity's scaled clock advanced 7.93 seconds in about 7.94 seconds of wall time. Both runs had zero red diagnostics, crashes, or reported audio underruns.

A host-only display pacing check presented once per refresh while Unity still reported `vSyncCount = 2`. The shared Unity path reported 1 at the new default and 2 at the stock rate. The mechanism is engine-bound and the target is selected by the game profile. Only the Mac development build was tested for this change.

## Running on the Mac

Pass the cartridge folder to [`scripts/build_ipa_from_nsp.py`](../../../scripts/build_ipa_from_nsp.py) with `--platform mac --title-id 010012B020FDA000`, then use the printed launch command with `DM_METAL_HUD=1`. At the title screen, press A (J on Mac), acknowledge the save message, and select **Single Player** then **Main Mode**.
