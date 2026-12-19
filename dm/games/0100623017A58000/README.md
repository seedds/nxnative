# Alan Wake Remastered (`0100623017A58000`)

Update 1.0.1 (`v65536`), Nintendo SDK 13.3.0, Remedy's engine on NVN with Havok and FMOD. The [profile](game.tsv) loads `main` and `sdk`. The NPDM declares no system resource. The game needs no cuts in `main`.

## Found on this game

- [Remedy RFX effects and RMDP archives](../../../docs/reference/shaders.md#remedy-rfx-effects-and-rmdp-archives) (resolved). The original split found no shaders in the 75 effects under `shaders/build/switch`. Of those, 74 contain 48,918 programs, each with two length words matching the following code and control sections. The 43-byte `CopyVideoMemory.shaderbin` declares zero entries. The split found 603 distinct vertex, 1,658 pixel and 4 compute shaders. All 341 shader keys in the 1.0.1 prewarm captures are present. The existing list also includes 1.0.0 captures with 103 keys absent from this update.
- During the first split, the worker scanning the 8.9 GB `data/ep999-000.rmdp` reached an 8.4 GB physical footprint. A sample showed repeated byte searches. The run was stopped at 3 minutes 19 seconds. The chunked scan found no shaders there, and the full 405-file split completed in 48 seconds on Apple M6 with the files on S790.

## Mac verification

On an Apple M6 running macOS 27.2.1, all 2,265 Mac shader libraries built. The game requested a 3.14 GiB heap in the 3.25 GiB heap region. It selected near depth zero, so the profile sets `depth_mode zero` for offline pipeline preparation. The first boot compiled 274 bases at runtime with the default prebuild setting. With the matching depth mode and a warm archive, all 325 applicable render pipelines loaded with no failures.

From a fresh save, press A at the title, choose **New Game** and **Easy**, then press B to show the skip prompt and B again to skip the opening movie. Episode 1 saved a checkpoint and reached the camera tutorial on the road to the lighthouse. The host logged no red lines or unimplemented calls.

Before the frame-rate change, standing still on that road with audio and the Metal HUD enabled, the visible 1920 × 1080 window averaged **29.6 displayed FPS** against the game's 30 FPS target. Between captures, frames 3700–4169 gave 470 Metal presentation intervals over 15.884 seconds with no drops. Median frame time was 33.33 ms and p95 was 41.67 ms. Nine intervals lasted at least 50 ms. The longest was 83.33 ms, with 92 ms of frame-thread CPU time and 8.8 ms of GPU time on that frame. The reason for these occasional long frames is unknown.

## Frame rate

The default is **60 FPS**. Choose **30 FPS** in the player's Frame rate setting (`DM_FPS_TARGET=30`) for the original rate. The game initializes its NVN window with present interval 2. [Display mode](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode) lets the host present every tick at 60 Hz or every second tick at 30 FPS. This choice belongs in the game profile because interval 2 alone cannot tell the host whether a game advances by time or by frame count. It needs no instruction patch, engine hook or build-specific address.

Both runs used Continue Game with copies of the same Episode 1 save. The opening movie showed the same sequence of shots, with a small offset between runs. From the first rendered road scene, the camera approached Alan at the same pace at 2, 5 and 7.5 seconds. The light and tutorial prompt were visible at 10 seconds in both runs. The corresponding change in render-target stores came at 8.12 seconds at 60 FPS and 8.08 seconds at 30 FPS.

On the same M6 at 1920 × 1080, standing still 14–24 seconds into the scene with no captures during measurement, Metal showed **60.0 FPS** by default (600 frames in 10.000 seconds, no drops, p95 16.67 ms) and **29.8 FPS** at the 30 FPS setting (299 frames in 10.033 seconds, one drop). Process CPU use rose from 94% to 173% of one core and GPU time from 223 to 401 ms per second.

## Open

Movement, combat, later scenes, the base version and iOS are unverified.

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports a short check on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main`: **60 fps** in the menu and intro and **38–55 fps** on the bridge (CPU-limited). Longer play remains untested.
