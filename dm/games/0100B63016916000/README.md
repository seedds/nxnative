# My Time at Sandrock (`0100B63016916000`)

Update 1.4.2.0 (`v851968`), Unity 2021.3.26f1 IL2CPP, Wwise, Nintendo SDK 16.2.0 and NVN. The rewritten modules are `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The host reported all 27 supplied add-ons. Their content was outside the playtest.

## Memory

The NPDM declares 6 MiB of system resource. Unity allocates address regions, and the existing SDK rewriter matches the address-region node area and large-region alignment. The game needs no cuts in its own modules.

The compact-layout boot without an allocator cap reached alias +4.25 GiB of 4.375 GiB. The game's `StandardAllocator::Initialize` call from `main+0x956a20` requested 3.14 GiB. With the profile's 1 GiB cap, the Mac boot probe reached +2.44 GiB, and the station reached +3.38 GiB with 2.46 GiB of live reservations. Keeping the original allocator reservation alongside that observed set would total about 4.60 GiB before alignment. The cap makes room for those later allocations on iOS while keeping the standard 3.21 GiB application pool.

## Graphics

The Mac build translated all 11,650 shaders. Pipeline prebuild processed 5,783 pairs, archived 5,771 bases and left 12 to their draws, with zero failures. Unity sets the NVN near plane to zero, which the profile also uses for prebuild.

## Frame rate

Sandrock defaults to 60 FPS through the shared Unity frame-rate path. The rewriter finds `Application.targetFrameRate` and `QualitySettings.vSyncCount` from the engine's internal-call table, and the host sets the active quality level to one vsync and paces NVN presentation at 60 FPS. `DM_FPS_TARGET=0` restores the game's stock timing. [Unity frame-rate settings](../../../docs/reference/frame-rate.md#unitys-vsynccount-and-targetframerate-found-through-the-internal-call-table)

At 1920 × 1080 on an Apple M6 Mac mini, the same station autosave went from 30.0 to 60.0 FPS over 14-second standing samples. The median display-link interval fell from 33.33 ms to 16.67 ms. A second comparison with the rebuilt host confirmed the 60 FPS default without an environment override. Unity's elapsed game time advanced 9.93 s in 9.96 real seconds at stock settings and 9.95 s in 9.95 real seconds at the new default. The runs logged zero red lines. The FPS measurements use the display link because system presentation timestamps were unavailable.

## Mac testing

- 2026-12-08, Apple M6 Mac mini, macOS 27.2.1, Xcode 27.2. Booted with the Metal HUD and audio, created a character, reached the station tutorial, and used Continue to reload the first autosave with the compact alias and stack sizes. The shader-backed boot and opening runs logged no red lines. At stock settings the title menu ran at 29.9 FPS and the opening train scene at 30.0 FPS.
- Final Mac app and iOS IPA packaging were skipped. Later gameplay and iOS hardware remain untested.

## Found on this game

- [Sizing the pool and alias region for virtual address memory](../../../docs/reference/memory.md#sizing-the-pool-and-alias-region-for-virtual-address-memory).
