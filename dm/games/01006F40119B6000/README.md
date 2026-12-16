# Cultist Simulator: Initiate Edition (`01006F40119B6000`)

The [profile](game.tsv) registers the base game 1.0 (`v0`). It uses Unity 2019.3.15f1 IL2CPP, FMOD, Nintendo SDK 10.4.1 and NVN 53.313. The shared rewriter matched the SDK address-region rules. Neither `main` nor the movie module (`subsdk0`) needs a game-specific patch for the opening.

## Memory and graphics

Reservations reached 3.29 GiB of the 4.375 GiB alias region in the first 15 seconds of `nnMain`. The profile matches the game's near-zero NVN depth mode for offline pipelines.

All 663 Mac shaders built on chain `4cb79edd166f`, including 658 from Unity assets and five from `main`. The [prewarm list](pso_manifest.tsv.gz) covers 16 render pipelines from startup through the first hospital shift.

## Mac opening

With a fresh save, press A on **Begin Game**. On the Aspirant board, press A to put **Menial Employment** in **Work**, then Y to start **Another Shift at the Hospital**. The timer completed, Health rose to one, Funds rose to two and Dream unlocked.

With an empty pipeline archive, prewarming took 204 ms and the first 10 seconds of audio included 230 ms of silence from underruns. Subsequent audio reports were clean. Reusing the archive took 11 ms and logged no underruns. All development runs exited cleanly with no runtime `[RED]` lines.

Later play and save reload remain unverified. The final Mac app and iOS builds were skipped. No iOS gameplay was tested.

## Frame rate

The profile defaults to `fps_target 60`. The title requests two vsyncs per frame and the board already uses one. The [shared Unity limiter](../../../docs/reference/frame-rate.md#unitys-vsynccount-and-targetframerate-found-through-the-internal-call-table) finds the active quality level through Unity's internal calls and sets `vSyncCount` to one at the title. The host also presents every vsync. Only the target is game-specific. Use `DM_FPS_TARGET=0` to restore the original pacing.

On an Apple M6 running macOS 27.2.1, the title rose from **30.0 to 60.0 displayed FPS** (seconds 17–22). The Aspirant board averaged **59.9 FPS** with the target and 59.4 with original pacing (seconds 25–32, before screenshot capture). Both runs used a warmed archive, 1920 × 1080 game frames, a visible window, audio and the Metal HUD. With `DM_FPS_TARGET=60` the hospital timer went from 8.7 to 2.7 seconds in six real seconds and Dream unlocked normally.
