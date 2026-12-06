# TowerFall (`0100A1C00359C000`)

Update 1.4.1.6 (v262144), SDK 7.3.2. MonoGame for the Switch: MonoGame's and the game's C# compiled to C++ by Sickhead's BRUTE into `main`, XACT sound (`.xgs`, `.xsb` and `.xwb` in `Content/Music/Win`) and 837 `.wav` files through the audio renderer, on NVN (API 53.311). The RomFS holds the game in `Content` and the Dark World expansion in `DarkWorldContent` (489 Ogmo `.oel` levels among them). Modules `main` and `sdk` only; `sdk` is the same build as Slay the Spire's ([010026300BA4A000](../010026300BA4A000/README.md)). Brought up with no host or tool change.

On the Mac: the title and 19 minutes of play from a save with progress, up to a boss fight (68,100 frames), at 60 fps with sound (frame p50 16.67 ms, p95 16.78 ms, GPU 0.19 ms; 5 frames of 25.7–40.6 ms, two of them while new pipelines compiled in play), no red line; about 1.0 GB resident, 0.58 GB of Metal allocations and 27% of one core. A fresh save reaches the title screen (its `PRESS` prompt) 5 s after launch and, by the route below, the first trial, where the archer runs, jumps and shoots at 60 fps (frame p50 16.67 ms, p95 16.89 ms, GPU 0.3–0.9 ms over the last 300 frames of the route). Not run on the iPhone.

## What it needs

The provisional profile's guesses held; one key was added after the play above (`mem_used`, the last row).

| Setting | Where | Why |
|---|---|---|
| `sys_resource 0x0` | [`game.tsv`](game.tsv) | the NPDM declares no system resource, so `IsVirtualAddressMemoryEnabled` is false, as on Horizon: no virtual address memory. The SDK sizes the heap as the application pool − used memory and the game allocates from it |
| 4 GB layout: `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000` | `game.tsv` | 256 MB in front + 256 MB alias region + 256 MB stack region + 3.25 GB heap region |
| `mem_used 0x5B00000` (91 MB) | `game.tsv` | the rewritten modules are 87 MiB together, more than the default 64 MB of used memory. The heap is the pool less this figure, so the key gives a heap close to hardware's (3,194 MiB; the play above ran on the default, 3,221 MiB): [Heap sized from the application pool less used memory](../../../docs/reference/memory.md#heap-sized-from-the-application-pool-less-used-memory) |
| `shader_groups /Content/=content /DarkWorldContent/=darkworldcontent` | `game.tsv` | the MonoGame effects; see [Shaders](#shaders) |

No `pad_layout`: the virtual gamepad starts in the 2D layout (the default). No `patches.py`: the rewriter needs no cut.

## Shaders

- **Current:** 4 (3 pixel, 1 vertex) in MonoGame effects (MGFX version 8, profile 0x28): one pixel shader each in `Content/Misc/NX/LightingEffect.xnb` and `Content/Misc/NX/ScreenEffects.xnb`, and SpriteBatch's built-in effect in `main` (one vertex and one pixel shader), read by `shader_split.py` (`mgfx_effect`): [MGFX effects in MonoGame XNB files](../../../docs/reference/shaders.md#mgfx-effects-in-monogame-xnb-files). The two in `main` are the game's one vertex / pixel pair (there are no padding pairs).
- Every binding decodes. The app bundles a pipeline archive of the prewarm list's 6 pipelines (4 bases), made at build time; at launch the title's 6 pipelines are prepared in 0.05 s before the first frame, none compiled.

## Rendering

- The game renders at 1280x720 into a swap chain of 2 textures (present interval 1, a 60 Hz tick), with the window origin lower left (GL). Its textures are written by the CPU at load (`WriteTexels`; 2048x4096 RGBA8 atlases among them).
- The log's `same-target continuation refused (depth)` lines are informational (at most 8 a run): the game changes the depth target of an open pass there, so the host ends that pass and opens the next on the new targets.

## Audio

- The audio renderer runs at 48 kHz with 128 voices and 6 mix buffers on the host's CPU renderer: 0.06 ms a frame, no underrun after the first seconds. 11,502 of its first 12,000 frames were not silent.
- SDK 7.3.2 numbers its DSP commands as SDK 8 does (the first list `4×6 11×1 16×1 21×1`, and DeviceSink is ID 0x10). The host's rule for SDK 8 covers it: the log's `audren: no command with ID 0x13 in the command list; the only 0x148-byte command is ID 0x10, taking it as DeviceSink` is that rule at work, not a fault: [SDK 8: command IDs numbered differently](../../../docs/reference/audio.md#sdk-8-command-ids-numbered-differently).

## Input

- Played with a Pro Controller (player 1). The keyboard and the virtual gamepad were not tried. A jumps and X shoots, as the route below shows.

## Mac routes

- A fresh save reaches the first trial with `DM_KEYS="18:A,21:Right,24:Down,27:A,30:A,33:A,36:A,39:A"` (seconds from the host's start): the auto-save notice and the title take the first A; the main menu opens on VERSUS, where Right takes CO-OP and Down TRIALS; A again takes the archer select (P1 the Vigilante Thief), SACRED GROUND, the controls popup and the level card, and play from about 34 s after the first frame. [`smoke.tsv`](smoke.tsv) goes on with a walk to the right, a jump and two shots.
- The play above was by hand, from a save with progress.
- The prewarm list ([`pso_manifest.tsv`](pso_manifest.tsv.gz)) is the 6 render pipelines built on the spot in the play above; the route's 5 are among them.

## Found on this game

No host or tool change was needed. The game runs on mechanisms found on other games: MonoGame's effects ([Celeste](../01002B30028F6000/README.md)) and the command numbering the host first met as SDK 8's ([The Legend of Zelda: Link's Awakening](../01006BB00C6F0000/README.md)).

## Open

- Not run on the iPhone.
- `mem_used` was added after the play above, which ran with the default used memory. The profile as committed was built and launched on a fresh save: the heap it gives is the 3.12 GB of the log, and the route below plays to the first trial with no red line. Its value is the rewritten modules plus 4 MB, the other profiles' rule, not a console measurement.
- Only update 1.4.1.6 was built; the base game (v0) alone was not.
- What the play above reached and the first trial are all that was tried: the other trials, the quest and the versus modes were not. Sound was judged by ear in that play; no capture was analysed.
