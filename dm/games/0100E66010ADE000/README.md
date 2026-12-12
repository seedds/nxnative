# Crysis Remastered (`0100E66010ADE000`)

The [profile](game.tsv) registers Nintendo Switch update 1.8.0 (`v524288`). It is Saber Interactive's CryEngine port with Nintendo SDK 10.8.0, NVN and FMOD. The host loads `main` and `sdk`. The game sets the NVN near plane to zero. Its NPDM declares 16 MB of system resource.

## What it needs

- **CryEngine's shader caches.** The shaders are `CPCK` cache files inside `.pak` archives whose local headers name members with backslashes. The shader split reads both. [CryEngine's CPCK shader caches](../../../docs/reference/shaders.md#cryengines-cpck-shader-caches-in-backslash-named-pak-archives)
- **`mem_39bit on`.** The engine keeps pointers in 39 bits: `main` masks with `0x7fffffffff` at four sites. On the Mac the key places the whole guest block below 2^39. [Addresses past 2^39](../../../docs/reference/memory.md#the-macs-alias-region-is-the-switchs-64-gb)
- **Two NVN calls that do nothing on the host:** `nvnDeviceApplyDeferredFinalizes` and `nvnCommandBufferSetConservativeRasterDilate` (`hle_nvn.c`).
- **`SO_NO_OFFLOAD` accepted on a socket.** The tested host had this fix, which was the blocker for Crysis 3 Remastered. Whether Crysis Remastered needs it was not checked separately: no run was made without it. [`SO_NO_OFFLOAD` and `SO_NO_DDP` are accepted](../../../docs/reference/services.md#so_no_offload-and-so_no_ddp-are-accepted)
- **Memory.** The Mac heap check measured a 2.60 GB heap request. The profile's 1.875 GB alias region leaves a 2.625 GB heap region for it. In its first 15 seconds in `nnMain` the game's regions reached alias +0.69 GB. What the game takes later in play was not measured.

## Mac testing

Tested on an Apple silicon Mac with macOS 27.2 on 2026-12-12, in the Mac development host built by [the NSP script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`.

- The game boots and its menus work.
- The first campaign level, Contact, loads from a save and plays.
- All 11,822 Mac shaders compiled.
- The log had no `[RED]` line in play.

The shader split reports `Bad CRC` on five `.pak` archives of terrain textures. All shaders were still found. The cause is open.

## Frame rate

The game runs at its stock 30 fps. The GPU took about 8.5 ms a frame at the stock 1152×720 on the Mac (measured before the [render size](#render-size) patch), so the rate is set by the game's two limits, not by the Mac:

- `sys_maxfps = 30` in `engine/config/console.cfg` and `console_nx.cfg` in RomFS.
- A minimum frame time on the render thread, 0.022 s (45 fps), which a constructor sets (`main+0x2847f48` and `+0x2847f4c`). The render thread sleeps until a frame has lasted that long (`main+0x284d2cc`).

The profile's [patch](patches.py) lowers the minimum frame time to 0.008 s for build `45ce2b66…`, which leaves the limit to `sys_maxfps`. With the stock configs a frame already lasts 33 ms, so the patch alone changes nothing and the game stays at 30 fps. The profile does not change the configs.

With both limits lifted the first level held a steady 60 fps: the median frame took 16.67 ms and the GPU about 6.5 to 7 ms at 1152×720 ([Render size](#render-size) has the figures at 1920×1200). That run raised `sys_maxfps` with a local folder of edited configs in `DM_ROMFS_OVERLAY`, which is not part of this repository. Game speed, physics and scripted scenes at 60 fps were not compared with 30 fps.

## Render size

The profile's [patch](patches.py) makes the game render and present at 1920×1200 for build `45ce2b66…`. It is always on: the profile has no setting for it.

How the game sizes its picture. Every size is 16:10:

- It picks a render height of 720 or 900 from a flag byte at start (`main+0x28442a0`) and again in a callback on a mode change (`main+0x2835d50`). The width follows, 1152 or 1440 (`main+0x283b07c`). On the Mac the stock game starts at height 720, so it renders at 1152×720.
- It creates its swap chain textures at 1440×900, at three sites (`main+0x2849540`, `+0x2849a3c`, `+0x2849c00`).
- The 3D targets take their size from a table of 16 sizes in `main`'s data (`main+0x2d33878`), from 1440×900 down to 640×400. A ladder of compares on the render height (`main+0x283b198` to `+0x283b2d4`) gives the entry.

The patch is 13 cuts: both heights become 1200, the width 1920, the three swap chains 1920×1200, entry 0 of the table 1920×1200, and the compare that selects entry 0 takes 1200 where it took 900. The last two are needed. A height the ladder does not know leaves the 3D targets at the size they had: with the height and swap chain cuts alone the output was 1920×1200 with 1440×900 3D targets, and the menu was 1440×900 inside black bars.

Measured on the Mac in the first level, Contact, with both [frame rate](#frame-rate) limits lifted (60 fps):

| Variant | 3D targets | GPU a frame | Frame |
|---|---|---|---|
| Stock | 1152×720 | about 6.5 to 7 ms | steady 60 fps |
| The two 720 → 900 height cuts alone (not in the profile) | 1440×900 | about 6.9 ms | steady 60 fps |
| The patch | 1920×1200 | median 11 to 13 ms, 95th percentile about 15 ms | median 16.66 ms |

With the patch a pass dump had 105 targets of 1920×1200, and the half, quarter and eighth targets were 960×600, 480×300 and 240×150. The menu and the HUD cover the whole frame. The log had no `[RED]` line, and several minutes of play showed no visual fault.

Not checked:

- iOS, where the patch applies as well.
- Any level after the first.
- The memory the larger targets take, against the profile's regions.
- A 16:9 display. Every size here is 16:10, as the game's own are.

The patch is static cuts, not a stub that sizes the game by the host's render scale (`DM_RENDER_SCALE`), which is how [Hades II](../0100A00019DE0000/README.md) raises its size and how a player would choose one. Such a stub needs code in the patch area and a state page, and was not written because it could not be run where the patch was prepared. It is listed under [Open](#open).

Crysis 2 Remastered (`0100582010AE0000`) and Crysis 3 Remastered (`0100CD3010AE2000`) size their picture the same way. Neither has a profile in this repository. On provisional profiles the same change works at 1920×1200 in Crysis 2 Remastered. In Crysis 3 Remastered it leaves the 3D scene black while rain and the HUD still draw; the cause was not found.

## View distance and LOD settings

These were tried through a config overlay. The stock values show neither problem.

- `e_ViewDistRatioCustom = 100` makes every character invisible: only the weapons draw. The stock 50, 60 and 75 are fine.
- Raising the LOD and view-distance settings makes geometry visibly change shape as the player moves.

## A live engine log

The release build writes no log. Two functions take a format string, and `DM_PROBE` on them prints the engine's messages as they happen ([probes without a debugger](../../../docs/agents/05-debugging.md#probes-without-a-debugger-dm_probe)):

- `main+0x27d130`, the engine's warning function.
- `main+0x15b1160`, the animation log.

The format string is in x0 or x1.

## Found on this game

- [CryEngine's CPCK shader caches in backslash-named `.pak` archives](../../../docs/reference/shaders.md#cryengines-cpck-shader-caches-in-backslash-named-pak-archives)
- [Addresses past 2^39](../../../docs/reference/memory.md#the-macs-alias-region-is-the-switchs-64-gb)

## Open

- iOS was not tested. No final Mac app or IPA was built.
- No level after the first was played.
- Audio was not checked in depth.
- `scripts/regress.py` was not run.
- The `Bad CRC` reports on five terrain texture archives are unexplained.
- A profile setting that raises `sys_maxfps`, so that the frame-rate patch takes effect without a local overlay.
- The render size as a setting: a stub that takes the host's render scale (`DM_RENDER_SCALE`) in place of the fixed 1920×1200, and the stock size as the default if 1920×1200 is too much for an iPhone. The 1920×1200 patch was not run on iOS, on a 16:9 display or past the first level, and its memory use was not measured.
- Why the same render size change leaves Crysis 3 Remastered's 3D scene black.
