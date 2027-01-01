# Into The Breach (`010057D00B612000`)

The [profile](game.tsv) registers Switch update 1.2.88 (`v589824`). Subset Games' engine uses NVN from Nintendo SDK 13.3.5, FMOD and Lua scripts. The standard rewriter processes `main` and `sdk`.

## Build and boot

The shader split found five GLSLC stages in `/shaders/`. Both vertex stages and all three fragment stages compiled for Metal with every resource binding slot decoded. The profile sets the near-zero depth mode observed at boot for offline pipeline builds.

The NPDM declares zero system resource, and the game requested a 3.14 GiB heap inside the host's 3.25 GiB heap region. The Mac used its standard 64 GiB alias and 2 GiB stack regions.

## Mac testing

The development host booted to the title screen from a clean save, created the Alpha profile, started a Rift Walkers run and entered the Combat Simulation on Archive. The simulation completed its opening enemy turn and displayed the Power Grid tutorial. The test logged zero `[RED]` lines and zero underruns in 42,000 reported audio callbacks, wrote the save and exited cleanly.

Run the command printed by the [NSP build script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`. Press `J` (A) to confirm, Return (Plus) to start from squad selection, `W`, `A`, `S` and `D` to move the map cursor, and `U` (X) to start the simulation when prompted.

Save reload, later missions, the standalone base game and iOS device behavior are unverified. The final Mac app and iOS IPA builds were skipped.

## Frame rate

Measured on an Apple M6 Mac mini (16 GB, macOS 27.2.1, Xcode 27.2 build 27B52) with audio and the Metal HUD enabled. The game submitted a 1920 × 1080 surface to a 1280 × 720 drawable and requested one refresh per frame on a 60 Hz display link. FPS counts submitted frames. Metal did not provide on-screen presentation timestamps for these samples.

| Scene | Sample | Submitted FPS | Frame time p50 / p95 |
|---|---:|---:|---:|
| Title menu | 596 frames in 10 s | 59.6 | 16.67 / 16.78 ms |
| Combat Simulation, idle at the Power Grid tutorial | 600 frames in 10 s | 60.0 | 16.67 / 16.77 ms |
