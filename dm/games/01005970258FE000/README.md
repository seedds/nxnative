# Bluey's Happy Snaps (`01005970258FE000`)

Switch update 1.0.6 (`v393216`) uses Unreal Engine 5.7.3, Nintendo SDK 20.5.17, NVN and Wwise. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The base game was read from the cartridge image and the update from the NSP.

## What it needs

| Setting | Why |
|---|---|
| 5 GiB guest reservation, 4.375 GiB alias region, 20 MiB system resource | The NPDM declares the system resource. The existing Unreal region gate fits the engine's 62 GiB request into 4.06 GiB. |
| `romfs_marker BMC/Content/Paks/BMC-Switch.ucas` | The game's IoStore data container identifies its bundled RomFS. |
| `depth_mode zero` | The game sets near depth to zero. Offline pipeline compilation uses the matching vertex entry point. |
| `tex_dyn_slots on` | All 152 vertex shaders with dynamic buffer textures read their driver handles from the separate texture slots 0–9 and sampler slots 0–2. The existing dynamic slot path binds their fallback arrays. |

The existing IoStore decoder read 1,950 global and 3,562 game shader records from the mobile renderer's archives. The splitter produced 5,348 unique shaders. All compiled for Mac and iOS.

## Found on this game

- [Unreal's allocator constructor publishes its object](../../../docs/reference/memory.md#unreals-allocator-constructor-publishes-its-object). The rewriter preserves the constructor's two pointer stores when it replaces the allocator. Before the fix, the first large thread-local allocation could dereference null just after `nnMain`.

## Mac playtest

The bundled host reached the title screen, the opening movie and the playable ferry tutorial on an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2). The initial HUD-enabled runs used an isolated save and the profile's 4.375 GiB alias region, reaching at most 3.53 GiB. Six shaders bound the dynamic buffer-texture arrays during the tutorial. The packaged runs logged zero crashes and zero `[RED]` lines.

Press J (Switch A) on **Play**, then on **Play Game**. The opening scenes lead to the tutorial prompt to follow the arrows and stand on the star. The first launch also shows the publisher's terms.

The Mac app passed signature and resource checks. The unsigned iOS IPA passed ZIP integrity and resource checks.

## Frame rate

The profile defaults to 60 fps. The [shared Unreal frame pacing support](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name) finds `rhi.SyncInterval` by its registered name and changes both thread copies from two display ticks to one. The launcher's **Frame rate** setting offers 30 fps. For direct host runs, `DM_FPS_TARGET=0` restores the game's own timing.

On the same Apple M6 Mac mini, the standing ferry tutorial ran at 29.8 fps with the native cap and 60.0 fps with the new target. Median frame time fell from 33.34 to 16.67 ms (p95 from 33.49 to 16.87 ms). Host-reported CPU power rose from about 0.6 to 1.1 W. The opening movie took about 20 seconds in both runs. With the same menu inputs, the ferry tutorial prompt appeared between the 130- and 134-second captures in both runs.

## Open

- The two packaged Mac boots logged 13–15 audio underruns in the first reporting window (62–71 ms of silence inserted), with zero in subsequent windows through the tutorial. The audible effect at startup is unverified.
- Later areas, photo capture, multiplayer and iPhone and iPad gameplay remain unverified.
