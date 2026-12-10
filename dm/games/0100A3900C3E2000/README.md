# Paper Mario: The Origami King (`0100A3900C3E2000`)

Update 1.0.1 (v65536), SDK 8.3.1. Intelligent Systems' engine on NintendoWare (G3d, Vfx, Atk) on NVN, as [Paper Mario: The Thousand-Year Door](../0100ECD018EBE000/README.md) later. Modules `main`, `subsdk0` (the SDK's movie library) and `sdk`. The profile targets 60 fps through the game's [frame clock](#frame-rate).

## What it needs

| Setting | Where | Why |
|---|---|---|
| Node area 1 GB → 62 MB, regions of 4 MB and more aligned to 2 MB (SDK 20's) | `dm/tools/sdk_patches.py` SDK-wide rules, `sdk` build `86a2afd8…` (`sdk+0xc96f0` / `+0xc9790`, `+0xc98f4` / `+0xc98fc` / `+0xc9900`) | the SDK-wide rules' cuts (implementation 1 of each), which the provisional profile was booted with (before 2026-10-29 also a row of this build, as the rules skipped builds a profile names). [Blasphemous](../0100698009C6E000/README.md) 1.0.8 ships the same `sdk`; with no virtual address memory it never reaches them. See [Memory](#memory) |
| 5 GB block: `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000` | [`game.tsv`](game.tsv) | Engage's block, as the provisional profile guessed: 256 MB in front + 4.375 GB alias region + 256 MB stack region + 128 MB heap region (never used) |
| `sys_resource 0x800000` | `game.tsv` | the NPDM declares 8 MB of system resource |
| `depth_mode zero` | `game.tsv` | the game selects near-zero NVN depth (the NSP script's region check on the registered build); offline pipeline bases must use the matching vertex entry |
| `fps_target 60` | `game.tsv`, [`patches.py`](patches.py) | the host paces presents and supplies the step the game clock uses |

Everything else is the provisional profile's guess, unchanged.

## Memory

- 8 MB of system resource (virtual address memory) and no heap: `main` never calls `SetMemoryHeapSize`.
- `nninitStartup` makes the game's malloc a StandardAllocator over 62 GB of address space (the region returns to `main+0x5c05ac`); the host's cap gives it 4.06 GB ([StandardAllocators over 12 to 62 GB of address space](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space)). It fits the 4.375 GB alias region after the 62 MB node area and with 32 MB alignment (this `sdk` build aligns regions of 1 GB and more to 1 GB). 1.39 GB mapped at boot. Resident on the Mac: 1.3 GB at frame 300, 2.9 GB by frame 1,800 (still the title), then flat at 3.0–3.2 GB through the opening and the castle (frame 8,400).

## Rendering

9,438 shaders (4,633 vertex, 4,328 pixel, 477 compute), all BNSH: 3,763 in `shaders/*.bfsha.zst` and 5,675 in the particle effects (`effect/*.ptcl.zst`). Every one translated and built on the first split.

- **Resolved: magenta 16×16 blocks** (exactly (255, 0, 255), on the 16-pixel grid, a 16×16 or 16×8 block in some frames: on the castle path, beside the HUD) on the Mac. The anti-aliasing pass (`shaders/aa.bfsha` variation 1, pixel shader `8dc20835c07cd7ff`) samples the 1920×1080 RGB10A2 scene target (format 90) it renders into, once a frame ([Same-pass feedback read through a snapshot](../../../docs/reference/rendering.md#same-pass-feedback-read-through-a-snapshot)). With `DM_NVN_FB_SNAP=all` the only snapshotted shader was this one; with it in a `feedback_snap` key the same route's screenshots (frames 3,600–5,400) went from 258–261 magenta pixels to 0–6 (single pixels of the festival confetti). The host now finds the draw itself (it writes the attachment it samples) and the key is gone: on 2026-10-30 the route's 19 screenshots (every 100 frames from 3,600) held up to 273 magenta pixels in blocks with `DM_NVN_FB_SNAP=0` and 0–8 single pixels without a list, and this shader was the only one snapshotted. Variation 0 (`62cf4a72bc36a17b`) was not drawn on this route.
- `stage 0 cb5 has no uniform buffer bound` at the title, as on The Thousand-Year Door ([An unbound uniform slot reads the zero bank](../../../docs/reference/rendering.md#an-unbound-uniform-slot-reads-the-zero-bank)).

## Frame rate

- The game requests a two-vsync present interval. Its clock update (`main+0x43ea30`) measures elapsed active time, converts it to ticks of 1/59.94 s, and floors the result at two. Presenting every vsync alone would still advance the clock by two ticks. The store at `main+0x43eb04` supplies the base clock's step before it updates three dependent clocks.
- The [function-matched stub](../../../docs/reference/rewriter.md#frame-step-stubs-placed-by-their-function) supplies the host's step at that store, including extra ticks when frames take longer. The game's clock still applies its own scaling and pause rules. With the host step off (`DM_FPS_TARGET=0`) or before the first step is ready, the clock uses the game's measured step and original floor. The same fingerprint matches 1.0.0 and 1.0.1. The Thousand-Year Door has a different implementation of the clock.
- Checked 1.0.1 on an Apple M6 Mac mini (macOS 27.2.1, 60 Hz display). At the title, the original cap held 30.0 fps at a median 33.34 ms per frame. The new cap held 60.0 fps at 16.67 ms there and averaged 60.0 fps over 25 seconds of the opening drive into Toad Town. The 30 fps startup movie lowered the cap to 30 during playback and the title returned to 60. The clock logged 1.000 s of game time per second of real time in the last 1,800 frames of the opening run.
- At the title, an injected 33 ms delay over 80 consecutive presents forced two-vsync holds. The game returned to one-vsync holds after the delay and stepped 32.20 seconds in 32.25 seconds of real time over the window containing the burst.

## Mac routes

- On the original 30 fps cap, a fresh save reached Peach's castle with Mario under control with `DM_KEYS="25:A~0.3,32:A*80/2.5"` (A at the title and every 2.5 s through the opening, control at about 210 s). With 60 presses the route stops on Luigi's "park the kart" line before the castle. Use a 0.3 s hold at the title. On the current Mac host, select the local user in the native dialog to start a new game. Scripted presses only reach the game after the dialog closes.

## Found on this game

- **Offline depth metadata:** [Offline pipeline archive and profile depth disagree](../../../docs/reference/shaders.md#offline-pipeline-archive-and-profile-depth-disagree). The key was missing until the check boots began reading it; the archive at this mode has not been rebuilt or measured here.
Nothing new: every mechanism it needed was there. It is listed under [Same-pass feedback read through a snapshot](../../../docs/reference/rendering.md#same-pass-feedback-read-through-a-snapshot).

## Open

- At 60 fps, testing reached the opening dialogue in Toad Town. Battle action prompts, saves and loading, later movies and iPhone gameplay remain open.
