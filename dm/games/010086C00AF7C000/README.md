# Yo-kai Watch 4++ (`010086C00AF7C000`)

Update 2.2.0 (v917504) over the base game, SDK 7.3.2. It is Level-5's engine on NVN, with CRI middleware (CPK archives, ADX2 sound, Sofdec2 movies). The modules are `main` and `sdk`. This is the Japanese release, with languages ja, zh-Hant and zh-Hans.

It plays on the Mac (MacBook Pro with an M5 Pro, macOS 27.2.1, 2026-11-28). It has not been run on the iPhone.

The profile runs the game at 60 fps instead of the Switch's 30 (`fps_target 60`, with one frame-step stub, [Frame rate](#frame-rate)). The launcher's Frame rate setting takes 30 or 60. With no setting you get the Switch picture: a 1920x1080 window showing the docked 3D view at 1600x900, with the game's FXAA. `DM_SCREEN_ASPECT=1.6` and `DM_RENDER_SCALE` from 0.5 to 1.0 change the size and shape through stubs on the frame step's state page ([Resolution](#resolution)). Larger render sizes are not offered because the game's render-target pool is full ([Render scale above 1](#render-scale-above-1)).

## Settings

| Setting | Values | Result |
|---|---|---|
| none (default) | | 1920x1080 window, 3D view and UI at 1600x900, FXAA, 60 fps |
| `DM_FPS_TARGET` | `30`, `60` | the game's frame rate. Unset: the profile's `fps_target 60`. `0`: the game's own step, the Switch's 30 fps |
| `DM_SCREEN_ASPECT` | `1.6` | 1920x1200 window, 3D view and UI at 1920x1200. The cameras keep 16:9's sides and show more above and below (Vert+) |
| `DM_SCREEN_FOV` | `off` | with `DM_SCREEN_ASPECT`: the cameras keep the Switch's vertical angle and crop the sides instead (a trial mode) |
| `DM_RENDER_SCALE` | `0.5` to `1.0` | every size above times the scale, each side rounded to a multiple of 2 (`0.5`: 960x540, or 960x600 with `1.6`) |
| `DM_NVN_ANISO` | `16` | anisotropic filtering, a host switch ([Texture filtering](#texture-filtering-and-anti-aliasing)) |

## What it needs

| Setting | Where | Why |
|---|---|---|
| 4 GB layout: `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0` | [`game.tsv`](game.tsv) | the NPDM declares no system resource, and the survey's keys boot and play as they are |
| `fps_target 60` and a frame-step stub for the vsyncs per frame (`main+0x94ed10`) | [`game.tsv`](game.tsv), [`patches.py`](patches.py) | 60 fps, because the game then asks for present interval 1 itself; the launcher's 30 / 60 ([Frame rate](#frame-rate)) |
| the picture's size and shape: five stubs and one word (`main+0x3655c`, `0x94a61c`, `0x94be98`, `0x94bea4`, `0x94beb4`) and the camera rule: a routine run at the projection builder's entry (`main+0x97e358`) and in the per-frame settings copy (`main+0x97f52c`) | [`patches.py`](patches.py) | `DM_RENDER_SCALE` and `DM_SCREEN_ASPECT` ([Resolution](#resolution)). With neither set, the game keeps its own values |

There is no `present_interval` or `mem_used` key.

## Frame rate

`nnMain` (`main+0x94ecc0`) paces itself from one byte, the vsyncs per frame (`n`) at `main+0x56b82e8`. A static constructor (`main+0x36520`) sets it to 2. `nnMain` reads it once, at `main+0x94ed10`, and nothing else in `main` reads it. From `n` the game takes the present interval, the frame time of its own limiter ((n - 1) / 60 + 0.015 s, `main+0x950c3c`) and the rate of the GPU load check behind its dynamic resolution. All three come from that one load. The addresses agree with YW4Recomp's `runtime/src/framerate.c`.

The profile has `fps_target 60`, so the launcher's Frame rate setting (30 or 60) works as in other games. A frame-step stub at `main+0x94ed10` makes `n` 60 / the target the loader wrote to the state page: 1 at 60 and 2 at 30. At 60 the game asks for present interval 1 and its limiter (15 ms) ends before the vsync. At 30 it is the Switch's own pacing. With `DM_FPS_TARGET=0` the stub runs the original load, so `n` is 2 and the game runs at 30.

The byte is read once before the first present, so a host write on each present would come too late. The stub reads the target, which the loader writes before the game starts. The host's frame step paces the presents (1 vsync a frame at 60, 2 at 30) and holds a late frame longer. The game steps by the time that passed, a float at `main+0x586527c` (0.0333 at 30 fps, 0.0167 at 60), so its speed is the same at both rates. The stub does not count steps on the state page, so the host's `frame step: game time` line reads 0.00 s here. The game's speed is read from the time step and from a walk instead ([Measured](#measured)).

Above 60 fps a running jump is cut short. A motion's least time is compared with one frame's step (`main+0x1c6458`), and under 1/30 s the compare never lets the jump end as it does at 60 (YW4Recomp's decision 0069). The profile does not go above 60.

## Resolution

The docked game renders 1600x900 into the top left of its 1920x1080 window textures and crops the window to that size. `DM_SCREEN_ASPECT=1.6` makes the 3D view, the UI and the window 1920x1200. `DM_RENDER_SCALE` multiplies the game's own 3D size (`render_base` in [`game.tsv`](game.tsv), 1600x900 docked). At 16:9 the 3D view and the UI target are 1600 s x 900 s inside a 1920 s x 1080 s window.

The sizes live in two places. The display block's resolution table is built by the constructor at `main+0x36520`. Each entry is a u16: window width 1920 at `+0xe`, window lines 1080 and the 3D view's lines 900. The graphics init (`main+0x94a560`) holds the window and layer size (`main+0x94a61c`, 1920 | 1080 << 16) and the output clamp (`main+0x94be98` to `0x94beb4`). The clamp makes the UI's target min(window width, 1600) x min(window lines, 900). The 3D width is not stored. The render targets fit min(lines x 16/9, output width).

The stubs sit on the frame step's state page (scale at `+0x10`, shape height at `+0x48`, `FRAME_STEP` in [`patches.py`](patches.py)). At a scale of 1 and no shape, each stub runs the game's own instructions.

The camera rule is a small routine in the patch area, called from two places: the entry of the projection builder (`main+0x97e340`, x0 is the camera) and the loop of the per-frame copy of each camera's settings into its working fields (`main+0x97f510`, at `main+0x97f52c`). A camera's settings are fovy at `+0x2e4`, aspect at `+0x2e8`, near and far. The builder turns them into the matrix (`tanf` of half the fovy at `main+0x97e37c`, m11 is 1 over it and m00 is m11 over the aspect), and many other readers (culling, the on-screen markers, the copy) read the settings themselves. So the rule changes the settings in place and every reader agrees with the projection.

With a shape set, a camera whose aspect is exactly 16/9 gets the shape's aspect (`+0x58` of the state page). Unless `DM_SCREEN_FOV=off` (a negative `+0x60`), its fovy then becomes 2 atan(tan(fovy / 2) k), with k = (16/9) / the shape's ratio (`+0x5c`). The sides stay those of 16:9 and the taller screen shows more above and below (Vert+, as other profiles do under `DM_SCREEN_ASPECT`; YW4Recomp's decision 0033 keeps the vertical angle and crops the sides, which `DM_SCREEN_FOV=off` reproduces).

The vertical angle must not be widened twice, and it has other writers: some write it alone, and an animated zoom writes it every frame. The routine keeps a table on the state page (`+0x400`, 256 slots of a camera's address and the fovy it last wrote, linear probing over 16). A camera with the shape's aspect that is not in the table is taken as already widened and recorded as it is. One that is in the table with another fovy was changed by a writer, so it is widened and recorded. The same fovy means nothing to do. A camera with any other aspect is left alone, and so is every camera without a shape.

Cameras whose settings give no fovy (an orthographic view with its own size) keep the height they have, so their sides are cropped as before.

The HUD lays itself out for the new lines. Menus and notices stay 16:9 in the middle. Handheld values are not scaled.

## Render scale above 1

The profile declares a largest scale of 1, so the loader refuses `DM_RENDER_SCALE` above 1.0 and keeps the game's size. The stubs' arithmetic would take larger scales.

The cause is that the render-target pool is full. The game makes six NVN memory pools (`main+0x94a818` to `0x94a894`), sized from a u32 table at `main+0x14d1020` with 16-byte entries: 64, 32, 298, 900, 64 and 32 MB. The 298 MB pool (flags 0xa1) holds every render target, the shadow maps and the minimap targets. Its size word is at `main+0x14d1040`.

The memory comes from a heap object (`main+0x1607d00`, size 0x5a800000 at `+0x110`). Its size is the `Device` row of `data/common/system/app_config_4.00.20.cfg.bin` (MEM_DEF_INFO, records of 0x38 bytes from file offset 0x1c8, the Switch column's MB at record `+0x20`). The row says 1448 MB, 58 MB more than the pools take. The targets are made in order, so the minimap's fail first. The log shows `attachment-less pass` lines and the minimap is garbled.

This was measured with the stock data from a save at the player's front gate. "Used" is where the render targets end in the 298 MB pool.

| Shape | Scale | Window | Pool used (free) | `attachment-less` | Picture |
|---|---|---|---|---|---|
| 16:9 | 0.5 / 0.75 / 1.0 | 960x540 / 1440x810 / 1920x1080 | 90.6 / 145.9 / 219.9 MB (207.4 / 152.1 / 78.1) | 0 | right |
| 16:9 | 1.25 | 2400x1350 | 293.0 MB (5.0) | 0 | right |
| 16:9 | 1.5 / 2.0 | 2880x1620 / 3840x2160 | 297.9 MB (0.1) | 1 | minimap targets missing |
| 16:10 | 0.5 / 0.75 / 1.0 | 960x600 / 1440x900 / 1920x1200 | 90.6 / 157.1 / 236.8 MB (207.4 / 140.9 / 61.2) | 0 | right |
| 16:10 | 1.25 | 2400x1500 | 298.0 MB (0.0) | 1 | minimap icon atlas garbled |
| 16:10 | 1.5 | 2880x1800 | 297.9 MB (0.1) | 1 | minimap targets missing |

The largest whole scale that works in both shapes is 1. 16:9 alone holds 1.25 with 5 MB left, which the whole-number `ctx.render_scale` cannot express.

A profile cannot raise the limit. A larger pool needs a larger `Device` row, which is RomFS data. Raising the pool word alone crashes: a 400 MB pool with the stock row failed in a later pool creation. A code-only fix needs the place where the `Device` size is taken from the row. I did not find it (the generic config reader is `main+0x3f2a0`). This is open.

## Texture filtering and anti-aliasing

Anisotropic 16x works through the host switch `DM_NVN_ANISO=16` ([docs/settings.md](../../../docs/settings.md#texture-filtering)). The game builds every sampler with anisotropy 1 and min filter 3 (linear within a level, nearest between levels). Its shadow samplers compare, so they are left alone. There is no game patch.

The anti-aliasing is the game's FXAA (pass-dump key `e544829c9606c2bf`). The AA type is the first field of the settings object at `main+0x152ad58` (0 off, 1 TAA, 2 FXAA, 3 and 4 SMAA). The profile leaves it alone.

## Measured

MacBook Pro with an M5 Pro, 48 GB, macOS 27.2.1, 2026-11-28. A save inside the player's house and one at its front gate, stock game data, 40 to 45 s of each, read from the host's frame log.

| Setting | Window | Frame p50 / mean p95 (house; gate) | Time step | `[RED]` / `attachment-less` |
|---|---|---|---|---|
| none | 1920x1080 (13 targets at 1600x900) | 16.67 / 17.59 ms; 16.65 / 17.62 ms | 0.0164 to 0.0168 s | 0 / 0 |
| `DM_SCREEN_ASPECT=1.6` | 1920x1200 | 16.68 / 17.57 ms; 16.68 / 17.65 ms | 0.0165 to 0.0168 s | 0 / 0 |
| `DM_SCREEN_ASPECT=1.6 DM_FPS_TARGET=30` | 1920x1200 | 33.36 / 34.46 ms; 33.36 / 34.55 ms | 0.0331 to 0.0336 s | 0 / 0 |

The picture at 1920x1200, in the house, at the gate, the Yo-kai Pad and a conversation (Mom in the kitchen), against a 16:9 picture of the same scenes from the same save. The central 1080 lines of the house picture (the 16:9 picture's lines) match the 16:9 picture with a shift of 0 pixels in x and y (mean abs difference 1.3 of 255 outside the HUD), so fixed objects have the same left and right extent, and 60 more lines show above and below (the fridge and cabinets above, the rug and the sofa below). The speech bubble over Mom, the compass, the quest banner and the minimap stay where they belong. At the gate the buildings and the hedge are at the same x too (Whisper moves between runs). With `DM_SCREEN_FOV=off` the pictures equal the Switch-vertical-angle picture before this change (house mean abs difference 0.94 against 0.71 between two runs of the old build; the Pad 0.01).

At 30 fps the house run is not a valid timing run by the harness's own test (8 of 16 windows under 80% performance-core CPU, because the game is idle half of each frame); its frame times are as steady as the gate's, which is valid. The game's speed is the same at both rates: the time step is 0.0166 s at 60 fps and 0.0332 s at 30, and a walk from the gate (stick up 1.5 s, right 1.0 s) ends with Nate's shirt at x 966.0, y 668.4 at 60 fps and x 967.0, y 668.7 at 30.

`DM_RENDER_SCALE` 0.5 and 0.75 in both shapes booted to the scene with the picture right. `DM_RENDER_SCALE=1.25` logs `[RED] DM_RENDER_SCALE=1.25: must be 0.5 to 1.0; keeping the game's size` and runs at the game's size.

## Shaders

The split finds 1,353 shaders in Level-5 HBH1 files, one stage each. They are in `data/nx/shader/shader.cpk` (1,877 entries) and 16 loose files: 758 vertex, 568 pixel, 14 compute and 13 geometry. The vertex shaders are paired with the single-stage cover (`shader_pairs.tsv`, 2,274 rows). `pso_manifest.tsv` is empty because no prewarm list is recorded yet.

## Found on this game

- The shader split found no shaders: [Level-5 HBH1 shader files, loose and in a CRI CPK archive](../../../docs/reference/shaders.md#level-5-hbh1-shader-files-loose-and-in-a-cri-cpk-archive).

## Open

- Render scale above 1 (see above).
- Not checked: battles (the intro may grow the 3D view in 16:9 steps), event cutscenes with a moving camera (their zoom writes the vertical angle every frame, which the table handles in theory), the fast-travel map, 3D models in menus (the Pad's Members page uses 2D portraits), the menu strips at 16:10, and the 13 geometry shaders in a scene that draws them. The opening movie plays as before.
- There is no `bench.tsv` or `smoke.tsv` yet. Both run in a window and need a save from a real play-through.
- Not run on the iPhone. Only the 2.2.0 copy is extracted, and the base game's build IDs are not registered.
