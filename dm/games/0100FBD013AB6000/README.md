# SnowRunner (`0100FBD013AB6000`)

Nintendo Switch update 1.0.42 (`v2490368`) uses Saber Interactive's engine, Nintendo SDK 10.4.1, NVN, and Havok. The host loads `main` and `sdk`. The game sets NVN depth to near = 0. Its NPDM declares 8 MiB of system resource. The Mac boot measured a 3.14 GiB heap request, which fits the profile's 3.25 GiB heap region.

## Mac validation

On an Apple M6 with macOS 27.2.1 and Xcode 27.2, the registered profile reached the title and rendered the opening Michigan scene without shader-load or pipeline errors. On first launch, decline the agreement to continue offline, then choose New Game, New Campaign, and a save slot. Press X on the Michigan welcome panel to enter the opening scene.

The NSP script's `--platform mac` mode builds the development host and shader library. All 4,956 stages are generated from the user's RomFS. The 43 supplied DLC packages contain licence records. DLC and online features await testing.

## Frame rate

The stationary truck in the opening Watchtower tutorial averaged 30.0 game fps over 10 steady seconds on the M6 Mac. The host counted 300 frames with a 33.37 ms median and 34.36 ms at the 95th percentile. An earlier 10-second sample in the same scene averaged 29.1 fps and included a 339 ms hitch. The game requested two display ticks per frame, with 1920 × 1080 game output and a 1280 × 720 Mac drawable. FPS comes from the host's game-frame counter. Metal returned no positive on-screen timestamps in the measured windows.

## Found on this game

- [Saber's shader caches in padded ZIP archives](../../../docs/reference/shaders.md#sabers-shader-caches-in-padded-zip-archives)
- [More than 64 bindings in one shader](../../../docs/reference/shaders.md#more-than-64-bindings-in-one-shader)
- [Single-stage programs paired with a cover](../../../docs/reference/shaders.md#single-stage-programs-paired-with-a-cover)

## Open

- Later gameplay, save resumption and the base release await validation.
- Final Mac and iOS builds and iPhone testing were skipped.
