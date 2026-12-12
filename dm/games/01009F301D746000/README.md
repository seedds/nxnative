# The Rise of the Golden Idol (`01009F301D746000`)

The profile registers Switch update 1.5.0 (`v327680`) over the base NSP. The title screen shows internal version 1.10.57.2594. The game uses Unity 2022.3.38f1 IL2CPP, FMOD, Nintendo SDK 18.3.2 and NVN 55.15. `subsdk0` is NintendoSDK_movie. [Game profile](game.tsv)

## Memory and shaders

The NPDM declares 32 MiB of system resources. With the stock 3.14 GiB StandardAllocator reservation, the Mac probe reached alias +4.35 GiB in the 4.375 GiB fallback layout. An FMOD worker loaded a null audio state pointer from its object and faulted while reading offset `0x9d28` at `main+0x118b58c`. The 1 GiB StandardAllocator cap leaves room for other reservations and preserves the stock 3.21 GiB application pool. The capped region check reached alias +2.44 GiB in the first 15 seconds. The constrained windowed run passed the fault point and opened the first investigation. [StandardAllocator reservation cap](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space)

The shader split found 579 stages under `Data/` and 11 GLSLC outputs in `main`. All 590 compiled for Mac with chain `7752ec7001b4`, with zero unresolved bindings. The game selects near-zero depth. The pipeline prebuild used that mode and built 258 bases, with 13 pairs left for first draw and zero failures.

## Mac verification

From the title screen, press A (J on the default Mac keyboard map) on **New Game**. In the chapter selector, press D-pad Down to highlight the illustrated card and A to open **Constriction**. Press A again to enter the investigation and B to continue past its opening overlay.

Both runs exited cleanly with no `[RED]` lines or missing shaders. The 55-second FPS run passed through the title and first investigation in the 4.375 GiB layout, reached alias +2.51 GiB and committed the test save. The initial run logged 16 startup audio underruns (76.3 ms of padding). The replay logged zero underruns through 10,000 audio callbacks.

Final Mac app and iOS IPA builds were skipped. The standalone base build, later investigations, DLC, save reload and iOS runtime are unverified.

## Frame rate

Measured on an M4 Pro MacBook Pro with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52). The game requests present interval 1 at 60 Hz. The Mac host used a 1920 × 1080 game image, a 2560 × 1440 drawable, audio and the Metal HUD. Each sample counts Metal's reported presentations over 10 seconds of the loaded scene.

| Scene | Displayed frames | Displayed FPS | Game frame time p50 / p95 |
|---|---:|---:|---:|
| Title screen | 600 | 60.0 | 16.67 / 16.70 ms |
| Constriction, investigation idle | 600 | 60.0 | 16.67 / 16.70 ms |
