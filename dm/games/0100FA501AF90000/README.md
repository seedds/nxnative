# Castlevania Dominus Collection (`0100FA501AF90000`)

Update 1.3.1 (v196608) over the base game, SDK 17.5.4. Konami's collection of the three DS
Castlevanias (Dawn of Sorrow, Portrait of Ruin, Order of Ecclesia), built by M2: an M2 collection
shell (SQuirrel scripting, PSB containers, MSound) with its DS emulator, on NVN. Modules `main`,
`subsdk0` (NintendoSDK_movie) and `sdk`, beside five NROs in the RomFS that `nn::ro` loads at run
time. Plays on the Mac: the collection's title and menu, the Order of Ecclesia NRO load, its
title, a new game's name entry, the prologue and the opening scene with its HUD. The other two DS
games are not started yet, and the iPhone and iPad are untested.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `sys_resource 0x0` | [`game.tsv`](game.tsv) | the NPDM declares 0 MB of system resource: `IsVirtualAddressMemoryEnabled` is false, so the game's heap comes from the application pool |
| 4.5 GB layout: `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000` | `game.tsv` | the provisional profile's heap check; the boot measured a 3.05 GB heap inside a 3.25 GB heap region. The iPhone is not tested |
| `romfs_marker alldata.bin` | `game.tsv` | the biggest file at the RomFS root (595 MB): the three games' data (with `alldata.psb.m`) |
| `shader_groups …` | `game.tsv` | the shaders are split per top-level RomFS folder; the DS games' shaders are inside their NROs |

No `patches.py`: the general rewriter and the SDK-wide rules are all the build needs.

## Frame rate

- 60 fps, the collection's own step. Headless on the Mac: frame time p50 16.65–16.67 ms, p95
  19–23 ms over the menus and cutscenes; the first frame after a load can reach about 110 ms.
- GPU time p50 2.5–4.0 ms a frame.
- The collection draws both DS screens in one 16:9 frame: the game's top screen as the large 4:3
  picture and the bottom screen (map and status) in the right-hand panel.

## Memory

- `nninitStartup` sets a heap; the boot log reports `[mem] heap 3.05 GB (heap region 3.25 GB)`.
- On the 8 GB M1 Air: system free memory stayed at 70–200 MB with about 2.4 GB compressed, and a
  620 s run logged no critical memory-pressure event.
- The layout is the provisional profile's 4.5 GB; a phone port would need its own heap and alias
  measurements.

## Files and shaders

- The merged RomFS has 448 files, 1.11 GB: `alldata.bin` (595 MB) and `alldata.psb.m` at the root,
  277 `.mp4`, 163 `.m4a`, five `.nro`, one `.nrr`, and the `023` / `095` / `096` / `097` /
  `system` folders.
- The five NROs are mapped at boot (`NRO: 5 modules mapped … loaded when the game asks`) and
  rewritten beside the other modules; `ro::LoadModule nro3` brings up Order of Ecclesia.
- 499 shaders split (from the NROs and the shell's folders); the Mac build compiled 499 of 499.
  The offline archive holds 494 bases and no compute pipelines; `pso_manifest.tsv.gz` has the R
  rows recorded during bring-up.
- A community Russian translation ships `patchdata.bin` / `patchdata.psb.m` as a LayeredFS overlay
  at the RomFS root; the game's own data is `alldata.*`. It is not part of this profile.

## Mac routes

- From a fresh save, with `DM_KEYS="15:A,20:A,25:A,30:A,35:A,60:A,65:A,70:A,75:A,80:A,85:A,90:A,108:Plus,115:A"`:
  the collection's title and menu take the first A presses, then Order of Ecclesia's title,
  GAME START and a new game. On the name entry screen **Plus jumps the cursor to OK** and A
  confirms. The prologue text follows; press A every 5 s and the opening scene's HUD appears at
  about 380 s.
- The route's last stretch is the opening cutscene, so movement input has not been exercised yet.

## Open

- Provisional-profile build. The SDK 17 NVN and service layouts were not checked item by item
  against the host's SDK 16 sizes; the game boots and plays anyway.
- Only Order of Ecclesia was started; Dawn of Sorrow, Portrait of Ruin and the shell's extras are
  untested.
- The touch screen (stylus), the collection's in-game menu and physical controllers were not
  exercised.
- iPhone and iPad, audio (the log reports the renderer; nobody listened), and a long session's
  memory.
- `pso_manifest.tsv.gz` holds only the 18 rows of the bring-up route; a full playthrough should
  record more.
