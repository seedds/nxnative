# Wolfenstein II: The New Colossus (`01009040091E0000`)

The [profile](game.tsv) registers Switch update 1.2 (`v131072`) over the supplied base game. It uses id Tech 6 with Havok, Wwise, Bink 2 and NVN on Nintendo SDK 4.4.0. The host loads `main` and `sdk`.

## Memory and graphics

The NPDM declares zero system resource. Startup sets a 3.14 GiB heap in the 3.25 GiB heap region. The game sets NVN depth to near = 0 before presenting. The shared rewriter handles both modules and applies the existing SDK 4 rules.

The 1.2 RomFS contains `gameresources.resources`, `patch_1.resources` and `patch_2.resources`. Across the three archives, 2,611 render programs yield 4,366 distinct NVN stages (1,663 vertex, 1,577 pixel, 583 compute and 543 geometry). The split recovered both shader keys from the first NVN present.

## Frame rate

The Switch defaults to a two-refresh swap interval and a 30 Hz adaptive gameplay tick ceiling. The profile passes `+set r_swapInterval 1 +set com_adaptiveTickMaxHz 90` through id Tech's command-line parser. The one-refresh interval targets 60 fps. The 90 Hz adaptive ceiling lets the engine account for short frame intervals using elapsed time. A 60 Hz ceiling clipped them and advanced game time about 7% too fast in the submarine room. The renderer's dedicated Bink mode still requests a two-refresh interval. The published [FPSLocker 1.2 configuration](https://github.com/masagrator/FPSLocker-Warehouse/blob/v4/SaltySD/plugins/FPSLocker/patches/01009040091E0000/F2FE5EF877839F4F.yaml) identifies the same adaptive tick variable.

The stock and 60 fps runs both reached the standing submarine checkpoint on an Apple M6 Mac. Median frame time in the room fell from 31.5–32.3 ms to 15.7–16.7 ms. With the 90 Hz ceiling, 1,320 frames took 21.942 wall seconds (60.2 fps) while the game clock advanced 21.944 seconds. The scripted 60 fps runs used `DM_FOCUS_KEEP=1` because the game suppresses input when its window loses focus.

## Mac validation

The development build produced all 4,366 Metal shader libraries and all 1,577 graphics pipeline bases. On an Apple M6 with macOS 27.2.1 and Xcode 27.2, the game reached the title menu and the first playable submarine scene, wrote a campaign checkpoint and loaded a copy of it. From **New Game**, move the progression-slot selection once before confirming a slot with A. Confirm a difficulty, then use Y at the control prompt when loading the checkpoint. macOS app and iOS IPA packaging were skipped.

### Resolved: magenta surfaces in the opening campaign

Armor, sleeves, walls and floor grates in `c01p1` showed bright magenta patches. The corruption also appeared on checkpoint reload, with all shaders present. CPU and GPU texture deswizzling both reproduced it. Two affected ASTC 8×8 textures had 32 of 256 and 964 of 4,096 zero blocks at their first mip-0 upload. Metal still held those blocks later in the scene. The guest memory at the same addresses then decoded cleanly. The texture storage sizes and mip offsets matched the game's SDK for the descriptors checked. Refreshing sampled descriptors on CPU writes cleared the patches in the checkpoint comparison.

## Found on this game

- [id Tech render programs in IDCL archives](../../../docs/reference/shaders.md#id-tech-render-programs-in-idcl-archives).
- [Streamed textures kept stale in sampled descriptor pools](../../../docs/reference/rendering.md#streamed-textures-kept-stale-in-sampled-descriptor-pools).
- [Passthrough geometry kernels that read clip z](../../../docs/reference/shaders.md#passthrough-geometry-kernels-that-read-clip-z).

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports a short check of build 1.2 on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main`: **15–39 fps** before composing clip-`z` passthrough geometry pairs into mesh libraries (310 of 534 variation pairs fell back to the compute path), and **52–60 fps** in the hospital and first fights (**33–39 → 60 fps** on the same save) with the clip-`z` mesh fix (now on `main`). Longer play remains untested.
