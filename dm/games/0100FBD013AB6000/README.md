# SnowRunner (`0100FBD013AB6000`)

Nintendo Switch update 1.0.42 (`v2490368`) uses Saber Interactive's engine, Nintendo SDK 10.4.1, NVN, and Havok. The host loads `main` and `sdk`. The game sets NVN depth to near = 0. Its NPDM declares 8 MiB of system resource. The Mac boot measured a 3.14 GiB heap request, which fits the profile's 3.25 GiB heap region.

## Mac validation

On an Apple M6 with macOS 27.2.1 and Xcode 27.2, the registered profile reached the title and rendered the opening Michigan scene without shader-load or pipeline errors. On first launch, decline the agreement to continue offline, then choose New Game, New Campaign, and a save slot. Press X on the Michigan welcome panel to enter the opening scene.

The NSP script's `--platform mac` mode builds the development host and shader library. All 4,956 stages are generated from the user's RomFS. The 43 supplied DLC packages contain licence records. DLC and online features await testing.

## Frame rate

The profile targets 60 fps through shared NVN display pacing. The 1.0.42 game requests two display ticks per frame during startup (`main+0x1a771b8`). Its engine clock (`main+0x194ba80`) computes the time since the previous update from `nn::os::GetSystemTick` and clamps the step to `Game.MaximumDeltaTime`. The 1.0.0 executable uses the same elapsed-time clock (`main+0x122d2d0`). The profile applies to derived builds without executable addresses. The launcher's **Frame rate** setting also offers 30 fps (`DM_FPS_TARGET=30`). [Shared NVN display pacing](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode)

With the truck stationary in the Watchtower tutorial on the M6 Mac, the 1.0.42 development host counted 300 frames at the stock interval and 600 at the new default over matching 10-second windows. Median game frame time went from 33.36 ms to 16.68 ms and the 95th percentile from 34.55 ms to 17.37 ms. The engine clock advanced 19.75 s in 19.95 s at 30 fps and 20.08 s in 20.10 s at 60 fps. The game rendered at 1920 × 1080 with a 1280 × 720 Mac drawable. Metal returned no positive on-screen timestamps in these windows.

## Found on this game

- [Saber's shader caches in padded ZIP archives](../../../docs/reference/shaders.md#sabers-shader-caches-in-padded-zip-archives)
- [More than 64 bindings in one shader](../../../docs/reference/shaders.md#more-than-64-bindings-in-one-shader)
- [Single-stage programs paired with a cover](../../../docs/reference/shaders.md#single-stage-programs-paired-with-a-cover)
- [A present interval that is the game's only limit](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode)

## Open

- Later gameplay, save resumption and the base release await validation.
- Final Mac and iOS builds and iPhone testing were skipped.
