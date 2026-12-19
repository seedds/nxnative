# What Remains of Edith Finch (`010038900DFE0000`)

Base game 1.0.0 (`v0`), Nintendo SDK 7.3.0, Unreal Engine 4 with Wwise and NVN API 53.311. The host loads `main`, `subsdk0` (`NintendoSDK_movie`) and `sdk`.

## What it needs

- [`game.tsv`](game.tsv) uses the standard 5 GiB layout for titles with virtual address memory. The NPDM declares 80 MiB of system resources. The game uses the host's existing Unreal allocator support.
- The startup sets the NVN near plane to zero. The profile records that depth mode and selects the full touch layout for movement and camera controls.
- `FinchGame/Content/Paks/FinchGame-Switch.pak` holds 46,574 files, including two version 1 shader archives. The game archive holds 19,097 records and the global archive holds 1,399. Both use Zlib and their names in the pak index are lowercase.

## Mac validation

The development build compiled all 19,694 unique shaders. On an Apple M6 running macOS 27.2.1, the game reached the title and the opening ferry scene in two short windowed runs with the Metal HUD. Tilting the right stick down moved the camera to the journal and flowers. The host started stereo audio output.

Both runs used the profile's 4.375 GiB alias region. The ferry reached 4.26 GiB into that region, with about 2.2 GB resident and 1.2 GB of Metal allocations. The runs produced no crashes or red lines. Later scenes and iOS remain untested.

## Frame rate

The profile targets 60 fps with `fps_target 60`. The rewriter finds Unreal's `t.MaxFPS` and `rhi.SyncInterval` by their registered names. The shared limiter raises `t.MaxFPS` from 30 to 60, with one refresh per frame as the game already requests. Use `DM_FPS_TARGET=0` to restore its original limit. [Unreal's frame limit and present interval](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name)

In a 13-second window on the opening ferry on Apple M6 (macOS 27.2.1), the render rate went from 30.0 to 59.8 fps and median frame time fell from 33.33 to 16.72 ms. A foreground run displayed 59.4 fps with a median display interval of 16.67 ms. Over 15 seconds the island silhouette moved 237 pixels at the original limit and 234 pixels with the new target. The same right-stick input gave a comparable camera turn.

## Found on this game

- **Resolved.** The split found zero shaders before it could read the game's pak. [Version 5 Unreal paks with shared shaders](../../../docs/reference/shaders.md#version-5-unreal-paks-with-shared-shaders)
- **Checked.** The Unreal region matcher reports a warning because `nninitStartup` passes the address of a stack slot to `AllocateAddressRegion` at `main+0x7c2da8`. The actual reservation is 2 MiB and needs no size adjustment.

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports a short check of build 1.0.0 on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main`: **60 fps** in the 3D opening. Longer play remains untested.
