# BRIGANDINE ABYSS (`040010002804A000`)

The Switch 2 release of BRIGANDINE ABYSS. The [profile](game.tsv) registers build 1.0.2 (`v0`). The game runs on Unreal Engine 5.5 on Nintendo SDK 20.5.28 (Ounce) and NVN2. Modules `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

| Setting | Why |
|---|---|
| `modules main subsdk0 sdk` | `main` imports from `subsdk0` (NintendoSDK_movie) and `sdk`. |
| `sys_resource 0x1400000`, `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0x240000000` | The NPDM declares 20 MiB of system resource and `main` never sets a heap. Unreal's engine region reaches alias +62 GB in the first 15 s, which the host fits into the 4.375 GB alias region; FMallocBinned3 runs on the host allocator. In play the game stayed at about 4.4 GB resident. |
| `depth_mode zero` | The game calls `nvnDeviceSetDepthMode` with near = 0 before its first pipelines. |
| `romfs_marker`, `zip_store`, `shader_groups` | Identify the IoStore RomFS (48 files, 6.6 GB) and group the two decoded shader archives. |

No game-specific rewriter cuts or host workarounds are needed. The game needs two general fixes found on it:

- "An allocator constructor that returns with `retab`" in the memory reference: without it the game crashes with a null read in Unreal's allocator before the first frame.
- "A texture view of more layers than its texture has" in the rendering reference: without it Metal's validation aborts the game on starting a new game.

## Files

- Packed from a NUP holding the game at 1.0.2 (7.1 GB) and 10 add-ons. The host reports indices 1–10 as owned.
- Shaders: 20,278 split from the IoStore shader archives (31,114 decoded: 26,959 from the game's, 4,155 from the global one). The offline pipeline archive for the Mac is 311 MB; the Mac app is 8.8 GB.

## Mac verification

- Apple M4 Pro (Mac16,8, macOS 27.3.1, Xcode 27.3), Mac app, windowed at 2560×1440.
- From the start into a new game and about 10 minutes of play: 30 fps (frame time p50 33.4 ms, p95 33.9–35.0 ms), about 4.4 GB resident (1.7 GB GPU allocated) at frame 2,700, no red line.

## Frame rate

The game runs at its native 30 fps; no frame-rate override.

## Open

- Longer play, save resumption, the add-ons' content, a 60 fps target, an IPA, and iPhone / iPad.
