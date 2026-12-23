# Super Mega Baseball 3 (`010067300E024000`)

The [profile](game.tsv) registers Switch update 1.8.0 (`v524288`) over the base game. It loads `main` and `sdk` (Nintendo SDK 9.3.0). Metalhead Software's engine (`metaltech` / `bigfly`) runs on PhyreEngine with Wwise audio and NVN (`53.313`, lower-left window origin, GL `-w..w` depth, 1920×1080 at native 60 fps). The NPDM declares 16 MiB of system resource (virtual address memory) and `main` maps its memory directly in the alias region without a conventional heap; entering an Exhibition stadium match reaches alias `+4.50 GB` (`2.55 GB` actively mapped within the `3.21 GB` application pool), so the profile reserves `6 GiB` of alias space (`mem_alias 0x180000000`, `mem_reserve 0x1A8000000`, which requires extended VA / increased memory limit on iOS). There are no title-specific code patches or frame-rate overrides.

## Found on this game

- [Metalhead PhyreEngine `.mt` / `.mt.index` shader archives](../../../docs/reference/shaders.md#metalhead-phyreengine-mt--mtindex-shader-archives): `shader_split.py` originally found 0 shaders because all shaders live inside chunked raw-deflate `.mt.index` / `.mt` streams containing PhyreEngine `RYHP` (`' NVN'`) clusters. Adding the general reader recovers all 447 unique shaders (351 pixel, 77 vertex, 3 geometry, 16 compute; 154 cover pairs) in 3 s, and all 447 build cleanly on Mac.
- [Compute writes to buffer-backed linear images and `b2tq` snapshots](../../../docs/reference/nvn-objects.md#compute-writes-to-buffer-backed-linear-images-and-b2tq-snapshots): 3D character models on Exhibition Setup originally rendered with purple skin and 4×4 block artifacts because GPU BC3/BC5 compression dispatches wrote into a buffer-backed linear `RGBA32UI` (`IMAGE | LINEAR`) texture before `nvnCommandBufferCopyBufferToTexture` without noting the pool range in `sbw_note`, allowing `b2tq` to serve stale pre-submit snapshots. Tracking writable buffer-backed linear images in `encode_args` resolved the corruption with `DM_NVN_B2T_SNAP=1`.

## Mac check

With the EA User Agreement accepted in the save, press `A` on the title screen, news popup, Main Menu (`Play!`), Play Menu (`Exhibition`), Exhibition Setup (team select, `Ready`), Game Settings (`NEXT`), and pre-game lineup to enter a live 3D stadium match:

`DM_KEYS="f520:A~f8,f620:A~f8,f720:A~f8,f820:A~f8,f960:A~f8,f1140:A~f8,f1220:A~f8,f1440:A~f8,f1560:A~f8,f1700:A~f8,f1850:A~f8"`

On an Apple M4 Pro running macOS 27.3.1 (1920×1080, `DM_AUDIO=1`, default `DM_NVN_B2T_SNAP=1`):

| Scene | Frame window | FPS | Frame time (p50 / p95) | GPU (p50 / p95) | Submit+present (p50) |
|---|---|---:|---:|---:|---:|
| Title & menus | 301–600 | 60.0 | 16.67 / 16.67 ms | 2.83 / 3.74 ms | 0.46 ms |
| 3D stadium flyover | 1801–2700 | 59.3–60.0 | 16.67 / 16.67–17.39 ms | 6.44–9.50 / 9.12–12.84 ms | 5.25–5.42 ms |
| On-field at bat (steady state) | 3301–4500 | 60.0 | 16.65–16.67 / 17.07–17.17 ms | 4.87–5.37 / 8.02–8.39 ms | 2.91–2.95 ms |

Exhibition Setup 3D players, stadium flyover, crowd, scoreboard, and close-up batter/catcher/umpire views rendered cleanly with zero `[RED]` lines and stereo 48 kHz Wwise audio (0 underruns across 16,000 callbacks).

## Open

- Active pitching/batting controls, multi-inning play, other stadiums, the base game (`v0`) alone, the final Mac `.app` bundle, and iOS `.ipa` build/testing have not been run.
