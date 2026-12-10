# TowerFall (`0100A1C00359C000`)

Switch update 1.4.1.6 (`v262144`), Nintendo SDK 7.3.2, MonoGame on NVN. The host reports NVN API 53.311. The game uses XACT sound banks through the SDK audio renderer. The profile loads `main` and `sdk`. Its `sdk` build matches Super Mario Odyssey 1.4.1. [TowerFall profile](game.tsv) · [Super Mario Odyssey](../0100000000010000/README.md)

## Mac verification

The development build booted from a fresh save and reached the first wave of Sacred Ground on Normal in solo Quest mode. The HUD-enabled window showed the level, player, and enemies. The host logged zero runtime `[RED]` lines and produced non-silent stereo audio.

On an M6 Mac mini running macOS 27.2.1, Metal reported 602 on-screen presents in 10 seconds (**60.2 fps**) during the first wave with the player standing still. The median interval on screen was 16.67 ms at the game's native frame rate. The first entry into the arena had a 131 ms frame, including 129 ms spent loading a shader library and building a pipeline. The game presented a 1280×720 image. Resident memory held near 970 MB from arena entry to the end of the run.

The first run recorded 164 audio underruns, totaling 410 ms of zero-padding, while navigating the menus. The measured gameplay window and a second menu boot had zero underruns. The cause of the first run's intermittent stalls is unknown.

To reproduce, enter **Co-op → Quest**, confirm the first archer with A, press +, then select **Sacred Ground → Normal**. Press A on the controls card and again on the level title to start the first wave.

## What it needs

The standard host and rewriter run the game with the surveyed profile values. The NPDM declares zero system resource and the game uses a 3.14 GB heap. The rewriter recognizes the existing SDK address-region functions by their fingerprints.

All four shaders compiled for Mac. The stock effect in `main` supplies one vertex and one pixel shader. `Content/Misc/NX/LightingEffect.xnb` and `Content/Misc/NX/ScreenEffects.xnb` each supply one pixel shader. The existing MonoGame effect reader extracts all four.

## Frame rate

- **Current: 60 fps** as on the Switch, with **30 fps** and, on a screen that shows 120 Hz, **120 fps** as the player's **Frame rate** choice; 60 is the default. The game turns MonoGame's fixed time step off (its constructor calls `IsFixedTimeStep`'s setter with false at `main+0x92c900`, so `Game.Tick` at `main+0x8381c` sets the game time from the time each frame took) and sets no other limit: its present interval is all that paces it. `present_interval display` presents one frame a tick, and the 30 and 60 caps are applied by the present interval alone ([A present interval that is the game's only limit, in display mode](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode)). The profile names no address, so the setting holds for every build.
- **120 fps** needs no engine limiter ([120 fps without an engine limiter the host writes](../../../docs/reference/frame-rate.md#120-fps-without-an-engine-limiter-the-host-writes)): `fps_max 120` lets the choice run the host's 120 fps path, whose holds pace the screen alone. `fps_hold off`: the game's time follows the clock, so a late frame is shown at the next refresh instead of the rate stepping down to 60.
- **Speed (2026-12-09, 1.4.1.6, the first trial from a fresh save, the same presses):** the trial's own timer, on five screenshots taken at the same instants of the route (46.5, 50.5, 56.5, 64.5 and 74.5 s after the first frame), read 2.391, 6.462, 12.429, 20.403, 30.433 at 60 fps and 2.494, 6.559, 12.419, 20.514, 30.655 at 120 fps (two vision models, the same ten values): 28.04 s and 28.16 s of game time over the same 28 s. A game counting frames would have shown about 56 s at 120. Per frame: eight consecutive presented frames captured during a wall slide and eight during a jump at 120 fps were all new states, the first three 1/120 s apart in game time (2.225, 2.233, 2.241), with the archer moved between every pair.
- **Frames (Apple M2 Pro, built-in 120 Hz screen, an idle desktop, the title screen):** at 120 fps p50 8.33 ms, p95 8.42 to 8.43 ms, no frame dropped on screen in the last 900 presents of two runs; at the default p50 16.67 ms, p95 16.82 ms.
- **In play (the first trial, 80 s, windows of 300 frames, on this desktop with its other apps):** at 120 fps p50 8.33 to 8.62 ms, p95 12.3 to 17.5 ms, GPU p50 0.14 to 0.44 ms; 1,191 of 5,328 presents were dropped on screen (679 of them discarded before display), and 1,484 of 4,823 in a second run. At the default p50 16.67 ms, p95 16.8 to 24.5 ms; 58 of 2,085 presents dropped. Display pacing by environment alone (`DM_PRESENT_INTERVAL=display`, `DM_PRESENT_HZ=120`, `DM_PRESENT_LINK=2`) gave the same at 120 fps: p50 8.33 to 8.65 ms, p95 8.7 to 19.9 ms, 954 of 5,051 presents dropped (952 of them discarded). The game's longest frames are its own: 94 to 96 of 20 to 25 ms in each 80 s run, with the GPU at 0.2 to 0.4 ms and no pipeline or texture work; they do not account for all the dropped presents.
- **Late frames:** with a test lag of 25 ms on three frames in a row every 300 presents (`DM_TEST_PRESENT_LAG=300,25,3`), the 120 fps choice with `fps_hold off` never left hold 1 (0 up / 0 down in 5,400 presents); with **Hold frames when late** on it stepped down to 60 after each hitch and returned (3 up / 3 down, 415 presents at hold 2 after the first).
- In play, the environment-only path at 120 fps was judged good, with no issue found.
- Not checked at 120: long sessions, the later trials, versus and quest modes, a 60 Hz or a 144 Hz screen, and the iPhone. Open: in play a fifth to a third of the presents are dropped at 120 fps in these windows (3 % at the default, the same by environment alone, none on the title screen). Whether the 12 to 25 ms frames and the discarded presents come from the game's own code, the host's work in a busy scene or the desktop's other apps was not measured.

## Found on this game

- Resolved: no **120 fps** in the launcher, and `[RED] 120 fps: this main has no engine frame limit the host writes` with `DM_FPS_TARGET=120`: the game has no limiter the host could write and needs none, since it steps by the time each frame took → [120 fps without an engine limiter the host writes](../../../docs/reference/frame-rate.md#120-fps-without-an-engine-limiter-the-host-writes).

## Open

- Validation covers update 1.4.1.6 on Mac through the first Quest wave. The base build, other modes, multiplayer, and iOS remain untested.
