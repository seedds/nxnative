# DOOM (2016) (`0100416004C00000`)

The [profile](game.tsv) registers Switch update 1.4.1 (`v327680`). It runs id Tech 6, with Wwise audio, Bink movies and NVN 53.310 on Nintendo SDK 6.4.0. Startup requests a 3.10 GiB heap. The game selects NVN depth mode near = 0, which the profile uses for its offline pipeline bases.

## Frame rate

The profile requests one refresh with `r_swapInterval 1` and gives the adaptive clock a 15–90 Hz range. The Switch presenter imposed a two-refresh minimum even when the variable read 1 in Resource Operations. The shared [id Tech presenter rule](../../../docs/reference/frame-rate.md#id-techs-two-refresh-floor-in-adaptive-gameplay) honors the one-refresh request during live play with the adaptive game clock enabled. The engine keeps its original interval in fixed-rate scenes and front-end screens. The rule matches the 1.4.1 engine functions, and the supplied 1.0 executable has a different implementation, which the rule skips. [FPSLocker 1.4.1 timing configuration](https://github.com/masagrator/FPSLocker-Warehouse/blob/v4/SaltySD/plugins/FPSLocker/patches/0100416004C00000/C638A0730217792B.yaml)

Standing in either the opening room or Resource Operations on an Apple M6 Mac mini at 1280×720 output, the game went from **30.0 to 60.0 fps**. At seconds 32–42 the opening room's median frame interval fell from 33.34 to 16.64 ms and p95 fell from 35.33 to 18.82 ms. In Resource Operations the median fell from 33.32 to 16.68 ms and p95 fell from 33.88 to 17.23 ms. The game clock advanced 28.00 seconds over 28.07 seconds of wall time in the opening room and 16.00 seconds over a steady 16.03-second interval in Resource Operations. Loading used the original 30 fps interval.

Two general NVN host fixes removed the remaining MegaTexture re-upload/residency storms and shadow-atlas copy overhead: direct sub-region `nvnTextureWriteTexels` staging with tight dirty-prepare bounds (`DM_NVN_WT_SUBREGION=1`) and defaulting bounded depth snapshots on (`DM_NVN_FB_DEPTH_RECT=1`). On the Apple M6 Mac mini at 1280×720, uncapped opening-room frame rate rose from **100.4 to 192.3 fps** (+92%, median frame time `10.28 → 5.18 ms`, GPU `6.80 → 4.86 ms`, upload GPU `4.02 → 0.00 ms`, submit CPU `6.78 → 2.00 ms`). At 60 fps, steady-state residency commits and full texture re-uploads dropped to 0 in both the opening room (frame time p50 16.67 / p95 17.00–17.06 / max 17.24–17.39 ms, submit CPU `3.97 → 1.63 ms`, CPU power `2.99 W` / `49.8 mJ/frame`) and Resource Operations (p50 16.67 / p95 17.00–17.05 / max 17.29 ms, submit CPU `2.65 → 1.11 ms`, CPU power `2.28 W` / `38.1 mJ/frame`).

## Shaders

The update's newest resource index lists 1,278 Switch shader binaries. The split finds 863 distinct stages (262 vertex, 560 pixel, 6 geometry and 35 compute) and 584 vertex–pixel pairs. The Mac development build compiled all 863 libraries and verified that all 584 graphics pipeline bases were available.

### Resolved: black triangles in the opening room

The first material pass already showed black triangles on the floor, arms and doorway. The pass used `EQUAL` against the depth prepass. The wedges persisted through the full geometry kernel. In the prepass, geometry shader `38d8127afde928b3` bound its 16-bit output index buffer at addresses ending in `0x3b9a` and `0xd602`, among others. The material pass reused those buffers for indirect draws. Substituting native halfword stores in the geometry kernels restored the surfaces with the original depth comparisons. [Switch footage of the same room](https://www.youtube.com/watch?v=8mZcptMmw7Q&t=41s)

## Mac validation

The first-run flow reached the agreement screen. The engine's `+map game/sp/intro/intro` command started the offline campaign on a separate save. The fixed build rendered the opening room at 1280×720 and wrote its first autosave. The live draws logged no missing shaders. The prewarm skipped one manifest entry from an earlier version.

On an Apple M6 Mac mini with macOS 27.2.1 and Xcode 27.2, the standing opening view averaged **30.0 fps** over 300 frame intervals using the stock present interval. The median was 33.33 ms and the 95th percentile was 35.26 ms. The same scene before the store fix averaged 30.0 fps, with a 33.32 ms median and 33.80 ms at the 95th percentile. These are game present-call intervals.

The normal menu-to-campaign path after the agreement, later missions, multiplayer and iOS remain untested.

## Found on this game

- [id Tech GLSLC programs in RES archives](../../../docs/reference/shaders.md#id-tech-glslc-programs-in-res-archives).
- [Subword stores into halfword-aligned storage buffers](../../../docs/reference/shaders.md#subword-stores-into-halfword-aligned-storage-buffers).
- [A UDP socket with SOCK_NONBLOCK in its type is refused offline](../../../docs/reference/services.md#a-udp-socket-with-sock_nonblock-in-its-type-is-refused-offline).
- [id Tech's two-refresh floor in adaptive gameplay](../../../docs/reference/frame-rate.md#id-techs-two-refresh-floor-in-adaptive-gameplay).
- [Sub-region `nvnTextureWriteTexels` re-upload and residency storms](../../../docs/reference/frame-rate.md#sub-region-nvntexturewritetexels-re-upload-and-residency-storms).
