# It Takes Two (`010092A0172E4000`)

Updates 1.0.3 (v196608) and 1.0.5 (v327680) over the base game, SDK 13.3.5. Hazelight Studios, Unreal Engine 4 with AngelScript gameplay scripts (5,655 `.as` files under `Nuts/Script` in 1.0.3), NVN, Wwise. Modules `main`, `subsdk0` (the SDK's movie module) and `sdk`. The two DLC packages (Friends Pass, Full Game) are licences with no content. Two-player only: local split-screen co-op.

Status for 1.0.3: on the Mac, the boot (the Turn Me Up logo, the title), the first-run setup (language, EA's privacy policy and user agreement, accessibility, sound, usage sharing), the main menu, Play Local with two players (both join and pick their characters), the opening cutscenes (about 6 minutes) and the first level of The Shed in split-screen play with both players moving; Continue from the save. 60 fps in play (30 on the Switch), about 3.7–4.2 GB resident and 1.3–1.9 GB of Metal allocations over 11 minutes, no `[RED]` line. Tested on 2026-11-20 with sound off (scripted player 2, engine `ccd834e0`) and on 2026-11-21 on an Apple M5 Max (macOS 27.2.1, PR #3101 head `ae6bc43`) with two physical controllers and sound on (last 300 frames: p50 16.59 ms, p95 18.83 ms, 299 shown and 2 dropped; four display-link queue drains near the opening cutscenes, open below).

Status for 1.0.5: on 2026-12-09, a Mac mini with Apple M6 (macOS 27.2.1, host `4a81ca761`) booted through first-run setup, Play Local, character selection and the opening cutscenes into split-screen in The Shed. The run used scripted controllers with sound on and logged no `[RED]` lines. The update uses the same SDK and movie module build IDs as 1.0.3 and the same profile settings. The shared Unreal rules found the allocator, address-region and present-interval sites in its new `main`.

## What it needs

| Setting | Where | Why |
|---|---|---|
| A 5 GB guest block (4.375 GB alias region): `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000` | [`game.tsv`](game.tsv) | the standard virtual-address layout ([Provisional Unreal profiles asked an iPhone for 64 GB](../../../docs/reference/memory.md#provisional-unreal-profiles-asked-an-iphone-for-64-gb)): `nninitStartup` reserves a 62 GB engine region, and the rewriter's engine-wide rule gives it what the alias region has room for ([Unreal's engine address region and its options](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options)). The Mac reserves the Switch's 64 GB alias region regardless ([The Mac's alias region is the Switch's 64 GB](../../../docs/reference/memory.md#the-macs-alias-region-is-the-switchs-64-gb)); the address region check reached alias +62.06 GB in its first 15 s in `nnMain` on that 64 GB layout |
| FMallocBinned3 constructor call cut, the host's allocator in its place | the rewriter's engine-wide rule (`dm/tools/ue_malloc.py`), no build ID | [Unreal's FMallocBinned3 replaced by the host allocator](../../../docs/reference/memory.md#unreals-fmallocbinned3-replaced-by-the-host-allocator); the rewrite log: `cuts 2 obs 2` in `main` |
| `sys_resource 0x5000000` | `game.tsv` | the NPDM declares 80 MB of system resource |
| `fps_target 60` | `game.tsv`, `hle_fpslock.c` | the host writes `rhi.SyncInterval` 2 → 1; see [Frame rate](#frame-rate) |
| `depth_mode zero` | `game.tsv` | the address region check boot saw `nvnDeviceSetDepthMode` with near = 0 |

## Frame rate

- **Current:** 60 fps in play (59.3–60.0 in the power lines' windows of 300 frames, The Shed; M5 Max two-controller sound-on run on `ae6bc43`: p50 16.59 ms, p95 18.83 ms, 299 shown / 2 dropped). The game asks for present interval 2; with `fps_target 60` the host writes `rhi.SyncInterval` 1 on both threads ([Unreal's frame limit and present interval, found by name](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name)). `bUseFixedFrameRate` is off: the rewriter found `UEngine::FixedFrameRate` (`[main+0xacf7858]+0x7a8`, the flag bit 0x40 of `+0x7a4`), but the host logged no write, so the engine steps by the time that passed.
- **1.0.5 on M6:** the display link took frames at 60.0 fps (p95 16.67 ms) over a 4.4-second sample entering split-screen in The Shed. The game presented at 59.6 fps during the same sample. The run used the default 60 fps target in a 1280×720 Mac window with a 1920×1080 game image.
- **Checked 2026-11-20:** the same 2 s stick hold for both players from the level's start covers the same distance at 30 and at 60 (screenshots framed alike). Not checked: jumps, timed puzzles, cutscene length at 60; 120 not measured (no `fps_max`).

## Memory

- The heap check: the C library heap is 0.01 GB, the engine region 62 GB.
- From the boot into The Shed: 3.7–4.2 GB resident, 1.3–1.9 GB of Metal allocations, flat over 11 minutes.

## Files and shaders

- One pak, `Nuts/Content/Paks/Nuts-Switch.pak` (9.9 GB, the profile's `romfs_marker`); `Nuts/Script` holds the AngelScript sources and their caches.
- Both versions have 32,102 shaders (vertex 5,080, pixel 24,770, compute 2,171, geometry 81). The first 1.0.3 build reported 119 pixel shaders losing a bindless `imageBuffer` access. The 1.0.5 development build (chain `5f7235f59db3`, Xcode 27.2) translated all shaders with zero reported losses. One slice-writing geometry shader uses reflection instead of a separate Metal library.
- The 1.0.5 Mac host prebuilt 3,105 entries from the existing 1.0.0 prewarm seed list with zero failures. The separate offline pipeline archive (`pso_offline.py`) failed on the earlier `ccd834e0` bring-up (`applegpu-nt: error: cannot find private metadata at offset '8'`). The shared tool was fixed after that run ([Specialized second functions in the offline pipeline archive](../../../docs/reference/shaders.md#specialized-second-functions-in-the-offline-pipeline-archive)). A fresh offline archive build for this game remains unverified.

## Input

- Two players, split screen. Play Local's Join is the game's own lobby: a press on player 2's npad joins, no controller applet was opened. The log shows the supported npads set to `0x1ff` (No1–No8 and Handheld), then `0x7`. Each Mac controller is its own player, or the keyboard is player 1 with `DM_KBD_PLAYER=own` and the first controller player 2.
- Verified on 2026-11-21 on macOS 27.2.1 (M5 Max) with two physical controllers: both join, pick characters, and move in split screen in the opening area and The Shed's first room. The earlier bring-up drove player 2 with a local `DM_CTL` extension (`p2 <keys>`), not part of this profile.

## Mac routes

- First start: A at the title, A through the setup pages, B (disable usage sharing) → main menu. Play Local → New Game (or Continue) → player 2 presses A to join → A (Proceed) → character select: player 1 left, player 2 right, both A. The opening cutscenes end in The Shed's first room.
- Later starts skip the setup pages (the save keeps them).

## Open

- Opening-cutscene pacing remains open. On `ae6bc43` (M5 Max, sound on) four drain events each held the game's acquire for one more tick (~16.7 ms). The 1.0.5 M6 run also logged display-link drains and occasional long frames in the opening with sound on. The audio callbacks logged no underruns. A sound-off comparison on the same build has yet to be made.
- Play past The Shed's first room.
- iPhone and iPhone-sized alias layout (`DM_ALIAS_SIZE=0x118000000`): not tested; Mac runs used the Mac's 64 GB alias region.
