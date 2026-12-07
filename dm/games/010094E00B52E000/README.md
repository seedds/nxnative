# CAPCOM BEAT 'EM UP BUNDLE (`010094E00B52E000`)

Version 1.0.1 (v65536), Capcom's MT Framework on NVN, SDK 5.4.0. The bundle runs in one program with `main` and `sdk`, using the existing host and standard NSO rewriting.

## What it needs

| Setting | Why |
|---|---|
| 4 GiB address reservation with a 3,328 MiB heap region | The NPDM declares zero system resource. The development boot requested a 3.14 GiB heap. |
| `depth_mode zero` | The game selects NVN's near = 0 depth convention. Offline pipeline archives use the corresponding vertex entry points. |
| `romfs_marker nativeNXx64/arc/game_nx.arc` | Identifies the bundle's RomFS. |

## Files and shaders

The merged RomFS contains 266 files, including 253 MT Framework ARC archives. Shader packages in `nativeNXx64/sa/NX_64/root.arc` and `root_win.arc` yielded 272 unique shaders (136 vertex and 136 pixel). All compiled for macOS with Apple Metal 32023.922. See [SPK shader package in an MT Framework ARC](../../../docs/reference/shaders.md#spk-shader-package-in-an-mt-framework-arc).

## On the Mac

- At the title screen, press A. On a fresh save, confirm creation and acknowledge completion. Choose Offline Mode and then Final Fight. Press Plus to reach character selection and A to select Guy.
- On an Apple M6 with macOS 27.2.1 (2026-12-01), the development build reached the title screen, created and reloaded a save, and showed Final Fight's intro, character select and opening street. The standing-still gameplay check presented at 60.0 fps with a 16.87 ms p95 frame time over 300 frames.
- Startup audio remains open. Some runs logged 6–19 underruns (30–65 ms of zero-fill total) in the first 2,000 callbacks on 48 kHz USB audio. The title screen reproduced it with the HUD and screenshots off. The following 4,000 callbacks in each offline playthrough had zero underruns.
- The other six arcade games, multiplayer and iPhone or iPad play remain untested.
