# FINAL FANTASY CRYSTAL CHRONICLES Remastered Edition (`0100CE4010AAC000`)

Update 1.0.3 (v196608) over the base cartridge (v0 = 1.0.0, whose control data says display version 1.0.1), SDK 8.2.1. Unity 2018.4.2f1 IL2CPP with FMOD, on NVN. Modules `main`, `subsdk0` (the movie module) and `sdk`. Brought up on the Mac on 2026-10-25: boot, intro movies and in-engine cutscenes, title, the village, field and dungeon play with Mog carrying the chalice, at 30 fps. Not tried on an iPhone; an IPA has not been built and its size is not yet measured. The Mac app (`--platform mac-app`) is 5.34 GB (RomFS 3.9 GiB and Mac shader libraries 1.1 GiB). A Mac screenshot of field play was captured on 2026-10-26.

Build IDs (first 16 hex digits, as cheat files name them): 1.0.0 `DF154E1D08E39646`, 1.0.1 `687AB956C7A3914B`, 1.0.2 `1369AD3EA91E2C40`, 1.0.3 `E1D8B399B787AE41` (the version table of [switch-cheats-db](https://github.com/HamletDuFromage/switch-cheats-db/blob/master/versions/0100CE4010AAC000.json)). Only 1.0.0 and 1.0.3 were on hand.

## What it needs

| Setting | Where | Why |
|---|---|---|
| ThreadedStreamBuffer load-acquires (8 sites) | the engine-wide rule in `dm/tools/engine_patches.py` (Unity 2018), matched by function in any build | without them the boot deadlocks in 3 of 5 runs: [Unity's stream buffer handshake loses a wake-up on Apple cores](../../../docs/reference/threads.md#unitys-stream-buffer-handshake-loses-a-wake-up-on-apple-cores) |
| the profile's other keys | [`game.tsv`](game.tsv) | the provisional profile's static guesses (`build_ipa_from_nsp.py` / `profile_guess.py`), unchanged: they boot and play |
| 60 fps target and 30 Hz CFlat gameplay | [`game.tsv`](game.tsv) and [`patches.py`](patches.py) | Unity renders at 60 fps while CFlat runs on its original clock. See [Frame rate](#frame-rate). |

`dm/tools/sdk_patches.py`'s SDK-wide rules cut its `sdk` build (`5fd4f531c1195e9e5510c9e73f22cd39`, Super Smash Bros. Ultimate's).

## Code

- **Rewriter: a jump-table form of its own.** `main+0x2d103cc` and `+0x2d10590` (1.0.0) index an offset table with a register masked in the block that branches in (`and x6,x17,#0x7ff; …; cbz w18,L`), while the bounds check in the dispatch block masks the same source again (`L: and w18,w17,#0x7ff; cmp w18,#3; b.hi`). The [jump solver](../../../docs/reference/rewriter.md#jump-tables-proved-over-control-flow) proves it: both masks are of the same `w17`, so the check narrows the index too.
- **The freeze.** All guest threads asleep on condition variables before the first frame; the main thread in `AcquireSemaphore` after posting a command to `UnityGfxDeviceWorker`, the worker one wait later. The cause is a store-release followed by a plain load in Unity's `ThreadedStreamBuffer` sleep handshake (details and the fix in the threads reference above). Since 2026-11-09 an engine-wide rule finds the 8 sites by their four functions in any build (`dm/tools/engine_patches.py`: 1.0.0 and 1.0.3, and Raging Loop's Unity 2018.3); until then 1.0.3's `patches.py` registered them. To carry the sites by hand, match ±24 instructions around each with PC-relative immediates masked: each 1.0.0 site had exactly one match in 1.0.3, all moved by +0x25380. On the base cartridge's build (1.0.0, main `df154e1d08e3964689eecef47fc057e6`) the rule puts them at `main+0x1e426d0`, `0x1e42cdc`, `0x1e42dd4`, `0x1e42e58`, `0x1e43028`, `0x1e43118`, `0x1e4319c` (`080140b9` → `08fddf88`) and `0x1e43448` (`290140b9` → `29fddf88`), the sites found by hand before.

## Files and shaders

- The game's own maps and effects use 1,207 shaders kept as whole GLSLC outputs in the TextAsset `shader.switch.vfxsb` of `Data/resources.assets`, not in Unity `Shader` objects. Before `shader_split.py` read Unity TextAssets the terrain drew with black holes and the log listed ~57 keys "not in the shader map": [GLSLC outputs in a Unity TextAsset](../../../docs/reference/shaders.md). The split gives 31,525 shaders for 1.0.3: 31,509 graphics shaders (1.0.0: 31,635) and the 16 compute kernels below.
- The 3 Unity 2018.4 `ComputeShader` objects (`EyeHistogram`, `Internal-BlendShape`, `Internal-Skinning`: 16 kernels) are read since `unityfs.py` carries the 2019.4 layout their type hash `1a95529a…` names (ecbeae1); no run has asked for one.

## Frame rate

- Stock uses present interval 2 (30 fps). `BootController.Awake` sets both `Time.captureFramerate` and `Application.targetFrameRate` from its 30 fps setting. Unity's TimeManager then advances game time by 1/30 second per rendered frame. `CFlatEngine.Update` and `LateUpdate` also advance the original game's loop once per Unity frame. For example, the native CFlat update adds one to its frame counter and `FadeManager.UpdateTimer` subtracts one from its countdown. Changing presentation alone makes both clocks run twice as fast.
- The shared Unity limiter finds `Application.targetFrameRate` and applies the profile's 60 fps target. At that target the [matched timing patch](patches.py) gives Unity elapsed time and runs both CFlat callbacks only when the frame crosses a 30 Hz boundary. Both decisions use the same frame timestamp. The callbacks can run at most once per draw, as at stock, and use their original cadence with `DM_FPS_TARGET=30` or `0`.
- The rewriter checks the CFlat callbacks and the Unity timer and refuses the native 60 fps target if a required function or the shared Unity target field is missing. The functions and sites match on both 1.0.0 and 1.0.3. This is a game-bound correction because the capture setting and CFlat tick rate belong to Crystal Chronicles.
- `PadController.UpdatePad` runs inside `CFlatEngine.Update`, but Unity menus read its cached button edges every draw. The first 60 fps patch let one A press appear on two consecutive draws in the Terms menu. The rewriter checks the pad layout and clears the previous press, release and repeat flags on a draw without a CFlat tick. It keeps held buttons, analog input and the 30 Hz repeat counter. One A press opened Terms once and one Down press moved one menu item in matching 1.0.3 runs at stock 30 and corrected 60 fps.
- Mac mini (Apple M6, macOS 27.2.1, 1920×1080), 1.0.3, ten seconds at the first-run autosave notice. The stock build presented 299 frames at 29.97 fps with 33.33 ms p95 frame time. The patched build presented 599 at 59.90 fps with 16.67 ms p95. Probes measured both CFlat callbacks at about 30 Hz in both runs.
- The rebuilt 5.0 GB Mac app launched with the default 60 fps target. A separate 1.0.3 run with `DM_FPS_TARGET=30` requested present interval 2 and ran one CFlat update per draw.

## Mac routes

- Run with `DM_GAMES_DIR` unset (the profile is here) and `DM_ROMFS=<extract>/v196608/RomFS`. The intro reaches the title at about 105 s, the in-engine opening plays by itself.
- With lldb on the running game, ignore `EXC_BAD_ACCESS` / pass `SIGBUS` and `SIGSEGV` (the host's write-protection faults) and always detach (`-k "process detach"`); a debugger killed while attached takes the game with it ([05-debugging.md](../../../docs/agents/05-debugging.md)).

## Found on this game

General changes first needed here; each applies to every game:

- **Jump tables masked in the predecessor block** (now the [jump solver](../../../docs/reference/rewriter.md#jump-tables-proved-over-control-flow), `dm/tools/jump_solver.py`).
- **`patches.py` of profiles in `DM_GAMES_DIR`** (a provisional profile can carry cuts; `patch_nso.py`, `build_ipa_from_nsp.py` `patch_files`).
- **Unity ThreadedStreamBuffer memory order:** [threads reference](../../../docs/reference/threads.md#unitys-stream-buffer-handshake-loses-a-wake-up-on-apple-cores).
- **GLSLC outputs in Unity TextAssets** (`unity_text_glslc`, `unityfs.text_assets`): [shaders reference](../../../docs/reference/shaders.md).

## Open

- The ThreadedStreamBuffer load-acquires on 1.0.1 and 1.0.2: the engine-wide rule matched 1.0.0 and 1.0.3 (2026-11-09); the two between were not on the drives to check.
- The 60 fps patch was measured through the 1.0.3 startup. A fresh save requires the player to review the Terms of Use and Privacy Policy before starting a caravan. Field and dungeon play at 60 fps and a live run of 1.0.0 remain to check.
- iPhone: not tried; build an unsigned IPA and record its packaged size in this note.
