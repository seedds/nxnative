# The Binding of Isaac: Afterbirth+ (`010021C000B6A000`)

Update 1.7.17 (`v589824`), SDK 21.4.4, KAGE engine (Nicalis) on NVN. Modules `main`, `subsdk0` (GLSLC), `subsdk1` (NintendoSDK_movie), and `sdk`, plus two RomFS NRO modules (`.nro/AfterbirthPlus.nro` and `.nro/Repentance.nro`, registered by `.nrr/AfterbirthPlus.nrr` and `.nrr/Repentance.nrr`). Without the Repentance add-on content, `main` loads `AfterbirthPlus.nro`.

Verified on the Mac (Apple M6, macOS 27.3, Xcode 27.3 / `metal 32023.928`, 1920x1080 presented from a 1280x720 swap chain, real audio, Metal HUD): opening, title screen, file select, New Run as Isaac, Basement I starting room, left-stick movement, right-stick tear shooting, and 7 atomic save commits completed with zero `[RED]` diagnostics and zero crashes. Steady-state gameplay ran at **59.6–60.0 fps** (`frame p50 16.67 ms`, `p95 17.47 ms`, `GPU p50 0.48–0.51 ms`, 0 dropped frames across the 15–35 s window; settled 300-frame window up to frame 1800: 60.0 fps, `max 18.93 ms`). Audio used the SDK 21 renderer (48 kHz, 240 samples/frame, 64 voices) with 0 steady-state underruns across callbacks 2,000–6,000 (`audren` mean render time 0.02 ms). Final Mac `.app` / iOS `.ipa` builds and iPhone testing were not run.

## What it needs

No game-specific rewriter cuts or host overrides are needed. Two general fixes were needed during bring-up (see [Found on this game](#found-on-this-game)).

| Setting | Where | Why |
|---|---|---|
| `modules main subsdk0 subsdk1 sdk` | [`game.tsv`](game.tsv) | `main` compiles shaders through `subsdk0` (GLSLC) and the NROs import from `subsdk1` (NintendoSDK_movie) |
| `sys_resource 0x0` | `game.tsv` | the NPDM declares no system resource: no virtual address memory, as on Horizon |
| `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000` | `game.tsv` | ordinary 4 GB layout; the game takes a 3.14 GB heap within its 3.25 GB heap region |
| `pad_layout full` | `game.tsv` | left stick moves and right stick shoots; face buttons also shoot |

The window origin is upper left.

## Shaders

`resources/shaders/` and `rp_patch/resources/shaders/` hold 34 GLSL `#version 430` `.vs` / `.fs` source files, and each NRO embeds 7 GLSL strings. At boot `subsdk0`'s GLSLC (API 17.24, GPU code 1.16) compiles 16 single-stage outputs (4 vertex, 12 pixel) for `AfterbirthPlus.nro`; no additional shaders were compiled during title, menus, or Basement I gameplay. All 16 translate and build cleanly for Mac (0 failures) with the default translator binding layout.

[`pso_manifest.tsv.gz`](pso_manifest.tsv.gz) merges the 1.7.17 Mac gameplay pipeline records into the existing 1.7.9 seed list.

## Memory

During the 40-second fresh-save gameplay run, resident memory remained flat across gameplay: 597 MiB at frame 300, 615 MiB at frame 900, 621 MiB at frame 1200, 622 MiB at frame 1500, 612 MiB at frame 1800, and 592 MiB at frame 2100, with Metal allocations steady at 325 MB.

## Mac routes

From a fresh save: A skips the opening, A on the title, A on file 1, A on New Run, A on Isaac. [`smoke.tsv`](smoke.tsv) spaces these by 120 presented frames starting at frame 240, then stands in the safe Basement I starting room. Left stick moves, right stick shoots.

## Found on this game

- **`nn::friends::Profile::GetProfileImageUrl` connects to `friend:u` in SDK 21:** `hle_friends.c` now hooks `Profile::GetProfileImageUrl` to return `RES_OK` with an empty URL offline so callers wrapping it in `NN_ABORT_UNLESS_RESULT_SUCCESS` do not abort at boot: [reference](../../../docs/reference/services.md#sdk-21s-friendsprofilegetprofileimageurl-connects-to-friendu).
- **Text `.vs` / `.fs` GLSL shaders in RomFS for GLSLC capture:** `dm/games/profile_guess.py` `romfs_glsl_files()` now recognizes plain-text `.vs` and `.fs` GLSL files (containing `#version` or `void main(`) alongside `.vert` / `.frag`: [reference](../../../docs/reference/shaders.md#encrypted-vert-and-frag-files-are-no-run-time-glsl).

## Open

- Repentance DLC (`Repentance.nro`) was not included in the supplied NSP folder and remains untested.
- Later floors, bosses, room transitions, and local co-op remain untested.
- Final Mac `.app`, iOS `.ipa`, and physical iPhone gameplay and touch controls remain untested.
