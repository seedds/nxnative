# Verification

**Platform for the checks below** (except [On the iPhone Duo](#on-the-iphone-duo)):
- a Mac (Apple silicon), running the host with this change (`dm/host`, built with `make -C dm/host GAME=0100606026F12000`) headless;
- `DM_SCREEN_ASPECT=1.43` (frames 1920x1344) unless marked 16:9 (1920x1080);
- `DM_FPS_TARGET=30` (test runs), screenshots by `DM_NVN_SHOT`, input by `DM_KEYS` routes;
- the patched `main`: for [On the current main](#on-the-current-main), this change's `patches.py` rewritten on the current `main`; for the [earlier checks](#checks), the experiment branch's output at the time (`patched_duo7`, or `patched_duo8` = duo7 + the BeginPlay net), whose stubs emit the same code.

"Dark rows" is `tools/bars.py`: the number of rows at the top/bottom whose max channel is ≤ 8. Run tags (`t143`, `u143`, ...) name the log `<tag>.log` and the shots `<tag>_<frame>.png` in the author's experiment folder. Those files are not in the repository; six of them are in [screens/](screens/) as small JPEGs.

## On the iPhone Duo

Owner's playtest, a couple of hours, docked, *Picture shape* `auto` (the inner screen's window reads 1.422:1, so 1920x1350):

| Check | Result |
|---|---|
| Before the startup-order fix | 16:9 with bars; the device log showed 1280x720, then 1920x1080 and no screen-shape arguments |
| Title screen | looks right, no bars |
| Early play | looks right, no bars; the thin lines of the earlier phone build are gone |
| Everything else | not verified yet (see [UNVERIFIED](#unverified)) |

## On the current main

RESULTS_PLACEHOLDER

## Checks

Earlier runs on the experiment branch, before it was redone on the current `main`:

| Check | Result | Evidence |
|---|---|---|
| Title screen fills 1920x1344, not stretched | **PASS**: 0 dark rows; logo 540 px tall vs 545 at 16:9; copyright at the real bottom-left | `u143_1400` vs `g16x9_1400` ([screens/title_143.jpg](screens/title_143.jpg), [title_16x9.jpg](screens/title_16x9.jpg)); round 4 `h143_1400` |
| Size reaches the engine | **PASS**: `WindowInitialize ... first 1920x1344`, `picture shape 1920x1344` | `t143.log`, `d143.log`; probe `p143.log` → `d143` (0x780 x 0x540) |
| Opening movie | **PASS**: 16:9 band, 132/132 black rows (max 0); centred correlation 0.969 with 16:9 vs 0.525 stretched | `t143_2300`, `t143_4000`, `u143_2300` ([screens/movie_band_143.jpg](screens/movie_band_143.jpg)) |
| Movie skip (hold Minus) | **PASS**: 3D back by f2680, full height, 0 dark rows; same with and without the BeginPlay net | `mv9_2680`–`mv9_7000`, `mv9n` (corr 1.000) |
| Load during a movie (Plus → Load → Yes) | **PASS**: field at full height, 0 dark rows, with and without the net | `mv10c_2850`–`mv10c_5000`, `mv10n` (corr 0.990) |
| In-engine cutscene | **PASS**: full frame, round moon; Auto/Log/Skip at the real bottom-right | `t143_7000`, `x7b_2100`–`2550`, `soak_8000` |
| Tutorial panel (Move/Sprint) | **PASS**: dialog same size as 16:9 (947 px), centred; "L R Switch Page" at the real bottom-right | `u143_9800` ([screens/tutorial_143.jpg](screens/tutorial_143.jpg)), `h143_9800` vs `f169_9800`, `m143_11000` vs `f169_11000` |
| Field HUD | **PASS** (by eye; no 16:9 frame of the same moment): minimap at the real top-right, hints mid-left | `n143_10800` |
| Battle HUD (live) | **PASS**: turn bar at the top, command menu top-right, HP/MP bottom-right, "Hide Tips" bottom-left; scale vs 16:9 is a GUESS (no 16:9 battle frame) | `t143_12480`, `t143_13300`, `u143_12480` ([screens/battle_hud_143.jpg](screens/battle_hud_143.jpg)), `soak_3300` |
| Battle won → field | **PASS** | soak / x7 runs, f3600-3900 |
| Menus: System Menu, Load, Help, Return-to-title | **PASS**: panels at 16:9 size, centred (132 px lower), "B Back" at the real bottom-right; no clipping | `soak_4100/4400/4900/5400` vs `b169_*` same frames |
| Portrait dialogue | **PASS**: portrait the same size, anchored bottom-left; text box about 20 px from the real bottom; more scene above | `pd143_3400` vs `pd169_3400` ([screens/dialogue_portrait_143.jpg](screens/dialogue_portrait_143.jpg)), `soak_9200` |
| Stability soak, 55 min | **PASS**: 0 `[RED]`, no crash; RSS flat 507-515 MB after 20 min; frame time p50 53 ms at f9,900 and f41,100. Caveat: the last 35 min sat on one tutorial screen | `soak.log`, `soak.rss` |
| Every 1.43 run, `[RED]` lines | 0 in t143, u143, mv9, mv9n, mv10c, mv10n, pd143, soak | the logs |
| 16:9 gating (no `DM_SCREEN_ASPECT`) | **PASS within noise**: gated vs pre-patch mean diff 0.32-0.42/px, control pre-patch vs pre-patch 0.33-0.39/px; window sizes 1280x720 → 1920x1080 as before; all diffs are animated fire | `s169` vs `c169` vs `f169`, `r6_diff_9800.png` |
| Stubs assemble as intended | **PASS**: caves disassembled after the rewrite | `tools/chk_stubs.py` on `patched_duo7`/`duo8`; rewrite log `stub: 5` (+1 in duo8) |
| BOTW regression of the host change (before vs after the state-page change, experiment branch) | **CHANGED, no regression**: 0 shader/MSL changes, 0 new `[RED]`; the 65 s shot "moved" (the same fade at a different moment; fps 30.5 → 34.7 from machine load). Fresh-save route only, not the open world | `regress_botw_r8b/report.md`, `botw_r8_shot65_base_vs_cand.png` |
| Gate bug caught (sink divided by 9·W) | fixed before these runs; shows what a broken gate looks like (centred 1080 picture) | `r143.log` (`1920x149`), `r143_1400` |

## UNVERIFIED

| Item | Why not | Expectation (GUESS) |
|---|---|---|
| On the phone, past early play | playtest in progress | as on the Mac |
| Phone performance, heat, memory | not run | +24% pixels → more GPU time and heat; `DM_FPS_TARGET=30` as a fallback |
| Touch controls and their layout at 1.43 | not run | the host lays touch out on the presented shape (`front_picture_shape`) |
| Outer (folded) screen | not run | with a fixed 1.43 in env.txt: side bars there |
| Handheld 1280x896 | out of scope (owner decision: docked only) | the stubs are size-independent, so it may work |
| Equipment, items, world map, shops | not reachable in chapter 1 from the saves available | UMG anchors as elsewhere; check by playing |
| Later movies | only the opening movie is reachable | the same `CreateMovieScreen` path; the BeginPlay net covers dropped widgets |
| Cinematic cameras with an intentional letterbox | none seen | now full frame with X-locked FOV |
| TOTK regression of the host change | no Mac build of TOTK (about 40-45 min to make) | TOTK's `patches.py` declares `MATCH_FRAME_STEP` (line 561), so it gets a state page and the new branch should not run (GUESS: only if that match succeeds) |
| BOTW in the open world | the owner's outdoors save is not on the test Mac | as the fresh-save route |
| 16:9 byte-identity | impossible: two runs of the old build differ too | within noise (above) |
