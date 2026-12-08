# TowerFall (`0100A1C00359C000`)

Switch update 1.4.1.6 (`v262144`), Nintendo SDK 7.3.2, MonoGame on NVN. The host reports NVN API 53.311. The game uses XACT sound banks through the SDK audio renderer. The profile loads `main` and `sdk`. Its `sdk` build matches Super Mario Odyssey 1.4.1. [TowerFall profile](game.tsv) · [Super Mario Odyssey](../0100000000010000/README.md)

## Mac verification

The development build booted from a fresh save and reached the first wave of Sacred Ground on Normal in solo Quest mode. The HUD-enabled window showed the level, player, and enemies. The host logged zero runtime `[RED]` lines and produced non-silent stereo audio.

On an M6 Mac mini running macOS 27.2.1, Metal reported 602 on-screen presents in 10 seconds (**60.2 fps**) during the first wave with the player standing still. The median interval on screen was 16.67 ms at the game's native frame rate. The first entry into the arena had a 131 ms frame, including 129 ms spent loading a shader library and building a pipeline. The game presented a 1280×720 image. Resident memory held near 970 MB from arena entry to the end of the run.

On an M2 Pro, 19 minutes of play from a save with progress, up to a boss fight (68,100 frames), ran at 60 fps with sound: frame p50 16.67 ms, p95 16.78 ms, GPU 0.19 ms, with 5 frames of 25.7–40.6 ms, two of them while new pipelines compiled in play; about 1.0 GB resident, 0.58 GB of Metal allocations and 27% of one core, and no `[RED]` line. A fresh save reaches the title screen (its `PRESS` prompt) 5 s after launch and, by the route below, the first trial, where the archer runs, jumps and shoots at 60 fps (frame p50 16.67 ms, p95 16.89 ms, GPU 0.3–0.9 ms over the last 300 frames of the route).

The first run recorded 164 audio underruns, totaling 410 ms of zero-padding, while navigating the menus. The measured gameplay window and a second menu boot had zero underruns. The cause of the first run's intermittent stalls is unknown.

To reproduce, enter **Co-op → Quest**, confirm the first archer with A, press +, then select **Sacred Ground → Normal**. Press A on the controls card and again on the level title to start the first wave.

[`smoke.tsv`](smoke.tsv) is a second route from a fresh save: the auto-save notice and the title take the first A; the main menu opens on VERSUS, where Right takes CO-OP and Down TRIALS; A again takes the archer select (P1 the Vigilante Thief), SACRED GROUND, the controls popup and the level card, and play from about 34 s after the first frame. The route goes on with a walk to the right, a jump and two shots (`DM_KEYS="18:A,21:Right,24:Down,27:A,30:A,33:A,36:A,39:A"` reaches the trial; seconds from the host's start).

## What it needs

The standard host and rewriter run the game with the surveyed profile values. The NPDM declares zero system resource and the game uses a 3.14 GB heap. The rewriter recognizes the existing SDK address-region functions by their fingerprints.

[`game.tsv`](game.tsv) sets `mem_used` to `0x5B00000` (91 MB): the rewritten modules are 87 MiB together, more than the 64 MB of used memory the host assumes by default. The heap is the application pool less this figure, so the key gives a heap close to the console's (3,194 MiB, against 3,221 MiB on the default): [Heap sized from the application pool less used memory](../../../docs/reference/memory.md#heap-sized-from-the-application-pool-less-used-memory).

All four shaders compiled for Mac. The stock effect in `main` supplies one vertex and one pixel shader. `Content/Misc/NX/LightingEffect.xnb` and `Content/Misc/NX/ScreenEffects.xnb` each supply one pixel shader. The existing MonoGame effect reader extracts all four: they are MonoGame effects (MGFX version 8, profile 0x28), and the two in `main` are the game's one vertex / pixel pair (there are no padding pairs): [MGFX effects in MonoGame XNB files](../../../docs/reference/shaders.md#mgfx-effects-in-monogame-xnb-files).

The profile's prewarm list ([`pso_manifest.tsv`](pso_manifest.tsv.gz)) holds the 6 render pipelines the 19 minutes above built on the spot (4 bases). The app bundles a pipeline archive of them, made at build time: at launch the title's 6 pipelines are prepared in 0.05 s before the first frame, none compiled.

## Rendering

- The game renders at 1280x720 into a swap chain of 2 textures (present interval 1, a 60 Hz tick), with the window origin lower left (GL). Its textures are written by the CPU at load (`WriteTexels`; 2048x4096 RGBA8 atlases among them).
- The log's `same-target continuation refused (depth)` lines are informational (at most 8 a run): the game changes the depth target of an open pass there, so the host ends that pass and opens the next on the new targets.

## Audio

- The audio renderer runs at 48 kHz with 128 voices and 6 mix buffers on the host's CPU renderer: 0.06 ms a frame in the play above, no underrun after the first seconds.
- SDK 7.3.2 numbers its DSP commands as SDK 8 does. The host's rule for SDK 8 covers it: the log's `audren: no command with ID 0x13 in the command list; the only 0x148-byte command is ID 0x10, taking it as DeviceSink` is that rule at work, not a fault: [SDK 8: command IDs numbered differently](../../../docs/reference/audio.md#sdk-8-command-ids-numbered-differently).

## Input

- Played with a Pro Controller (player 1). The keyboard and the virtual gamepad were not tried. A jumps and X shoots, as the routes above show.

## Found on this game

No host or tool change was needed. The game runs on mechanisms found on other games: MonoGame's effects ([Celeste](../01002B30028F6000/README.md)) and the command numbering the host first met as SDK 8's ([The Legend of Zelda: Link's Awakening](../01006BB00C6F0000/README.md)).

## Open

- Validation covers update 1.4.1.6 on the Mac through the first Quest wave and 19 minutes of play to a boss fight. What that play reached and the first trial are all that was tried: the other trials, the quest and the versus modes were not. The base build, multiplayer, and iOS remain untested.
- `mem_used` was added after that play, which ran on the default used memory. The profile as committed was built and launched on a fresh save: the heap it gives is the 3.12 GB of the log, and the route above plays to the first trial with no red line. Its value is the rewritten modules plus 4 MB, the other profiles' rule, not a console measurement.
- Sound was judged by ear in that play; no capture was analysed.
