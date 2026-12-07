# Fitness Boxing 2: Rhythm & Exercise (`0100073011382000`)

Switch update 1.2.0 (`v393216`), Unity 2019.3.2f1 IL2CPP, FMOD, Nintendo SDK 9.4.1 and NVN 53.313. The shared rewriter handles `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

- The NPDM declares 16 MiB of system resource. In the 15-second startup check the game reserved 3.14 GiB through `nn::mem::StandardAllocator::Initialize`, mapped 1.42 GiB and reached alias +3.31 GiB. The profile provides a 4.375 GiB alias region inside a 5 GiB reservation.
- The game sets NVN near depth to zero. `depth_mode zero` makes the pipeline prebuild use the matching vertex entry point.
- The existing Unity shader split found 10,230 stages, including 190 compute and one geometry shader. All 10,230 compiled for the Mac with Xcode 27.2. The split covered all 89 keys requested during the startup probes.

## Mac validation

On an Apple M6 Mac mini with macOS 27.2.1, three development runs from fresh saves held the L/R instruction screen for 45, 90 and 35 seconds. All three reached the timed tutorial workout at 1920 × 1080 game resolution, with zero crashes, `[RED]` diagnostics or audio underruns. Each measured 60.0 fps at the prompt and during the workout in separate 10-second windows, matching a successful unpatched run. Workout frame time was 16.67 ms at p50 and 16.71–16.73 ms at p95.

Use J (A) at the title and through the instructor's dialogue, then press Q and E together (L and R) when the trainer shows how to grip the Joy-Con. J advances the remaining dialogue into the first timed exercise. The Mac's performance HUD is enabled with `DM_METAL_HUD=1`.

## Renderer cleanup

The original build crashed intermittently at the grip tutorial and after advancing into the workout. In frame 7007 the pool trace tied a renderer's deleting destructor to the free-list write that replaced its virtual table pointer. A culling job then read that exact value. The [shared Unity cleanup fix](../../../docs/reference/threads.md#unity-releases-cached-renderers-before-their-culling-jobs-finish) joins the frame's culling jobs before the first camera-cache trim after rendering. The runtime trace confirmed that order on frames 6800–6803.

## Open

- Physical Joy-Con motion, punch scoring, workout completion, multiplayer and iOS still need validation.
