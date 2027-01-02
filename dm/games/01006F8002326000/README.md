# Animal Crossing: New Horizons (`01006F8002326000`)

Update 3.0.3 (v2228224) over the base game, with the Happy Home Paradise add-on mounted. SDK 20.5.4. Nintendo EPD's own engine (code name Park; sead / agl / gsys, NintendoWare G3d / Ui2d / Vfx2 / Atk / Font, Havok, Pia and NEX for local and online play) on NVN. Modules `main`, `subsdk0` (the SDK's movie library) and `sdk`. The stock build plays on the iPhone at 30 fps, as on the Switch.

On the Mac: a new game through Tom Nook's counter (name entry on the game's own keyboard, birthday, look, hemisphere, island choice), the in-flight movie with its sound, the island's creation and the arrival (Timmy's welcome, the player at the dock under control); no red line but the ones below. 1.85 GB resident and 1.15 GB of Metal allocations at the dock.

## 60 fps

Park advances many systems once per rendered frame. On 3.0.3, model animation defaults to one animation frame per update (`main+0x374f700`), dialogue has its own rates (`main+0x1afcc1c` and following), and the autosave icon counts 60 updates (`main+0x2e0bbb8`). Player movement and other systems also use per-update amounts in RomFS. Forcing every present onto one refresh by itself changes the speed of these systems. tmouh's SpeedFix v1.4.6 rescales the code and parameter data for 60 updates a second, with timing measurements for movement, dialogue, fishing and other actions. [SpeedFix source](https://github.com/tmouh/acnh-60fps/tree/bf46149834d8aac38052af17ca5431a15714a2ea), [timing measurements](https://github.com/tmouh/acnh-60fps/blob/bf46149834d8aac38052af17ca5431a15714a2ea/docs/measured.md).

Presentation uses the host's existing display mode at 60 Hz. This replaces the mod's SDK edit (`sdk+0x19cff0`), which changes a swap request in Nintendo's NVN implementation. The main-module changes are selected by build ID. The upstream mod supplies them for 3.0.0 through 3.0.3. The preparation script checks the mod files and the original `StaticParam.pack` before publishing the variant. The timing changes compensate for the closed-source game's fixed update rate. Sustained drops below 60 fps make the game run slower in proportion.

### Mac

For a standalone app, add `--acnh-speedfix <SpeedFix checkout>` to the `--platform mac-app` build command. By default the filename ends in `-60fps.app` and the bundle ID ends in `.60fps`. The stock app keeps its own settings. Both use the same save, so quit one before starting the other. Rebuild the 60 fps app with the same command. The measurements below are from the development launcher. Gameplay in the standalone variant remains unverified.

Build for the Mac with `scripts/build_ipa_from_nsp.py --platform mac`. Check out the linked SpeedFix revision separately, then run `scripts/prepare_acnh_60.py` with the `<title ID>_build` folder and the SpeedFix checkout as its two arguments. Open `Play Animal Crossing at 60 FPS.command` from the output folder. It loads the matching code and RomFS files and uses the same local save as the stock Mac build. To play at 30 fps, use the original Mac build command. [Preparation script](../../../scripts/prepare_acnh_60.py).

On an Apple M6 Mac mini running macOS 27.2.1 at 1920×1080, 3.0.3 ran at 30.0 fps stock (33.33 ms median) and 59.9 fps with SpeedFix (16.67 ms median) in 15-second windows at the opening counter. The 60 fps route completed the 30-picture-per-second flight movie and reached the island dock. A 20-second dock sample held 59.9 fps (16.67 ms median, 16.87 ms p99). Both builds logged two texture-type diagnostics in the opening. The 60 fps route logged one more from the same NVN path during character setup. Later island gameplay is open.

### iOS

Add `--acnh-speedfix <SpeedFix checkout>` to the iOS build command. This produces `AnimalCrossingNewHorizons-60fps.ipa` by default. The option also works with `--prepare-xcode`. To build for 30 fps, omit the option. Both builds use the same default bundle ID and local save location.

With `--romfs separate`, transfer the original `RomFS.img` the build names. The IPA already carries the four timing files. Its settings and overlay are loaded with the embedded code before the launcher starts. [Code variants in iOS builds](../../../docs/reference/packing.md#code-variants-in-ios-builds).

The unsigned 3.0.3 IPA built with Xcode 27.2 passed its archive integrity check. Its embedded `main` matches the Mac 60 fps variant byte for byte. The four timing files, pacing settings and original RomFS identity were checked in the archive. On-device frame rate and gameplay remain open.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `sys_resource 0x0` | `game.tsv` | the NPDM declares no system resource (META +0x14 = 0): `nninitStartup` sets a heap (3.09 GB) |
| 4 GB layout: `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000` | `game.tsv` | 256 MB in front + 256 MB alias region + 256 MB stack region + 3.25 GB heap region |
| `mem_used 0x7a00000` (122 MB) | `game.tsv` | the rewritten modules are larger than the default 64 MB of used memory (`main` alone is 63 MB of text and 15 MB of bss); the NSP script's guess after the rewrite, which leaves a 3.09 GB heap |
| `pad_layout full` | `game.tsv` | the 3D layout: the D-pad holds the tool ring and the right stick turns the camera |
| `shader_groups` `/Shader/` `/System/` `/Effect/` `/Model/` `/Layout/` `/Swkbd/` | `game.tsv` | see [Files and shaders](#files-and-shaders) |

Render conditions, which the host evaluates for every game ([Conditional rendering evaluated at replay](../../../docs/reference/rendering.md#conditional-rendering-evaluated-at-replay); until 2026-11-12 the profile key `render_cond`): the game wraps its clears in render conditions that skip a target nothing drew into since its last clear, as Tears of the Kingdom does ([0100F2C0115B6000](../0100F2C0115B6000/README.md)). Without the key, four clear-only passes wiped the composite before the window copy at frame 900, and every frame came out black (the island probe and the loading icon were drawn into render targets).

## Rewriter

- **Resolved: a `B()` assertion at a spin wait, a branch into the patch area beyond the ±128 MB a `b` reaches.** Its `main` was the first module to put branches out of range of the patch area: 63 MB of text and 51 halfword jump tables (`ldrh wE, [xT, xI, lsl #1]; …; adr x18, #L; add x18, x18, xE, lsl #2; br x18`). Each got a landing pad for every one of the 65,536 values an entry can hold (768 KB a table), whatever the switch's size: 40 MB, and the spin-wait stubs placed after them were out of reach. The rewriter now pads only up to a table's largest entry (`half_pads`, from the [jump solver](../../../docs/reference/rewriter.md#jump-tables-proved-over-control-flow)'s table); 7 of the 51 could not be read then and kept all 65,536. The patch area went from 42 MB to 7.9 MB.
- The spin-wait search through stores finds 166 loops in `main` (162 before), and the movie library's thread loop is wider in `subsdk0` ([development.md, Power](../../../docs/development.md#power)).

## Threads

- **Resolved: a black screen with the plane icon for 77 s after the opening movie** (also about 40 s of the same at boot), the CPU nearly idle. `SaveProc` yielded about 2,600 times a second, the power line's top yielder with as many back-off sleeps. The thread was working, not waiting: its grid walks over the new island (`main+0x157d020`) call `nn::os::YieldThread` once per cell, and the back-off made each yield a 250 µs sleep. A yield whose caller's x19–x28 changed since the last one now counts as progress and returns at once (`thr_yield` in `hle_thread.c`). The island now shows about 10 s after the movie, as with `DM_YIELD_BACKOFF=0`. A temporary log of which of x19–x28 move at each yield, per thread, told the working loops from the polls.

## Services

- **Resolved: abort in `sm::Initialize` under `sf::hipc::InitializeHipcServiceResolution`, right after the first frames** (from `main+0x5b8198`). `main` links its own clients of `olsc:u` (cloud save data backup settings) and `npns` (push notifications), which talk HIPC through `sm` and `svcSendSyncRequest`. For each user the game asks whether backup is on and switches it off where it is (`main+0x2809c8c`); a failed connect aborts as well. `hle_sf.c` takes over the SDK's HIPC client entry points (`InitializeHipcServiceResolution`, `ConnectToHipcService`, `SendSyncRequest`, `CloseClientSessionHandle` and the control requests `QueryPointerBufferSize`, `ConvertSessionToDomain`, `DuplicateSession(Ex)`): `olsc:u` gets a host session, and every request on it succeeds with zeroed output, which reads as backup off for every user. Any other name is refused with a red line, as `sm` refuses a service nobody registered (`npns` was never connected). `DM_SF_TRACE=1` dumps each request.
- **Current: device save data.** 3.0.3's `main` mounts no account save data; the island is in device save data (`MountDeviceSaveData`, `GetDeviceSaveDataSize`, `ExtendDeviceSaveData`), which the host gives the account save's host directory and transaction (one player). A second mount name over a save already mounted shares that mount's transaction (`mount_ex`); it used to clone the committed directory again, over the first name's pending writes. Also `fs::Commit` with a `CommitOption` (its one flag clears the restore flag) and `GetSaveDataRestoreFlag` (never restored from a backup). A game whose `main` imports `MountSaveData` too gets a device save of its own (Mario Kart 8 Deluxe, [0100152000022000](../0100152000022000/README.md)); this game does not, so its islands stay where they are.
- **Resolved (PR #25): `fs::Commit(const char* const*, int)`, the mount-list overload.** The SDK's own code opened fsp-srv and aborted, leaving the save writes uncommitted. The host commits the list as one transaction when every name is the same host save; cache and temporary storage in the list are skipped, and a list of two separate saves is refused without committing either.
- Found in `main`'s imports before the first boot: the adjustable user clock (`time::AdjustableUserSystemClock::GetCurrentTime`, which the game's days follow) reads the time service's shared memory in the SDK (`MonotonicSystemClock::GetCurrentTime`, `sdk+0x4421cc`), which the host never maps, so it is the host's clock, as the user clock; `time::GetStandardSteadyClockCurrentTimePoint`, the free-function form of the steady clock; `oe::GetRegionCode` (from the language: Japan, the Americas, Europe or Hong Kong / Taiwan / Korea); the SDK 20 album calls `SaveAndShareScreenshot` with a share ID and `GetSharePostedLastUrl` (no album: they fail).

## Saves

- A save is not reached on the Mac: the game first saves when the player sleeps at the end of the first day (the `−` menu says "You can't save right now." before that). Until then it only probes for `main.dat`, `mainHeader.dat` and `Moved/personal.dat` in its device save data.

## Movies

- The in-flight movie `Movie/OpeningMovie.webm` is VP9 1080p with Vorbis, demuxed by `movie::Extractor` and decoded on the host (`hle_movie.c`).
- **Resolved: the movie showed as a black screen with the loading icon, one picture every few seconds, while its sound decoder kept up.** The player holds every output it is offered (16 of 16 video, 59 of 64 audio), so how far its extractor can get ahead of the picture on screen is the video slots plus the 4 queued packets. With 8 video slots that was 0.4 s, and the audio behind the next video packet, whose clock the player follows, ran dry: 86 pictures in 25 s. With 16 or 32 slots all 1,960 play at 30 fps. A video decoder now has 16 (`MD_NOUT_VIDEO`); a slot is allocated when first used, so the 8 more cost 24 MB of NV12 at 1080p only in a player that holds them all.

## Files and shaders

- RomFS: 97,997 zstd files (`.zs`, most of them models), BWAV sound, a few Yaz0 SARC archives (`.szs`). The profile's `romfs_marker` is `Movie/OpeningMovie.webm`.
- **Current:** 9,766 BNSH programs: `Shader/Park_UBER_All` (3,385) and the other bfsha / sharcb in `Shader/`, agl's `System/Agl/agl_resource` (3,206), particle effects in `Effect/` (2,522), models' own bfsha in `Model/`, layouts (bgsh) in `Layout/`, the game's keyboard in `Swkbd/` and 40 in `main`.
- The keyboard's ocean background has 8 geometry shaders, which do not translate; the name entry draws without them.
- Prewarm list: recorded from a fresh save through the counter, the movie and the arrival to the dock (965 lines).

## Mac routes

- From a fresh save, `DM_KEYS="40:A*51/2,145:B*12/0.4,151:Down,152:Right*4/0.4,154.5:A,155.5:Right*4/0.4,158:A,159:Down*2/0.4,160.5:Left*2/0.4,162:A,163.5:Plus,167:A*4/2,175:Plus,178:A*146/2,179:Plus*30/4"` names the player "tom" on the keyboard, takes the defaults, watches the movie and reaches the dock at about frame 14,100 (470 s).

## Found on this game

- [The 60 fps Mac launcher prepares its run folder](../../../docs/reference/packing.md#a-mac-variant-launcher-cannot-enter-the-run-folder).

General host changes first needed here; each applies to every game:

- [Code variants in Mac apps](../../../docs/reference/packing.md#code-variants-in-mac-apps) keep the timing files and settings with the code that needs them.
- **The host's shaders compiled when the host is built** (`dm/gfx/msl`, `host_msl_lib`): the HUD's `Compiled 2 shaders … 102.70ms` in play on an iPhone 17 Pro Max came from clear-triangle libraries compiled from source when a new room first issued a scissored clear; [The host's own shaders compiled from source at run time](../../../docs/reference/shaders.md#the-hosts-own-shaders-compiled-from-source-at-run-time).
- **Halfword jump tables padded to their largest entry** (`half_pads` in `patch_nso.py`, from the [jump solver](../../../docs/reference/rewriter.md#jump-tables-proved-over-control-flow)'s tables): [Halfword jump table landing pads sized to the largest entry](../../../docs/reference/rewriter.md#halfword-jump-table-landing-pads-sized-to-the-largest-entry).
- **Yields that make progress return at once** (`thr_yield` in `hle_thread.c`): [Yields that make progress return at once (`thr_yield`)](../../../docs/reference/threads.md#yields-that-make-progress-return-at-once-thr_yield) and [development.md, Power](../../../docs/development.md#power) ("Yield loops").
- **The game's own HIPC clients answered by host sessions** (`hle_sf.c`, `DM_SF_TRACE`), **device save data and shared transactions** (`mount_ex`), **`fs::Commit` with a mount list or a `CommitOption`**, and the adjustable user clock, region code and SDK 20 album and steady-clock calls: [Game-linked HIPC clients of system services](../../../docs/reference/services.md#game-linked-hipc-clients-of-system-services), [Device save data on the account save's directory](../../../docs/reference/services.md#device-save-data-on-the-account-saves-directory), [`fs::Commit` with a list of mounts](../../../docs/reference/services.md#fscommit-with-a-list-of-mounts), [Steady clock, clock snapshots and user clocks](../../../docs/reference/services.md#steady-clock-clock-snapshots-and-user-clocks), [Region code from the language](../../../docs/reference/services.md#region-code-from-the-language), [Album calls fail with no album](../../../docs/reference/services.md#album-calls-fail-with-no-album).
- **16 output slots for video movie decoders** (`MD_NOUT_VIDEO` in `hle_movie.c`): [Video output slots: how far the extractor gets ahead](../../../docs/reference/movies.md#video-output-slots-how-far-the-extractor-gets-ahead).
- **Functions with function constants specialized by the pipeline** (`fn_spec`): the HUD's `Compiled 2 shaders … Consider adopting MTL4Compiler` during play on the iPhone with Metal 4 pipelines on: [Functions with function constants specialized by the pipeline, not the library](../../../docs/reference/shaders.md#functions-with-function-constants-specialized-by-the-pipeline-not-the-library).
- [The alpha test through a library of its own](../../../docs/reference/rendering.md#the-alpha-test-through-a-library-of-its-own): the island map's corruption (issue #73) improved with an alpha test in a downstream runtime (PR #430).
- **Touch samples on a 4 ms grid, with a history** (`touch_read` in `hle_hid.c`): the name-entry keyboard highlighted tapped letters but entered none, since its reader and the input manager read the touch screen in the same frame and the first used up the Start and End (issue #2567): [Touch samples on a 4 ms grid, with a history](../../../docs/reference/services.md#touch-samples-on-a-4-ms-grid-with-a-history).
- **The game's view in the shape the game presents** (`front_picture_shape`; with `DM_SCREEN_ASPECT=1.43` the 1920x1344 picture was fitted into a 16:9 view on the phone): [The picture laid out in the shape the game presents](../../../docs/reference/rendering.md#the-picture-laid-out-in-the-shape-the-game-presents).
- [Burst renders when a device callback releases multiple blocks](../../../docs/reference/audio.md#burst-renders-when-a-device-callback-releases-multiple-blocks) explains the villager dialogue crackle and the Bluetooth retest from issue #2981.
- **Local wireless (`nn::ldn`) and `nn::pctl` free communication under `DM_NETWORK=lan`** (issues [#892](https://github.com/seedds/nxnative/issues/892), [#3597](https://github.com/seedds/nxnative/issues/3597)): [Local wireless (`nn::ldn`) over `DM_NETWORK=lan`](../../../docs/reference/services.md#local-wireless-nnldn-over-dm_networklan) (station join verified against a Switch running `ldn_mitm` in [PR #871](https://github.com/seedds/nxnative/pull/871); full AP/station live two-device retest on `main` pending).

## Open

- Check the island map (issue #73) with the host's alpha test.
- `game.tsv` still describes the game as "In bring-up", while it plays on the iPhone.
- A save on the Mac (the end of the first day) has not been reached.
- The keyboard's 8 geometry shaders do not translate.

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports a short check of build 3.0.3 on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main`: **30 fps** (native) at the start of the game, with first-launch pipeline prebuild (9,267 pipelines) taking about 8 minutes. Longer play remains untested.
