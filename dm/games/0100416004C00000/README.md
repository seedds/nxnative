# DOOM (2016) (`0100416004C00000`)

The [profile](game.tsv) registers Switch update 1.4.1 (`v327680`). It runs id Tech 6, with Wwise audio, Bink movies and NVN 53.310 on Nintendo SDK 6.4.0. Startup requests a 3.10 GiB heap. The game selects NVN depth mode near = 0, which the profile uses for its offline pipeline bases.

## Frame rate

The profile requests one refresh with `r_swapInterval 1`, gives the adaptive clock a 15–90 Hz range, and selects the microsecond immediate ticker (`com_adaptiveTickImmediateMode 1`). The Switch presenter imposed a two-refresh minimum even when the variable read 1 in Resource Operations. The shared [id Tech presenter rule](../../../docs/reference/frame-rate.md#id-techs-two-refresh-floor-in-adaptive-gameplay) honors the one-refresh request during live play with the adaptive game clock enabled, while keeping the original interval in fixed-rate scenes and front-end screens. A second matched engine rule ([id Tech's adaptive game clock runs slow above 30 fps](../../../docs/reference/frame-rate.md#id-techs-adaptive-game-clock-runs-slow-above-30-fps)) replaces the immediate ticker's hardcoded `0.96f` scale (`main+0x1ecea78`) with `1.0f`. Both rules match the 1.4.1 engine functions and skip the supplied 1.0 executable. [FPSLocker 1.4.1 timing configuration](https://github.com/masagrator/FPSLocker-Warehouse/blob/v4/SaltySD/plugins/FPSLocker/patches/0100416004C00000/C638A0730217792B.yaml)

Standing in either the opening room or Resource Operations on an Apple M6 Mac mini at 1280×720 output, the game went from **30.0 to 60.0 fps** (opening room median `33.34 → 16.64 ms`, p95 `35.33 → 18.82 ms`; Resource Operations median `33.32 → 16.68 ms`, p95 `33.88 → 17.23 ms`; loading keeps the original 30 fps interval). With the default integer-ms adaptive ticker (`com_adaptiveTickImmediateMode 0`) and the 90 Hz ceiling, the game clock ran ~9% slow at 60.0 fps — `0.915×` on a 14-inch MacBook Pro with an Apple M2 Pro (`55.7 s` in `60.9 s`, 64–72 Hz in the first level's stairwell, [issue #3962](https://github.com/seedds/nxnative/issues/3962)) and `0.912×` on the Apple M6 Mac mini (`20.064 s` in `22.000 s`, 65–67 Hz; an earlier M6 note had read `frameCount` and wall time instead of `GameTimeManager`'s `game_time_ms`). With `com_adaptiveTickImmediateMode 1` and the `0.96f → 1.0f` engine cut, `game_time_ms` tracked wall time at **26.153 s over 26.145 s (`1.0003×`)** in the opening room and **26.040 s over 26.025 s (`1.0006×`; steady-state 10.000 s over 10.000 s)** in Resource Operations on the M6 Mac mini.

Two general NVN host fixes removed the remaining MegaTexture re-upload/residency storms and shadow-atlas copy overhead: direct sub-region `nvnTextureWriteTexels` staging with tight dirty-prepare bounds (`DM_NVN_WT_SUBREGION=1`) and defaulting bounded depth snapshots on (`DM_NVN_FB_DEPTH_RECT=1`). On the Apple M6 Mac mini at 1280×720, uncapped opening-room frame rate rose from **100.4 to 192.3 fps** (+92%, median frame time `10.28 → 5.18 ms`, GPU `6.80 → 4.86 ms`, upload GPU `4.02 → 0.00 ms`, submit CPU `6.78 → 2.00 ms`). At 60 fps, steady-state residency commits and full texture re-uploads dropped to 0 in both the opening room (frame time p50 16.67 / p95 17.00–17.06 / max 17.24–17.39 ms, submit CPU `3.97 → 1.63 ms`, CPU power `2.99 W` / `49.8 mJ/frame`) and Resource Operations (p50 16.67 / p95 17.00–17.05 / max 17.29 ms, submit CPU `2.65 → 1.11 ms`, CPU power `2.28 W` / `38.1 mJ/frame`).

## Shaders

The update's newest resource index lists 1,278 Switch shader binaries. The split finds 863 distinct stages (262 vertex, 560 pixel, 6 geometry and 35 compute) and 584 vertex–pixel pairs. The Mac development build compiled all 863 libraries and verified that all 584 graphics pipeline bases were available.

### Resolved: black triangles in the opening room

The first material pass already showed black triangles on the floor, arms and doorway. The pass used `EQUAL` against the depth prepass. The wedges persisted through the full geometry kernel. In the prepass, geometry shader `38d8127afde928b3` bound its 16-bit output index buffer at addresses ending in `0x3b9a` and `0xd602`, among others. The material pass reused those buffers for indirect draws. Substituting native halfword stores in the geometry kernels restored the surfaces with the original depth comparisons. [Switch footage of the same room](https://www.youtube.com/watch?v=8mZcptMmw7Q&t=41s)

## Rendering

- The game renders at docked 1280×720. Its internal GPU timer (`nvnCommandBufferReportValue`) previously read `0.0 ms`, leaving dynamic resolution inactive; with the general [`nvnCommandBufferReportValue` counter-report fix](../../../docs/reference/frame-rate.md#nvncommandbufferreportvalue-writes-16-byte-counter-reports-and-pre-work-timestamps), `rs_showResolutionChanges 2` reports live GPU time in the opening room on an Apple M6 Mac mini (median `6.10 ms`, matching host `GPU p50 6.17–6.31 ms`, 0 red lines). Dynamic resolution holds `1.00` at the game's default `rs_dropMilliseconds 33.0`, and scales smoothly down and back up (`0.25`–`1.00`) when tested with lowered thresholds (`rs_dropMilliseconds 3.0`, `rs_raiseMilliseconds 2.0`). Forcing a scale above 1.0 (`rs_enable 1`, `rs_forceFractionX`, `rs_forceFractionY`) does not raise the 1280×720 render size.
- Passing `+set image_anisotropy 16 +set vt_maxAniso 16` with the host's sampler floor (`DM_NVN_ANISO`) off shows no measurable GPU or pixel difference in the stairwell on Mac, so the profile leaves both unset.

## Mac validation

Update 1.4.1 played through the title screen and first level from a save on a 14-inch MacBook Pro (Apple M2 Pro, macOS 27.2.1): stairwell, landing, door prompt, and imp combat, with 0 red lines at 60.0 fps (p50 `16.65–16.68 ms`, p95 `17.05–17.27 ms`; GPU p50 `10.8–11.0 ms` fullscreen with 2× present upscale and `8.6–8.8 ms` in a 2560×1440 window).

The normal first-run flow from an empty save (without `+map`) was also verified on the M6 Mac mini: logos → agreement (`A` checkbox, `Down`, `A` `CONTINUE`) → Adjust Brightness → Main Menu → `SELECT CAMPAIGN` (`NEW SLOT`) → `START CAMPAIGN` → difficulty → `The UAC` loading screen (`B`) → opening sarcophagus intro, with 0 red lines. The live draws logged no missing shaders. The prewarm skipped one manifest entry from an earlier version.

On an Apple M6 Mac mini with macOS 27.2.1 and Xcode 27.2, the standing opening view averaged **30.0 fps** over 300 frame intervals using the stock present interval (median `33.33 ms`, p95 `35.26 ms`; before the store fix, `30.0 fps`, median `33.32 ms`, p95 `33.80 ms`).

## Input

- Update 1.4.1 checks on the Mac used scripted keys ([Mac routes](#mac-routes)); update 1.4 was played with a Pro Controller. Both sticks are used (movement and camera). Keyboard and virtual gamepad remain untested.

## Mac routes

- From the title screen, A three times loads GAME SLOT 1 and B ends the loading screen. The first level opens at the foot of a stairwell: ~1.0 s full left stick climbs to the landing, ~1.5 s reaches the door prompt (R3 opens it). Past the door an imp charges immediately; crouch (B, `pm_crouchToggle 1`) before firing until it falls.
- For stairwell screenshots, tap the stick for 0.2–0.4 s between captures; walking all the way to the closed door puts the weapon in dark silhouette.

## Found on this game

- [macOS Game Mode holds the GPU at its lowest clock](../../../docs/reference/frame-rate.md#macos-game-mode-holds-the-gpu-at-its-lowest-clock): clean on an M2 Pro (2026-12-13), 7 minutes in play with Game Mode on at GPU p50 14.08 to 14.16 ms a block, the same with the key false.
- [id Tech GLSLC programs in RES archives](../../../docs/reference/shaders.md#id-tech-glslc-programs-in-res-archives).
- [Subword stores into halfword-aligned storage buffers](../../../docs/reference/shaders.md#subword-stores-into-halfword-aligned-storage-buffers).
- [A UDP socket with SOCK_NONBLOCK in its type is refused offline](../../../docs/reference/services.md#a-udp-socket-with-sock_nonblock-in-its-type-is-refused-offline).
- [id Tech's two-refresh floor in adaptive gameplay](../../../docs/reference/frame-rate.md#id-techs-two-refresh-floor-in-adaptive-gameplay).
- [id Tech's adaptive game clock runs slow above 30 fps](../../../docs/reference/frame-rate.md#id-techs-adaptive-game-clock-runs-slow-above-30-fps).
- [Sub-region `nvnTextureWriteTexels` re-upload and residency storms](../../../docs/reference/frame-rate.md#sub-region-nvntexturewritetexels-re-upload-and-residency-storms).
- [`nvnCommandBufferReportValue` writes 16-byte counter reports and pre-work timestamps](../../../docs/reference/frame-rate.md#nvncommandbufferreportvalue-writes-16-byte-counter-reports-and-pre-work-timestamps).

## Open

- Later missions, multiplayer, and iOS remain untested.
