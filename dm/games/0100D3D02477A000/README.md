# Suika Game Planet (`0100D3D02477A000`)

The [profile](game.tsv) registers Switch update 1.0.2 (`v131072`). It uses Unity 6000.3.0b6 IL2CPP, FMOD and NVN 55.15 from Nintendo SDK 20.5.21. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## Build and boot

The Unity shader split found 791 stages under `Data/` and 11 GLSLC stages in `main`. All 802 compiled for Mac with every binding slot decoded. The profile uses the near-zero depth mode selected at boot for pipeline prebuilds.

The NPDM declares 16 MiB of system resource. The startup probe reached +1.24 GiB in the alias region, and the first Fruit Planet round reached +1.76 GiB with the profile's 4.375 GiB alias region and 256 MiB stack region. The SDK matches the existing [address-region node rewrite](../../../docs/reference/memory.md#the-sdks-address-region-node-area). The `ALLOC_BUCKET` rewrite skips this Unity build because its helper takes the allocator name in `x0`. The stock allocator fit the compact layout in the tested route.

## Mac testing

The development host created a save, reached the title menu and entered Fruit Planet. Six fruit drops increased the score from 0 to 1. The runtime logged zero `[RED]` lines and exited cleanly. Audio underruns during the first run stopped by the title menu. A fresh-save boot using the prebuilt pipeline archive logged zero underruns in the first 4,000 callbacks.

Run the command printed by the [NSP build script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`. Press Tab (Minus) when the intro shows **Skip**, and `J` (A) to select **Start** and drop fruit. `A` and `D` on the keyboard move the left stick. Set `DM_METAL_HUD=1` for the Metal HUD.

Save reload, online play, longer sessions, the standalone base game and iOS device behavior still need validation. The final Mac app and iOS IPA builds were skipped.

## Frame rate

The game requested one refresh per frame on a 60 Hz link. The Apple M6 Mac mini (16 GB, macOS 27.2.1, Xcode 27.2 build 27B52) rendered a 1920 × 1080 picture to a 1280 × 720 drawable with audio and the Metal HUD enabled. The rates count submitted frames in each sample. Metal supplied no usable on-screen presentation timestamps for these samples.

| Scene | Sample | Submitted FPS | Frame time p50 / p95 |
|---|---:|---:|---:|
| Title menu | 598 frames in 10.00 s | 59.8 | 16.67 / 17.02 ms |
| Fruit Planet during drops | 621 frames in 10.42 s | 59.6 | 16.63 / 17.75 ms |
