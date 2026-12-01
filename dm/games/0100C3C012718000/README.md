# Grand Theft Auto III – The Definitive Edition (`0100C3C012718000`)

The [game profile](game.tsv) registers Switch update 1.0.8 (`v524288`) over the base package. It uses Unreal Engine 4.26, Nintendo SDK 10.4.1 and NVN 53.313. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## Memory

The NPDM declares 80 MiB of system resources. Unreal requests a 62 GiB address region at startup. The shared region gate grants 4.0625 GiB with the profile's 4.375 GiB alias region, and the slot-19 FMallocBinned3 replacement uses a host malloc zone. [Unreal's engine address region](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options) · [Unreal's FMallocBinned3 replacement](../../../docs/reference/memory.md#unreals-fmallocbinned3-replaced-by-the-host-allocator)

## Shaders

Both version 11 paks in `Gameface/Content/Paks/` use Zlib and Oodle entry compression. Shaders are inline in the cooked packages and `Engine/GlobalShaderCache-GLSL_SWITCH.bin`. The packer uses the game's Oodle decoder for pak blocks and generates the shader tables from the supplied files. The registered split read all files and found 6,449 unique stages, including 1,511 vertex, 4,109 pixel, 803 compute and 26 geometry shaders. The game sets NVN near depth to zero.

## On the Mac

The development build ran on Apple M6 with macOS 27.2.1 (26B131), Xcode 27.2 (27B52) and shader chain `a234b4066d33`. A fresh save with the profile's 4.375 GiB alias region reached playable Callahan Bridge via the first-launch prompt, main menu and opening cutscene. With the Metal HUD and audio enabled, the run passed 5,100 frames and exited cleanly with no runtime red lines or recorded audio underruns. The character, car, lit scenery and gameplay HUD appeared together. On this cold run, first-use Metal pipeline compilation produced a frame of about 1.07 seconds as the opening scene loaded.

After accepting the first-launch terms, select **Start** with J (Switch A). WASD moves, Shift and the arrow keys control the camera, and U (Switch X) enters or exits a vehicle. The profile uses the full virtual gamepad layout for the right stick.

## Frame rate

The profile targets 60 fps through the shared Unreal timing code. The game sets `t.MaxFPS` to 30 and `rhi.SyncInterval` to 2. The host sets both threads' copies to 60 fps and one vsync. The rewriter found both variables by their registered names at different addresses in the base release and update 1.0.8. The launcher's 30 fps option keeps the stock rate. A direct host run can use `DM_FPS_TARGET=0` for stock timing. [Unreal's frame limit and present interval](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name)

On Apple M6, two windowed 1.0.8 development runs stood at the same spot on Callahan Bridge. In 10-second samples, stock timing averaged 29.9 fps (33.37 ms median, 35.31 ms p95) and `DM_FPS_TARGET=60` averaged 59.8 fps (16.71 ms median, 17.56 ms p95). The HUD clock advanced 15 game minutes in 15.4 seconds at stock and in 15.2 seconds at 60. Both runs exited cleanly with no runtime red lines or recorded audio underruns.

## Found on this game

- **Resolved on the opening route.** The current pak reader decodes the 16,057-byte `Engine/Config/BaseCompat.ini` in one Zlib block. Both paks split with zero unreadable files, and 3D geometry renders at Callahan Bridge. [Single-block Unreal pak entries truncated by their 6-bit block size](../../../docs/reference/shaders.md#single-block-unreal-pak-entries-truncated-by-their-6-bit-block-size)

## Open

- The translator reports seven buffer texture reads that return zero in global compute shader `1105dc0e4648ddb8`. The opening run recorded 17 compute pipeline keys and did not use that shader. Its later gameplay use is unknown.
- The base package alone, later gameplay and iOS gameplay are unverified. Final Mac app and iOS IPA packaging were skipped.
