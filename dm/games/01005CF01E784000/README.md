# Teenage Mutant Ninja Turtles: Splintered Fate (`01005CF01E784000`)

Switch update 2.1.1 (`v2228224`) uses Super Evil Megacorp's engine, Nintendo SDK 17.5.0, NVN and FMOD. The title screen calls it the 2.1.0 Shell Squad Update. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

- The NPDM declares zero system resource. The game opens a 2.64 GiB heap in the profile's 2.75 GiB heap region. The 256 MiB alias region and 256 MiB stack region cover the tested route.
- `PackData/direct.pak2` identifies the RomFS. The packer extracted the six supplied add-on indices. The game found their metadata through the host's add-on content service.
- The game sets NVN depth to near = −w, the default used to prebuild the Metal pipelines.

## Found on this game

- **Resolved: the HUD drew over a black world.** The split previously found only 136 shaders in `main`. The archive reader recovered all 165 keys missing during the opening. The full split found 3,376 distinct shaders (3,240 from `PackData/overhead.pak2`), and all compiled for Mac. [Super Evil Megacorp PAK2 shader resources](../../../docs/reference/shaders.md#super-evil-megacorp-pak2-shader-resources)

## Mac verification

On Apple M6 with macOS 27.2.1 and Xcode 27.2, the HUD-enabled development host played the intro, opened the title screen, and reached standing gameplay as Leonardo in the tutorial. The world and HUD drew with zero missing shader reports. Standing gameplay ran at 59–60 fps, with a median frame time of 16.7 ms and a p95 of 18.2–20.5 ms in the sampled windows.

Use J for Switch A on the Mac keyboard. From the title screen, select **Play**, then **Play** again to enter the tutorial. First launch presents the game's Terms of Use and privacy prompts.

## Open

- The last retest logged 14 audio underruns (69 ms of inserted silence) in the first startup reporting window and zero in the subsequent windows.
- Later stages, co-op, and DLC gameplay remain unverified. Online play was outside the offline smoke test. The final Mac app and iOS IPA builds were skipped.
