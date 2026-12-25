# Unravel TWO (`0100E5D00CC0C000`)

Update 1.0.1 (`v65536`), Nintendo SDK 6.4.0, PhyreEngine on NVN 53.310, FMOD audio. The [profile](game.tsv) loads `main`, the movie module (`subsdk0`) and `sdk`. The game uses precompiled shaders and boots without the GLSLC module (`subsdk1`).

## What it needs

The game requests a 2.98 GiB heap. The 3.75 GiB reservation leaves a 3 GiB heap with the profile's 256 MiB alias and 256 MiB stack regions. The NPDM declares no system resource.

## Frame rate

**Current: 60 fps by default, with 30 and 120 fps options.** The game sets NVN present interval 2 (30 fps) on its own while stepping simulation from elapsed time. The profile sets `present_interval display`, `fps_target 60`, and `fps_max 120` using the existing host path ([A present interval that is the game's only limit](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode), [120 fps without an engine limiter](../../../docs/reference/frame-rate.md#120-fps-without-an-engine-limiter-the-host-writes)). Selecting **30 fps** (`DM_FPS_TARGET=30`) restores the original two-tick cadence; **120 fps** (`DM_FPS_TARGET=120`) requires a 120 Hz display.

Verified on Apple M4 (16 GB, macOS 27.3, 120 Hz display, stock resolution, windowed with audio) in Foreign Shore (loaded via **Save slot 1 → Continue game**), with a scripted 2.0 s `LRight` walk from the same checkpoint beside the suitcase at all three targets:

- **Speed parity:** before/after screenshots matched position and tether length identically across 30, 60, and 120 fps (1.0× real-time speed).
- **30 fps (`DM_FPS_TARGET=30`):** 30.0 fps (`F1800`: 300/300 shown, 0 dropped, frame interval p99 33.46 ms, submit CPU 2.27 ms, CPU energy 0.16 W; one boot-time 1,304 MiB residency commit `[RED]` of 107.3 ms, 0 gameplay `[RED]` lines).
- **60 fps (`DM_FPS_TARGET=60`):** 60.0 fps (`F3300`: 300/300 shown, 0 dropped, on-screen p99 16.67 ms, frame interval p99 16.76 ms, submit CPU 1.58 ms, CPU energy 0.39 W, 0 `[RED]` lines).
- **120 fps (`DM_FPS_TARGET=120`):** 120.0 fps (`F5400`–`F6000`: 900/900 shown, 0 dropped, on-screen p99 8.33 ms, frame interval p99 8.41 ms, submit CPU 0.87–0.94 ms, CPU energy 0.94–1.06 W, 0 `[RED]` lines).

## Found on this game

- [Phyre effects in split KIT archives](../../../docs/reference/shaders.md#phyre-effects-in-split-kit-archives) (resolved). The shared reader handles `NVNKits/Data.kit` and its twelve numbered parts. All 2,629 shaders compiled on Mac. The existing prewarm list built 1,770 render and 142 compute pipelines with zero failures.

## Mac verification

On Apple M6, macOS 27.2.1, at 1920 × 1080 with audio and the Metal HUD enabled, the title averaged **29.9 displayed FPS** over 150 Metal presentation intervals (5.017 seconds, frames 445–594).

Press J (A) at the title to open the first-run EA agreement. After acceptance the game plays the opening movie and loads the shore. A second launch loaded the same save through **Save slot 1** and **Continue game**.

Standing still beside the suitcase in Foreign Shore after the opening cinematic, the game averaged **30.0 displayed FPS**. Metal recorded 299 presentation intervals in 9.967 seconds with no drops (median 33.33 ms, p95 41.67 ms). The window stayed visible for this sample on Continue.

Both runs logged one slow Metal residency commit on the NVN replay thread when the level loaded. Adding one 1,304 MiB allocation took 205 ms on a fresh save and 267 ms on Continue. The corresponding frames took 265 and 382 ms. Both loads completed.

## Open

Later levels, co-op, the base version and iOS are unverified.
