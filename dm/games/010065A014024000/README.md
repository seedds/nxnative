# Grand Theft Auto: San Andreas – The Definitive Edition (`010065A014024000`)

The [game profile](game.tsv) registers Switch update 1.0.8 (`v524288`) over the base package. It uses Unreal Engine 4.26, Nintendo SDK 10.4.1 and NVN 53.313. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## Memory

The NPDM declares 80 MiB of system resources. Unreal requests a 62 GiB address region. In the profile's 5 GiB layout, the shared region gate grants 4.0625 GiB from the 4.375 GiB alias region. The shared slot-19 FMallocBinned3 replacement uses a host malloc zone. [Unreal's engine address region](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options) · [Unreal's FMallocBinned3 replacement](../../../docs/reference/memory.md#unreals-fmallocbinned3-replaced-by-the-host-allocator)

## Shaders

The two version 11 paks in `Gameface/Content/Paks/` keep their shaders inline in the cooked packages and the engine's global shader cache. The shared pak reader uses the game's Oodle decoder for compressed blocks and generates the tables from the supplied files. The registered split had zero unreadable files and recovered 6,965 unique stages, including 1,566 vertex, 4,570 pixel, 803 compute and 26 geometry shaders. The game sets NVN near depth to zero. [Single-block Unreal pak entries truncated by their 6-bit block size](../../../docs/reference/shaders.md#single-block-unreal-pak-entries-truncated-by-their-6-bit-block-size)

## On the Mac

The development build ran on Apple M6 with macOS 27.2.1 (26B131), Xcode 27.2 (27B52) and shader chain `da51882ee408`. A fresh offline save reached CJ's first playable alley in Los Santos via the first-launch prompt, main menu and airport cutscene. The run used the profile's 4.375 GiB alias region with the Metal HUD and audio enabled. The character, bicycle, scenery and HUD rendered, and the in-game clock advanced from 06:42 to 07:02 while CJ stood still. The host exited cleanly after about 7,800 frames with zero runtime red lines and no recorded audio underruns.

The stock frame rate averaged 29.9 fps over a 300-frame sample in the alley (33.39 ms median, 36.92 ms p95). On the cold route, the first airport frame took 1.75 s and created 105 Metal pipelines.

Select **Start** with J (Switch A). WASD moves CJ, and Shift with the arrow keys controls the camera. The iOS profile defaults to the full touch layout for the right stick.

## Open

- The shared translator returns zero for seven buffer texture reads in global compute shader `1105dc0e4648ddb8`, also present in Grand Theft Auto III. The opening run recorded 16 compute pipeline keys, and the affected shader was absent. Its first use is unknown. [Grand Theft Auto III shader note](../0100C3C012718000/README.md#open)
- Later gameplay, the base package alone and iOS are unverified. Final Mac app and iOS IPA packaging were skipped.
