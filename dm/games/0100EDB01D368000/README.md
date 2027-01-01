# Valiant Hearts: Coming Home (`0100EDB01D368000`)

Switch update 1.0.1 (`v65536`) uses Unity 2021.3.33f1 IL2CPP, FMOD, Nintendo SDK 16.2.6 and NVN. The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. At startup the game registers its NRR and loads `Plugins/ubiservices.nro`.

## What it needs

- Unity leaves the conventional heap unset. In the first 15 seconds of `nnMain`, address regions reached +4.20 GiB, inside the 4.375 GiB alias region. With that limit enforced on the Mac, starting **New game** passed +4.25 GiB and crashed. The allocator call at `main+0xa66e40` returned null. Unity wrote the last 32 bytes of a 16 MiB block at `main+0xa66e50`, faulting at `0xffffe0`.
- The SDK reserved 3.14 GiB for StandardAllocator but mapped only 212 MiB in the last sample before the crash. The [allocator cap](../../../docs/reference/memory.md#the-heap-checks-1-gb-pool-picked-a-games-low-graphics) limits that reservation to 1 GiB to leave room for Unity's separate allocations on the smaller iOS address space. The application pool stays at 3.21 GiB.
- The game sets NVN near depth to zero. The offline pipeline prebuild uses the same depth mode as live draws.

## Mac controls

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and use the command it prints. Press `J` (Switch A) at the title and again to select **New game**. Set `DM_METAL_HUD=1` for the performance HUD.

## Mac validation

- On 2026-12-18, Xcode 27.3 (27C47), Metal 32023.928 and shader chain `71fc1596962d` compiled all 4,102 stages (4,091 from `Data/`, 11 from `main`) with zero unresolved bindings. The pipeline prebuild built 1,988 bases, deferred 12 pairs to live draws and reported zero failures.
- With the cap and the same `DM_ALIAS_SIZE=0x118000000`, a fresh save reached the Meuse-Argonne prologue. The soldier moved right with the left stick (`D`). The last live regions reached +2.79 GiB. The 92-second run logged three save commits, zero audio underruns in 18,000 reported callbacks and no runtime `[RED]` lines. The host exited cleanly.

The base version alone, later gameplay, save reload and iOS remain unverified. Final Mac app and iOS builds were skipped.

## Frame rate

On an Apple M6 running macOS 27.3 (26C62), the windowed development host rendered **59.9 fps** at 1920×1080 with audio and the Metal HUD enabled. Standing still at the first movement prompt, 899 frames in seconds 64–79 of the frame log had a median frame time of 16.67 ms and p95 of 16.72 ms. The game requested one refresh per frame. The 60 Hz display link took one frame per tick throughout the sample. Metal returned [no positive presentation timestamps](../../../docs/reference/frame-rate.md#a-virtual-display-reports-every-drawable-without-a-presentation-time), so the on-screen rate could not be measured independently.

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports **60 fps** on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main` (title, menu or intro only; gameplay remains untested).
