# SnowRunner Nintendo Switch 2 Edition (`0400B3E026C64000`)

The Switch 2 Edition of SnowRunner. The [profile](game.tsv) registers build 1.45.1 (`v0`). The game runs on Saber Interactive's engine with Havok on Nintendo SDK 20.5.15 (Ounce) and NVN2. Modules `main` and `sdk`. The [Switch build](../0100FBD013AB6000/README.md) has its own profile.

## What it needs

| Setting | Why |
|---|---|
| `modules main sdk` | `main` imports only from `sdk` and the host; no `subsdk*` modules ship. |
| `sys_resource 0x10000000`, `mem_reserve 0x378000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0x240000000` | The NPDM declares 256 MiB of system resource. The heap check measured an 8.94 GB heap request, which the reserve holds inside the Switch 2's 9 GiB pool. |
| `depth_mode zero` | The game calls `nvnDeviceSetDepthMode` with near = 0 before its first pipelines. |
| `romfs_marker`, `zip_store`, `shader_groups` | Identify the RomFS (744 files, 48.7 GB, nearly all of it `.pak` archives) and group its shader sources. |

No game-specific rewriter cuts or host workarounds are needed. The game needs two general fixes found on it:

- "Saber's Switch 2 shader caches named for Ounce" in the shader reference: without it the split reads no shaders from `paks/shader.pak` and the build stops.
- "`ReadTexels` of a small region decoded the whole level" in the NVN objects reference: without it the photosensitivity warning holds for about 33 s before the title.

## Files

- Packed from a NUP holding the base game at 1.45.1 (46.7 GB) and 51 add-ons. The host reports indices 1–51 as owned.
- Shaders: 5,151 split from the ten SDC caches in `paks/shader.pak` (5,235 records: 1,211 vertex, 4,024 pixel). No offline pipeline archive is bundled. The Mac app is 49.3 GB.

## Mac verification

- Apple M4 Pro (Mac16,8, macOS 27.3.1, Xcode 27.3), Mac app, windowed at 2560×1440.
- From the start through the title into the game, driving in the first map: 30 fps (frame time p50 33.3 ms, p95 34.9–35.1 ms), resident memory about 6.1 GB (2.6 GB GPU allocated) at frame 2,100, no red line. The longest start-up frame was 1.74 s, while the first level created its pipelines.

## Frame rate

The game runs at its native 30 fps; no frame-rate override. The [Switch build's profile](../0100FBD013AB6000/README.md#frame-rate) targets 60 fps through display pacing; that has not been tried on this build.

## Open

- Longer play, save resumption, the add-ons' content, online features, a 60 fps target, an IPA, and iPhone / iPad.
