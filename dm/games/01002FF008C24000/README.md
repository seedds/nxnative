# Ring Fit Adventure (`01002FF008C24000`)

Switch update 1.2.0 (`v327680`), Nintendo SDK 9.3.0 and NVN API 53.313. The game uses Nintendo's sead, agl and gsys. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The NPDM declares no system resource. The game set a 3.14 GiB process heap during `nninitStartup` on the Mac.

## Mac boot

The development host played the Suit-Up Guide and reached the animated 3D gym from a fresh save. At 1920 × 1080 on an Apple M6 Mac mini running macOS 27.2.1 (26B131) with Xcode 27.2 (27B52), the guide displayed 61.7 fps and the gym displayed 60.5 fps in separate 20-second samples. The median presented interval was 16.67 ms in both. Exercise gameplay FPS is unknown.

Use the NSP script with `--platform mac --seen-shaders` for this boot route. Launch its command with `DM_METAL_HUD=1`. Return sends Plus and skips the guide after it starts. The offline split found 13,745 stages. The registered profile's 191 recorded keys built 1,103 stages including linked partners. The partial library logged the expected missing stamp and `c1_full.tsv` diagnostics. The registered run reached the gym with no missing shader messages and exited cleanly. CoreAudio's first callback sample had underruns that cleared in later samples.

## Found on this game

- [NVN1 primitive drawer and font programs](../../../docs/reference/shaders.md#nvn1-primitive-drawer-and-font-programs). Four keys observed at boot matched the loose files `System/PrimitiveRenderer/primitive_drawer_nvn_shader.bin` and `System/Font/nvn_font_shader_jis1_mipmap.bin` by control and code bytes. The regular font file `System/Font/nvn_font_shader_jis1.bin` uses the same layout.

## Open

- The host's `nn::hidbus::GetBusHandle` reports no external controller bus, so it cannot supply Ring-Con force samples through the right Joy-Con. Accessory setup, calibration and exercise gameplay remain open. The hardware was unavailable for this test. [Nintendo's control guide](https://www.nintendo.com/en-gb/Support/Purchases-Subscriptions/Games/How-Do-I-Control-the-Game-Ring-Fit-Adventure--1664664.html)
