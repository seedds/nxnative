# Firewatch (`0100AC300919A000`)

The base Switch release, version `1.0.0` (`v0`), uses Unity `2017.4.4f1` IL2CPP, Wwise, Nintendo SDK `4.5.0`, and NVN `53.313`. The [profile](game.tsv) loads `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk` with no game-specific code patches. The shared SDK rewriter matches the older `VammManager` 64 MB node-area and 32 MB alignment rules (`sdk+0x93dfc`, `0x93e8c`, `0x93fe0`).

## What it needs

- **Address space**: the NPDM declares `0 MB` of system resource (`sys_resource 0x0`), so Unity requests a `3.14 GB` heap that fits the `3.25 GB` heap region (`mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`).
- **Near-zero depth (`depth_mode zero`)**: Unity selects upper-left window origin and `near=0` depth mode at NVN initialization (`main0_z` vertex entries); setting `depth_mode zero` matches offline pipeline prebuild to runtime.
- **60 fps target (`fps_target 60`)**: menus and prologue text screens run at `present interval 1` (`60 fps`) natively, while 3D gameplay switches to `present interval 2` (`30 fps`). The shared rewriter locates `QualitySettings.vSyncCount` automatically (`unity_fps.py`, `[[main+0x30be228]+0x30] + [[main+0x30be228]+0x4c] * 0x88 + 0x68`), allowing the host to hold `vSyncCount = 1` (`60 fps`) in 3D scenes; `DM_FPS_TARGET=0` restores stock `30 fps` in 3D. [Unity frame-rate controls](../../../docs/reference/frame-rate.md#unitys-vsynccount-and-targetframerate-found-through-the-internal-call-table)

## Shaders

Shaders live in UnityFS asset bundles and serialized assets under `Data/` (`6,091` stages) and `main` (`4` GLSLC outputs).

On 2026-12-31 with Apple Metal `32023.928` (`metalfe-32023.928.1`) and shader chain `a15c8485ac83`, `shader_split.py` extracted all `6,095` unique shaders (`3,172` vertex, `2,838` pixel, `36` hull, `36` domain, `12` compute, `1` geometry; `1` single-stage cover pair) in `10 s` with zero `[RED]` lines. `dmsh_build.py` compiled all `6,095` Mac shader libraries in `55 s` with zero failures and `5,800` bounded uniform shaders (`cb_extent.tsv`). [pso_manifest.tsv.gz](pso_manifest.tsv.gz) seeds `894` pipeline entries (`892` render pipelines across `847` bases, `2` compute pipelines), which covered 100% of pipelines seen through startup, prologue, and the opening 3D scenes.

## Mac controls

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and run the printed command (`DM_WINDOW=1 DM_AUDIO=1`). Press **A** at the title screen, select **NEW GAME** and save slot 1 with **A**, pick prologue choices with **D-pad Left/Right** and **A**, move with the left stick, look with the right stick, and interact with objects (backpack in the elevator) using **ZR**.

## Mac validation

- Tested on 2026-12-31 on an Apple M6 Mac mini (`Mac18,5`, 16 GB, macOS `27.3.1` build `26C91`, Xcode `27.3` build `27C47`) with shader chain `a15c8485ac83`, `1920 × 1080` swapchain, `1280 × 720` window drawable, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`.
- Booted cleanly through the title screen, main menu, save-slot selection, opening credits, interactive prologue choices, first-person 3D elevator scene (camera rotation, walking, picking up the backpack with **ZR**), and into the parking garage with Henry's truck.
- Save creation (`save commit #1–5`) and reload (**CONTINUE** on the second launch straight into the 3D elevator) worked cleanly.
- Zero `[RED]` lines across both runs; `0` audio underruns (`0.0 ms` zero-padded) across `106,000+` callbacks in the stock run and `28,000+` callbacks in the 60 fps run.
- Memory stayed flat in 3D gameplay: `1,958–1,970 MB` resident (`722–725 MB` GPU allocated) over `6,000+` frames in the stock run, and `1,961–2,013 MB` resident (`727–730 MB` GPU allocated) in the 60 fps run.

## Frame rate

Measured on the Mac development host above (`1920 × 1080` game image, `1280 × 720` window drawable, audio and Metal HUD enabled; 300-frame host timing windows):

| Scene | Stock (`DM_FPS_TARGET=0`) | 60 fps profile (`fps_target 60`) |
|---|---:|---:|
| Title screen & menus | 60.0 fps (`p50 16.67 / p95 16.88–16.99 ms`, GPU `p50 3.96–4.35 ms`) | 60.0 fps (`p50 16.66–16.68 / p95 16.89–16.92 ms`, GPU `p50 3.90–4.61 ms`) |
| Opening 3D elevator & garage | 30.0 fps (`p50 33.33–33.35 / p95 33.62–33.85 ms`, GPU `p50 4.80–6.01 ms`) | 60.0 fps (`p50 16.66–16.69 / p95 16.84–16.97 ms`, GPU `p50 4.07–6.40 ms`) |

An identical `0.5 s` right-stick pan (`RRight~0.5`) from the elevator spawn produced the same camera rotation angle at both 30 fps and 60 fps, confirming normal delta-time speed.

## Open

Later outdoor Wyoming forest gameplay, extended play, and iOS runtime remain untested. Final Mac app and iOS IPA builds were skipped.
