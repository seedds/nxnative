# WORLD OF FINAL FANTASY MAXIMA (`010072000BD32000`)

The [profile](game.tsv) covers update 1.0.1 (`v65536`) on Nintendo SDK 4.5.0. The game loads GLSLC (`subsdk0`) and NintendoSDK_movie (`subsdk1`) alongside `main` and `sdk`. It requests no system resource in its NPDM.

## Found on this game

- [A conditional compare guarding a jump table](../../../docs/reference/rewriter.md#a-conditional-compare-guarding-a-jump-table) at `main+0x46077c`. The generic rewriter proves the 14 entries without a game patch.
- [Gx shader packages in GDAT archives](../../../docs/reference/shaders.md#gx-shader-packages-in-gdat-archives) supplied all ten shader keys missing at first boot. The split found 8,440 stages in compressed entries and 61 in whole GLSLC outputs in `masterNX64/GxArchivedFile001.dat`, plus 3,028 in the YEBIS effects in `main`.
- The game sets NVN's near depth to zero. The profile uses `depth_mode zero` so prebuilt pipelines use the same vertex entry point as the game.

## Mac verification

Build with `scripts/build_ipa_from_nsp.py` and `--platform mac`, then run the printed command with `DM_METAL_HUD=1`. Choose New Game. To skip an opening scene, press Plus, X, Up and A. After the second skip, Lann appears in the street with the objective to reach North Promenade before work.

All 11,529 Mac shader libraries compiled. The [prewarm list](pso_manifest.tsv.gz) contains 167 distinct render pipeline records from startup through the first playable area. The run showed the opening scenes, pause and skip menus, street, character, objective and minimap. The host logged no `[RED]` or `UNIMPL` lines and exited cleanly. Combat, later areas and iOS remain untested.

### Frame rate

On an Apple M4 Pro, standing still in the first street of **Awake at Last**, the game presented 300 frame intervals in 10.013 seconds (29.96 fps, frames 4,000–4,300). The game sets present interval 2 on a 60 Hz display. The profile leaves that setting alone.
