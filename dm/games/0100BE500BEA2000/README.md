# Transistor (`0100BE500BEA2000`)

Update 1.0.2 (`v131072`), SDK 4.5.0, NVN API 53.313. Supergiant Games' C# engine on MonoGame compiled into `main`, FMOD (`Audio/AudenFMOD`, direct `nn::audio::OpenAudioOut`), Bink 2 movies (`.bk2`), and `subsdk0` (GLSLC) on NVN. Modules: `main`, `subsdk0`, `sdk`.

On the Mac (Apple M6, macOS 27.3, 1600×900 window): intro logo, title, opening Cloudbank scene (`TRANSISTOR > KILLS TODAY: 1`), pulling out the Transistor, and walking down the promenade into the first Process encounter (`PROCESS > (B) TO USE CRASH()`) at **60.0 fps** (frame time p50 16.67 ms / p95 16.67 ms, frame interval p99 16.67 ms, GPU p50 1.13–1.52 ms, CPU 13–21% of one core, 0.40–0.76 W) with music and voice audio (`DM_AUDIO_DUMP` RMS 1169, peak 15788) and no unexpected `[RED]` lines; memory steady at 2.34–2.44 GiB `phys_footprint` and 575–683 MiB Metal allocations. Not run on the iPhone yet.

## What it needs

The provisional profile's guesses held, and no `patches.py` cuts are needed. One key is set by hand, `clock_poll` (see [Frame rate](#frame-rate)).

| Setting | Where | Why |
|---|---|---|
| `modules main subsdk0 sdk` | [`game.tsv`](game.tsv) | `subsdk0` is GLSLC, used at boot to compile the game's GLSL effects |
| `sys_resource 0x0` | `game.tsv` | the NPDM declares no system resource, so virtual address memory is disabled |
| `mem_reserve 0xf0000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000` | `game.tsv` | `main` has 257.4 MB of bss and takes a 2.89 GB heap inside the 3.00 GB heap region |
| `clock_poll on` | `game.tsv` | `Game.Tick` reads the clock without a pause until its frame is due: 1.2 fps without it |
| `shader_groups /glslc_capture/=runtime` | `game.tsv` | the 39 GLSLC outputs captured at boot (54 stage shaders) |

## Shaders

- **Current:** 54 stage shaders (37 pixel, 17 vertex) from 39 GLSLC outputs compiled at boot from `Switch/Effects/*.xnb` (`Microsoft.Xna.Framework.Content.EffectReader` holding GLSL source). All 54 of 54 translate and compile cleanly on Metal.
- No additional GLSLC compiles occurred after boot through the opening scene and first Process encounter (comparing `glslc_capture` against a full gameplay `DM_GLSLC_CAPTURE` run).

## Rendering

- Window origin is lower left (GL); swapchain is 2 textures at 1600×900 (`format 0x25`).
- Volumetric light shafts, bloom, particles, reflections, HUD icons, and text render cleanly across the opening promenade and first encounter.

## Frame rate

- **Resolved: 1.2 fps (730–1000 ms/frame) during boot and menus on Apple Silicon.** MonoGame's `Game.Tick` (`main+0x3cf138`) tight-polls `nn::os::GetSystemTick()` (`sdk+0x90708: mrs x0, cntpct_el0`) without yielding, converts `delta_ticks` to 10 MHz C# `TimeSpan` ticks via `trunc(delta_ticks * 10e6 / 19.2e6)`, and unconditionally overwrites `prev_ticks`. On fast Apple Silicon a single poll iteration takes ~60–90 ns (`delta_ticks == 0` or `1`), truncating `1 * 10 / 19.2 = 0.52` to `0` and discarding ~98% of elapsed time. Fixed in the host via `dm_clock_poll`, which `clock_poll on` turns on for this game: [Tight clock-polling spin loops without yields](../../../docs/reference/threads.md#tight-clock-polling-spin-loops-without-yields).
- After the fix, steady **60.0 fps** across logos, title, opening scene, and first encounter.

## Audio

- FMOD outputs stereo 48 kHz PCM directly via `nn::audio::OpenAudioOut`. Verified via `DM_AUDIO_DUMP` (strong music and narrator audio starting at ~15 s).

## Mac routes

- Fresh save into the opening scene and first Process encounter: `DM_KEYS="16:A,20:A,24:A,28:A,34:A,36:A,38:LRight~2,41:LUp~1.5,43:LRight~2,46:Y,48:LRight~2,50:ZR,52:LUp~1.5,53:ZR"`. [`smoke.tsv`](smoke.tsv) covers boot into the opening scene.
- The prewarm list ([`pso_manifest.tsv.gz`](pso_manifest.tsv.gz)) was recorded across the opening and first encounter.

## Found on this game

- [Tight clock-polling spin loops without yields](../../../docs/reference/threads.md#tight-clock-polling-spin-loops-without-yields) (`clock_poll on`; `dm/host/hle_thread.c` `dm_clock_poll`, `hle.c`, `hle_svc.c`): backs off pure `cntpct_el0` / `svc GetSystemTick` spin loops whose callee-saved registers stay constant, fixing both fast-CPU tick truncation (1.2 → 60.0 fps on Transistor) and idle core burn.

## Open

- Not run on the iPhone.
- The local base NSP tested (`[ERR]`) had two files failing NCA hash checks (`/Movies/720p/MuseBlink.bk2` and `/Switch/Packages/HaunterShooter.pkg`, extracted with `--allow-damaged`), neither touched in the opening sequence; a clean base dump was not checked.
- Only update 1.0.2 (`v131072`) is registered; base `v0` alone was not checked.
