# Grand Theft Auto: Vice City – The Definitive Edition (`0100182014022000`)

The [game profile](game.tsv) registers Switch update 1.0.8 (`v524288`) over the base package. It uses Unreal Engine 4.26, Nintendo SDK 10.4.1 and NVN 53.313. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## Memory

The NPDM declares 80 MiB of system resources. Unreal requests a 62 GiB address region. The shared region gate grants 4.0625 GiB within the profile's 4.375 GiB alias region, and the shared slot-19 FMallocBinned3 replacement uses a host malloc zone. [Unreal's engine address region](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options) · [Unreal's FMallocBinned3 replacement](../../../docs/reference/memory.md#unreals-fmallocbinned3-replaced-by-the-host-allocator)

## Shaders

The two version 11 paks in `Gameface/Content/Paks/` use Zlib and Oodle. Shaders are inline in the cooked packages and `Engine/GlobalShaderCache-GLSL_SWITCH.bin`. The shader split used the game's Oodle decoder, read both paks without unreadable files, and recovered 6,545 unique stages (1,529 vertex, 4,187 pixel, 803 compute and 26 geometry). The game sets NVN near depth to zero.

## On the Mac

The development build ran on Apple M6 with macOS 27.2.1 (26B131), Xcode 27.2 (27B52) and shader chain `da51882ee408`. A fresh offline save passed the first-launch prompt and opening cutscenes to reach the playable alley outside Ken's office in Vice Beach. Tommy, the car, buildings, traffic and gameplay HUD rendered with the profile's 4.375 GiB alias region. The in-game clock advanced from 21:24 to 21:42 over 19 seconds while Tommy stood still. The host ran with audio and the Metal HUD enabled, presented 6,233 frames and exited cleanly with zero runtime red lines or recorded audio underruns.

The first 3D scene had a 1.91-second frame on the cold run, with 100 Metal pipelines created in that frame.

Select **Start** with J (Switch A). WASD moves Tommy and Shift with the arrow keys controls the camera. The iOS profile uses the full touch layout for the right stick.

## Frame rate

The profile defaults to 60 fps through the shared Unreal timing code. Vice City sets `t.MaxFPS` to 30 and `rhi.SyncInterval` to two vsyncs. The host sets both threads' copies to 60 fps and one vsync. The rewriter finds both variables by name at different addresses in the base release and update 1.0.8. The base release's derived profile also inherits the target. The launcher offers 30 fps, and `DM_FPS_TARGET=0` keeps stock timing in a direct host run. [Unreal's frame limit and present interval](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name)

On Apple M6, 55-second standing samples from the same 1.0.8 autosave in Vice Beach averaged 29.95 fps at stock timing (33.38 ms median frame time, 34.40 ms p95) and 59.83 fps with the profile default (16.70 ms median, 17.58 ms p95). With focus held in both tests, the HUD clock advanced from 21:33 to 22:33 in about 60 real seconds at each rate. Both runs exited cleanly with no runtime red lines or recorded audio underruns.

## Found on this game

- **Resolved on the opening route.** The current pak reader decodes the 16,057-byte `Engine/Config/BaseCompat.ini` in a single Zlib block, and 3D geometry renders in the Vice Beach alley. [Single-block Unreal pak entries truncated by their 6-bit block size](../../../docs/reference/shaders.md#single-block-unreal-pak-entries-truncated-by-their-6-bit-block-size)

## Open

- The shared translator returns zero for seven bindless buffer texture reads in global compute shader `1105dc0e4648ddb8`. The opening run recorded 16 compute pipeline keys and the affected shader was absent. Its later gameplay use is unknown. [Grand Theft Auto III shader note](../0100C3C012718000/README.md#open)
- Later gameplay, the base package alone and iOS gameplay are unverified. Final Mac app and iOS IPA packaging were skipped.
