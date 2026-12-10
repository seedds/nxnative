# Risk of Rain 2 (`010076D00E4BA000`)

Switch update 1.4.1 (`v1376256`) over the base game. It uses Unity 2021.3.33f1 IL2CPP, Wwise, Nintendo SDK 16.2.6 and NVN. The supplied add-on packages are licenses for indices 1, 2 and 3. The Mac host reports all three as owned. [Game profile](game.tsv)

## What it needs

- The NPDM declares 16 MiB of system resource. Unity uses virtual address regions and leaves the conventional heap unset. In the 4.375 GiB test region, StandardAllocator's uncapped 3.14 GiB reservation left too little space for Unity's later regions. At +4.25 GiB, an allocator call at `main+0x127e56c` returned null and the store at `main+0x127e5c0` faulted. The existing `stdalloc_cap` limits the reservation to 1 GiB and keeps the 3.21 GiB application pool. Startup then reached +3.52 GiB in the first 15 seconds of `nnMain`. The cap works around the iOS address-space limit. [StandardAllocator and the application pool](../../../docs/reference/memory.md#the-heap-checks-1-gb-pool-picked-a-games-low-graphics)
- The existing rewriter handles all three modules. `subsdk0` is NintendoSDK_movie. The shared SDK rules cover the address-region node area and alignment, on the same SDK build as [GRIME](../0100F300169B6000/README.md#what-it-needs).
- The standard Unity splitter found 110,606 shader stages under `Data/` and in `main`. The game selects near-zero NVN depth. The profile uses that depth mode for offline pipelines.

## Mac controls

For a development run, use `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac --seen-shaders` and run the command it prints. Set `DM_METAL_HUD=1` to show the performance HUD.

Choose **Singleplayer** after the opening cinematic. On the Mac keyboard, J is A. With Commando highlighted, press Y (I) for **Ready** and again to exit the escape pod. The full controller layout exposes the right stick for aiming.

## Frame rate

On the Apple M6 Mac mini, with a 1280 × 720 window and a 1920 × 1080 game frame, two 15-second samples in Stage 1 averaged **59.7 fps** and **60.0 fps** while standing near the escape pod. The second sample used the registered profile and measured a 16.67 ms median and p95 between display-link presents. Both samples used partial development shader libraries and the game's own one-vsync present interval.

## Mac validation

- December 3, 2026, macOS 27.2.1 (26B131), Xcode 27.2 (27B52), shader chain `4e5fb1704c52`. The developer host reached the title, showed survivor selection and the three DLC indicators, and started solo runs as Commando. It exited the pod, showed live combat around the stationary player and reached the defeat summary. A save commit and stereo output were logged.
- The capped 4.375 GiB alias region reached +4.01 GiB during the brief play checks. There was no crash after applying the cap.
- All 784 [shader stages captured along the opening route](shader_seen.tsv) compiled. The last 62, observed in the last Stage 1 run through defeat, were checked in a separate compile after playtesting. The host logged the partial library's missing full-build stamp and uniform extent tables, and the newly encountered shader keys before those stages were compiled.

## Open

Full Mac and iOS builds were skipped. On-device iOS behavior, longer runs, stage transitions, DLC gameplay and multiplayer remain unverified.
