# Super Mario Party Jamboree – Nintendo Switch 2 Edition + Jamboree TV (`0400965017338001`)

Switch 2 program (`program 1`) of [Super Mario Party Jamboree](../0100965017338000/README.md) (`0100965017338000`). Version `2.3.0` (`v0`), SDK `20.5.8` built for the Switch 2 (`Ounce`), NintendoWare Bezel Engine `2.15.0` on NVN2, by NDcube. Modules `main`, `subsdk0`, `subsdk1`, `subsdk2`, `subsdk3` (`NintendoSDK_movie`) and `sdk`; `subsdk4` and `subsdk5` are not imported by `main` or any of the 110 Ounce NROs (`nro/Ounce_Release/*.nro`, registered by one NRR). No `patches.py`: the standard rewriter covers `main`, `subsdk0`–`subsdk3`, `sdk` and all 110 NROs.

Packed with Program 0 (`0100965017338000`) through `program_of 0100965017338000` and Program 0's `programs 1=0400965017338001`: `scripts/build_ipa_from_nsp.py` starts the build in Program 0 so the game opens on the Switch 2 Edition pipe launcher (Super Mario Party Jamboree and Jamboree TV), switches into Jamboree TV via `oe::ExecuteProgram(1)`, and returns to Program 0 via `oe::ExecuteProgram(0)` ([A Switch 2 Edition whose game starts in its Switch 1 program boots into its Switch 2 mode](../../../docs/reference/packing.md#a-switch-2-edition-whose-game-starts-in-its-switch-1-program-boots-into-its-switch-2-mode)).

On Apple M4 Pro (`Mac16,7`, macOS 27.3, headless `dmhost` at 2560×1440):
- **Multi-program handoff (`DM_PROGRAMS=programs.tsv`):** Program 0 (`0100965017338000`, `v0` 2.3.0, 1920×1080) booted to the Switch 2 Edition pipe launcher offering Super Mario Party Jamboree and Jamboree TV; selecting Jamboree TV ran `oe::ExecuteProgram(1)` and started Program 1 (`0400965017338001`, 2560×1440) cleanly at locked 60.0 fps (`frame 1800`: frame time `p50 16.67 ms`, `0/300` dropped frames, `5,406 MiB` resident, `0` runtime pipeline compiles).
- **Jamboree TV gameplay:** studio theater intro, curtain opening, contestant introduction, Jamboree TV hub stage (`60.0 fps`, frame time `p50 16.67 / p95 16.72–16.74 ms`, GPU `p50 11.53–12.75 ms`, `6,028 MiB` resident), Mario Party island map, hot-air balloon transition, and Mega Wiggler's Tree Party board (`60.0 fps`, frame time `p50 16.66–16.67 / p95 16.70 / p99 16.67 ms`, `0/300` dropped frames, GPU `p50 6.23–7.04 ms`, NVN submit+present `p50 3.19–3.75 ms`, `6,216–6,361 MiB` resident, `3,254–3,398 MiB` Metal allocated, flat across 310,500 frames). Saves (`bqSaveData`, `bqSaveData2`) were written cleanly; no crashes, no rendering glitches, and only the two benign one-time boot `[RED]` lines noted below. Brief gameplay verification at the user's request; final Mac `.app` and iOS `.ipa` builds were skipped.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `program_of 0100965017338000` | [`game.tsv`](game.tsv) | packed with Program 0 (`0100965017338000`) so the game boots on the Switch 2 Edition launcher and switches into Jamboree TV via `oe::ExecuteProgram(1)` |
| `mem_reserve 0x1028000000`, `mem_alias 0x1000000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x1000000` | `game.tsv` | `nninitStartup` reserves 2 GB for its startup `StandardAllocator` (`main+0x144a4c4`), probes 63 GB of the alias region (`main+0x8fd858`), and reserves 56 GB for Bezel's `StandardAllocator` (`main+0x8fd804`). Keep the 64 GB alias region (expanded to 128 GB on Mac for Switch 2) and Switch 2's 9 GB pool without `stdalloc_cap`; capping `StandardAllocator` to 1 GB crashes Bezel at `main+0x6f40c8` when `AoC0001:` loads |
| `depth_mode zero` | `game.tsv` | the game calls `nvnDeviceSetDepthMode` with near = 0, so prebuilt pipeline bases use the vertex shaders' `main0_z` entries |
| `modules main subsdk0 subsdk1 subsdk2 subsdk3 sdk` | `game.tsv` | `subsdk3` is `NintendoSDK_movie`; `subsdk4` and `subsdk5` are not imported by `main` or the 110 Ounce NROs |
| `romfs_marker ac.ounce.archiveconfig` | `game.tsv` | Switch 2 archive config at Program 1's RomFS root |
| `shader_groups /Archive/=archive` | `game.tsv` | archive shaders live under `Archive/` (in `aoc/1.img` `*.ounce.bea`) |

## Shaders and rendering

- 24,090 NVN2 shaders (`compute 93`, `domain 4`, `geometry 12`, `hull 1`, `mesh 7`, `pixel 16,352`, `raytracing 12`, `task 1`, `vertex 7,608`; sources: `archive 23,709` in `aoc/1.img` `Archive/*.ounce.bea`, `main 381`; `20,365` variation pairs).
- All 24,080 Mac shader libraries (24,078 ordinary + RT + mesh libraries) built on chain `56858fc778e4` (identical logic to `273690b40ada`, which adds only a type annotation in `_pool_init`) with 0 compile failures, 0 undecoded or unrecognized bindings, and 0 reported translation losses. All 1,501 rows in [`pso_manifest.tsv.gz`](pso_manifest.tsv.gz) (1,335 shaders, 1,496 render pipelines, 5 compute pipelines) match `shader_map.tsv`.
- Swapchain 2560×1440 RGBA8 sRGB (`format 0x38`), window origin upper left, depth mode near = 0, present interval 1.
- Two benign one-time `[RED]` lines at boot: `stage 0 cb7 has no uniform buffer bound: shader cdf8a55caccd8c6c_b` (frame 69) and `sampler ID 4095 not registered` (matching Switch 1 Jamboree and Welcome Tour).

## Files

- Packed from `Super Mario Party Jamboree - Nintendo Switch 2 Edition [0100965017338000][v0].nup` (12.4 GB): Program 0 (`0100965017338000`, 5.71 GB RomFS), Program 1 (`0400965017338001`, 5.81 GB RomFS including Switch 1 `Archive/*.nx.bea` and 110 Ounce NROs in `nro/Ounce_Release`), and upgrade add-on `0100965017339001` (`aoc/1.img`, 7.38 GB, holding `Archive/*.ounce.bea` and `stream/`).

## Found on this game

- [Target-architecture shader filtering in `shader_split.py`](../../../docs/reference/packing.md#sibling-program-romfs-shaders-in-two-program-switch-2-editions): `sdk_target_nvn2` and `_filter_target_nvn2` keep only NVN2 shaders for Switch 2 (`spec: Ounce`) targets and only NVN1 shaders for Switch 1 targets across RomFS, add-ons, sibling programs and `main`. Without this, Program 1 compiled 25,447 unused Switch 1 NVN1 shaders from its `Archive/*.nx.bea` archives and Program 0 would pick up 23,709 unused Switch 2 NVN2 shaders from `aoc/1.img`.

## Open

- Brief gameplay verification covered the Program 0 → Program 1 launch, the Jamboree TV studio intro and hub, and landing on Mega Wiggler's Tree Party; Bowser Live, Carnival Coaster, Joy-Con 2 mouse/camera/microphone minigames, and returning from Jamboree TV to Program 0 via the in-game menu (`oe::ExecuteProgram(0)`) were not exercised in this pass.
- Final packaged Mac `.app` and iPhone/iOS `.ipa` builds were skipped; iPhone address-space and runtime behavior remain untested.
