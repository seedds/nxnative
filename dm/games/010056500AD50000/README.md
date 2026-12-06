# Rogue Legacy (`010056500AD50000`)

Base game 1.0.1 (v65536), SDK 5.4.0, NVN API 53.209. Cellar Door Games' C# game on MonoGame 3.0 (`Microsoft.Xna.Framework`, `MonoGame.Framework, Version=3.0.0.0` in the XNB files) compiled into `main`, XACT sound banks (`Content/Audio`: one `.xgs`, two `.xsb`, two `.xwb`) through the audio renderer, on NVN. Modules `main` and `sdk` only.

On the Mac: from a save with progress, 1 hour 52 minutes of play by hand (heirs in the castle, the Manor between them), 402,300 frames at 60 fps (frame p50 16.67 ms, p95 16.79 ms, GPU 0.4 ms), the audio renderer running throughout with no underrun, no red line and no unimplemented call; about 2.0 GB resident and 1.6 GB of Metal allocations. That session had 651 frames over 20 ms, 515 of them 50 ms and more, each on entering a room: see [Long frames on entering rooms](#long-frames-on-entering-rooms). Not run on the iPhone yet.

## What it needs

The provisional profile's guesses held: no key needed changing, and no host or tool change was needed.

| Setting | Where | Why |
|---|---|---|
| `sys_resource 0x0` | [`game.tsv`](game.tsv) | the NPDM declares no system resource, so `IsVirtualAddressMemoryEnabled` is false, as on Horizon: no virtual address memory |
| 4 GB layout: `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000` | `game.tsv` | 256 MB in front + 256 MB alias region + 256 MB stack region + 3.25 GB heap region |
| no `mem_used` | `game.tsv` | the rewritten modules are 58.5 MiB, under the default 64 MB of used memory, so the heap stays the application pool less that default: [Heap sized from the application pool less used memory](../../../docs/reference/memory.md#heap-sized-from-the-application-pool-less-used-memory) |
| `shader_groups /Content/=content /Resources/=resources` | `game.tsv` | the MonoGame effects; see [Shaders](#shaders) |

No `pad_layout`: the virtual gamepad starts in the 2D layout (the default). No `patches.py`: the rewriter needs no cut.

## Shaders

- **Current:** 70, in MonoGame effects of MGFX version 5, read by `shader_split.py` (`mgfx_effect`): [MGFX version 5 effects (MonoGame 3.0)](../../../docs/reference/shaders.md#mgfx-version-5-effects-monogame-30). 48 are from MonoGame's stock effects in `Resources/*.dx11.mgfxo` (30 vertex, 18 pixel) and 22 from the game's 14 effects under `Content/Shaders` (19 pixel, 3 vertex); 33 are paired as two-stage programs.
- The XNB files are platform `w`, version 5, uncompressed.

## Rendering

- The window origin is lower left (GL), and the window textures are 1280x720, three in the swap chain.
- The play above was fullscreen on a variable-refresh 120 Hz screen, with the present upscale (MetalFX, 1280x720 → 2560x1440) set in the launcher.

## Audio

- XACT: the renderer at 48 kHz with 256 voices, 8 mix buffers and 1 submix. SDK 5.4.0's DeviceSink is taken as SDK 5's: [SDK 5: a startup list that walks in two layouts, and a 0x138-byte DeviceSink](../../../docs/reference/audio.md#sdk-5-a-startup-list-that-walks-in-two-layouts-and-a-0x138-byte-devicesink).

## Mac routes

- A fresh save: the opening cutscene (a knight running through a rainy night) to about 20 s after the first frame, then the prologue in the castle (sepia, with the credits rolling until about 85 s), where the knight waits for the stick. `DM_KEYS="26:LRight~2.0,30:A,33:B,35:LRight~2.0,39:A,42:B,44:LLeft~1.0,47:A"` (seconds from the host's start) has it walk and jump (B) there; [`smoke.tsv`](smoke.tsv) is that route.
- From a save with progress: the game boots straight into CHOOSE YOUR HEIR. A opens the Confirm dialog and A again takes the heir into the Manor, where A on a node buys an upgrade; B leaves the Manor for the courtyard. Hold right about 6 s to the gate, where an arrow prompt stands over Charon: Up asks "Give Charon all of your money and enter the castle?" and A confirms it.
- The prewarm list ([`pso_manifest.tsv`](pso_manifest.tsv.gz)) is the 17 render pipelines built on the spot in the play above.

## Found on this game

Nothing new: the game runs on the entries linked above, MonoGame's MGFX version 5 effects and SDK 5's audio command list.

## Open

- Not run on the iPhone.
- Only 1.0.1 was built.

### Long frames on entering rooms

- **Measured in the play above.** 515 frames took 50 ms or more: 384 of 80–99 ms, 35 of 150–159 ms and 69 of 210–239 ms, each a single frame. The time is the game's own frame work: the present takes under 1 ms, and no pipeline, texture upload or present-queue wait is in these frames.
- **Cause: the game's own code.** A scripted run that enters the castle from the gate has one frame of 220 ms as the heir walks in, and thread dumps taken 50, 110, 170 and 215 ms into it each find the game's main thread in the same routine of its MonoGame build (`main+0x1ca00`, next to the names `saveslot` and `StorageContainer.NX.cpp`), in another call. The routine allocates 10 MiB and clears all of it two bytes per loop iteration, and that entry runs it four or five times in one frame. Its loop's own instructions, run in a test program on the Mac, take 21.5 ms for the 10 MiB on a performance core and 30–68 ms on an efficiency core.
- **Why the play above was slower than a window.** It was fullscreen on a variable-refresh 120 Hz screen, and there the host's threads ran on efficiency cores: the acquire thread at 1.1 GHz, 1–3 % of the process's CPU time on performance cores and 0.5–0.9 mJ of CPU energy a frame, where a scripted run in a window had 3.0 GHz, 97 % and 4.4–5.1 mJ. The present thread declared 3–8 ms of computation for a 16.67 ms period there, against 1 ms in the window. The same game code takes about three times longer there.
- Not shown: which loads make up each room entry in the play above, and what keeps a fullscreen session on efficiency cores. Nothing in the host adds to these frames, and no host change was made for them: a long load kept on performance cores would cut it to a third, at the energy cost a windowed run shows.
