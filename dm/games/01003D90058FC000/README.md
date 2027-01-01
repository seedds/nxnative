# CrossCode (`01003D90058FC000`)

Update `v983040` displays version 1.0.19. This Switch build uses Haxe/hxcpp with Kha and Kinc (`CrossCrossCode`), Nintendo SDK 16.2.4, and NVN. The [profile](game.tsv) loads `main` and `sdk`. The NPDM declares no system resource and the profile uses the standard Switch application pool. All three supplied licence-only add-ons (`01003D90058FD001`–`003`) mounted during boot and unlocked the `[Y] DLC` prompt on the main menu.

## What it needs

- All 6 NVN shader stages (`painter-colored`, `painter-image`/`painter-video`, and `painter-text` vertex and fragment shaders) live in `main` as Haxe `Unserializer` `Bytes` strings (`s<len>:<haxe-base64>`), decoded by the [Kha / Kinc shader reader](../../../docs/reference/shaders.md#kha--kinc-nvn-shaders-in-haxe-serialized-strings).

## Found on this game

- [Kha / Kinc NVN shaders in Haxe-serialized strings](../../../docs/reference/shaders.md#kha--kinc-nvn-shaders-in-haxe-serialized-strings) (`dm/gfx/tools/shader_split.py` `kha_shaders`): 6 unique NVN stages extracted from `main`.

## Mac testing

An Apple M4 Pro on macOS 27.2.1 (`26B131`) with Xcode 27.2 (`27B52`) compiled all 6 NVN stages. In visible 1920×1080 runs with audio enabled:

- Title screen and main menu over 2 minutes (6,900 frames): **60.0 FPS** steady (59.7 FPS during scene transition; GPU p50 0.6–2.9 ms, NVN submit+present p50 0.20–0.24 ms, CPU ~7–9%, 0.13–0.21 W). Resident memory stayed flat at 1,035–1,056 MB (GPU allocated flat at 405 MB). Audio ran 22,000 device callbacks with 0 underruns and 0.0 ms zero-padded.
- **New Game** into the opening level (`hideout/entrance`): upright, crisp pixel rendering, lighting, portraits, and dialog box; **60.0 FPS** steady in-level (59.2 FPS during level load; GPU p50 1.7–2.8 ms, NVN submit+present p50 0.22–0.37 ms, CPU ~8–16%), resident memory flat at 1,200–1,205 MB (GPU allocated 425–430 MB).
- Zero `[RED]` host diagnostics and zero `UNIMPL` calls across all runs.

Later areas, combat, saving and reloading, DLC content, and iOS testing remain untested. Final Mac and iOS builds were skipped.

## Running on the Mac

Pass the game's NSP folder to [`scripts/build_ipa_from_nsp.py`](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`. Press A (J on Mac) on the title screen and again on **New Game** to enter the opening level (`hideout/entrance`).
