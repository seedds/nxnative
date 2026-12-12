# Tools used for the FFR Duo-shape work

These are the scripts that found the patch sites and checked the result. They are cleaned copies of the experiment scripts, with no machine paths: set the environment variables below. They are **development tools**, not needed to build or play.

Python needs `capstone` (5.x), `numpy` and `Pillow`. The `.sh` scripts need a Mac build of the game: `scripts/build_ipa_from_nsp.py "<FFR folder>" -k path/to/prod.keys --platform mac`, which makes `<FFR folder>/0100606026F12000_build`. They also need the host built from this branch: `make -C dm/host GAME=0100606026F12000`.

| Variable | Meaning | Default |
|---|---|---|
| `FFR_BUILD` | the game's build folder (`…/0100606026F12000_build`) | required |
| `FFR_OUT` | where logs, saves and screenshots go | `./ffr-out` |
| `FFR_REPO` | this repository | three levels above the script |
| `HOSTBIN` | the `dmhost` to run | `$FFR_REPO/dm/host/gen/0100606026F12000/dmhost` |
| `PY` | Python for the rewrite | `python3` |

`main` below means the decompressed, relocated image: `$FFR_BUILD/patched_v65536/main.patched.bin`, or a `run_rewrite.sh` output. Offsets in it are the `main+0x…` offsets used in the docs.

## Running the game headless

| Script | What it does |
|---|---|
| `shots.sh <tag> <1.43\|none> <1920x1344\|1920x1080> <patched dir> <frames> [timeout]` | Runs FFR once, headless, with a pad route (`KEYS`, default: the README's new-game route at 30 fps) and screenshots at the listed frames. It writes `<tag>.log`, `<tag>.rss` (RSS every 30 s) and `<tag>_<frame>.png`. `SEED=<save dir>` starts from a copy of an earlier save. It refuses to start if a `dmhost` is already running: run **one game at a time**. |
| `run_probe.sh <tag> <patched dir> <main:0xOFF,...> [frames] [timeout]` | `shots.sh` at 1.43 with `DM_PROBE`, which logs registers each time code reaches an offset. This is how the `r.SetRes` sink was found: probe the writer of the window-size globals (`main:0x5250f0`) and read x1/x2 and the caller. |
| `run_rewrite.sh <out dir>` | Rewrites **only `main`** with this branch's `patches.py` (`dm/tools/patch_nso.py`) into a new folder, with no shader work. It links `sdk`/`subsdk0` from the build. Pass that folder to `shots.sh`. |

Useful routes (frame numbers at `DM_FPS_TARGET=30`, VERIFIED in the test runs):
- **Default route** (fresh save): title about f1400, opening movie f2300-6000, in-engine cutscene about f7000, Move/Sprint tutorial about f9800.
- **First battle:** add `f12400:B,f12550:B,f12700:B` to close the Turn Order tutorial; the battle HUD is up about f12480.
- **From a save in the first field:** `SEED=<a save> KEYS=f1500:A,f1700:A` (Continue) reaches the field by about f1800.
- **Movie skip:** hold Minus. A tap does nothing.

## Judging frames

| Script | What it does |
|---|---|
| `bars.py <png>...` | Dark rows at the top/bottom and dark columns at the left (max channel ≤ 8), plus the mean. 0/0 = no bars; 132/132 at 1920x1344 = a centred 16:9 picture. |
| `stretch.py <1.43 png> <16:9 png>` | Correlates a 1920x1344 frame with a 1920x1080 one under three hypotheses: stretched, centred (rows 132-1212), or cover-scaled. It tells a stretched movie from a correct band. |
| `sheet.py <out.png> <cols> <width> <png>...` | A labelled contact sheet, for comparing the same frames across runs or aspects. |

## Reading the binary

| Script | What it does |
|---|---|
| `ffr_dis.py <main> <off:len>...` | capstone disassembly of ranges (hex), with the raw words. |
| `find_prop.py <main> <PropertyName>...` | Finds a UE reflection property name, the `FPropertyParamsBase` entries pointing at it, and disassembles any code pointers there (the bit setter shows the field offset and bit). This found `bConstrainAspectRatio` = `+0x68` bit 0. |
| `scan_bit.py <main> <hex off> <bit>` | Every `ldrb wN,[xM,#off]` followed within 4 instructions by `tbz/tbnz wN,#bit`. These are the code that tests a bool field, such as the projection's constrain test. |
| `scan_glob.py <main> [text end]` | Code that loads or stores the window-size globals, directly or through the GOT. The offsets are FFR's; edit them for another game. |
| `scan_refs.py <main> <hex target>...` | `b`/`bl` callers of a function and 8-byte data pointers to it (vtables, reflection). |
| `scan1080.py <main> <hex start> <hex end>` | `movz/movk` of 1080/720/1920/1280. Lesson from round 3: many hits, and the obvious one never ran; probe instead. |
| `chk_stubs.py <main.patched.bin> <patch area size>` | Follows the `b` at each of the six stub sites into the patch area and disassembles the cave, to check the stubs after a rewrite. |
| `chk_patch.py <reference main> <new main>` | Word-by-word difference of two rewritten mains, plus the stub sites. |

## iOS shaders without the full build

| Script | What it does |
|---|---|
| `ios_shaders_driver.py <repo> <scratch folder> <game _build folder>` | Runs only the pipeline's iOS shader stage (`build_ipa_from_nsp.build_shaders`, iOS). `build_ipa_from_nsp.py` has no shader-only stop.<br>**Use a scratch folder:** run in place, the stage deletes and rebuilds the Mac shader library that headless runs use. The scratch folder needs APFS clones of `shader/pkg`, the cache db and memos, plus a copy of the derived profile. Then move `ios/b-<chain>.img` and `.key` into the build's `shader/ios/`.<br>It needs `DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer` if `xcode-select` points at the Command Line Tools. It took 1 h 50 min for 73,496 shaders on a shared Mac. |
| `check_reuse.py <repo> <game _build folder>` | Recomputes the iOS shader reuse key, to check that the next `--prepare-xcode` build will reuse `shader/ios` instead of compiling again. `patches.py` edits do not change the key. |

These two import the pipeline's internals (`scripts/build_ipa_from_nsp.py`), so they may break when that script changes. Read them before running.
