# ROMANCE OF THE THREE KINGDOMS XIV: Diplomacy and Strategy Expansion Pack (`0100ED7012DB2000`)

Update 1.0.10 (v458752) over the base game, with its 43 DLC (8 with content, the rest licences only). SDK 10.4.1. Koei Tecmo's KTGL engine on NVN. Modules `main`, `subsdk0` (the movie library, NintendoSDK_movie: the MP4 logo, opening and event movies) and `sdk`. Plays on the Mac with a [60 fps mode](#frame-rate). Started from the NSP script's provisional profile and booted to the strategy map on the first run.

## What it needs

| Setting | Where | Why |
|---|---|---|
| 4 GB layout: `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0` | [`game.tsv`](game.tsv) | the NPDM declares no system resource (META +0x14 = 0): no virtual address memory; `nninitStartup` sets a heap of the pool − used memory |
| `mem_used 0x4600000` (70 MB) | `game.tsv` | the rewritten modules take more than the default 64 MB, which `SetHeapSize` checks the request against (the NSP script's measure) |
| Native 60 Hz timing mode | [`patches.py`](patches.py) | the game selects the 30 Hz row during startup and uses a two-refresh KTGL window interval, a 1/30 s clock and a per-update map cursor step |

## Frame rate

- On 1.0.10, startup initializes the timing mode to 0 at `main+0xc13360`. The game looks up 30 or 60 in its native table and passes the selected rate to the frame limiter at `main+0xc12efc`. Other users of the mode include the menu update at `main+0xb8f524`, which uses the reciprocal as its delta. Selecting mode 1 supplies 60 and 1/60 s to those users.
- The title builds its own KTGL window config at `main+0xb93218`. It requests two refreshes per present even when the game clock can run at 60 Hz. The patch sets the config to one refresh. The clock at `main+0x1109040` independently adds a literal 1/30 s per update, so the patch also gives it a 1/60 s increment. [FPSLocker's timing research](https://github.com/masagrator/FPSLocker-Warehouse/blob/v4/SaltySD/plugins/FPSLocker/patches/0100ED7012DB2000/1A971CC40B6D5B3F.yaml)
- The free map cursor computes a distance from the time the stick has been held and the current zoom, then adds it along X and Z once per update. On 1.0.10 the shared distance calculation at `main+0xfc9bd8` loads its divisor of 55,000 via the instruction pair at `main+0xfc9bc4`. The rewriter gives that pair a private divisor of 110,000 at 60 Hz to preserve the cursor's distance per second, including its acceleration as the stick is held.
- The rewriter applies the timing and cursor changes together after matching the startup, display setup, fixed-step clock and map cursor functions. Both Western builds supplied here, the base game and 1.0.10, match. Other builds keep their original timing if any required function fails to match. The host follows the interval requested by the game.
- On the Apple M6 Mac mini, 1.0.10 measured 29.97 fps at stock timing and 59.89 fps with the patch during about 20 seconds on the same Sun Jian save at Xiapi. Frame-time p50/p95 went from 33.36/34.77 ms to 16.68/17.88 ms. Across six half-second holds per axis, median cursor travel went from 4,326 to 4,346 world units on X and from 4,326 to 4,429 on Z, a difference of at most 2.4%.

## Files and shaders

- Age of Calamity's RDB layout ([01](../../../docs/agents/01-extract.md#compressed-romfs-content)): the indexes `0002/*.rdb` over `0002/*.rdb.bin*` files and `0002/data/0x<KTID>.file`, 7 GB of the 12.3 GB RomFS. Movies are MP4 in `0003`, `0003_SC` and `0003_EN`; scenarios (`.s14`) in `0004` and `0010_EN`; messages in `0001_EN`; the expansion's data in `0000`.
- Shaders: 55,383 GLSLC outputs (51,342 pixel, 3,837 vertex, 202 compute, 2 geometry): 55,263 in the G2S containers of the RDB entries under `0002` and 120 in `main`. The vertex shaders are single-stage programs, paired with a cover pixel shader. All build for the Mac (1 h 53 min). The profile's other `shader_groups` hold none; they stay as the provisional profile guessed them because the groups are in every shader's cache key.

## Input

- `main` reads the touch screen (`GetTouchScreenState`, `GetGestureStates`) as well as the pads, a USB mouse and a keyboard. Touch has not been tried.
- `pad_layout` is the default (2D). Whether the strategy map wants the right stick or the D-pad on the iPhone has not been checked.

## Status on the Mac

- From the Koei Tecmo logo and the opening movie, the title, the main menu, Start New (tutorial declined), the scenario list (with the expansion's EP scenarios), officer and scenario settings, Sun Jian in 184's Yellow Turban Rebellion, the opening story and its events (skipped with Plus), to the strategy phase on the 3D hex map: terrain, forests, territory tint, the HUD, the advisor and the Force Commands menu, with no `[RED]` line.
- The original 30 fps run measured 33.2 ms p50 and 35.4 ms p95 frame time, with 7 ms of GPU time per frame on the map. Sound had no underruns, and the map used about 2.7 GB resident and 1.8 GB of GPU memory.
- Not reached: the advancement phase. On the first turn X went to the advisor panel (each press showed its next suggestion), not to the phase button.

## Mac routes

- The work folder's `run/boot.sh <log> [secs] VAR=value…` runs `build/k14host` (a copy of a worktree's `dm/host/dmhost`); `run/ctl.sh press|snap|line` drives a run started with `DM_CTL=<run>/ctl.txt`; shots with `DM_NVN_SHOT_OUT=1280x720`.
- From a fresh save: A (logo), A (movie), A (title), A at the main menu after its load (about 75 s from boot), A on Start New, B (no tutorial), A, A (first scenario), X (officer settings), A (Sun Jian), X (scenario settings), X (confirm), then Plus and B through the opening story, X on the event card and Plus, X at the dialogue: the strategy map, about 3 minutes.

## Found on this game

General host changes first needed here; each applies to every game:

- **A deferred-release drain reading entries it had handed back** (`defer_drain`, a crash in `class_conformsToProtocol` from a completion handler in the main menu): [A deferred-release drain read entries it had handed back to the queue](../../../docs/reference/nvn-objects.md#a-deferred-release-drain-read-entries-it-had-handed-back-to-the-queue).

## Open

- The iPhone: no IPA built or run yet (the iOS shader libraries are not built).
- The base build matches the 60 fps patch by disassembly and rewrites successfully. The Mac gameplay check uses 1.0.10.
- The advancement phase, battles and duels on the Mac.
- Touch and the iPhone pad layout (above).
