# Kirby's Dream Buffet (`0100A8E016236000`)

Base game 1.0.0 (v0) and update 1.0.0a (v65536), SDK 13.3.0, HAL Laboratory's engine and Basil scripts on NintendoWare, NVN. Modules `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The Mac title, hub and solo Single Minigame reach 60 fps. Both releases have byte-identical executable modules and RomFS contents.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000` | [`game.tsv`](game.tsv) | no system resource; the game sets a 3.14 GB heap in the 3.25 GB heap region |
| `modules main subsdk0 sdk` | `game.tsv` | the game demuxes its WebM with NintendoSDK_movie; the host decodes VP9 video and Vorbis audio |
| BaseSystem initialization before dependent Info setup | `dm/tools/engine_patches.py` | engine-wide HAL Basil rule: the game's parallel initialization caches a manager before the job that creates it finishes; see below |
| 60 fps scene defaults | [`basil_defaults.tsv`](basil_defaults.tsv) | selects the game's one-refresh fixed-rate mode and gives its variable-rate mode a 60 fps target |

All 4,503 shaders are built for the Mac.

## Frame rate

`Scn.Step.PerformanceCtrl.ResetCurrentMode()` selects `CfrDrop30` by default. Its own `CfrDrop60` mode changes the scene loop from two refreshes per update to one. The engine's `get_TimeSpanForUpdate()` divides the refresh count by the update count, so the time passed to gameplay falls from two 60 Hz ticks to one as the update rate doubles. When `IsSeparatelyMode` selects variable-rate timing, the second edit changes the argument of `SetTargetFps` from 30 to 60. That mode keeps its elapsed-time smoothing and three-tick maximum step.

The packer finds the named controller in the Basil archive directory and verifies the compiled unit before editing a private RomFS image. The unit contains the mode enum, its selection and both timing paths. Other scripts can change or move it. A changed or ambiguous controller keeps the original image. This has **game** binding. NVN already receives present interval 1, and Forgotten Land's controller chooses a different variable-rate policy on the same engine.

On an Apple M4 Pro (macOS 27.2.1), the standing hub went from 300 to 601 frames in a ten-second sample. Median on-screen intervals fell from 33.33 to 16.67 ms, with zero discarded frames in either run. The title measured 30.0 and 59.9 fps. From closing the skipped intro to starting the next attract movie took 53.60 and 54.08 seconds respectively. The decoder played 20 seconds of that movie in 19.48 and 19.47 seconds.

In Battle Mode's offline Single Minigame on Sweet difficulty, Kirby stood still while three CPU opponents played. Ten seconds of active play averaged 29.5 fps stock and 59.8 fps in the packaged 1.0.0a app. The 99th-percentile frame time fell from 33.38 to 16.73 ms. The game picked different stages in the two runs. The HUD counted down 9 game seconds in 9.01 real seconds stock and 16 in 16.27 seconds at 60 fps. A probe at minigame setup confirmed one update per two refreshes stock and one per refresh in the app.

A separate diagnostic selected the variable-rate branch on the title screen. The native setter received 30 fps and wrote a refresh divisor of 2 with the stock settings. With the packed settings it received 60 and wrote a divisor of 1. The game produced 30.0 and 59.9 fps respectively.

## Intro transition: initialization dependency

**Resolved ([issue #1569](https://github.com/seedds/nxnative/issues/1569)).** Both skipping the intro and letting it finish crashed at `main+0x7f23ec`, address `0x8`, LR `main+0x7f14d8`. On an M4 Pro the original code failed after 7.6 s with `DM_KEYS=5:Plus`, and after 38.4 s without input. The font errors were separately resolved before these runs.

The fault is Basil's integer member-load instruction: `Scn.Step.Info.RewardGet.MasterImpl.OnUpdate()` reads `_gamePause.__bf_IsPause`, but `_gamePause` is null. Its `OnSetup()` caches `Scn.Step.Modules.GamePauseManager`. `Modules.Initialize()` queues `InitializeBaseSystem`, `InitializeInfo` and `InitializeDecor` in one parallel batch; BaseSystem creates the manager while Info calls the dependent UI setup. A targeted trace captured the null cache assignment at 6.9021 s on one worker, then the source manager's initialization at 6.9029 s on another, followed by the exact crash. Both workers belong to that same batch. The native queue claims tasks under its mutex and waits for every worker's completion LightEvent before returning; both events start unsignalled and clear automatically.

This is a dependency in the game's own code. The existing movie Stop/destructor fences do not order these jobs, and `DM_PREEMPT=1` still reproduced the crash. Shared decoder/event code is left alone. Logging before the source read can hide the race by changing timing; it is not a fix.

The engine-wide structurally matched patch in `dm/tools/engine_patches.py` wraps `Parallel.Manager.Add` so only the exact `Scn.Step.Modules` / `InitializeBaseSystem` task invokes `ExecuteAndWait` before `InitializeInfo` and `InitializeDecor` are queued, tracks the `InitializeBaseSystem` worker stack in the task runner to defer any `UiSys.Master::OnSetup` call from `CreateMaster` during `InitializeBaseSystem`, and flushes deferred `OnSetup` calls when `ExecuteAndWait` finishes the subsequent `InitializeInfo`/`InitializeDecor` batch (handling Forgotten Land's reverse `AdviceWindow` → `ReplaceTextureMaster` dependency without altering Dream Buffet's queue behavior, where `InitializeBaseSystem` creates no `UiSys.Master`). Structural discovery anchors on Basil's native-method registration hashes for `Parallel.Manager.Add` (`0x8d9bcd82`), `ExecuteAndWait` (`0x0b8ea035`) and `UiSys.Manager.CreateMaster` (`0xf5f9771c`), plus `"%s.OnSetup(UiSys.Master)"`, deriving `args_offset`, prologues and the single `OnSetup` call site directly; a missing or ambiguous invariant installs no patch. There are no fixed addresses or game checks in the host, no sleep, movie skip or null guard. The binding is **engine**, at its loosest correct scope: both Kirby's Dream Buffet and [Kirby and the Forgotten Land](../01004D300C5AE000/README.md#audio) (`#450`, `#3803`) exhibit this `Scn.Step.Modules.Initialize()` dependency race across two HAL Basil engine builds.

The extra queue wait occurs during module initialization. The short name predicate also runs for other Add calls; its CPU cost is estimated negligible, while the change in scene-loading time from ordering the dependent jobs has not been measured.

For the inspected v0, native Add is `main+0x76b2f0`, ExecuteAndWait `main+0x76b3e8`. In `basil/ScnCommon.bin`, Modules.Initialize queues the three jobs at `0x3ae28`, `0x3ae34`, `0x3ae40` and waits at `0x3ae48`; BaseSystem assigns GamePauseManager at `0x3bb8c`; RewardGet.OnSetup caches it at `0x45faac`; OnUpdate reads it at `0x45fc74` and its IsPause field at `0x45fc7c`. These offsets describe this build; patch placement uses the structural locator.

## Mac routes

- Build the supplied folder with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac-app` for the double-clickable 1.0.0a app. Add `--package v0` to select the base game.
- From an empty save, no input lets the intro finish; `DM_KEYS=5:Plus` skips it. Both routes must reach the scene after the movie without the null read.
- `A` at the title enters the hub. The 30/60 fps comparison used `DM_KEYS=5:Plus,16:A` on a fresh save and measured seconds 25–35 with Kirby standing on the starting plate, facing Main Menu.

## Testing

- 2026-11-17, Apple M4 Pro (Mac16,7): original natural and skip routes reproduce the same crash. An ARM64 instruction replay verifies the inserted dependency boundary, unchanged queuing of Info/Decor and unrelated tasks, exact class/method matching, original context arguments, aligned stacks and preserved callee-saved registers.
- The fixed game, with no probes: the skip route reaches the title and continues presenting through 30 s; natural completion reaches the same title and continues through 60 s. A visible HUD-enabled 180 s title run also returns from two further attract-movie cycles without the crash. Another visible run enters the hub with `A`; its screenshot shows Kirby standing on the starting plate. These runs verify the transition and initial scene, not a completed race.
- All 4,503 Mac shaders are ready; the NSP script builds from the registered profile. The registry/matcher tests and Python lint/type ratchet pass. Final review added the task-runner matcher precondition; rewriting the real module with it is byte-identical to the live-tested code.

- 2026-11-17, MacBook Pro M4 Pro, macOS 27.2.1: full `regress.py check` of the [shared audio output-route rework](../../../docs/reference/audio.md#stereo-only-on-a-51-system), against main `2925d7af`, PASS over the 60 s intro/title route with real Core Audio enabled and muted (`DM_AUDIO=1 DM_AUDIO_MUTE=1`). The six-input DeviceSink queues six channels and its original stereo fold together, and the built-in stereo AudioUnit selects the fold. Its 10,000 logged callbacks had 0 underruns and 0 zero padding in both revisions. The separate movie AudioOut stays two-channel. All 4,503 shaders built in both revisions, no changed MSL or new interface/red finding; 29.9 to 29.9 fps, frame p99 33.36 to 33.37 ms, peak 3,679 to 3,690 MB. Physical six-channel route changes and iOS remain untested.

## Open

- The transition still logs a texture-type mismatch for shader `6927d8e65dd8ffe2_b`, slot 1. The captured title and hub look correct; other uses of that shader are unchecked. We should leave it for this fix.
- Full races, multiplayer and iOS remain untested.
