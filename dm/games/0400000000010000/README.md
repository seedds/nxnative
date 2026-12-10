# Super Mario Odyssey (Switch 2, `0400000000010000`)

Version 1.4.1, SDK 20.5.4 (Ounce), Nintendo EPD's engine (sead / agl, NintendoWare) on NVN. This is the Switch 2 build of [Super Mario Odyssey](../0100000000010000/README.md), not the Switch 1 executable. The tested NUP supplies the game's ExeFS and RomFS in base package `v0`, without a separate update or add-on. The NACP retains the Switch 1 save owner; the executable's NPDM identifies the Switch 2 program. No Switch 1 gameplay patches are applied.

## What it needs

- `main`, `subsdk0` (Nintendo's movie module), and `sdk`, identified by their build IDs.
- The SDK targets the Switch 2's 9 GiB application pool. Its NPDM declares no system resource reservation. The reviewed Mac profile reserves a 9 GiB heap region, with separate alias and stack regions.
- The existing prewarm manifest. Mac build on shader chain `00ac103c4aaf` compiled 66,057 shader libraries; the pipeline archive exported 2,092 unique pipelines from 2,259 prewarm rows with none left out. Shader split tables are generated from the player's own files.
- For the tested NUP, standard control metadata records supply the game name, display version and icon without CLI overrides.

## Mac test

Pack the Switch 2 input with `python3 scripts/build_ipa_from_nsp.py <game.nup> --platform mac-app`.

A packaged Mac app on an Apple M6 with 16 GB RAM (macOS 27.0.1, upstream `d6731cbe02f3` with a local profile) accepted a DualSense, played early gameplay, and quit normally. The longer SDR run logged 30,900 frames and a median sampled 59.8 fps. The longest frame was 168 ms; it coincided with new texture uploads and no new shader pipeline or library compilation.

A shorter docked test with **TV resolution: 4K** and **Game's HDR** reached a 3840 × 2160 active output crop and switched from startup SDR conversion to the game's native PQ path. The median sampled rate was 60 fps and the app quit normally. The crop measures the presented image, not the internal 3D render size. The iOS/iPadOS build, GameShare, two-player play, and a full playthrough are untested.
