# BioShock Infinite: The Complete Edition (`0100D560102C8000`)

Update v65536 = 1.0.2, SDK 9.3.1, NVN. Blind Squirrel's Unreal Engine 3 port of Irrational Games' BioShock Infinite:
`main` (26.9 MB text, build `48681f1d90704f6c802cb5a0afc25a34`) and `sdk` (5.2 MB text, build
`ad3fdfbd62a5f4b082d385ffe420d440`), `rtld` replaced by the host, Wwise audio, Bink movies, and LZ4-compressed `.xxx`
packages.

**Plays on the Mac:** a brief playthrough in a Mac app boots past the two legal pages, plays, and exits cleanly with
code `0`, with no shader-map misses and one non-fatal `[RED]` line (`ssl` service self-connect). The memory split is
the survey's, not measured against hardware ([What is open](#what-is-open)). Nothing here was run on an iPhone.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `romfs_marker XGame/Content/Audio/Packed/NX/Packs/CombinedStreaming_SFX.pck` | [`game.tsv`](game.tsv) | RomFS marker for the game's packed audio |
| memory keys: `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0` | `game.tsv` | the NPDM declares no system resource, so `main` sets its own heap of at most the pool less 64 MB |
| `shader_groups /DLC/=dlc /XGame/=xgame` | `game.tsv` | splits the shader map between `DLC/` and `XGame/` |
| LZ4 UE3 chunk decompression (including chunk-at-offset-0 packages) and `DNBC` shader array reader | `dm/gfx/tools/shader_split.py` (`ue3_package`, `ue3_body`, `_ue3_dnbc_shaders`) | `.xxx` packages use LZ4 chunks (9 core/startup packages start with a chunk at offset 0) and store shaders as LZ4-compressed `DNBC` arrays ([Shaders](#shaders)) |
| the web view's answer to `window.close()` | `dm/host/web_apple.m` | both legal pages end with the browser's `close()` ([The legal pages](#the-legal-pages)) |

There is no `patches.py`: this build needs no rewriter cut, no frame-step stub and no allocator replacement.

## Files

- RomFS: 15,938 files, 20.54 GB across `XGame/` and `DLC/DLCA`, `DLC/DLCB`, `DLC/DLCC`: 2,119 `.xxx` UE3 packages,
  1,937 `.shaders` material parameter files (`0xfee3fee3`, no shader binaries), 3,957 `.bnk` + 28 `.pck` Wwise audio
  archives, 931 `.tfc` texture caches, 126 `.bik` movies, and 4 `GlobalPersistentCookerData.upk` files, plus the
  HtmlDocument NCA (`html0/html-document/legal_terms.htdocs/`).
- Modules: `main` (26.9 / 10.4 / 2.5 MB text/ro/data, 8.3 MB bss), `sdk` (5.2 / 6.3 / 6.4 MB text/ro/data, 0.7 MB bss), `rtld`.
- The control data names it "BioShock Infinite: The Complete Edition" and carries its icon, so the app needs no `--icon`.

## Shaders

34,367 rows in `shader_map.tsv`: **20,458 pixel** and **13,909 vertex** shaders (**23,182** from `dlc`, **11,185** from
`xgame`), paired with a cover of 1 pixel shader (`13,909` cover pairs). Every shader translates (`34,367` of `34,367`
built in `dmsh_build.py`).

Unlike [BioShock Remastered](../0100AD10102B2000/README.md) and [BioShock 2 Remastered](../01002620102C6000/README.md),
BioShock Infinite has no `shadercache.nx`:
- **Package chunks:** 2,110 `.xxx` packages start with a UE3 `FPackageFileSummary` followed by LZ4-compressed chunks
  (padded with zeros to 32 KiB), and 9 core/startup packages (`Core.xxx`, `Engine.xxx`, `GFxUI.xxx`, `IpDrv.xxx`,
  `KynapseEngine.xxx`, `OnlineSubsystemNX.xxx`, `Startup.xxx`, `Startup_LOC_INT.xxx`, `XCore.xxx`) begin directly with
  a compressed chunk at offset `0` (`FileVersion == 0`, `bs = 0x20000`).
- **Shader records:** inside the decompressed `.xxx` packages, shaders are stored as `{u32 ulen, u32 clen, lz4_block}`
  streams that decompress to concatenated `0x20`-byte-header `DNBC` (`0x43424e44`, version `1`) records holding the
  NVN code area, control section, and reflection.

During the first Mac playthrough, 812 Metal 4 pipeline bases compiled on-the-fly (causing initial `[longframe]` stalls
up to 1382.2 ms at frame 1023) and were saved to `pso_archive`; [`pso_manifest.tsv`](pso_manifest.tsv) is seeded with
the 465 `R` entries from that playthrough's `pso_user.tsv`.

## Found on this game

- [Unreal Engine 3 LZ4 packages and DNBC shader arrays](../../../docs/reference/shaders.md#unreal-engine-3-lz4-packages-and-dnbc-shader-arrays):
  LZ4 chunk decompression (including chunk-at-offset-0 packages) and `DNBC` shader array extraction in `shader_split.py`.

## The legal pages

A fresh save boots into `legal_terms.htdocs/termsofservice.html`, then `privacypolicy.html`, both ending with a bare
`close()` (`exit reason 4`), after which the game writes `FirstRun.nx` and skips them on later boots. On the first boot,
the EULA text inside `<object data="language/eula&tos_en.html">` appears blank because `main.css` sets dark grey text
(`color: rgb(45, 45, 45)`) with no background color while `web_apple.m` uses a transparent `WKWebView` over the dark
startup framebuffer.

## What is open

- **The memory split is the survey's.** The game boots, plays and saves with `mem_reserve 0x100000000` /
  `mem_alias 0x10000000`; those numbers were not measured against hardware.
- **Depth of play is a brief Mac playthrough.** No `smoke.tsv` or `bench.tsv` route exists yet, and the iPhone was not built.
- **`depth_mode` is unrecorded.**
- **One non-fatal `[RED]` line:** `sf: the game connects to service ssl itself, which the host does not serve`.
- **Blank EULA text on first boot:** `hle_web.c` / `web_apple.m` do not yet apply `ShowOfflineHtmlPageArg` background
  kind, leaving unstyled dark-text legal pages transparent over the dark startup framebuffer.
