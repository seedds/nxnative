# Super Mario Maker 2 (`01009B90006DC000`)

The profile registers Switch update 3.0.3 (`v458752`) over the base NSP. The game uses Nintendo EPD's `sead` / `agl` / `gsys` engine with NintendoWare (`G3d`, `Ui2d`, `Vfx2`, `Atk`, `Font`), Nintendo SDK 7.3.2 (`sdk` build `fcf93a41b08c5193a1410d262602dc62`, shared with Super Mario Odyssey 1.4.1), and NVN 53.311. No game-specific host changes or rewriter patches are needed. [Game profile](game.tsv)

## Memory and shaders

The NPDM declares 0 MB of system resource (`sys_resource 0x0`). Using the standard 4 GiB partition (`mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`), the game requests a 3.14 GiB heap inside the 3.25 GiB heap region and boots without further overrides.

The shader split extracted 10,566 shaders (4,115 vertex, 6,441 pixel, 9 compute, 1 geometry; 6,378 variation pairs). All 10,566 compiled cleanly for Mac with chain `7752ec7001b4`. Pipeline prebuild compiled all 8,988 shader-pair bases and 1,382 prewarm entries (1,378 render, 4 compute) with zero failures.

## Mac verification

From the title screen (playable SMB1 underground course), press **L + R** to open the mode menu, select **Play**, and enter **Story Mode**. After the opening cutscene, walk left to speak with Chief Toadette, then right to speak with Taskmaster Toad and start Job 1 (**A Downhill Battle**, NSMBU style).

The Mac windowed run (`DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1`) ran for over 58,800 frames through the title screen, Story Mode intro and 3D hub (character movement and NPC dialogue), Job Board, and Course 1 (*A Downhill Battle*, running and jumping) with zero `[RED]` lines, zero missing shaders, working 48 kHz `audren` audio (0.34 ms mean render time), and save files written (`save.dat`, `quest.dat`, `myworld.dat`, `later.dat`, `network.dat`). Resident memory stayed steady in each scene (~2201 MiB on title, ~2608 MiB in the Story Mode hub, ~2984 MiB in Course 1).

Final Mac app packaging and the iOS IPA build were skipped. Course Maker, Course World / online features, standalone base `v0`, save reload, and iOS runtime are unverified.

## Frame rate

Measured on an Apple M4 Pro MacBook Pro (`Mac16,7`) with macOS 27.2.1 (`26B131`) and Xcode 27.2 (`27B52`). The game requests present interval 1 at 60 Hz with a 1920 × 1080 swapchain (2560 × 1440 drawable, audio and FPS HUD enabled). Each row reports representative steady 300-frame host windows in the loaded scene.

| Scene | Displayed FPS | Game frame time p50 / p95 | GPU time p50 / p95 |
|---|---:|---:|---:|
| Title screen | 60.0 | 16.67 / 16.70 ms | 0.46 / 1.86 ms |
| Story Mode 3D hub | 60.0 | 16.67 / 16.72 ms | 5.40 / 6.33 ms |
| Course 1 (*A Downhill Battle*) | 60.0 | 16.67 / 16.80 ms | 2.93 / 5.90 ms |
