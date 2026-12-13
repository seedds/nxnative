# FINAL FANTASY RESONANCE on the iPhone Duo inner screen (no black bars)

**Status:** tested on the Mac in headless runs. On an iPhone Duo, testing is underway: the title screen and early play look right, with no bars, and the thin lines an earlier phone build showed are gone. Everything else on the phone is unverified (see [Verified vs not](#verified-vs-not)). Docked only.

This change makes FINAL FANTASY RESONANCE render a picture shaped like the iPhone Duo's unfolded inner screen when docked, instead of the 16:9 picture with black bars above and below. With *Picture shape* at `auto` the app reads the inner screen's window as 1.422:1, so the picture is 1920x1350; a fixed `DM_SCREEN_ASPECT=1.43` gives 1920x1342.

- **The 3D view** keeps the 16:9 horizontal framing and shows more above and below.
- **The HUD and menus** sit at the real screen edges.
- **Movies** stay 16:9 in a centred band with black strips above and below.

Everything is gated. Without `DM_SCREEN_ASPECT` the game runs its own code at every patched site.

Who this is for: someone who already builds nxnative games for their iPhone, owns the game, and has an iPhone Duo (or wants to read how the patch works).

- How it works (for reverse engineers): [HOW_IT_WORKS.md](HOW_IT_WORKS.md)
- How it was found, round by round: [JOURNEY.md](JOURNEY.md)
- Every check, with its evidence and the unverified list: [VERIFICATION.md](VERIFICATION.md)
- The scripts used for testing: [tools/README.md](tools/README.md)

Evidence tags used in these docs:
- **VERIFIED** means seen in a run log, a screenshot or a disassembly. The file is named.
- **GUESS** means inferred and not checked.

The game's own note, [dm/games/0100606026F12000/README.md](../../dm/games/0100606026F12000/README.md#screen-shape-dm_screen_aspect), has the short version: where the size comes from, the stubs and the checks.

The run logs and full-size screenshots named in these docs (`t143_*.png`, `u143.log`, …) are in the author's experiment folder. They are not in this repository; only the small JPEGs under [screens/](screens/) are.

## What you see

| 16:9 (before) | 1.43, this branch |
|---|---|
| ![title 16:9](screens/title_16x9.jpg) | ![title 1.43](screens/title_143.jpg) |

| Opening movie at 1.43: 16:9 band, black strips | Tutorial at 1.43 |
|---|---|
| ![movie](screens/movie_band_143.jpg) | ![tutorial](screens/tutorial_143.jpg) |

| Battle HUD at 1.43 | Portrait dialogue at 1.43 |
|---|---|
| ![battle](screens/battle_hud_143.jpg) | ![dialogue](screens/dialogue_portrait_143.jpg) |

All six are Mac headless screenshots (`DM_NVN_SHOT`), downscaled to 1000 px wide. They come from runs `g16x9` (frame 1400), `u143` (frames 1400, 2300, 9800 and 12480) and `pd143` (frame 3400). VERIFIED.

## Requirements

- **Your own legitimate copy of the game:** FINAL FANTASY RESONANCE (`0100606026F12000`), the base game plus **update 1.0.1 (v65536)**. The patch keys on that exact `main` build (`84e182f72ee1da4f477804bd05b54c15`). Any other version gets no screen-shape stubs and stays 16:9.
  - `STUBS` are keyed by build ID (`dm/tools/patch_nso.py`, its table header), so another build gets none. VERIFIED in code.
- **Your own `prod.keys`**, dumped from your own console.
- **A Mac with Apple silicon and Xcode 27.2,** with the iOS platform and the Metal toolchain. See the upstream [README](../../README.md#build-from-the-command-line) for the tools (Homebrew packages, Python 3.12+ with `capstone`, `lz4` and the rest).
- **An iOS developer setup:**
  - an Apple developer account in Xcode;
  - Developer Mode on the phone;
  - a team that can provision the Increased Memory Limit entitlement;
  - `afcclient` (libimobiledevice) for the RomFS push. Optional, but much faster.
- **Disk:** about 9 GB for the RomFS image, 6.6 GB for the iOS shader library, plus the usual build space. The first iOS shader build compiles 73,496 shaders; it took about 1 h 50 min on a busy M-series Mac (VERIFIED, round 7B).

## Quickstart

All commands run from a checkout with this change (branch `ffr-duo-shape` until it is merged), so its `patches.py`, `game.tsv` and host change are used.

### 1. Build the Xcode project for iOS

```sh
cd nxnative                      # this repository, with this change
export DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer   # or: sudo xcode-select -s /Applications/Xcode.app
python3 scripts/build_ipa_from_nsp.py "path/to/FFR folder" -k path/to/prod.keys \
    --romfs separate --prepare-xcode --bundle-id com.<you>.ffr
open "path/to/NxNative.xcworkspace"      # the workspace the script prints, beside the game folder
```

- `path/to/FFR folder` holds the base game and the v65536 update (`.nsp` / `.xci` / `.nsz` / `.xcz`).
- `--romfs separate` keeps the 9 GB of game files out of the app. They are pushed once (step 2).
- `--prepare-xcode` stops after generating the Xcode project. In Xcode:
  1. Select your team under **Signing & Capabilities** of the **DmIOS** target.
  2. Select the scheme **FINAL FANTASY RESONANCE (0100606026F12000)** and your iPhone.
  3. Press **Run** (Release).
  - Details: [Build and run on a device with Xcode](../development.md#build-and-run-on-a-device-with-xcode).
- To build an unsigned IPA instead, drop `--prepare-xcode`.
- The owner's phone build went through this route (`--romfs separate --prepare-xcode`, then Xcode): 73,496 / 73,496 iOS shaders. Edits to `patches.py` do not invalidate that library (only the rewrite step reads it). VERIFIED.

### 2. Push the game files (RomFS) once

```sh
scripts/push_romfs.sh <device UDID> com.<you>.ffr \
    "path/to/FFR folder/0100606026F12000_build/xcode/Gen/resources.env"
```

The build script prints the exact command at its end. It is needed again only for a new game version or extraction. The push is about 9 GB; GUESS about 4-5 min over USB with `afcclient`.

### 3. Turn on the Duo picture shape

In the launcher, set **Picture shape** to **Match screen** (`auto`, the default) and play docked. `auto` reads the app window's own shape when it is taller than 16:9; on the Duo's inner screen that is 1.422, so the game renders 1920x1350 (`screen_aspect_step 2`: the height follows the screen in steps of 2 rows, not 48).

`DM_SCREEN_ASPECT=1.43` in the app's `Documents/env.txt` fixes the shape instead (1920x1342), whatever the window.

**The iOS startup order (found on the phone, fixed in `dm/host/main.c`).** On iOS the host starts loading the game in the app's `main()`, in the background, before the launcher has applied its settings (the launcher puts *Picture shape* into the environment only when you tap **Play**). The first version built the `-ResX=` / `-ResY=` arguments during that load, so on the phone they were never added and the game stayed 16:9: the log showed 1280x720, then 1920x1080. The arguments are now added when the guest starts (just before `SetHostArgc`), after the launcher's settings are in place. On the Mac the environment is there from the start, which is why the Mac runs never showed it.

### 4. Check it worked

- The picture fills the unfolded inner screen with no bars on the title screen (seen on the phone).
- The opening movie (New Game) shows as a 16:9 band with black strips.
- The log shows these lines (Mac, VERIFIED; on the phone the log is `Documents/log.txt`, and with `auto` the front end's `picture shape auto: window … (1.422:1)` line comes first):
  ```
  game arguments for the screen shape 1.422: -ResX=1920 -ResY=1350
  WindowInitialize ... first 1920x1350
  ```

To go back to 16:9, remove the line from `env.txt` or set `DM_SCREEN_ASPECT=0`.

### Mac (development)

On the Mac the host reads the environment at launch, so `DM_SCREEN_ASPECT=1.43` in the Mac app's `env.txt`, or in the environment of a `dmhost` run, works directly (VERIFIED, all the test runs). The headless test scripts are in [tools/](tools/README.md).

## What changed

Three commits:

| Commit | What |
|---|---|
| host | `dm/host/loader.c` reports the screen shape for builds without a frame-step state page; `dm/host/main.c` adds the profile's `screen_aspect_args` when the guest starts (the iOS startup order above); `dm/games/game.py` adds `screen_aspect_step` (default 48, as before) |
| games/ffr | `patches.py` (six gated stubs, `CAPABILITIES` `SCREEN_ASPECT`), `game.tsv` (`screen_aspect on`, `screen_aspect_args -ResX=1920 -ResY=%u`, `screen_aspect_step 2`), the game note's Screen shape section, the games table |
| docs | this folder |

The files that matter:
- [`dm/games/0100606026F12000/patches.py`](../../dm/games/0100606026F12000/patches.py): the six stubs;
- [`game.tsv`](../../dm/games/0100606026F12000/game.tsv);
- the game's note, [Screen shape](../../dm/games/0100606026F12000/README.md#screen-shape-dm_screen_aspect);
- `dm/host/loader.c`, `dm/host/main.c` and `dm/games/game.py`.

The only change every game shares is the host's; a game opts in through its profile (`screen_aspect on` with `screen_aspect_args`), and no other profile sets `screen_aspect_args` or `screen_aspect_step`.

## Verified vs not

Full table: [VERIFICATION.md](VERIFICATION.md). In short:

- **On the iPhone Duo (a couple of hours of play, docked, `auto` → 1920x1350):** it looks good, no bars, the thin lines gone. The screen's rounded corners partly cover a button prompt in one corner of the picture (not a blocker).
- **VERIFIED on the Mac (headless, 1920x1344 on the experiment branch; 1920x1342 and 1920x1350 on the current `main`):**
  - title, opening movie (16:9 band, black strips), movie skip (hold Minus) and load during a movie;
  - in-engine cutscenes, tutorial, field HUD, live battle HUD, victory back to the field;
  - System Menu, Load, Help, Return-to-title confirm, portrait dialogue;
  - a 55-minute soak (0 errors, flat memory);
  - 16:9 behaviour unchanged within run-to-run noise;
  - BOTW host regression: CHANGED by timing only.
- **NOT verified:**
  - on the phone: everything past early play, performance, heat, memory, touch controls, the outer screen;
  - equipment / items / map / shops (not reachable in the first chapter, on the Mac either);
  - later movies and the late game;
  - handheld;
  - a TOTK regression (BOTW's quick route showed none for the host change; TOTK has no Mac build here).

## Known limits and honest caveats

- **Docked only.** The Duo uses the docked size, 1920x1350 (`auto`) or 1920x1342 (1.43). Handheld was out of scope and never tested; GUESS that the same stubs would produce it.
- **Gated, not unconditional.** Every stub runs the game's original instruction first. It changes behaviour only when the window-size globals hold a picture taller than 16:9, which only the host's `-ResX/-ResY` puts there. A 16:9 run takes the original paths. It is not *byte-identical* to the old build's frames, but neither are two runs of the old build: animated effects differ by the same amount (VERIFIED, round 6).
- **About a quarter more pixels** (1920x1350 vs 1920x1080 = +25%). Expect more GPU time and heat on the phone (GUESS). `DM_FPS_TARGET=30` in `env.txt` is the fallback if it runs hot.
- **Cinematic cameras** that letterbox on purpose (`bConstrainAspectRatio`) now render full frame at 1.43 with the horizontal angle kept. None was seen in the first chapter.
- **Movies other than the opening one** were not reachable (no late-game save). The stub covers every movie made through the game's `CreateMovieScreen`; GUESS that all movies go that way.
- **The outer (folded) screen:** not tried. With `auto`, a window not taller than 16:9 gets 16:9 (the shape is read once, at start). With `DM_SCREEN_ASPECT=1.43` fixed in `env.txt`, the picture stays 1.43 whatever the window, which would mean bars at the sides of a wider screen (GUESS).
- **The movie band at 1920x1350** is computed for 1920x1344, so it is 0.4 % taller than 16:9 (a few rows); not visible on the Mac shots (GUESS that it is not visible on the phone either).
- **Shared host change.** `dm/host/loader.c` and `dm/host/main.c` are used by every game. Code reading shows the new paths run only for a profile with `screen_aspect on` (and, in `main.c`, `screen_aspect_args`), under `DM_SCREEN_ASPECT`, and for `loader.c` only on a build without a state page. A BOTW Mac regression from a fresh save showed no regression. TOTK was not checked.
