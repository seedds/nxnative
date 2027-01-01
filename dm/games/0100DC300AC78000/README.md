# The Messenger (`0100DC300AC78000`)

Switch update 2.0.3 (`v589824`) over the base game. Unity 2017.4.12f1 IL2CPP with FMOD, Nintendo SDK 5.5.0 and NVN 53.209. The Mac host reached playable Ninja Village. Later levels and iOS remain untested.

## Profile

[`game.tsv`](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The NPDM declares no system resource. Unity allocated a 3.14 GiB heap in the 3.25 GiB heap region. No game-specific code patches or frame-rate overrides were needed.

The shader split found 3,530 shaders under `Data` and four in `main`. All 3,534 were ready on Mac. `depth_mode zero` gives offline pipelines the same near plane that Unity selects at runtime.

## Mac check

On Apple M6 with macOS 27.3, the development host loaded the first Ninja Village slot from a copy of an existing save. To repeat, select Play, load that slot and advance the opening dialogue with A. The tested input was `DM_KEYS="f410:Plus,f510:Plus,f610:Plus,f710:A*6/65,f1450:A*44/25"`.

The 65-second run showed the title, save slots, opening scene and the ninja on the dock with the gameplay HUD. At 1920×1080 the last three 300-frame samples each measured 60.0 fps standing still (median frame time 16.66–16.67 ms). The sample spanning the load into the village measured 58.6 fps. No red diagnostics or unimplemented calls appeared.

With an empty pipeline cache, the audio device logged 85 underruns (423 ms of silence) in its first 10 seconds and none in the next 50 seconds. A second boot with the cache populated logged none in the first 10 seconds. The audible effect at startup is unknown.
