# The journey: eight rounds to a full-height FFR

Each round was one agent job (about an hour) with a written brief and a report. The point of this page is what each round learned. Most rounds' first idea was wrong in an instructive way.

## Round 1: feasibility, read only
- **Question:** can a UE 5.6 Switch game be made to fill a 1.43:1 screen the way BOTW does?
- **Findings:**
  - The PC mod's levers are all present in the Switch `main` as reflection names: `bConstrainAspectRatio`, `AspectRatioAxisConstraint`, `MaintainXFOV`, and the CRI `HandleManaComponent*` handlers.
  - `DM_SCREEN_ASPECT` did nothing for FFR: the game had no stubs to read the host state.
- **Verdict:** MAYBE, leaning yes for 3D, with the UI as the unknown. Estimate 25-50 h.
- **Limit:** no disassembly was allowed that session, so the source of the 1920x1080 was not found.

## Round 2: where does 1920x1080 come from? (code reading)
- **Done with capstone:**
  - the window-size globals (`0x77c61a8` / `0x77c61b0`) with their 1280x720 startup defaults and the `-ResX=` / `-ResY=` command-line parser;
  - a "game-side resolution switch" `main+0x417735c` with `movk #0x438` (1080) / `#0x2d0` (720);
  - several other 1920x1080 constant pairs.
- **Recorded in:** the notes file of the time, now the Screen shape section of the game note.
- **Lesson:** the round used all its turns reading code and wrote no report. Later briefs demanded an early report.

## Round 3: patch the constants, and the bars stay
- **Changes:**
  - `screen_aspect on`;
  - a host route adding `-ResX=1920 -ResY=1344`;
  - six unconditional `movk` cuts (1080 → 1344, 720 → 896).
- **Result:** the swapchain and the screenshots became 1920x1344, but every frame had exactly **132 black rows** at the top and the bottom. The game was still drawing a centred 16:9 picture.
- **Two hypotheses:**
  - (A) the size patch never took effect;
  - (B) Unreal constrains the camera aspect inside a taller frame.

## Round 4: A, then B, then the host (first full-height frame)
- **A was true.**
  - The log still said `WindowInitialize ... first 1920x1080`.
  - A probe on the window-size writer showed 0x780 x 0x438 arriving from `main+0x33a75ec`, the **`r.SetRes` cvar sink**.
  - The round-3 functions were never called at all.
  - **Key insight: probe the writer of the value, don't guess the constant.** Cutting the sink's Y to X·0.7 gave `WindowInitialize 1920x1344`.
- **Then B was true too.**
  - The 3D sat in an 868-row band and the UI shrank.
  - Reflection gave `bConstrainAspectRatio` = `FMinimalViewInfo+0x68` bit 0, and a bit-test scan found the projection function.
  - Skipping the test and forcing Maintain-X FOV (the PC mod's trick) filled the view rect.
- **Then the host.**
  - The frame was 1920x1344 but presented squashed into 16:9.
  - `loader.c` returned before reporting the shape for a build without a state page.
- **Result:** 0 dark rows on the title and the tutorial, the UI at the same scale as 16:9, edge prompts at the real corners.
- **Still to do:** everything was unconditional, and nothing had been checked beyond two frames.

## Round 5: movies stretch
- **Found:** the opening movie filled all 1344 rows, stretched 1.244x (correlation 0.949 with the stretched 16:9 frame). In-engine cutscenes were fine (round moon).
- **Cause:** the CRI movie is a UMG widget added full screen. The PC mod's movie handling does not apply, because there it is not a viewport widget.
- **Fix:** after `AddToViewport`, `SetAnchorsInViewport` to a centred band of (9/16)/0.7 of the height. The movie became a correct 16:9 band.
- **New problem:** the strips showed the dim 3D scene behind the widget.

## Round 6: black strips, the gate, the battle HUD
- **Black strips:** world rendering is turned off in the movie stub (the inlined `SetEnableWorldRendering`) and back on in `RemoveMovieScreen`. The strips became pure black.
- **The gate:** all stubs now run the original instruction unless the window-size globals are taller than 16:9.
  - The first gated sink had an arithmetic bug: it divided by the 9·W the check leaves behind. It computed a height of 149, the gate switched itself off, and round 3's centred picture came back. A frame showing the bug made it obvious. Fixed.
- **16:9 proof:** the gated 16:9 build is not byte-identical to the old frames, but a control run of the *old* build differs from itself by the same amount (animated fire).
  - **Insight:** byte-identity was the wrong test for this game. Compare against run-to-run noise.
- **Other changes:**
  - the six round-3 `movk` cuts were dropped (proved unused);
  - the live battle HUD was verified (turn bar on top, HP/MP bottom-right);
  - a launcher capability was declared so *Picture shape* appears.

## Round 7: breadth and the long soak
- **Sampling:** a playthrough from a seed save, with shots every ~600 frames: title menu, cutscenes with Auto/Log/Skip, portrait dialogue, a battle won, System Menu, Load, Help, the Return-to-title confirm. All clean at 1.43.
- **Not reachable in chapter 1:** equipment, items, map, shops.
- **Safety net:** a disassembly showed `RemoveMovieScreen` skips its body for a dead widget. So a `UWorld::BeginPlay` stub was added to turn world rendering back on at every level start.
- **Soak:** 55 minutes, 0 errors, memory flat at about 510 MB RSS. The route stalled on a tutorial for the last 35 minutes, so it proves stability, not coverage.
- **Round 7B (in parallel):** built the iOS shader library on its own (73,496 shaders, 1 h 50 min). It was done in a scratch folder, because building in place would have deleted the Mac library the test runs used.
- **Gaps:** the round hit its turn cap before the movie-skip test and the BOTW regression actually ran.

## Round 8: closing the gaps
- **Skip:** a movie is skipped by **holding** Minus. Round 7 had only tapped it. A held skip and a load from the System Menu during a movie both bring the 3D back at full height, with and without the safety net.
  - **Insight:** the native path handles both; the net is insurance only.
- **BOTW:** a regression of the host change (before vs after the state-page change, on the experiment branch) from a fresh-save route gave CHANGED, by timing only. There were 0 shader changes and 0 new errors.
- **Side by side:** 16:9 and 1.43 UI frames differ only by the expected taller layout.

## On the phone: the startup order and the window's own shape
- **First phone build: still 16:9.** The device log showed 1280x720, then 1920x1080, and no `game arguments for the screen shape` line. On iOS the host starts loading in the app's `main()`, before the launcher's Play sets *Picture shape*; the arguments were built during that load. They are now added when the guest starts. The Mac never showed it, because there the environment is complete before the host starts.
- **`auto` reads 1.422, not 1.43.** The Duo's inner-screen window measures 1.422:1. At the host's 48-row step that is 1344 rows, a picture slightly wider than the window. A per-game `screen_aspect_step` (default 48; 2 for this game, which takes any height) gives 1920x1350, the window's own shape.
- **Phone result** (owner's playtest, docked, a couple of hours): it looks good, no bars, and the thin lines of the earlier phone build are gone. The one flaw is that the inner screen's rounded corners partly cover a button prompt in a corner of the picture; the owner does not consider it a problem. The rest is listed as unverified in [VERIFICATION.md](VERIFICATION.md).
- **Upstream form:** the change was redone on the current `main` as three commits (host, game, docs), with the game's findings in its note, and checked again on the Mac (1.43, 1.422 and 16:9).

## What carried the work
- **Probes over theories.** `DM_PROBE` on the writer of a value settled in one run what two rounds of reading had not.
- **Reflection names as a map.** UE's ASCII property names lead to offsets, and the offsets lead to the code that tests them. No symbols were needed.
- **Numbers on every frame** (`bars.py`, `stretch.py`), plus eyes on the same frames at 16:9.
- **Short rounds with written reports.** Each brief started from the last report, so a round that ran out of turns cost little.
