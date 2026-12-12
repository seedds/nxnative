# Rogue Legacy (`010056500AD50000`)

The [profile](game.tsv) registers Switch update 1.0.1 (`v65536`) over the base game. It uses MonoGame, XACT sound banks, Nintendo SDK 5.4.0, and NVN API 53.209. The host loads `main` and `sdk`. The SDK build is shared with [Bastion](../010038600B27E000/README.md).

## Profile and shaders

- The NPDM declares no system resource. The game requests a 3.14 GiB heap, which fits in the profile's 3.25 GiB heap region. Its rewritten modules are 58.5 MiB, under the 64 MB of used memory the host assumes by default, so the profile needs no `mem_used`: [Heap sized from the application pool less used memory](../../../docs/reference/memory.md#heap-sized-from-the-application-pool-less-used-memory).
- The standard shader split reads MGFX version 5 effects from `Content/Shaders` and `Resources`. All 70 programs (37 pixel, 33 vertex) built on the Mac with shader chain `0097adfa5125`. The game selects near-zero NVN depth, which the profile also selects for offline pipeline bases. 48 of the 70 are MonoGame's stock effects in `Resources/*.dx11.mgfxo` (30 vertex, 18 pixel) and 22 the game's 14 effects under `Content/Shaders` (19 pixel, 3 vertex); 33 are paired as two-stage programs: [MGFX version 5 effects (MonoGame 3.0)](../../../docs/reference/shaders.md#mgfx-version-5-effects-monogame-30).
- The port uses the existing rewriter, NVN renderer, and SDK 5 audio path without a title-specific patch.
- The profile's prewarm list ([`pso_manifest.tsv`](pso_manifest.tsv.gz)) holds the 17 render pipelines the play below built on the spot.

## Mac validation

From a fresh save, the opening narration leads directly to the castle prologue without input. The smoke run checked the rendered room, the pause menu with **+**, a local save write, and non-silent stereo output from the audio renderer.

Standing still in the prologue on an Apple M6 Mac mini with macOS 27.2.1, the game averaged **58.9 displayed FPS** and submitted **59.6 game frames per second** over 15 seconds. The median display interval was 16.67 ms and p95 was 27.19 ms. The game surface was 1280 × 720, drawn in a 2560 × 1440 Mac window with the Metal HUD enabled. The game requested one tick per frame at 60 Hz. No pipelines were created during the sample.

Both boots reached the prologue without crashes or `[RED]` lines. The first run logged temporary audio underruns with PCM capture enabled. The repeat with capture disabled logged zero underruns. macOS reported the window covered during the repeat's 15-second sample, which measured 59.5 game frames per second.

On an M2 Pro, 1 hour 52 minutes of play by hand from a save with progress (heirs in the castle, the Manor between them; 402,300 frames) ran at 60 fps: frame p50 16.67 ms, p95 16.79 ms, GPU 0.4 ms, the audio renderer running throughout with no underrun, no `[RED]` line and no unimplemented call; about 2.0 GB resident and 1.6 GB of Metal allocations. That session had 651 frames over 20 ms, 515 of them 50 ms and more, each on entering a room: [Long frames on entering rooms](#long-frames-on-entering-rooms). It was fullscreen on a variable-refresh 120 Hz screen, with the present upscale (MetalFX, 1280x720 → 2560x1440) set in the launcher.

[`smoke.tsv`](smoke.tsv) is the prologue route from a fresh save: the opening cutscene (a knight running through a rainy night) to about 20 s after the first frame, then the prologue in the castle (sepia, with the credits rolling until about 85 s), where the knight waits for the stick and then walks and jumps (B) (`DM_KEYS="26:LRight~2.0,30:A,33:B,35:LRight~2.0,39:A,42:B,44:LLeft~1.0,47:A"`, seconds from the host's start).

From a save with progress, the game boots straight into CHOOSE YOUR HEIR. A opens the Confirm dialog and A again takes the heir into the Manor, where A on a node buys an upgrade; B leaves the Manor for the courtyard. Hold right about 6 s to the gate, where an arrow prompt stands over Charon: Up asks "Give Charon all of your money and enter the castle?" and A confirms it.

## Rendering

- The window origin is lower left (GL), and the window textures are 1280x720, three in the swap chain.

## Audio

- XACT: the renderer at 48 kHz with 256 voices, 8 mix buffers and 1 submix. SDK 5.4.0's DeviceSink is taken as SDK 5's: [SDK 5: a startup list that walks in two layouts, and a 0x138-byte DeviceSink](../../../docs/reference/audio.md#sdk-5-a-startup-list-that-walks-in-two-layouts-and-a-0x138-byte-devicesink).

## Found on this game

Nothing new: the game runs on the entries linked above, MonoGame's MGFX version 5 effects and SDK 5's audio command list.

## Open

- The play above reached heirs in the castle and the Manor between them; what lies past them was not played. The standalone `v0` package, and iPhone and iPad remain untested. Final Mac and iOS packages were skipped.

### Long frames on entering rooms

- **Measured in the play above.** 515 frames took 50 ms or more: 384 of 80–99 ms, 35 of 150–159 ms and 69 of 210–239 ms, each a single frame. The time is the game's own frame work: the present takes under 1 ms, and no pipeline, texture upload or present-queue wait is in these frames.
- **Cause: the game's own code.** A scripted run that enters the castle from the gate has one frame of 220 ms as the heir walks in, and thread dumps taken 50, 110, 170 and 215 ms into it each find the game's main thread in the same routine of its MonoGame build (`main+0x1ca00`, next to the names `saveslot` and `StorageContainer.NX.cpp`), in another call. The routine allocates 10 MiB and clears all of it two bytes per loop iteration, and that entry runs it four or five times in one frame. Its loop's own instructions, run in a test program on the Mac, take 21.5 ms for the 10 MiB on a performance core and 30–68 ms on an efficiency core.
- **Why the play above was slower than a window.** It was fullscreen on a variable-refresh 120 Hz screen, and there the host's threads ran on efficiency cores: the acquire thread at 1.1 GHz, 1–3 % of the process's CPU time on performance cores and 0.5–0.9 mJ of CPU energy a frame, where a scripted run in a window had 3.0 GHz, 97 % and 4.4–5.1 mJ. The present thread declared 3–8 ms of computation for a 16.67 ms period there, against 1 ms in the window. The same game code takes about three times longer there.
- Not shown: which loads make up each room entry in the play above, and what keeps a fullscreen session on efficiency cores. Nothing in the host adds to these frames, and no host change was made for them: a long load kept on performance cores would cut it to a third, at the energy cost a windowed run shows.
