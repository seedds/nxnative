# Bravely Default Flying Fairy HD Remaster (`0400DC401FCE6000`)

The [profile](game.tsv) registers the Switch 2 update `v131072` from a NUP without control metadata. The game uses Unity 6000.0.28f1 IL2CPP, Nintendo SDK 19.3.7 (Ounce), NVN2 (231.16), and CRIWARE. `subsdk0` supplies NintendoSDK_movie. The shared rewriter handles `main`, `subsdk0`, and `sdk`.

## Address space and shaders

Unity allocates virtual address regions directly. The NPDM declares 16 MiB of system resources, and the game sees the Switch 2's 9 GiB application pool. The first 15 seconds of startup reached alias +4.93 GiB on the console-sized layout. In the Mac address-space test, the provisional 4.375 GiB alias crashed during startup in `nvn_sparse_pool`. With the same modules, shaders, and 256 MiB stack region, a 5.375 GiB alias and 6 GiB total reservation completed the boot check. A 16 GiB alias also reached the frame loop in a headless check. Actual iOS address space and memory headroom are still unverified.

The split extracted 17,464 shaders from Unity assets and 11 from `main`. All 17,475 compiled for the Mac on chain `7752ec7001b4`. Unity selects near = 0, so the profile uses `depth_mode zero`. The pipeline prebuild built 8,685 bases, deferred 13 pairs to draw time, and reported zero failures.

## Mac testing

Run [the NSP script](../../../scripts/build_ipa_from_nsp.py) with the game folder and `--platform mac`, then use its printed launch command. From a fresh save, press **B** to leave the default language screen. Choose **Start Game** and a difficulty. During the opening movies, use the on-screen **+** skip prompt. Press **A** to advance the dialogue until Tiz can move in the Caldisla inn.

The windowed development host reached the first playable room with the Metal HUD and audio enabled. The 5.375 GiB alias layout reached +5.26 GiB on that run. The log showed no red runtime diagnostics. One audio underrun burst (34 callbacks, 85 ms zero-padded) coincided with a diagnostic 4K screenshot in the inn dialogue. Audio recovered before the standing sample.

### Frame rate

Measured on an Apple M4 Pro with 48 GB of memory, macOS 27.2.1 and Xcode 27.2. The game requested a 1920×1080 crop and the Mac window had a 2560×1440 drawable. Each 10-second sample counted 600 displayed frames (**60.0 FPS**, 16.67 ms p95): the title prompt and Tiz standing in the Caldisla inn. The opening movie decoded at its source rate of 30 pictures per second.

Later gameplay and iPhone or iPad operation remain untested. The final Mac app and iOS IPA builds were skipped.
