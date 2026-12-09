# PAYDAY 2 (`0100274004052000`)

Display 1.1.0 with update `v65536` merged, SDK 3.5.1, Starbreeze's Diesel engine on NVN. Modules `main`, `subsdk0` and `sdk`; the compiled programs are not in `main` but in Diesel record-store banks under `assets/`. Brought up on the Mac: the title screen (`PRESS [L] + [R] TO START`) at 60.0 fps (frame time p50 16.66 ms) with 31 draws per frame, no crash and no red line, from a precompiled shader library that leaves nothing to translate at run time; 120 is offered too ([Frame rate](#frame-rate)). Not played past the title screen, and no IPA is built.

## Bring-up

```sh
scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --work-dir <work folder> \
    --title-id 0100274004052000 --platform mac --no-heap-check --progress lines
cd <work folder>/run && DM_ROMFS=<work folder>/extract/v65536/RomFS.img \
    DM_SAVE=<work folder>/run/save DM_TEMP=<work folder>/run/temp \
    DM_MSL_DIR=<work folder>/shader/cache \
    DM_NVN_SHMAP=<work folder>/profile/0100274004052000/shader_map.tsv \
    DM_NVN_SHOT=1800:shot.png <work folder>/tools/dmhost <work folder>/patched_v65536
```

- The shader split reads **7 Diesel banks** (6 in `stream_default_1.bundle`, 1 in `stream_default_0.bundle`): 4,034 program placements, **1,534 distinct programs (767 vertex, 767 pixel), 0 rejected**. All 1,534 are `memcmp`-equal to a Mac run's `DM_NVN_SHDUMP` capture, control section (cut to `ctl_len`) and code area: **1,534/1,534 exact, 0 differing, 0 missing**. The reader is [Diesel record-store program banks](../../../docs/reference/shaders.md#diesel-record-store-program-banks).
- The Mac shader build: `shaders 1534: ok 1534` (chain `74966e9badf7`, library inputs `5d254bb846c0`), 0 failures; the pipeline prebuild built 767 pairs / 767 bases, 0 failed.
- The first boot (`DM_WINDOW` unset, on the bring-up profile at 30 fps): `>>> nnMain`; `power up to frame 1800: … (30.0 fps)`; `translation up to frame 1800: … 31 draws per frame`; 0 runtime shader translations, 0 `[RED]` lines and 0 crashes. The screenshot at frame 1800 is the title screen with its logo, banknote art and `PRESS [L] + [R] TO START` prompt.
- The provisional profile's memory layout ran the title screen unchanged; no rewriter patch is keyed to this game.

## Frame rate

- **Current: 60 fps default, 120 offered** (30 on the Switch). The game asks for present interval 2 once (`the game sets present interval 1 → 2`) and has no engine frame limit the host writes, so the profile presents one frame a display tick (`present_interval display`) and 120 is the display tick itself, not a cap the host writes ([120 fps in display mode, with no engine limiter to write](../../../docs/reference/frame-rate.md#120-fps-in-display-mode-with-no-engine-limiter-to-write)). `fps_target 60` + `fps_max 120` is the convention: the launcher offers 30/60/120 and the player picks 120.
- **Measured on an M5 Max, headless (`DM_WINDOW` unset), from this profile's build**: at `DM_FPS_TARGET=60`, 60.0 fps, frame time p50 16.66 / p95 16.80 ms, GPU p50 3.87 ms, 31 draws a frame, 0 `[RED]`, 0 crashes; at 120, 120.0 fps, p50 8.33 / p95 8.41 ms, GPU p50 3.87 / p95 4.30 ms, `120 fps: held 1 / 2 ticks 1800 / 0 frames` over two consecutive 1800-present windows, 0 `[RED]`, 0 crashes. The earlier local runs of the same route read p50 16.66-16.67 ms at 60 and 8.32-8.34 ms at 120.
- **Speed: real time at 120, not frame-tied.** The title animation shot every 200 ms at each rate: a fixed-wall-time comparison leaves a mean residual of 0.117 (of 255) against real-time steps and 0.767 against the 2x hypothesis, and the fresh run of this build, over 1.4 s of the animation, measured 0.21 and 2.68. The probe can fail: the same metric moves 6.1 over 0.4 s of the animation, and two separate boots at the same wall time (frame 3600 at 60, 7200 at 120) differ by 25 of 255 because the animation's phase follows when the boot reaches the title screen, so the comparison is of the curves, not of matched frames.
- **Movies stay 60**: the intro decoder reads 20.02 s of pictures in 19.49 s at both rates (30 pictures a second), and the log steps `120 fps: cap 120 → 60 fps (movie playing)` and back to 120 when it ends; the 120 windows above are after it.
- **Not measured: a window.** Every run is headless, so the display-tick path is proven and the on-screen one is not: `high_cap_tick()` sets the display link to the target, but a panel that is not a multiple of 120 Hz can only express 120 in whole ticks (160 Hz quantizes to 80 in a window). The player's own log is the evidence there.

## Found on this game

- **Shaders:** the game keeps its compiled programs in Diesel `.bundle` record-store banks: [Diesel record-store program banks](../../../docs/reference/shaders.md#diesel-record-store-program-banks).

## What it needs

| Setting | Where | Why |
|---|---|---|
| 5 GB block: `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`; `sys_resource 0x1000000` | [`game.tsv`](game.tsv) | the NPDM declares 16 MB of system resource (virtual address memory) and `main` sets a heap: a 5 GB block with a large alias region |
| `modules main subsdk0 sdk` | [`game.tsv`](game.tsv) | every module `main` imports from |
| `fps_target 60`, `fps_max 120`, `present_interval display` | [`game.tsv`](game.tsv) | the game asks for present interval 2 once and has no engine frame limit the host writes: display mode presents one frame a display tick, 60 by default and 120 on the rung ([Frame rate](#frame-rate)) |
| `shader_groups /assets/=assets …` | [`game.tsv`](game.tsv) | names the split's sources in the shader map |

## Open

- Not played past the title screen: no menu, no heist, no save.
- No IPA; iOS is untested.
- No compute programs are in the banks (the split finds none), so a compute path is untested.
- The two control words the bank's variants differ in (`0x778`, `0x7D0`) are unexplained.
