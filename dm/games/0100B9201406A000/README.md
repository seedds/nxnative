# Neon White (`0100B9201406A000`)

The [profile](game.tsv) registers Switch update 1.0.2 (`v131072`). It uses Unity 2020.3.21f1 IL2CPP, FMOD, Nintendo SDK 13.3.7 and NVN 55.15. The rewriter handles `main`, `subsdk0` (NintendoSDK_movie) and `sdk` through the shared rules.

## Address space

On the Mac with the iPhone fallback alias region (4.375 GiB), the uncapped boot reserves 3.14 GiB for `StandardAllocator` from `main+0x2cb1b0`. The alias high-water mark reaches +4.27 GiB. Unity's allocation call for a 2 MiB block returns null and `main+0x7bd188` writes at `0x1fffe0`.

The profile applies the existing [StandardAllocator cap](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space) at 1 GiB. The same 4.375 GiB layout then boots into the first level. At the end of the run, 219 MiB was mapped inside the allocator's reservation and live alias regions held 2.04 GiB of mapped memory. The application pool stays at the Switch's 3.21 GiB.

## Shaders

The standard Unity shader split finds the serialized shader objects under `Data/` and 11 embedded GLSLC outputs in `main`. All 53,606 shaders compiled for the Mac. The game selects near-zero depth on boot, so the profile uses `depth_mode zero` for the offline pipeline build. That step built 25,952 pipeline bases, deferred 13 pairs to their draws and reported zero failures.

## Mac testing

The development host booted from a fresh save through the opening movie and title menu into **Movement** in Glass Port. The run used the 4.375 GiB alias layout, wrote `savedata.dat`, produced zero `[RED]` lines and exited cleanly. Resident memory held at about 2,860 MiB in the level, with about 1,637 MiB of Metal allocations.

Audio logged 224 underruns (1.12 s of zero padding) in its first 2,000 callbacks, while the prebuilt pipeline archive took 1.22 s to open after the audio output started. A separate boot with the archive disabled saw 63 underruns (0.31 s) in the same startup window. Every later audio reporting window in the gameplay run had zero underruns.

Run the command printed by the [NSP build script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`. At the title, select New Game (`A` / `J`). Use `Y` / `I` to fast-forward the intro, then `A` / `J` to dismiss the Katana Soul Card. Use `ZR` / `C` to start Movement and `A` / `J` to close its tutorial.

The tested scope ends at the first level's spawn. Later gameplay, save reload, the standalone base version and iOS device behavior remain unverified. Final Mac app and iOS IPA builds were skipped.

## Frame rate

Measured on an Apple M6 Mac mini (16 GB, macOS 27.2.1, Xcode 27.2 build 27B52), with 1920 × 1080 game output in a 1280 × 720 window drawable, audio and Metal HUD enabled. The game uses present interval 1.

| Scene | Sample | Display-link FPS | Game frame time p50 / p95 |
| --- | ---: | ---: | ---: |
| Title menu | 10.0 s | 60.0 | 16.67 / 16.69 ms |
| Movement, standing still | 63.5 s | 60.0 | 16.67 / 17.70 ms |

The display link scheduled every submitted frame in both samples.
