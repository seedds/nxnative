# Lorelei and the Laser Eyes (`01009F701688E000`)

The [profile](game.tsv) registers Switch update 1.1.0 (`v131072`) over the base NSP. It uses Unity 2021.3.42f1 IL2CPP, FMOD, Nintendo SDK 18.3.2 and NVN 55.15. `subsdk0` is NintendoSDK_movie. The shared rewriter matches the SDK's [address-region node area and large-region alignment rules](../../../docs/reference/memory.md#the-sdks-address-region-node-area).

## Memory and shaders

The NPDM declares 16 MiB of system resources. In the first probe with the 4.375 GiB fallback alias region, StandardAllocator reserved 3.14 GiB. The mapped high-water mark reached alias +4.25 GiB before Unity's allocator wrote to `0xffffe0` at `main+0x746120`. The preceding allocator call returned null, which the caller used as a base for its pool metadata. The address-space pressure motivated the existing [StandardAllocator reservation cap](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space). Setting it to 1 GiB preserves the stock 3.21 GiB application pool and leaves room for Unity's later reservations. With the cap, the 15-second address-region check reached alias +3.06 GiB, and the windowed opening completed in the 4.375 GiB layout with regions ending at +3.05 GiB at exit.

The shader split found 2,921 stages in `Data/` and 11 GLSLC outputs in `main`. All 2,932 compiled for Mac with chain `68160c9d3b83`. The game initializes NVN with near-zero depth. The offline pipeline prebuild used that mode and built 1,402 bases from 1,415 pairs, with 13 deferred to draws and zero failures.

## Mac verification

Both windowed development runs reached the title and the opening scene by the car, then exited cleanly. Press A (J on the default Mac keyboard map) on **New game** and wait for the scene to load. The game mounted and committed its scratch save. The runs reported zero missing shaders.

The first run used a fresh pipeline archive and logged 14.11 seconds of startup audio padding during pipeline preparation. A rerun with the prebuilt archive reported zero audio underruns through 20,000 callbacks. Both runs logged slow Metal residency commits on the queue replay thread during scene loading (110–503 ms per call). The game recovered and continued rendering. The transition stalls remain open. [Shared residency diagnostics](../../../docs/reference/memory.md#upload-retirement-can-block-metal-4-feedback)

The standalone base version, later gameplay, save reload and iOS runtime are unverified. Final Mac app and iOS IPA builds were skipped.

## Frame rate

Measured on an Apple M6 Mac mini (16 GB, macOS 27.2.1 build 26B131, Xcode 27.2 build 27B52) with a 1920 × 1080 game image and a 2560 × 1440 drawable. Audio and the Metal HUD were enabled. The game requests present interval 1 at 60 Hz. Each sample counts presentations reported by Metal over 10 seconds after the scene loaded.

| Scene | Displayed frames | Displayed FPS | Game frame time p50 / p95 |
|---|---:|---:|---:|
| Title screen | 598 | 59.8 | 16.67 / 16.73 ms |
| Opening car scene, standing still | 591 | 59.1 | 16.67 / 16.71 ms |
