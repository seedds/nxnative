# Splatoon 3 (`0100C2500FC20000`)

Update 12.0.0 (v2818048) over the base game, SDK 20.5.32, Nintendo EPD's sead / agl / gsys engine on NVN, with Pia and NPLN for online play. The ExeFS loads `main` and `sdk`. The tested build packed three DLC packages. This is a provisional Mac profile; online play stays off, as everywhere in this repository.

| Module | NSO build ID |
|---|---|
| `main` 12.0.0 | `6cbb16698653e1af3c3a7602164819bb` |
| `sdk` 12.0.0 | `6a0a2600867712cd6f6c4dec53ae0d9c` |

## Profile

- **Memory.** The application layout comes from the executable's declared requirements (`mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`). The NPDM declares no system resource (`sys_resource 0x0`), and the rewritten modules need `mem_used 0x7600000`.
- **Shaders.** Build-time shader tables generated from 12.0.0's files describe 31,224 unique shaders: 13,020 vertex, 17,984 pixel, 100 compute and 120 geometry. The prewarm list is [`pso_manifest.tsv.gz`](pso_manifest.tsv.gz); no `validated.tsv` is committed yet.
- **No game-specific cuts or patches.** `romfs_marker Model/Fld_PlayerMake.bfres.zs` identifies the resource root.

## Rendering

- **Resolved: blown-out lobby.** Earlier builds showed black dots and coloured halos in the plaza, and the lobby and its practice area came out blown out in black and white. Frame captures found NaN in the HDR scene target, about 690,000 pixels in the lobby, traced to the environment-probe array's initial content: 35% of its texels were NaN left in reused storage. The Switch's blender discards them under a zero weight; Apple's does not. With [stale floating-point storage at first use](../../../docs/reference/nvn-objects.md#stale-floating-point-storage-at-first-use), replaying the probe-generation frames went from 1,790,418 NaN texels to none, and the plaza, lobby and practice area rendered as on hardware. It works together with [a NaN colour under a zero blend weight](../../../docs/reference/shaders.md#a-nan-colour-under-a-zero-blend-weight).
- **Eager pipeline prebuild (standard Mac bundle checked; cold empty archive open).** On 2026-11-21 (`e74c3fa7`, built with `--gpu none` on an M5 Max), the first launch's on-device prebuild of 27,707 pairs lost pairs to Metal compiler-service interruptions (`XPC_ERROR_CONNECTION_INTERRUPTED`), and testing used `DM_PSO_PREBUILD=0`. On 2026-11-29 (`8cd6f865`), a standard packed Mac app (`--platform mac-app`, default eager prebuild, 3.4 GB bundled `applegpu_g17s` archive) prepared 4,247 pipelines in 16.8 s before the first frame with no interruption in the log. That launch reused the existing device pipeline archive and user prewarm list from earlier runs, so a cold first launch from an empty archive (`--gpu none` or unbundled GPU) is not yet retested.

## Mac testing

On 2026-11-21, 12.0.0 was built for the Mac (`e74c3fa7` plus the stale-float fix) on an M5 Max (macOS 27.2) with `--gpu none`. All 31,224 shaders compiled. With `DM_PSO_PREBUILD=0` the game loaded a save, reached Splatsville's plaza, and accepted controller movement.

- **Plaza.** Before [stale floating-point storage at first use](../../../docs/reference/nvn-objects.md#stale-floating-point-storage-at-first-use) zeroed storage at the first non-finite element, buildings' reflections showed black and red blocks after returning from the lobby. A dump of the 128×128×78 probe array (`DM_CTL` `texraw`) found 14 NaN texels (0.001%), which an earlier 1% threshold kept; an earlier per-texel pass found six textures in `CPU_NO_ACCESS` pools with 79 to 22,215 non-finite elements (0.32% in a 256×256×78 probe array). `main` zeroes every such texture at its first non-finite element (`d75a2157a`). On 2026-11-29 (`8cd6f865` plus this profile, standard `--platform mac-app` build), the plaza, the lobby attempt and the return rendered cleanly with no black or red blocks, dots or halos; nine textures started from zeros, eight `RG11B10F` (`0x3f`) and one 2048×2048 of format `0x16` (the 256×256×78 probe array and its 256×256×7 companion three times each, the 128×128×78 probe array once, and one 201×280 texture).
- **Lobby.** Entering it stops at a connection error, as expected with online play off; the game then returns to the plaza.
- **Focus.** A window behind other windows takes the game out of focus (`oe focus state → 2`), and the game then draws only its HUD until the window is in front again. With `DM_FOCUS_KEEP=1` the title screen and the plaza kept drawing with Finder in front.
- The log's only red lines are one texture-type mismatch (a 3D texture bound where a shader declares a 2D one) and one invalid colour clear target.

## Found on this game

- [Stale floating-point storage at first use](../../../docs/reference/nvn-objects.md#stale-floating-point-storage-at-first-use).

## Open

- Sustained play, the DLC's content and iOS (including `pad_layout`).
- Cold-archive first launch (`--gpu none` / empty device archive) under eager pipeline prebuild.
