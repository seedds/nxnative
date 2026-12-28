# The Legend of Zelda: Skyward Sword HD (`01002DA013484000`)

Update 1.0.1 (v65536) over the base game, SDK 11.4.0. Nintendo's Wii-era engine, ported by Tantalus, on NVN. Modules `main`, `subsdk0` (GLSLC, NVN's runtime shader compiler), `subsdk1` (NintendoSDK_movie) and `sdk`. Tested on the Mac only, from a new game through the opening to Skyloft: 60 fps, about 1.8 GB resident, no red lines. Combat, the Sailcloth, flight, the dungeons and the iPhone are not tested here; the reporter of issue #928 played on through the Sailcloth tutorial on 1.0.0 and 1.0.1.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `depth_mode zero` | [`game.tsv`](game.tsv) | the game's last `nvnDeviceSetDepthMode` at boot is near = 0, so the pipeline bases made before it runs take the `main0_z` vertex entries |
| 4 GB layout: `mem_reserve 0xd0000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000` | `game.tsv` | no system resource in the NPDM: the game uses `SetHeapSize`, 696 MB of bss, so a 2.5 GB heap region (it takes 2.46 GB) |

No rewriter cuts of its own, no `patches.py`.

## Rendering

- **Resolved: a brown cast over the distance, near objects as dark silhouettes, in the title's sky and the opening's flight (issues #497, #928).** It came and went with the camera, because it depends on how much fog is on screen. `Dof_FogToAlpha` (`f11c15a99b0c1790`) writes `(0, 0, 0, fog)` with logic operation OR into the frame's RGBA8Unorm target, whose alpha was just cleared to 0, to hand the depth of field its fog in the alpha. The host drew logic operations only on integer targets, so here it wrote black into the colours. General fix: [Logic operations through a library of its own](../../../docs/reference/rendering.md#logic-operations-through-a-library-of-its-own). `eb1648acad4e38e3` takes the same path in the Knight Academy.
- **Resolved: dual-source blending.** Link's eyes and the Sailcloth, among others, blend output 1 as the second source ([A written secondary blend source](../../../docs/reference/rendering.md#a-written-secondary-blend-source-nvn-dual-source-blending)). Issue #928 originally listed all 432 pixel shaders writing colours 0 and 1 in `dual_want.tsv` after six visible bugs (oversized eyes, an invisible Sailcloth); every pixel shader's `main0_u` in `<key>_bx` now serves dual-source blending automatically without a profile list. None of the passes dumped on the title, in the Academy hall and outdoors in Skyloft has a second colour target (59 passes).
- **Resolved: the shaders.** `Shaders/Shaders.arc.gz` holds 2,412 of the 2,470: [Gzip-wrapped shader archives](../../../docs/reference/shaders.md#gzip-wrapped-shader-archives). The other 58 are the loose `Shaders/custom` files. `Shaders/Dummy.vert` and `Dummy.frag` are encrypted GLSL that the game compiles only for a program the archive lacks: [Encrypted `.vert` and `.frag` files](../../../docs/reference/shaders.md#encrypted-vert-and-frag-files-are-no-run-time-glsl).

## Open

- **Dark cinematic cast reported again after typed outputs (issue #928, 2026-11-16).** On 1.0.1, M1 Pro / macOS 26, the reporter found `d1b58260` clean and `8d62601f` dark, bisecting to `c75f0126`, with 2,470 shaders and no red lines in both builds. A general [typed-output logic-state binding defect](../../../docs/reference/rendering.md#logic-operations-through-a-library-of-its-own) is corrected and covered by generated-reflection GPU replay. A matching pass capture and a Skyward Sword gameplay retest remain open; the reported fog regression is not yet confirmed fixed.
- **A torn movie picture (issue #497, host fix landed; game retest open).** That report saw a horizontal band near the top of `THP/Demo01_01.webm`, rows from two successive pictures, reproduced twice on clean `main` on an M3 Max (not reproduced in 114 shots on an Apple M6 here). Native-texture movie frames now upload directly from a reusable resident linear staging ring via a single GPU blit ([A native-texture movie's upload mixes two frames](../../../docs/reference/movies.md#a-native-texture-movies-upload-mixes-two-frames)), eliminating the live-storage race in synthetic 1080p stress runs (0/400 torn); retest on the actual opening movie remains open.
- **Dash speed from a tilted stick (issue #928, not reproduced).** That report has Link running at dash speed without B at some diagonal angles, because a host stick can go outside the circle a Switch stick stays in, and proposes scaling every stick back onto the circle in `hle_hid.c`. In the Academy hall, a full diagonal for 1.2 s and the opposite diagonal on the circle for 1.2 s brought Link back to the same spot, so the game showed no extra speed at that angle. A shallower angle was inconclusive, the camera having turned. The change would reach every game, so it waits for a measurement.

## Mac routes

The work folder is `<NSP folder>/01002DA013484000-work`, with `boot.sh`, `ctl.sh`, `go.sh`, `mash.sh`, `health.sh` and the saves.

- A fresh save needs `DM_KBD=Link` for headless runs: the name entry is the software keyboard, and without an answer it counts as cancelled and the file list comes back.
- `A` or `Plus` skips the opening movie. At the title, `A~0.4`. Wait for the file list to settle (about 5 s; a press during its fade does nothing), then `LDown~0.25` and `A~0.3`: the stick moves the highlight, and it fades when the stick lets go, so send them one right after the other.
- From there `A` skips through the cutscenes to Link's room, about 4 minutes. The academy's way out is the carved double door behind the round carpet in the hall. The autosave reaches `save_ref` in Skyloft, outside that door.

## Found on this game

General host changes first needed here; each applies to every game:

- **Pipeline archives without their shader bitcode, on the Mac** (`nvn_arch_trim.c`, `pso_offline.py` `trim_archive`): [Pipeline archives are mostly shader bitcode](../../../docs/reference/shaders.md#pipeline-archives-are-mostly-shader-bitcode). Checked here in play: a save in the Lanayru Mining Facility loaded and walked, a second start and a compaction.
- **Direct linear staging for native-texture movies** (`hle_nvn.c`, `nvn_mtl.m` `mtl_tex_movie_write`): [A native-texture movie's upload mixes two frames](../../../docs/reference/movies.md#a-native-texture-movies-upload-mixes-two-frames) (issue #497; opening-movie retest on the game still open).
- **The compile cache as one file, read in place** (`shader_cache.py`): [The compile cache was unpacked for each build](../../../docs/reference/packing.md#the-compile-cache-was-unpacked-for-each-build).
- **The shader libraries as one file, read in place** (`shader_lib.py`, `msl_image.h`): [Shader libraries take a file per shader variant](../../../docs/reference/packing.md#shader-libraries-take-a-file-per-shader-variant). Measured here: the route from `save_ref` to the file list, 6,600 frames from the folder and from the image, with no `[RED]` line in either and pictures alike.
- **Logic operations on normalized targets** (`dmsh_logic.py` `dm_logic_norm`, `nvn_mtl.m` `lop_key`, `unorm_chan_masks`): [Logic operations through a library of its own](../../../docs/reference/rendering.md#logic-operations-through-a-library-of-its-own).
- **Plain gzip around a shader archive** (`shader_split.py` `ungzip`): [Gzip-wrapped shader archives](../../../docs/reference/shaders.md#gzip-wrapped-shader-archives).
- **`.vert` and `.frag` files count as run-time GLSL only as text** (`profile_guess.py` `glsl_text`): [Encrypted `.vert` and `.frag` files](../../../docs/reference/shaders.md#encrypted-vert-and-frag-files-are-no-run-time-glsl).
- **A pool registered over memory an earlier pool held counts older dirty-page stamps as written** (`nvn_dirty.c` `born`): [A pool registered over memory an earlier pool held counts older stamps as written](../../../docs/reference/nvn-objects.md#a-pool-registered-over-memory-an-earlier-pool-held-counts-older-stamps-as-written). Seen in a fork for Android that shares `nvn_dirty.c` (Skyloft drawn with the opening's meshes after a new game); not seen on the Mac.
- [Packing the game image into an IPA takes minutes on one core](../../../docs/reference/packing.md#packing-the-game-image-into-an-ipa-takes-minutes-on-one-core): its 7.55 GB image took 189 to 333 s, now 40 to 67 s (M5 Pro, 6 workers).
