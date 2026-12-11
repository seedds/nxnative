# Atari 50: The Anniversary Celebration (`010099801870E000`)

The [profile](game.tsv) registers Switch update 1.0.11 (`v720896`). Digital Eclipse's Bakesale Engine draws with NVN from Nintendo SDK 20.5.14. The standard rewriter processes `main`, the GLSLC compiler in `subsdk1`, `sdk` and the 17 emulator modules registered by the RomFS NRR.

## Build and boot

The 14 RIFF shader files in `assets/shaders/` contain GLSL. The [standard GLSLC boot capture](../../../docs/reference/shaders.md#built-in-shaders-compiled-with-the-games-own-glslc) collected 14 compiler outputs. All 28 stages compiled for Metal. The run through arcade Asteroids produced the same outputs byte for byte.

The NPDM declares zero system resource. The game's 3.14 GiB startup heap fits the host's 3.25 GiB heap region.

## Mac testing

Two fresh-save runs passed the opening, showed the timeline and game library, and loaded the Asteroids NRO for a live one-player arcade round. All three local DLC packs mounted. Both runs exited cleanly without `[RED]` lines or reported audio underruns.

Run the command printed by the [NSP build script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`. From the timeline, press Y for the game library, ZR to jump to Arcade, Right for Asteroids, then A to select and A to play. Plus starts a one-player round.

The first run logged three gaps of 1.43 to 3.20 seconds between submissions around the start of the round and while it was idle. The cause was undetermined. The gaps did not recur on a scripted rerun with screenshots deferred until after the FPS sample.

The standalone base version, save reload, other included titles, DLC gameplay and iOS device behavior are unverified. Final Mac app and iOS IPA builds were skipped.

## Frame rate

Measured in a window on an Apple M6 Mac mini (16 GB, macOS 27.2.1, Xcode 27.2 build 27B52), with audio and the Metal HUD enabled. The game submitted a 1920 × 1080 surface to a 1280 × 720 drawable. The samples count submitted frames on the 60 Hz display link.

| Scene | Sample | Submitted FPS | Frame time p50 / p95 |
|---|---:|---:|---:|
| Game library | 599 frames in 10 s | 59.9 | 16.67 / 16.76 ms |
| Arcade Asteroids, ship idle during a live round | 600 frames in 10 s | 60.0 | 16.66 / 17.01 ms |
