# Ultimate Chicken Horse (`0100FCF002A58000`)

The [profile](game.tsv) registers Switch update 1.13.13.765 (`v1507328`) over the base NSP. It uses Unity 2021.3.45f1 IL2CPP, Wwise, Nintendo SDK 18.3.5 and NVN. `subsdk0` is NintendoSDK_movie.

## Memory and shaders

The NPDM declares 16 MiB of system resources. The SDK-wide rewriter rules match the address-region node area and large-region alignment. With the stock application pool, StandardAllocator reserved 3.14 GiB. In the 4.375 GiB alias region, selecting **Play Local** failed a `0x103f000`-byte reservation at `sdk+0x13c11c`. Unity's pool allocator received a null pointer and wrote its 16 MiB pool trailer at `main+0x3a49f8`, faulting at `0xffffe0`. The same route loaded the Treehouse with the Mac's normal 64 GiB alias region, where live reservations reached alias +4.85 GiB.

The profile caps StandardAllocator's reservation at 2 GiB using the existing SDK-symbol hook. This leaves room for the game's other pools in the 4.375 GiB fallback region and preserves the stock application pool. [StandardAllocator's address space](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space)

The shader split found 1,023 stages under `Data/` and in `main`. All 1,023 compiled for the Mac with chain `7752ec7001b4`. The game selects near-zero depth. The development pipeline prebuild built 465 bases, left 13 shader pairs for first use and reported zero failures.

## Mac verification

On an Apple M4 Pro MacBook Pro (macOS 27.2.1, Xcode 27.2 build 27B52), the windowed development host reached **Play Local** and the Treehouse with the 2 GiB cap and `DM_ALIAS_SIZE=0x118000000`. The 51-second title and lobby run and the 33-second character-selection run both exited cleanly with zero `[RED]` lines and zero reported audio underruns. Live reservations reached alias +3.55 GiB, and StandardAllocator mapped 464 MiB of its 2 GiB reservation.

Press A (J on the default Mac keyboard map) at the title. Use the left stick to move the pointer onto **Play Local**, then press A again. In the Treehouse, move the pointer onto Horse and press A to reach **Pick Level**.

Final Mac app and iOS IPA builds were skipped. The standalone base version, matches, online play and iOS runtime are unverified.

## Frame rate

The game uses present interval 1 at 60 Hz. The samples count frames shown over ten seconds per scene with a 1920 × 1080 game image, a 2560 × 1440 window drawable, audio and Metal HUD enabled.

| Scene | Displayed frames | Displayed FPS | Game frame time p50 / p95 |
|---|---:|---:|---:|
| Title screen | 600 | 60.0 | 16.67 / 16.76 ms |
| Treehouse, idle | 600 | 60.0 | 16.67 / 16.75 ms |
| Treehouse, standing as Horse | 600 | 60.0 | 16.67 / 16.75 ms |
