# Game state

The games' own state: saves, scripted state, and behaviour that looks like a host bug but is not. Each entry: symptom, cause, fix, the games it was found on. The [symptom index](../agents/symptoms.md) lists every symptom.

## Game behaviour that is not a host bug

### Most draws are in command buffers replayed later

- **Symptom:** "stuck" at a screen with one draw per frame.
- **Cause:** usually not stuck: most draws are in recorded command buffers replayed later.
- **Fix:** dump the passes (`DM_NVN_PASSDUMP`, [04, Diagnostic switches](../agents/04-graphics.md#7-diagnostic-switches-host)) before assuming the game logic is blocked.

### Buttons mapped by position: B confirms

- **Symptom:** menus ignore A.
- **Cause:** not a host fault: the game maps its buttons by position, B confirms and A goes back (its prompts say so).
- **Found on:** [DARK SOULS: REMASTERED](../../dm/games/01004AB00A260000/README.md) (SDK 4.5.0). The first boot shows two notices before the title menu ("Unable to connect to the network", then "Game will start in offline mode"), and a new game first walks through Brightness, Options and Button settings.

### Any Lua error quits a LÖVE game

- **Symptom:** a crash in `main+0x339c00` a second or two into the title, in love-nx's video module teardown (`love::video::theora::Video` → `~Worker`; its thread released the worker that the closing module deletes too).
- **Cause:** the Lua state was closing: on the Switch, Balatro's `love.errhand` returns at once, so any Lua error quits. A `print` at the top of `love.errhand` in a copy of the RomFS (`DM_ROMFS=<copy>`) gave the error: `Shader uniform 'distortion_fac' does not exist` (the capture run had no shader library, so every program linked with no uniforms), then `bad argument #2 to 'send' (number expected, got boolean)` (a `bool` uniform reported as `GL_UNSIGNED_INT`).
- **Fix:** look for the Lua error first; the two errors here were host faults in the GL layer's shaders and uniforms (see [GL shaders put together at run time and captured](rendering.md#gl-shaders-put-together-at-run-time-and-captured) and [GL uniforms, pipelines and attributes](rendering.md#gl-uniforms-pipelines-and-attributes)).
- **Found on:** [Balatro](../../dm/games/0100CD801CE5E000/README.md) (SDK 18.3.2, LÖVE 11.4; one boot).
- **Check:** probing the destructors (`DM_PROBE`) and logging every object the Lua GC released (`DM_PROBE=main:0x18b920@x0+0`: the module proxies all at once) showed it was a shutdown, not a premature collection.

### TV latency calibration's late, beat-timed listening window

- **Symptom:** the TV latency calibration ("press A when you hear the fourth beat") ignores A.
- **Cause (not a host bug):** docked, the first boot runs it (scene script `main+0x4c0820`). It starts listening only `0x3c0` frames (16 s) after the prompt, through the active controller (`main+0x22b0` id `0x3ed`, virtual button 4 = A), and passes when about ten presses keep a steady offset within −5 to +13 frames of the cue (evaluation `main+0x2948c0`; offset = cue ticks at `+0x34` / about 17 ticks per frame, about 480 per beat).
- **Testing it:** scripted presses at fixed seconds drift off the beat; use frame-timed `DM_KEYS` at the bar period (117.12 frames at its 123 BPM) and read each press's offset with `DM_PROBE=main:2951f0@34`. A passed calibration is saved per TV panel identity (the host's all-zero one included, [Default display panel identifier](services.md#default-display-panel-identifier)) and not asked again.
- **Profile:** it plays handheld with Boost (`op_mode handheld`, `perf_mode boost`), which skips the TV setup and keeps the 1080p draw size.
- **Found on:** [Rhythm Heaven Groove](../../dm/games/0100D9F01D474000/README.md) (SDK 21.4.0).

### "Failed to authenticate" at the title: offline play only after a recent online login

- **Symptom:** A at the title shows "Connecting to Battle.net", then "Failed to authenticate. Please try again."; OK goes back to the title, and every try ends the same way. No `[RED]` line.
- **Cause (not a host bug):** the game's own policy. It allows offline play only within 30 days of its last Battle.net login, kept in its settings as "User Last Online"; a save that was never online has no such setting, so offline is refused, as on a console that never went online. The host is offline (nifm unavailable, the account token and Nintendo Account requests fail), and no answer of those services passes the check: the login is the game's own Battle.net request.
- **Fix:** a rewriter cut in the game's `patches.py` sets the offline-allowed flag, so the game behaves as a console that was online within 30 days; the title then goes to the main menu, where Offline is chosen when a character is made. The game's code is where the cause lies, so the cut is the fix: a fixed cut for 1.0.34.0 and the same cut as a function-matched rule (`MATCH_CUTS`) for the game's other builds that keep the function.
- **Found on:** [Diablo II: Resurrected](../../dm/games/0100726014352000/README.md) 1.0.34.0 (SDK 11.4.3). The check and its 30 days were first described in d2r-mobile's notes on a community offline fix; the cut here is its own.

## Scripted state

### A scripted run on a physical iPhone (`DM_CTL` pushed with `devicectl`)

- **Symptom:** a measurement on an iPhone needs someone to hold the phone and press the same buttons each run. No tool on a Mac puts touches into a physical iPhone (Xcode's device interaction lists simulators only), and a `DM_KEYS` list timed in seconds drifts with the prepare step and the heat.
- **Cause:** nothing in the host: `DM_CTL` was written up for the Mac only. Its reader opens the file again at every poll and reads on from its last offset (`ctl_main` in `hle_hid.c`), and the iOS app's working directory is its `Documents` folder, so a longer copy pushed over the file counts as appended lines.
- **Fix:** start the game with `DM_CTL=ctl.txt` and `DM_LAUNCHER=0` in the launch environment (`xcrun devicectl device process launch --device <udid> --environment-variables '{"DM_CTL":"ctl.txt","DM_LAUNCHER":"0"}' <bundle ID>`; without `DM_LAUNCHER=0`, an app packed with `dm/launcher.json` stops on the settings screen; add `"DM_SAVED_CHOICES":"0"` when a run needs tested defaults instead of the player's saved choices), and for each step push a longer copy over the old one: `xcrun devicectl device copy to --device <udid> --domain-type appDataContainer --domain-identifier <bundle ID> --source ctl.txt --destination Documents/ctl.txt`. Push an empty file before the launch, or the last run's lines play again. The eyes are `xcrun devicectl device capture screenshot --device <udid> --destination shot.png` (the whole screen, the frame counter included) and `Documents/log.txt`, which is line buffered: copy it out and wait for the line a step should cause. `DM_SAVE=<folder>` (relative to `Documents`) together with `DM_SAVE_SYNC=0` in the launch environment gives the run a save folder of its own without Cloud saves pulling into or syncing over the player's save; an empty folder is a new game. `xcrun devicectl device info processes --device <udid>` finds the process to end (`xcrun devicectl device process terminate --device <udid> --pid <pid>`).
- **Limit:** system UI is out of reach (Control Center, alerts, the Home screen), and the phone has to be unlocked for the launch. On a foldable the capture takes the primary display, which is black while the phone is open: `xcrun devicectl device info displays --device <udid>` lists both with a `uniqueId` and which one is active, for `--display-unique-id`. The log's lines carry no time: bracket an event by the nearest `[longframe] frame N (T s)` lines, or by the Mac's clock at the poll that first saw it.
- **Found on:** [The Legend of Zelda: Ocarina of Time](../../dm/games/0400486024DEC000/README.md) on an iPhone Duo (2026-11-09, iOS 27.3 beta): the title movie's `first picture` line, two `A~0.2` lines for a new game, a screenshot every 15 s to the opening movie's `end of stream`, the same route a dozen times (2026-11-09 and 11-10) with different switches.

### The software keyboard in scripted runs (`DM_KBD`)

- **Symptom:** in a scripted run, a screen goes back by itself right after a confirm; the log shows `swkbd: … → no window, treated as cancel`.
- **Cause:** the confirm opened the system keyboard (`swkbd`, name entry). Without a window the host answers "cancel" by design.
- **Fix:** pass `DM_KBD=<text>` to answer it.
- **Found on:** [Fire Emblem Engage](../../dm/games/0100A6301214E000/README.md) (its appearance choice).

### Player join screens (`hid::StartLrAssignmentMode`)

- **Symptom:** a player join screen that ignores A (a character select with four "L + R to join" slots after the title).
- **Cause:** the game calls `hid::StartLrAssignmentMode` and waits for L and R pressed together on the join screen itself, then a character choice with A.
- **Fix:** in `DM_KEYS` that is `L+R~0.5` while the screen is up (presses on the title before it are lost).
- **Found on:** [Super Mario 3D World + Bowser's Fury](../../dm/games/010028600EBDA000/README.md).
- **Note:** on the game select, holding the stick right for a second (`7:LRight~1`) switches to Bowser's Fury, which also uses `nvnTextureGetSwizzle` and `nvnTextureGetStorageClass`. Map and level movement read the left stick only: `DM_KEYS` takes `LLeft` / `LUp` / `LRight` / `LDown`. A working route into World 1-1 on a fresh save: `DM_KEYS=6:A,10:A,14:L+R~0.5,17:A*3/2,24:Plus*6/3,45:A*6/3,66:LUp~1,70:A,74:LRight~1,78:A,82:LLeft~1,86:A` (World 1-1 by frame ~6000).
