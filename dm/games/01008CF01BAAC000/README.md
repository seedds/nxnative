# The Legend of Zelda: Echoes of Wisdom (`01008CF01BAAC000`)

Update 1.1.0 (v196608) over the base game, SDK 20.5.1, NintendoWare G3d / Ui2d / Vfx / Atk / Font on NVN. Modules `main`, `subsdk0` (GLSLC), `subsdk1` (NintendoSDK_movie) and `sdk`.

## Status

Playable on the Mac: title movie and logo, file selection, the opening autosave and its reload, and Link's opening Suthorn Ruins corridor through the raised door, rubble jump and upper hall. Movement, jumping, sword input and the right-stick camera work. Both Mac and iOS shader builds produce all 9,858 libraries with no unresolved bindings. An unsigned IPA was built (about 7.8 GB); iOS gameplay remains untested.

## What it needs

| Setting | Where | Why |
|---|---|---|
| 4 GB address space, 256 MB alias and stack regions, `app_pool 0xCD500000` | [`game.tsv`](game.tsv) | NPDM declares no system resource; the game sets a 3.11 GB heap inside the 3.25 GB heap region |
| `mem_used 0x6400000` | `game.tsv` | the rewritten modules need 100 MB, exceeding the default 64 MB |
| `sys_resource 0` | `game.tsv` | NPDM META +0x14 is zero: virtual address memory is disabled |
| `pad_layout full` | `game.tsv` | the right stick rotates the camera |
| `depth_mode zero` | `game.tsv` | the game selects near-zero depth; offline pipeline bases must use the same vertex entry |

No game-specific rewriter cuts, SDK cuts or host branches are needed for the tested route. Only update 1.1.0 is registered; the base build has not been brought up.

## Rendering and shaders

- **Resolved: the Mac app had no shader-pair tables** ([Shader-pair tables in a Mac app](../../../docs/reference/shaders.md#shader-pair-tables-in-a-mac-app)), so the host skipped the pipeline prebuild although all 9,858 shader libraries were built. The first app had a 308.4 ms frame, 283.5 ms of it pipeline acquisition and 5.9 ms GPU work. With the tables an offline prebuild built all 7,495 bases with no failure. A player first reported audio over half a second ahead of the picture and drops to about 50 fps; after repacking, completing the prebuild and restarting the same opening, audio in sync or only slightly off and no stutter seen. This is playtest feedback, not a controlled cold-cache A/B (the learned pipeline list and the restart changed too), so neither a general synchronization fix nor hitch-free later play is established. Found by [PR #260](https://github.com/seedds/nxnative/pull/260).
- **Resolved: the bundled pipeline archive was built for the wrong depth mode** ([GitHub issue #758](https://github.com/seedds/nxnative/issues/758)). The missing `depth_mode` defaulted to `gl`, despite the near-zero NVN calls recorded below. The profile now declares `zero`; the [general mismatch check](../../../docs/reference/shaders.md#offline-pipeline-archive-and-profile-depth-disagree) compares the profile with runtime observations. The reporter verified rejection before the correction and acceptance of all 16 probed bases after rebuilding the archive. Their 150-second opening run did not cover the castle, so its improved fps samples do not establish castle or later-scene performance.
- **Archive validation (Mac):** both depth modes built all 7,495 bases. The same cached `157e1b96c8da` shaders and matching host revision `f8389959` rejected the GL archive and accepted the corrected archive (16/16 probes). This isolates archive selection on the opening route, rather than validating the latest chain or castle performance; reruns can reuse device caches, so their fps is not a cold-cache comparison. The scripts, archive-build logs, route logs, screenshots and `summary.json` are in `01008CF01BAAC000-work/issue758/` beside the NSPs. This key does not change the shader-library input digest: rebuild the archive and repack the app.
- **Open: short dips below 50 fps on entering the castle or changing scenes** (a later playtest, not sustained slow movement). A nearby foreground frame took 212.0 ms (189.7 ms submit/present, 7.1 ms GPU) with six new pipelines, 46 new shader libraries, 134.3 ms of pipeline and library acquisition and 34.0 MB of first texture uploads (6.7 ms); 145 hybrid draws, so the prebuilt stand-ins were in use. This does not isolate compiler CPU time, and other long transition frames had little or no pipeline work. Castle-entry timing with the corrected archive remains unvalidated: no castle save or repeatable input route was available for issue #758. Background-window timing is excluded.
- **Current:** lower-left window origin and near-zero depth, both selected from the game's NVN calls. The existing host handling used by [Link's Awakening](../01006BB00C6F0000/README.md#rendering) applies.
- **Resolved: a false red cube/2D warning at the first raised-door transition.** The particle fragment shader `aca252efc381a89d` (`region_common/effect/Common.ptcl`, BNSH at `0x59bc000`, variation 3868) chooses reflection cube slot 14 only when the first integer in uniform slot 13 is positive; otherwise it samples cube slot 13. The captured failing draw has that integer equal to zero and a valid 64×64 cube in slot 13. Slot 14 retains a 1408×792 2D depth-stencil texture (ID 272), so it is unused by this draw. The NVN descriptor itself is 2D: no cube view was lost. The existing zero-cube binding is valid; reporting the binding as a rendering error was wrong. Its [general handling](../../../docs/reference/rendering.md#a-2d-texture-in-a-cube-slot-binds-the-zero-cube) now reports an informational fallback. The particle shader and rendered output require no workaround.
- **Warning validation:** the isolated replay first reproduced the red line in 52.6 s; tracing captured the conditional input and selector. After the fix, the same fallback and the following room render without red lines (63.3 s through frame 3600). The GPU regression has 42 checks under Metal API validation: all pass, versus six false diagnostic failures before the fix. Reproduction scripts, isolated saves, logs and the room screenshot remain under the game's work folder in `cube-repro/`. The unsigned IPA was rebuilt with the fix.
- 9,858 unique shaders: 5,268 vertex, 4,553 pixel and 37 compute; 7,495 variation pairs. The split finds 9,818 in RomFS containers and 40 in `main`. No unbuilt shader and no undecoded binding in the full Mac build.
- **Current:** 281 prewarm entries in [`pso_manifest.tsv`](pso_manifest.tsv.gz), recorded through the title, menus, save reload and opening corridor. The final Mac check loaded 144 shaders, 129 render pipelines and eight compute pipelines in 0.37 s of background work, with no unmatched shader keys.
- Files: models and maps in `region_common/actor` and `region_common/map`, shared BNTX textures in `region_common/sharedtexture`, 96 `.bfsha` archives under `region_common/shader`, six `.ptcl` effect files, and SARC `.arc` UI archives. Nineteen WebM movies; NintendoWare sound in `region_common/audio/edward.bfsar` and `.bfstm` streams.

### Ultrawide on Mac

The [Aspect ratio setting](../../../docs/settings.md#aspect-ratio) defaults to **Original (16:9)**. **Match Display** widens the camera horizontally and keeps the HUD centered.

- **Camera.** [ReTri's camera investigation](https://github.com/peiikai/ReTri/blob/2f2ff54bd4b9d184d1c778e5b3850bf577ff693c/runtime/hle/widescreen.c) identified the gameplay projection and the need to correct projected UI positions. In the 1.1.0 main, 21 sites construct 16:9. At `+0x348084` the value reaches camera field `+0x30c` when bit 4 of the override mask is clear. The stub leaves the flag test, explicit overrides and vertical field of view intact.
- **Layouts.** A frame dump and write watches traced the 560-byte pane and 128-byte text uniforms to `+0x50b78` and `+0x868e0`. Scaling just the panes left the level label outside its gauge. Both paths scale the first row, including the text translation, for the 1920×1080 screen and the inverted 1920×500 quick-select pass. Other targets, including the 300-wide minimap, keep their projections. Seven world-to-layout conversions materialize 1920 and −960 before rounding. They use the wider span and its negative half so markers track projected positions.
- **Title and menus.** At `+0x505a0` and `+0x50784` Ui2d has written the pane rectangle at uniform offset `+0x210` and the reciprocal texture dimensions at `+0x1c0`. Centered 1920×1080 artwork such as the title movie uses uniform zoom, trimming the top and bottom. The menu blur samples a 480×270 copy of the wider view and keeps its vertical scale. The four vignette pieces and the header and footer span the display. Smaller panes such as the logo, item grid and prompts stay centered.
- **Resolved — narrow quick-select icons.** Holding D-pad right copies a 1920×500 strip from the screen at (0, 310). Ui2d draws icons over that copy, then composites it onto the screen. Scaling both the icons and the composite squeezed the row horizontally and left a visible boundary in the blur. The final pane now uses the original horizontal projection when its rectangle and sampled texture both match the strip. At 3840×1600 each 134-unit square icon spans about 199 pixels on both axes. The inventory and the quick-select row were checked against the original aspect on a copied save.
- **Mac check.** M4, macOS 27.2.1, copied save in the overworld. At 3840×1600, MetalFX presented the 1920×1080 frame across all 3840 columns, up from 2844 with **Original (16:9)**. The same scene showed more terrain on both sides at the same vertical scale. Manual 3440×1440 and 2560×1080 shapes filled matching gameplay captures too. Checked the title, save picker, movement, an interaction prompt, the minimap, level text, the map, inventory tabs and return to play. Used the installed app's shader libraries and matching host revision with the new loader and stubs. No fresh shader build.
- **Open.** Some fixed scenes may have inset edges, and full-screen panes can lose content at the top and bottom. Fixed cameras, lock-on targets, room boundaries, movies and late-game effects still need wider coverage. The game still renders the same number of pixels across the wider view.

## Audio and memory

- **Current:** the SDK audio renderer runs at 48 kHz, 240 samples per frame, 96 voices and a six-input DeviceSink. The Mac callback reports non-silent output and no underruns in the tested route.
- The first dungeon corridor settles around 1.7–1.8 GB resident with 1.3 GB allocated by Metal. Level transitions change the footprint; the seven-minute repeat ends at 1,831 MB resident / 1,261 MB Metal, with a stable 490-pool count and no continuing growth in the stationary corridor windows.
- The corridor runs at the game's 60 fps when the Mac window is presenting. Missing shader-pair tables and an archive built for the wrong depth caused first-use pipeline hitches (see [Rendering and shaders](#rendering-and-shaders)). Window-inactive timing is not a gameplay frame-rate measurement.
- **Validation:** four-minute and seven-minute repeats through the opening corridor, followed by an 85-second run of the finalized profile with prewarming enabled. The final run has no red line. Timed runs end deliberately with SIGALRM (`CRASH sig=14`), rather than a game crash. The unsigned IPA's ZIP CRC check passed; it contains all 9,858 base shader libraries and no signing entries.

## Controller rumble

- **Resolved: cached device info disabled rumble before a Bluetooth controller connected.** The game takes two full-key vibration handles at boot, then asks `GetVibrationDeviceInfo`. The host answered device type 0 until a haptics output was routed, so the game kept that answer and sent only one idle value for the session. The [general host fix](../../../docs/reference/services.md#a-vibration-device-before-its-controller-connects) separates channel validity, permission and send routing; no game-specific rule is needed.
- **Reported validation ([PR #2859](https://github.com/seedds/nxnative/pull/2859)):** update 1.1.0, a Pro Controller 2 over Bluetooth LE on an M5 Pro running macOS 27.3. Before the fix: device info answered type 0 and the game sent one idle value. After: type 1, about 400 game values/s, no unrouted values once the pad connected, and 22–27 rumble packets/s when the game set a nonzero amplitude; rumble was felt when an item was used. The game's rumble is on and has no switch. Ocarina of Time rumbled with the same controller before and after as a control. These are the PR author's checks, not a new local hardware test; iOS rumble remains untested.

## Mac routes

The development build is `01008CF01BAAC000_build/` beside the NSPs, with runs and diagnostic saves in `01008CF01BAAC000-work/run/`. Set `DM_ROMFS` to the build's `extract/v196608/RomFS`, `DM_MSL_DIR` to `shader/cache`, and `DM_NVN_SHMAP` to this profile's `shader_map.tsv`.

- A fresh save starts the opening prologue and creates File 1's Suthorn Ruins autosave. Subsequent starts show the title.
- From that save, `DM_KEYS="f600:L+R~0.5,f720:A,f840:A,f960:Up,f1080:A"` selects File 1, the autosave, then Yes (the confirmation initially selects No).
- In the opening corridor, `LUp~5` reaches the first raised door platform; `LUp+B~1.2` jumps onto it and triggers the opening. In the next room, jump over the low rubble with B, then walk up the stairs. The right stick rotates the view; Y swings the sword.
- `DM_CTL=<file>` accepts live inputs and `shot <absolute PNG path>` as described in [debugging](../../../docs/agents/05-debugging.md#scripted-input-and-thread-scheduling).

## Open

- Later gameplay and iOS runtime validation remain open.

## Found on this game

- **Wider gameplay with a centered HUD.** [Ultrawide camera and layout on Mac](../../../docs/reference/rendering.md#ultrawide-camera-and-layout-on-mac).
- **Registered 1.1.0 builds stopped at the shader table check.** On an M4 Pro, first-copy selection changed 36 `main` rows, with all 9,858 shader payloads identical by key. Keeping the verified registered occurrences makes the same extraction pass the strict check. [The split shader tables differ from a game profile's](../../../docs/reference/packing.md#the-split-shader-tables-differ-from-a-game-profiles).
- **A cached vibration-device answer prevented rumble after a late controller connection:** [A vibration device before its controller connects](../../../docs/reference/services.md#a-vibration-device-before-its-controller-connects).
- **An iPhone build's launcher toggles built no pipeline bases** (issue #1684): the build left out the pulling libraries, as the profile leaves `pso_mtl4` off; it keeps them now. [Pulling vertex inputs](../../../docs/reference/rendering.md#pulling-vertex-inputs). Not yet run on a device with the fix.
- **Mac app pair tables:** [Shader-pair tables in a Mac app](../../../docs/reference/shaders.md#shader-pair-tables-in-a-mac-app).
- **An archive built for the profile's default GL depth was rejected at runtime:** [Offline pipeline archive and profile depth disagree](../../../docs/reference/shaders.md#offline-pipeline-archive-and-profile-depth-disagree).
- **Unused conditional cube inputs are not rendering errors:** [A 2D texture in a cube slot binds the zero cube](../../../docs/reference/rendering.md#a-2d-texture-in-a-cube-slot-binds-the-zero-cube).
- **A stale `DM_ROMFS` crashed the game 0.3 s after `nnMain`:** [A stale `DM_ROMFS` path crashes the game soon after `nnMain`](../../../docs/reference/packing.md#a-stale-dm_romfs-path-crashes-the-game-soon-after-nnmain).
