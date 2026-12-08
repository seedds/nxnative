# LEGO Voyagers (`01005B901F8EE000`)

Switch update 1.1.0 (`v262144`) over the base game, plus the licence-only DLC package (`01005B901F8EF001`, index 1). It uses Unity 2022.3.52f1 IL2CPP, FMOD, Nintendo SDK 18.3.2 and NVN 55.15. The host loads `main`, `subsdk0` (`NintendoSDK_movie`) and `sdk`, plus five registered NROs from RomFS (`EOSSDK`, `kitt_webkit`, `kitt_data_eos`, `kitt`, `kitt_support`). [Game profile](game.tsv)

## What it needs

- The NPDM declares 16 MiB of system resource, so the game uses virtual address memory. Without a cap, `nn::mem::StandardAllocator::Initialize` (`main+0x1178a80`) reserved 3.14 GiB while `kitt_support` (`nro4+0x2528`) reserved 1.625 GiB (1.00 + 0.50 + 0.125 GiB) beside Unity's pools, pushing alias reach to +5.62 GiB in the 15-second startup check and +6.00 GiB in the opening beach scene on the Mac's 64 GiB alias region. Setting `stdalloc_cap 0x40000000` (1 GiB) keeps the 3.21 GiB application pool and brought alias reach down to +3.75 GiB (1.00 GiB mapped) in the opening beach scene when tested under `DM_ALIAS_SIZE=0x118000000` (the 4.375 GiB unentitled iOS layout). The SDK-wide matchers also applied the 62 MiB address-region node area and 2 MiB large-region alignment rules to `sdk`. [StandardAllocator's address space](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space)
- The game sets NVN depth to near zero (`depth_mode zero` for offline pipeline bases). The standard shader split extracted 5,191 shaders (2,413 vertex, 2,418 pixel, 359 compute, 1 geometry; 5,167 from `Data`, 13 from NROs, 11 from `main`), and all 5,191 compiled for the Mac development run. Pipeline prebuild compiled 2,391 of 2,404 shader pairs (13 deferred to draws, zero failed).

## Mac controls

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and run the printed command with `DM_METAL_HUD=1`. Local co-op requires two connected controllers (the controller support applet asks for 2–2 players; on Mac, connect a second controller or drive Player 2 through `DM_CTL`, e.g. `P2 A` to join and `P2 LRight~1.0` to move).

## Frame rate

The game requests one display tick per frame (native 60 fps). Across a 30-second stationary sample in the opening beach scene (frames 33,000–34,800, six consecutive 300-frame windows) on an Apple M6 (`Mac18,5`) at 1920 × 1080 game output and a 1280 × 720 drawable, it held **60.0 fps**: frame time p50 16.67 ms, p95 16.73–16.80 ms (max 16.88–18.38 ms), NVN submit+present p50 0.28–0.34 ms, and GPU p50 6.02–6.39 ms (p95 6.86–8.24 ms).

## Mac validation

December 8, 2026, macOS 27.2.1 (26B131), Xcode 27.2 (27B52), shader chain `ffed2188ff44`. The Mac development run decoded the 1920 × 1080 intro AVC movie at 60 fps via VideoToolbox (791/791 frames), mounted DLC index 1 (`dlc_unlock:`), reached the main menu and Local co-op opening beach scene, responded to both players' left-stick input, and wrote save file `0` atomically (5 commits). It ran with zero `[RED]` lines, zero missing shaders, and zero audio underruns across 118,000 callbacks, settling at a 1,691 MiB physical footprint (`footprint`). A second run with `stdalloc_cap 0x40000000` under `DM_ALIAS_SIZE=0x118000000` also reached the opening beach scene at +3.75 GiB of 4.375 GiB alias space with zero game or shader errors.

## Open

The standalone base version (`v0`), online co-op, later chapters and iOS remain untested. Final Mac and iOS builds were skipped.
