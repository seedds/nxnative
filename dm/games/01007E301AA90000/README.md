# Professor Layton and the New World of Steam (`01007E301AA90000`)

The [game profile](game.tsv) registers Switch update 1.0.1 (`v65536`) over the base cartridge image (`v0`). The game runs on Unreal Engine 5 (5.5/5.6 `FMallocBinned3` vtable layout, getter slot 26) with CRIWARE, Nintendo SDK 21.4.2, `NintendoSDK_movie` (`subsdk0`), 5 registered NRO modules, and NVN 55.15. It boots and plays on the Mac development host through language and button setup, the 1080p opening movie, title screen, `nn::swkbd` save naming, file creation, save reload (**Continue** → **Load**), and the Chapter 1 opening 3D scene in Steam Bison.

## Shaders

Two IoStore shader libraries (`ShaderArchive-IoStore-117bff66545ede45.ushaderbytecode` with 9,019 shaders and `ShaderArchive-IoStore-a1b6036ed3d34cc5.ushaderbytecode` with 3,279 shaders) hold 12,298 untagged Switch shader records, yielding 12,173 unique stages (7,540 pixel, 1,792 vertex, 2,839 compute, 2 geometry). All 12,173 shaders translated and compiled for the Mac with zero failures. The game selects upper-left window origin and near-zero depth, so the profile sets `depth_mode zero`.

## Address space and memory

The NPDM declares 20 MiB of system resources. The shared SDK rule cuts the address-region node area to 62 MiB (`sdk+0x14fbf0`, `sdk+0x14fc5c`), and the shared Unreal rules cap the 62 GiB engine reservation (`main+0x21c4c8`, 0.79 GiB mapped in the 15-second boot check; 4.06 GiB on the iPhone 4.375 GiB alias layout) and replace `FMallocBinned3` (`main+0x21c4e8`, vtable `main+0x813a9d0`, slot 26) with the host malloc zone.

Process footprint during the windowed Mac runs stayed steady at 2,583–2,640 MiB on setup screens, 3,025–3,069 MiB on the title menu and file select, and 3,849–4,004 MiB in the Chapter 1 Steam Bison 3D scene.

## Frame rate

The profile defaults to 60 fps (`fps_target 60`). The shared Unreal matcher (`ue_cvar.py`) finds `t.MaxFPS` (`main+0x9fd7ac0`), `rhi.SyncInterval` (`main+0xa021fb8`), and `r.Streaming.PoolSize` (`main+0x9ffa1b0`) by their registered names without build IDs; at runtime `hle_fpslock.c` raises `t.MaxFPS` from 30 to 60 on both the game and render threads (`DM_FPS_TARGET=0` restores stock 30 fps). The game already sets present interval 1 and steps by elapsed time: both the opening movie and the Chapter 1 Steam Bison arrival reached the same subtitle cues at the same wall-clock elapsed time (~15–18 s after the Chapter 1 title card) at 60 fps as at stock 30 fps. [Unreal's frame limit and present interval, found by name](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name)

Measured on 2026-12-10 on an Apple M6 Mac (16 GB RAM, macOS 27.2.1, Xcode 27.2) in a visible window with audio and the Metal HUD enabled (`DM_WINDOW=1 DM_AUDIO=1 MTL_HUD_ENABLED=1 DM_SHOW_FPS=1`). Across 30,000+ presented frames at 60 fps the game logged zero runtime `[RED]` lines, zero discarded frames after initial boot, zero crashes, and zero audio underruns on both audio streams (100,000 callbacks each). Both 1080p intro movies decoded cleanly via `subsdk0` (4.94 ms average per packet).

| Scene | Stock FPS (`DM_FPS_TARGET=0`) | 60 fps default (`fps_target 60`) | Frame time p50 / p95 (60 fps) | GPU p50 (60 fps) | Footprint |
|---|---:|---:|---:|---:|---:|
| Setup / Auto-Saving notice | 29.9–30.0 | 59.8–60.0 | 16.7 / 17.2 ms | 1.5–1.8 ms | 2,634–2,640 MiB |
| Title screen & file select (`Ver. 1.0.1`) | 29.9 | 59.8–60.0 | 16.7 / 17.3 ms | 3.4–3.6 ms | 3,025–3,029 MiB |
| Opening movie & Chapter 1 title card | 29.9–30.0 | 59.8 | 16.7 / 17.1 ms | 5.0–5.7 ms | 3,359–3,363 MiB |
| Chapter 1 opening 3D scene (Steam Bison) | 29.9–30.0 | 59.8–60.0 | 16.7 / 17.0 ms | 1.8–1.9 ms | 3,952–3,959 MiB |

## Found on this game

- **Resolved: crash in `sdk` `DT_INIT` via devirtualized `FMallocBinned3` TLS callbacks.** `nninitStartup` passed two `nn::os::SetMemoryAllocatorForThreadLocal` callbacks (`main+0x21c520`, `main+0x21c550`) that tail-called `FMallocBinned3::MallocExternal` (`main+0x8fb60`) and `FreeExternal` (`main+0x905d0`) directly on the static allocator object instead of dispatching through its vtable, bypassing the host allocator installed at `OBS_UE_MALLOC`. [Devirtualized FMallocBinned3 thread-local allocator callbacks](../../../docs/reference/memory.md#devirtualized-fmallocbinned3-thread-local-allocator-callbacks)
- **Resolved: 4 FP64 compute shaders rejected by `uepak.raw_record`.** Four compute shaders in `ShaderArchive-IoStore-a1b6036ed3d34cc5.ushaderbytecode` append NV assembly text past `+0x878`, giving control sections larger than `0x880` (`0x8188` to `0xe4ba8`, matching `+0x20`). [Untagged Unreal shader records with extended Maxwell control sections](../../../docs/reference/shaders.md#untagged-unreal-shader-records-with-extended-maxwell-control-sections)
- **Resolved: `ue_cvar.py` missed UE 5.5/5.6 out-of-line `TAutoConsoleVariable<T>` constructors.** The static initializers pass `(this=x0, flags=w1, name=x2, &default=x3, help=x4)` to `bl` constructors (`main+0x881e0` for `float`, `main+0x5b050` for `int32`), with `name` in `x2` rather than `x1` and `x0` sometimes offset from a callee-saved base (`x19`). [Unreal's frame limit and present interval, found by name](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name)
- **Resolved: mouse clicks did nothing in docked mode.** A docked Switch has no touch screen, so the host made docked touch samples without points; let through on the panel grid, the game took each tap as a pixel of its 1920x1080 picture and missed. Docked touch on the picture grid (`touch_docked picture`). [Docked touch for the Mac's mouse](../../../docs/reference/services.md#docked-touch-for-the-macs-mouse)

## Touch

The puzzles are played on the touch screen. A docked Switch has no touch screen within reach, so the host reports touch points in console mode only with docked touch on (`hle_hid.c` `touch_docked`), and the profile turns it on with `touch_docked picture`; it keeps `op_mode handheld`, so the iPhone starts handheld with its Tap layout, while the Mac launcher starts docked (`DM_GAME_OPMODE_MAC`). Docked, the game reads a touch point as a pixel of its 1920x1080 picture, not of the 1280x720 panel: with the panel grid every tap landed up and to the left of the pointer (a tap at the OK button's panel position (640,543) moved the game's pointer away from the button and pressed nothing). With `picture` the host reports the points in the pixels of the picture the game presents (`hle_touch.c` `dm_touch_picture`: its window texture, 1920x1080 docked), and the Mac's mouse taps and drags in the game docked at 1080p. Handheld (720p) takes them on the panel grid as a Switch's screen gives them. The game supports only No1 (`SetSupportedNpadIdType 0x1`) and still reads player 1 on the Handheld npad, so buttons work in both modes. The game does not gate touch on the operation mode: the flag it keeps from `GetOperationMode` (`main+0x9f6c384`) only picks a scale factor (`main+0x4f0334`, `main+0x4f08f4`, `main+0x4f0e24`).

Checked on 2026-12-11 headless, docked (`DM_OPMODE=1`) with `touch_docked picture` (`DM_TOUCH_LOG=1`) and scripted touches: **OK** on the Auto-Saving notice (960,815), the title screen, the settings gear in the bottom menu row, the Graphics tab, and a drag that scrolls the settings list. Handheld was checked the same way on the panel grid. **Touch when docked** off in the Mac launcher, or `DM_TOUCH_DOCKED=0`, gives the Switch's behaviour (no touch docked). On the iPhone, if the player picks Docked, taps that no control takes reach the game too; not tried on a device.

## Driving it on the Mac

Build the Mac development host with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`, then run the printed `dmhost` command with `DM_WINDOW=1 DM_AUDIO=1`. On a fresh save: press `Down`, `Down`, `A` on **Select Language**, `A` twice to confirm, hold `A` (~2 s) on **Button Settings**, `A` to confirm and dismiss **Auto-Saving**, `A` on the title screen, `A` on **New Game**, enter a save name via the text prompt (or `DM_KBD=Layton`), `Down`, `A`, then `A` to create and confirm slot 1. With an existing save: `A` on Auto-Saving, `A` on title, `A` on **Continue**, `A` on **Load**, `A` twice to load slot 1.

## Open

- Puzzles beyond the menus and dialogue, by touch, and later chapters remain untested. Final Mac app and iOS IPA builds were skipped, and iOS device behavior remains unverified.
