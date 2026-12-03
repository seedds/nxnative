# Mario Kart 8 Deluxe (`0100152000022000`)

Updates 4.0.0 (v1441792) and 4.0.1 (v1507328) over the base game, SDK 4.4.0, the oldest SDK until [Bayonetta 2](../01007960049A0000/README.md)'s 3.6.0. Nintendo's sead / agl / gsys engine with NintendoWare (G3d, Ui2d, Vfx, Atk) and Pia networking, on NVN. Modules `main`, `subsdk0` (the SDK's movie library: the menus' H.264 previews) and `sdk`. RomFS is mostly Yaz0-compressed SARC (`.szs`), BFRES models and BNTX textures, which the game reads itself. Plays on the iPhone (A20 Pro): 60 fps docked with about 6 ms of GPU time a frame, a 2.4 GB footprint with 3.7 GB of headroom, no audio underruns. Mii heads draw nothing (no firmware); see [Miis](#miis).

The 4.0.1 build has the same `subsdk0` and `sdk` build IDs as 4.0.0 and a different `main` build ID. Only the 4.0.1 main module has the [widescreen patch](#wider-screen). [A 4.0.1 iPhone report](https://github.com/seedds/nxnative/issues/281) covers the title, menus and a complete three-lap Grand Prix race after the shared notification-wait fix. A second 4.0.1 build from current upstream, with Booster Course DLC and a derived profile, completed a full race on an iPhone 15 Pro Max (iOS 27.0.1) and on a Mac. The registered profile's combined shader tables and Mac build passed shader and pipeline prebuild checks; gameplay on a build made from this registered profile has not yet been tested. A build from the registered profile needs both update NSPs in the input folder.

Brought up on the Mac from 4.0.0: boot, the title with its demo race, the Mii pick, the menus (their movie previews play), a 50cc Grand Prix race at Mario Kart Stadium to its results, and a second boot that loads the save. 60 fps (p50 16.7 ms), sound; about 2.4 GB resident and 1.26 GB of Metal allocations in the race, flat over minutes.

## What it needs

| Setting | Where | Why |
|---|---|---|
| 4 GB layout: `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000` | `game.tsv` | no virtual address memory: the game sets a 3.03 GB heap (pool − 64 MB) in the 3.25 GB heap region |
| `sys_resource 0x0` | `game.tsv` | the NPDM declares 0 MB of system resource: `IsVirtualAddressMemoryEnabled` is false, as on Horizon |
| `modules main subsdk0 sdk` | `game.tsv` | every module `main` imports from |
| `shader_groups` (`/MapObj/`, `/Course/`, `/UI/`, `/Kart/`, `/Driver/`, …) | `game.tsv` | the shader split's groups; see [Files and shaders](#files-and-shaders) |

Render conditions, which the host evaluates for every game ([Conditional rendering evaluated at replay](../../../docs/reference/rendering.md#conditional-rendering-evaluated-at-replay); until 2026-11-12 the profile key `render_cond`): the race records `SetRenderEnableConditional` as a course loads: evaluated at replay, as on the GPU (drawn anyway, the same race route at the same frames looked the same; evaluated is NVN's behaviour).

## Miis

The game builds Mii heads from the console's MiiModel system data, starting at boot for the title's demo race, and lists the six default Miis for its "Select a Mii". Firmware content is not the host's to ship, so without the player's own archive Mii heads draw nothing while bodies and favourite colours show.

- **Current: the Mii database** (`hle_mii.c`). The first boot logged `[RED] sf: the game connects to service mii:e … mii:u itself`, then aborted: `nn::mii::Database` keeps an `IDatabaseService` of the mii service at +0 (`Database::Initialize`, `sdk+0x1c5664`), and `AppendMii` / `ShowMiiEdit` start the MiiEdit applet. The host takes over the public methods: a console with no Mii of its own (an empty database: no index, nothing to update) that still has the six default Miis every console has. The game asks for those with `Get(…, 6, SourceFlag 2)` and never reads the count (`main+0x81e954`): its boot-time list of Mii icons (`main+0x419dc8`) builds a head model for each of the six, and zeroed entries failed the model's `CharInfoAccessor::IsValid` (`CharModel::Initialize` returned 0xd67e, `main+0x8f15b0`) and crashed at `main+0x8f152c`. A CharInfo the host builds is the default Mii's parameters with Switch common colours, a create ID with version 4 and variant bits (fixed per default Mii, so a saved choice finds the same Mii; fresh for `BuildRandom`, which the title's demo race calls for 12 racers) and the nickname "no name"; every field is within `CharInfoRaw::Verify`'s ranges (`sdk+0x1b68c8`). The Mii editor is cancelled (0xE7E, which `ShowMiiEdit` itself treats as success).
- **Current: the MiiModel stand-in** (`dm_mii_standin` in `hle_mii.c`, mounted by `hle_fs.c` `MountSystemData`; any other system data answers "target not found"). The game aborted in `fs::detail::GetFileSystemProxyServiceObject` under `fs::QueryMountSystemDataCacheSize` (`main+0x8f23bc`): it mounts system data 0100000000000802, MiiModel, as `MiiResource:` and reads `NXTexture{Low,Mid}{Linear,SRGB}.dat` and `Shape{Mid,High}.dat` whole; the SDK's Mii rendering is linked into `main` (`main+0x8f1400`–`+0x8fc000`). The host writes a stand-in of the same layout with every part empty. The layout as the code reads it:
  - texture file: +0xc the largest decompressed size of each of 11 part kinds, +0x38 their alignments, from +0x64 one 0x1c-byte entry per part (offset, size, stored size, 4 zlib parameters, then width, height, format, mips);
  - shape file: +0xc / +0x3c the same for 12 kinds, from +0x6c one 0x58-byte entry per part (offset, size, stored size, parameters, five vertex attribute offsets and sizes, index offset and byte size, bounding box), then hair (132 × 0x48, +0x12704) and faceline (12 × 0x24, +0x14c24) transforms.
  - A texture of size 0 is skipped (`main+0x8faaf4`). Shapes cannot all be absent, because the faceline is drawn without a check (a null buffer read at `main+0xa690d0` under `main+0x8286c4`), so every shape entry points at one shared mesh of one vertex and the triangle (0, 0, 0), 32 bytes of zeros in a stored zlib block. The largest sizes must not be 0: they size the model's memory pool (`main+0x8f2e6c`), whose alignment is the first one.

## Files and saves

- **Resolved: SIGSEGV in `crypto::detail::CbcModeAes128Helper::DecryptBlocks` with a null destination** (`main+0x8737e8`, right after `aoc:` is mounted). The add-on content (0100152000023001: `contents.dat` and `version.txt`; the courses are in the update) is decrypted in `AocHeap`, a 0x3130-byte heap that also holds the mount cache. The host answered `QueryMountAddOnContentCacheSize` with 4 KB, and the 0x1400-byte decryption buffer then did not fit. On Horizon the cache is the RomFS's file table as `RomFsFileSystem::GetRequiredWorkingMemorySize` sizes it: both hash tables (4 bytes a bucket, the builder's bucket count) and all directory and file entries (0x18 / 0x20 bytes plus the name, padded to 4), 0x88 bytes for these two files. The host computes that from the folder it mounts (`romfs_work_size` in `hle_fs.c`); `rom` keeps its minimum answer, which is too small rather than too large.
- **Resolved: every boot asked to pick a Mii again** (`DM_FS=1`: `UserSave:/userdata.dat` not found although the host save had it). The game mounts `CommonSave` with `MountDeviceSaveData` and `UserSave` with `MountSaveData(uid)` (`main+0x8b0c84`), two saves on Horizon; the host made device save data the account save (for Animal Crossing: New Horizons, which mounts only device save data), so both names shared one directory. At boot the save manager deletes `CommonSave:/userdata.dat` (`main+0x8b1910`, through its file device's `DeleteFile`, `main+0x633afc`; a probe there with `@*x1+8` shows the name) and commits, and in the shared directory that was the account save's own file. A game whose `main` imports `MountSaveData` too now gets its device save as `<DM_SAVE>_device`, a transaction of its own (`hle_fs.c`); of the games on hand only this one imports both.
- `romfs_marker` is `UI/cmn/movie/StaffCredits.mp4`.

## Audio

- **Resolved: an incomplete first command list permanently selected the wrong header layout.** The reproducing test from [PR #331](https://github.com/seedds/nxnative/pull/331) fails on the old host and produces stereo PCM with the fix; the PR author reports sound on the Mac with 4.0.1. Local validation uses synthetic command lists because this machine has no Mario Kart Mac build. See [Incomplete startup lists must not select the command layout](../../../docs/reference/audio.md#incomplete-startup-lists-must-not-select-the-command-layout).
- **Resolved: no sound; `[RED] audren: no DeviceSink (ID 0x10) in the command list, 0 commands of 0x148 bytes`.** SDK 4's command list has SDK 6's header, but its DeviceSink (`CommandBuffer::GenerateDeviceSinkCommand`, `sdk+0x19e690`) is ID 0xf and 0x130 bytes: device name +0x14, upsample buffer +0x118, input count +0x120, input indices as bytes from +0x124. `capture` takes the one 0x130-byte command with 1 to 6 inputs when there is no 0x148-byte one (`g_sink4` in `hle_audren.c`).
- **Resolved: the update lock.** Its `AudioRenderSystem::Update` (`sdk+0x19b77c`) locks an `nn::os::MutexType` at +0x1d0, not SDK 16's `SdkMutexType` at +0x1f0. The host took SDK 16's for every SDK before 20, which wrote a lock word into another field and excluded nothing; this was the first game it was plainly wrong for. `update_lock` in `hle_audren.c` now reads it off each SDK's own `Update`.

## Rendering

- **Resolved: a 2D array in a cube slot.** As a race loads, the game binds a one-layer 2D array (format 0x44) at slot 10 of two pixel shaders that declare a cube there, and it was bound as is (`texture type mismatch … declares slot 10 as Metal type 5, texture … is type 3`). The zero cube is now bound for a 2D array of fewer than six layers in a cube slot (`tex_fit`).
- The race records conditional rendering as a course loads; the host evaluates it at replay.

### Wider screen

Update 4.0.1 can render a wider horizontal field of view. Select **Match screen** on an iPhone, a fixed **19.5:9** or **21:9**, or **16:9** for the original picture. The 1080-pixel output height and 720-unit logical height stay fixed. For example, 19.5:9 renders at 2340×1080 with a 1560×720 layout. The patch checks the main module build ID. Update 4.0.0 keeps the original dimensions.

The output getter at `main+0x87de00` and the logical-size pair at `main+0xf73cf4` feed the renderer, viewport and cameras. Widening only the output left stale pixels beside the race. The original 88 MiB render-target pool also ran out of space on pause. Its allocation at `main+0x3c735c` now scales with pixel area and rounds up to 64 KiB. Expanding the UI camera bounds at `main+0x3cebf4` keeps text and HUD elements in proportion. The pane helper widens full-screen backdrops and scales the decorative menu background to cover the screen.

Mario Kart 8 Deluxe 4.0.1 with the Booster Course Pass passed a widescreen playtest on a physical iPhone 17. On Mac, a 19.5:9 run completed all three laps of Mario Kart Stadium, including pause and resume. Two brief transitions remain imperfect. The initial white overlay ends at the original frame edge, and the loading screen can briefly appear squeezed as a race starts.

## Files and shaders

- 29,785 shaders across 4.0.0 and 4.0.1 (12,579 vertex, 17,177 pixel, 28 compute, 1 geometry): BNSH in the courses' and objects' `.bfsha` / `.bfres` archives inside the `.szs` SARCs (courses, objects, karts, drivers), the effects' `.ptcl`, the layouts, agl's two BAHS sharcb and `main`; 19,012 variation pairs.
- The NSP script's Mac-only build (`--platform mac`) saves about 30,000 iOS shader compiles and the 12 GB IPA for this game ([development.md, A Mac-only build for development](../../../docs/development.md#a-mac-only-build-for-development)). The player README gives the IPA as about 11.9 GB.

## Rewriter

- The spin-wait search with the lock, test and store rules finds `main` 25 → 26 loops (a state setter like Breath of the Wild's, `main+0x715df8`) and one loop wider in `subsdk0` (the movie library's thread loop, `0x24118`) ([development.md, Power](../../../docs/development.md#power)).

## Mac routes

- The work folder's `run/ctl.sh` drives a run started with `DM_CTL`.
- `run/race.sh` boots from a copy of a save past the Mii pick into a 50cc Grand Prix (Mario, Mushroom Cup) with frame-timed keys and holds accelerate: `DM_KEYS=f960:L+R~0.3,f1260:A,f1500:A,f1740:A,f2000:A,f2240:A,f2400:A,f2560:A,f2800:A,f3040:A,f4300:A~70`.
- From a fresh save, L+R at the title opens "Select a Mii" (Right, A takes the first default Mii).
- 2P: from a save past the Mii pick, L+R at the title, Down, A (2P), A (Grand Prix), A (50cc) opens the controller applet; 1.5–4 s between presses, or the menu fades drop them. Headless runs report one player; two players need a second controller.

## LAN Play

On the main menu, hold L and R and click the left stick (`L+R+LS` in `DM_CTL`). Wireless Play changes to LAN Play. One player selects Create Room and the others select the host under Lobby. The game supports up to 12 racers. [Nintendo's LAN Play instructions](https://www.nintendo.com/en-gb/Support/Purchases-Subscriptions/Games/How-to-Use-the-LAN-Play-Feature-of-Mario-Kart-8-Deluxe-1515603.html)

The 4.0.1 `main` imports the SDK 4 IPv4 configuration calls, `__errno_location`, socket error accessors, `Poll`, `SendTo` and `RecvFrom`. Its import table contains no direct `RecvMsg` or `SendMsg` call. A contributor reported completing a 4.0.1 race between two Mac processes with native sockets and Horizon errno translation. They also observed that Mario Kart ignored a room when the peers' addresses were in different /24s. This can matter on a large LAN even when the operating system can reach both addresses. [Mac race and room discovery report](https://github.com/seedds/nxnative/pull/565)

**Wi-Fi HTTP discovery on the integration build, 2026-11-29.** These checks preceded the interface-selection and socket review changes. An M4 Pro Mac and a directly installed iPhone 16 Pro each hosted a 4.0.1 room. With Bluetooth discovery off and empty manual peer lists, each validated the other over HTTP, joined the room and showed moving karts on both screens. After the guest quit, each host removed its address. These short checks ended during the race. In a separate three-device check, the 16 Pro hosted, the Mac joined at 1/12, and an iPhone Duo running stock LiveContainer 3.8.14 joined at 2/12. Each device discovered the other two over Wi-Fi with empty address lists and Bluetooth discovery off. All three karts moved on track. When the Duo left, both remaining devices removed it.

Each game advertises its HTTP capabilities as `_http._tcp` on Wi-Fi. The Mac firewall must allow incoming connections to the game executable for the phone to validate it. The expected discovery logs are:

```
lan: discovery http
lan: explicit peers 0
lan: on-link en0 192.0.2.10/24 wifi
lan: http peer 192.0.2.11 instance=<16 hex digits> iface=en0
```

When the other game quits, it logs `lan: http removed 192.0.2.11 reason=gone`. If the other game stops answering, it logs `reason=timeout` or `reason=unreachable` after two rechecks, about 20 seconds. A Wi-Fi address change logs `reason=interface`. These lines mean something else:

- `lan: http discovery refused (not authorized)`: the running app's `NSBonjourServices` lacks `_http._tcp`, or local network access was denied.
- `lan: http discovery is waiting for local network access`: the system prompt is still open.
- `lan: on-link none`: the device has no Wi-Fi IPv4 address.

The Mac launcher only asks for access, so it never logs `discovery http`, and nothing is advertised under its name.

## Found on this game

- [Build-gated wider screen dimensions](../../../docs/reference/rendering.md#build-gated-wider-screen-dimensions) let the launcher expose the wider ratios supported by 4.0.1.

- [LAN rooms across nxnative devices](../../../docs/reference/services.md#lan-rooms-across-nxnative-devices).

- [Offline HTML startup overflows a small guest stack](../../../docs/reference/services.md#offline-html-startup-overflows-a-small-guest-stack): the Info screen (main menu, bottom row) crashed on 4.0.1. Checked on the Mac with 4.0.0 (2026-11-13): the page (`htmlcontents.htdocs/html/USen/index.html`) shows, B closes it (exit reason 1), it opens again and the menu takes input after.
- [Offline pages moved by the Switch browser's focus navigation](../../../docs/reference/services.md#offline-pages-moved-by-the-switch-browsers-focus-navigation) (resolved): the Info page's D-pad and A did nothing (its entries are `tabindex` elements the Switch browser's spatial navigation moves), its clicks threw on `window.nx.playReport`, its footer icon drew as an empty square, and after a subpage B no longer closed it. Checked on the Mac with 4.0.0 (2026-11-13): the D-pad moves through Driving Techniques, Items and Battle with the page's own wraps, A opens each, the Items grid moves both ways, B goes back and from the index closes the page (exit reason 1), and the menu takes input after. The page's sounds (`nx.playSystemSe`) stay silent.
- **A PDP Wired Controller for Xbox One over USB (resolved, Mac):** macOS has no driver for it, so the host powers it on and reads it: [Xbox One controllers from other makers over USB](../../../docs/reference/services.md#xbox-one-controllers-from-other-makers-over-usb). Checked with v1507328 on a MacBook Pro M1 (2026-11-14): player 1, every button.
- **A wired PDP Xbox 360 pad over USB (Mac, hardware retest pending):** macOS has no driver for third-party wired Xbox 360 pads (`0e6f:0301`), so the host reads them via the shared `IOUSBHost` reader: [Wired Xbox 360 controllers from other makers over USB](../../../docs/reference/services.md#wired-xbox-360-controllers-from-other-makers-over-usb). Reported in [PR #2436](https://github.com/seedds/nxnative/pull/2436) on 4.0.1 (Apple M5, macOS 27.2) alongside a Turtle Beach REACT-R (`10f5:7024`); hardware retest on the unified `IOUSBHost` path is pending.
- [A game that asks for an amiibo never finds one](../../../docs/reference/services.md#a-game-that-asks-for-an-amiibo-never-finds-one) (resolved, not played): 4.0.1 reads an amiibo's series from `ModelInfo`+3 (`main+0x48629c`) and switches on the series values 4–19, with cases for Splatoon, Animal Crossing, The Legend of Zelda, Kirby, Pikmin and Metroid; the host had the figure type there, so none matched ([#3538](https://github.com/seedds/nxnative/issues/3538)).
- **Sky-High Sundae's sky in red blocks (resolved, Mac):** the blue dome lost its depth test against the sunset panorama under it by one rounding step: [Depth on the far plane](../../../docs/reference/rendering.md#depth-on-the-far-plane). A depth bias with clamping on the course's four dome shaders removed the blocks in an on/off test of the same frame; the fix covers every vertex shader with z = w (a far value above the near one), and the course was checked in play on an M5 MacBook Air.
- **Display sleep during controller play on the Mac (resolved, player-confirmed):** [Mac display sleep during controller play](../../../docs/reference/services.md#mac-display-sleep-during-controller-play).
- **LAN play on the host's sockets (`DM_NETWORK=lan`):** [Network mode: the game's sockets on the host's own](../../../docs/reference/services.md#network-mode-the-games-sockets-on-the-hosts-own). Extracted from the NX Port Studio transport that carried a Mac–Switch LAN race on 3.0.5 (2026-10-31); not yet run in a multi-device LAN session on this head.
- **TLS on guest sockets (`DM_NETWORK=online`):** [TLS in network mode](../../../docs/reference/services.md#tls-in-network-mode). Prior in-game evidence was an online race on 4.0.1 in NX Port Studio (2026-11-02); on `main` it is verified by `t_ssl`, not yet run in a live game session.
- **Resolved in the sanitizer audit:** [Unaligned command headers during layout probing](../../../docs/reference/audio.md#unaligned-command-headers-during-layout-probing), reproduced with the SDK 4 command-list fixture.

- **Audio layout detection after incomplete startup lists (resolved):** [Incomplete startup lists must not select the command layout](../../../docs/reference/audio.md#incomplete-startup-lists-must-not-select-the-command-layout).
- **Rumble on a DualShock 4-style controller (resolved, Mac):** a GameSir Cyclone takes the [DualShock 4 effects report](../../../docs/reference/services.md#dualshock-4-rumble-through-its-effects-report). The game holds its low band at 0.1–0.4 all race long, which rotating motors play as constant rumble; `DM_RUMBLE_MIN=0.45` leaves crashes and drifts ([low levels on rotating motors](../../../docs/reference/services.md#controller-haptic-engines-without-advanced-players), open).
- **Fullscreen slowdown to 15 frames a second on an M4's ProMotion screen (#348, closed into #347):** the display link skipped refreshes at frame latency 1; latency 2 in fullscreen is the workaround: [Frame latency 2 for the display link in fullscreen](../../../docs/reference/frame-rate.md#frame-latency-2-for-the-display-link-in-fullscreen). Measured on TotK; not yet checked on this game.
- **2P hung on its 2P screen until the window lost and regained focus (resolved, GitHub issue #550):** the game applies the controller applet's answer only after the InFocus notification that follows a library applet, and with one controller it reopened the applet on an answer a Switch never gives: [Library applets take the application's focus](../../../docs/reference/services.md#library-applets-take-the-applications-focus). Checked on the Mac with 4.0.0, headless: two players (player 2 reported by a test build) reach the 2P character select, which takes input; one player goes back to the engine class menu. Leaving 2P and entering it again in one session did not hang before the fix either (reported, not traced).
- **Race and result layout archives left out of the shader split (resolved, GitHub issue #640):** since the split's archive budget came in, it counted the one Yaz0 layout archive in `UI/<lang>/race.sarc`, `tv.sarc` and `UI/cmn/tv_result.sarc` twice and stopped a registered build at `[RED] 14 file(s) could not be read` (28 with 4.0.1): [A Yaz0 member that expands is not overlap](../../../docs/reference/shaders.md#a-yaz0-member-that-expands-is-not-overlap). With the fix all 14 files of 4.0.0 read (4 shaders in `tv_result.sarc`, all also found in other files), and the split of 4.0.0 with the DLC finishes with no `[RED]` line and the same 29,650 shaders, package and tables as before.
- **Save-write failure isolation (resolved; host regression):** the separate device and account saves make this game a relevant two-save case. Failure state, recovery and commit synchronization now belong to each backing transaction: [Save-write failures stay with their backing transaction](../../../docs/reference/services.md#save-write-failures-stay-with-their-backing-transaction).

General host changes first needed here; each applies to every game:

- **The Mii database and the MiiModel stand-in** (`hle_mii.c`, `dm_mii_standin`, `MountSystemData`), **the add-on content cache sized as Horizon's RomFS working memory** (`romfs_work_size`), **device save data as a save of its own** for a game that mounts account save data too (`<DM_SAVE>_device`) and **SDK 4's DeviceSink** (`g_sink4`): [Mii database answered by the host](../../../docs/reference/services.md#mii-database-answered-by-the-host), [System data stand-in for the MiiModel archive](../../../docs/reference/services.md#system-data-stand-in-for-the-miimodel-archive), [Add-on content mount cache sized as RomFS working memory](../../../docs/reference/services.md#add-on-content-mount-cache-sized-as-romfs-working-memory), [Device and account save data as two saves](../../../docs/reference/services.md#device-and-account-save-data-as-two-saves), [SDK 4: DeviceSink is command 0xf of 0x130 bytes](../../../docs/reference/audio.md#sdk-4-devicesink-is-command-0xf-of-0x130-bytes).
- **The audio renderer's update lock read off each SDK's `Update`** (`update_lock`): [The renderer's update lock (`update_lock`)](../../../docs/reference/audio.md#the-renderers-update-lock-update_lock).
- **The zero cube for a 2D array of fewer than six layers in a cube slot** (`tex_fit`): [A 2D texture in a cube slot binds the zero cube](../../../docs/reference/rendering.md#a-2d-texture-in-a-cube-slot-binds-the-zero-cube).
- **Cold Mac Metal shader builds:** [Cold Mac shader builds compile each pixel shader more than once](../../../docs/reference/shaders.md#cold-mac-shader-builds-compile-each-pixel-shader-more-than-once). Apple M2, `J=8`, no keys, `own_compilers`: 22:46 (1366 s) to 14:47 (886.86 s), 1.54×.
- **SDK 4's `addrinfo` order in network-mode name resolution:** [Name resolution in network mode](../../../docs/reference/services.md#name-resolution-in-network-mode).

## Open

- Mii heads draw nothing unless the player supplies their console's MiiModel archive (`0100000000000802`) under `DM_SYSTEM_DIR` ([A console's own Mii database and system data](../../../docs/reference/services.md#a-consoles-own-mii-database-and-system-data)); not run with one, as no console files are on hand.
