# OCTOPATH TRAVELER 0, ASIA (`01001300232F4000`)

Update 1.0.5 (v327680) over the base XCI, SDK 19.3.13. Square Enix, Unreal Engine 5 on its mobile renderer (`SF_GLSL_SWITCH_MOBILE`), NVN, CRIWARE sound and movies. Modules `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. This ASIA version has its own title and program ID; `main` is build `e3e401c28d9fd3b1f9e033bb7bb31d42`, while `sdk` (`7bba185a35ee9b4d0af66a4df910a823`) and `subsdk0` (`ca7f78a09c547c54beac3a33ed6bf364`) match the [western release](../01005270232F2000/README.md).

Status: runs normally on an iPhone 15 Pro with iOS 27.0, reported by the user on 2026-11-02 with the 1.0.5 test IPA and its separate RomFS image. All 10,324 iOS shaders compiled. The contributor supplied a detailed iPhone playtest report on 2026-11-30: title, new game, cutscenes, dialogue, battles, exploration, audio, autosave, manual save and loading all pass. The profile targets 60 fps, but exploration and battles do not sustain it; no frame-time capture or device memory figures were supplied. Mac retesting on 2026-11-30 uses revision `bf4d851a` and chain `289e751de886`; see [Mac retest](#mac-retest).

## What it needs

| Setting | Where | Why |
|---|---|---|
| 3.75 GB guest block: `mem_reserve 0xF0000000`, `mem_alias 0xC8000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000` | [`game.tsv`](game.tsv) | room for the SDK node area, engine address region, later regions, stacks and heap; see [Memory](#memory) |
| FMallocBinned3 constructor cut and engine region gate | engine-wide rewriter rules, `dm/tools/ue_malloc.py` and `dm/tools/ue_region.py` | replace the allocator's large address reservation and size the engine region to the host's available alias space |
| SDK node area cut, 1 GB → 62 MB | `dm/tools/sdk_patches.py`, shared SDK build `7bba185a…` | the same SDK implementation as the western release; no ASIA-specific patch |
| `fps_target 60` | `game.tsv`, `hle_fpslock.c` | writes Unreal's `t.MaxFPS` and `rhi.SyncInterval`; see [Frame rate](#frame-rate) |
| Dynamic c2 buffer-texture slots | translator reflection | proven per shader and bound automatically; no profile override is needed (see [texture slots picked at run time](../../../docs/reference/shaders.md#texture-slots-picked-at-run-time)) |
| `depth_mode zero` | `game.tsv` | the mobile renderer's near = 0 depth convention, also used when building pipeline archives |
| `shader_groups ShaderArchive-Global-=global ShaderArchive-=game` | `game.tsv` | separate the engine's global shaders from the game's material shaders |

## Memory

- **Current:** the NPDM declares an 80 MB system resource and uses virtual address memory. The profile uses the western release's memory partition and the shared SDK's node-area cut; its [memory note](../01005270232F2000/README.md#memory) explains the mechanism.
- The rewriter discovers FMallocBinned3 at `main+0x9f480`, its constructor call at `+0x12e40`, and its vtable at `+0x5b09f38`. The engine region's size is stored at `+0x12e20`. These are observations for this build, not fixed address overrides in the profile.
- Device memory use and long-run growth have not been measured for ASIA.

## Frame rate

- **Current:** `fps_target 60`, using the general Unreal console-variable discovery. This build's `t.MaxFPS` is at `main+0x7c768d0`, `rhi.SyncInterval` at `+0x7b35690` and `r.Streaming.PoolSize` at `+0x7c74608`.
- The frame-limit mechanism is covered by the [western frame-rate note](../01005270232F2000/README.md#frame-rate). `DM_FPS_TARGET=30` keeps the original frame limit for lower power use. The contributor reports 60 fps overall on iPhone 15 Pro, with drops below 60 fps during exploration and battles (2026-11-30). No minimum, average, frame-time capture or measurement method was supplied; sustained 60 fps is not claimed.

## Files and shaders

- 370 RomFS files totaling about 3.88 GiB: `Octopath_Traveler0/Content/Paks/pakchunk0-Switch.pak` (the profile's `romfs_marker`), 356 loose CRIWARE `.awb` sound banks and one `.usm` movie, among other files.
- The game's own Oodle decoder decoded 10,596 shader records: 1,219 from the Global archive and 9,377 from the game archive. The split produced 10,324 unique shaders; all compiled for iOS with the locked Metal compiler.
- The original test build generated shader tables independently from ASIA's files: `shader_pairs.tsv` matched the western release, while package ordering in `shader_map.tsv` differed. Generated tables are not committed; the NSP script recreates them from the player's game files in `<id>_build/profile/<id>/` (see [generated shader tables](../README.md)). The [western file and shader notes](../01005270232F2000/README.md#files) cover the encrypted pak and archive format.
- Both supplied DLC packages (indices 1 and 2) were extracted and bundled as `aoc/1.img` and `aoc/2.img`. Their in-game effects have not been checked separately.

## Prewarm seeds

- **Recorded:** [`pso_manifest.tsv.gz`](pso_manifest.tsv.gz) contains 476 unique pipeline records (447 render, 29 compute) from ASIA 1.0.5 on the Mac on 2026-11-30, covering the opening gameplay and autosave reload described in [Mac retest](#mac-retest). Rows retain their recorded order; render keys are normalized by the current host parser. The file is compressed at gzip level 6 with `mtime=0`.
- **Validated (2026-12-07):** on revision `c718f7ea`, chain `14a172aebdec`, all records pass the current host key parser and match the newly generated 10,324-shader map, with no missing shaders, stage mismatches or duplicates. A separate build from the extracted 1.0.5 files rewrites all modules and compiles all 10,324 Mac shader libraries. On Apple M4, the production prebuild tool reads the compressed list directly and prepares all 447 render and 29 compute pipelines in 3.9 s, with zero failures and no `[RED]` lines. This validates Mac pipeline preparation, not fresh gameplay, battle coverage or iOS pipeline compilation.
- Build and prewarm logs and the validation summary remain outside the repository in `<NSP folder>/01001300232F4000-work/prewarm-check-20261207/`; the prebuild log is `build/logs/pso_prebuild.log`. The original recording and saves remain unchanged.

## Rewriter

- **Current:** `main`, `subsdk0` and `sdk` rewrite successfully. The general Unreal rules find the allocator, address region and console variables from the code; this profile needs no `patches.py` or ASIA-specific host changes.
- `main` has a 71.21 MB range without unwind entries, analysed in 298 pieces. Its rewrite finds 78 spin loops.

## Mac retest

- **Recorded test (2026-11-30):** the existing `game.tsv` settings work unchanged with revision `bf4d851a`, chain `289e751de886`, on an Apple M4 Mac mini (16 GB, macOS 27.2.1). The test uses ASIA 1.0.5, Simplified Chinese, both supplied DLC images and an independent fresh save. No ASIA-specific rewriter patch, host change or shader override was added.
- A clean `scripts/build_ipa_from_nsp.py --platform mac --language zh-Hans` build extracts the base XCI plus v327680 and DLC 1 / 2, rewrites all three modules, decodes 10,596 shader records with the game's Oodle, and regenerates 10,324 unique shaders in the build's derived profile. All 10,324 Mac libraries compile; the build reports no operations lost without failing and no driver reads the replay cannot fill. The test revision used the then-required `tex_dyn_slots on` setting for 61 dynamic-slot shaders. Current upstream proves those c2 slot arrays per shader automatically, so this profile no longer carries the retired key; the recorded run does not validate the current shader chain.
- The runtime sets near=0 (`main0_z`), matching `depth_mode zero`, and the general console-variable hooks change `t.MaxFPS` 30 → 60 and `rhi.SyncInterval` 2 → 1 on both threads. This Mac uses its general 64 GB alias region, so the run does not revalidate the smaller iOS address-space partition.
- **Tested route:** initial options → title → new game → opening book → character creation with default appearance, Double Strike skill, system-keyboard text `Lyra`, and three belongings → story scenes → prologue bedroom → free movement and camera tracking → downstairs conversation / food tutorial → exit to the outdoor story scene. Initial options use Plus; A advances title and dialogue; Plus accepts the appearance; the later choices use A / Right, followed by name entry and the journey confirmation. Screenshots cover the Chinese menus, town panorama, snowy castle, fire and particle effects. The first run passes frame 50,100 with zero `[RED]` lines, no `UNIMPL` and no crash, then exits gracefully by SIGTERM. Logged memory reaches 3,567 MB resident and 1,656 MB GPU allocated. The final twelve 300-frame windows report 53.6–60.0 fps (including transitions and first-use pipelines); these are runtime observations, not a benchmark or a whole-game guarantee. System-keyboard calls return successfully; audio device callbacks report zero underruns, but audible quality has not been independently assessed.
- **Save/load:** the game writes `SaveData0`, `SaveSS0_0` and `SystemData` into the independent test save. After a graceful quit and a fresh host process, Continue lists the level-1 `Lyra` autosave (in-game time 00:08:50); A selects it, A accepts the load confirmation, and the game returns to the playable bedroom. The second boot also has no `[RED]` or crash. This checks autosave persistence and loading, not manual save slots.
- Logs and screenshots are outside the repository: `<NSP folder>/retest-mac-build.log`, `<NSP folder>/01001300232F4000-work/run/boot.log` `reload.log` and the PNGs beside them. `<NSP folder>/01001300232F4000_build/run/run-mac.sh` retains the generated launch command; the test save is separate under the work folder.

## iOS testing

- **User-tested:** iPhone 15 Pro, iOS 27.0, ASIA 1.0.5. The initial report was supplied on 2026-11-02; the contributor added the following details on 2026-11-30. Title screen, starting a new game, cutscenes, dialogue display, battles, map exploration and audio playback all pass. Autosave, manual save and loading saved games also pass. Cloud save synchronization has not been tested.
- **Performance:** the contributor reports 60 fps overall, with exploration and battles unable to maintain 60 fps. Test duration, minimum/average frame rates, measurement method, frame-time captures and device memory figures were not supplied. This report describes the existing iOS test build; it does not establish validation of a newly rebuilt IPA on the current chain.
- The test build uses `scripts/build_ipa_from_nsp.py --platform ios --romfs separate`, bundle ID `org.nxnative.01001300232f4000`. The IPA contains the rewritten code, iOS shaders and two DLC images; the matching `romfs.img` is copied into the app's Documents directory.
- IPA ZIP CRC validation passed. Its `romfs.id` matches the delivered image (`size=4161860131 index=a3e1685f04afcc3e`). File Sharing is enabled; the executable carries the Increased Memory Limit entitlement for the sideloading tool to preserve.

## Found on this game

No new general host or translator fix was needed. The existing engine-wide rewriter rules and shared SDK cuts cover ASIA's build.

## Open

- Recheck gameplay and save/load on the current chain: [prewarm validation](#prewarm-seeds) covers current Mac compilation and pipeline preparation, while [Mac retest](#mac-retest) records the earlier gameplay route and its limits.
- Long-run memory growth and cloud save synchronization remain untested. The iPhone report covers battles, audible playback, autosave, manual save and loading; the Mac retest covers opening gameplay, scripted input and autosave reload only. A current-chain iOS device test and quantified exploration/battle frame timings remain open.
- Check the two DLC packages' in-game effects and the base game without update 1.0.5.
