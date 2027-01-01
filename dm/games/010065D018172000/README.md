# Moving Out 2 (`010065D018172000`)

Switch update `1.3.315` (`v327680`) over the base game (`v65536`) uses Unity `2021.3.16f1` IL2CPP, FMOD, Nintendo SDK `14.3.1`, and NVN. The [profile](game.tsv) loads `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk` with no game-specific code patches.

## What it needs

- **Address space**: the NPDM declares 16 MiB of system resource (`sys_resource 0x1000000`), so Unity uses SDK virtual address regions and leaves the conventional heap unset (`mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`). Setting `stdalloc_cap 0x40000000` (1 GiB for `StandardAllocator`) leaves room for Unity's regions inside the 4.375 GiB iOS alias layout (peaked at alias `+2.32 GB` in the 15 s address-region check).
- **Near-zero depth (`depth_mode zero`)**: Unity calls `nvnDeviceSetDepthMode` with near = 0; setting `depth_mode zero` matches offline pipeline preparation to runtime `main0_z` vertex entries so archived bases are reused at boot.
- **60 fps target (`fps_target 60`)**: the stock game requests present interval 2 (30 fps) via Unity `QualitySettings.vSyncCount`. The shared Unity matcher (`dm/tools/unity_fps.py`) locates `Application.targetFrameRate` at `main+0x8ff34e8` and `QualitySettings.vSyncCount` at `[[main+0x93672d8]+0x30] + [[main+0x93672d8]+0x4c] * 0xa8 + 0x68`, switching `vSyncCount` from `2` to `1` for 60 fps while keeping `present_interval game`. `DM_FPS_TARGET=30` restores 30 fps.

## Shaders

All shaders live in UnityFS bundles and serialized assets under `Data/` (`6,975` stages) plus Unity's `11` built-in GLSLC outputs in `main`.

On 2026-12-20 with Xcode 27.3 (`27C47`), Apple Metal `32023.928` (`metalfe-32023.928.1`), and shader chain `00522d5a012b`, `shader_split.py` found all `6,986` unique shaders (`109` compute, `1` geometry, `3,440` pixel, `3,436` vertex; `3,433` variation pairs + `6` single-stage cover pairs) in 6 s with zero `[RED]` lines. `dmsh_build.py` compiled all `6,986` stages for Mac with zero failures, zero unresolved bindings, zero silent losses, `934` unbounded `c1` shaders, and `12,064` bounded uniform read slots across `6,031` shaders (`cb_extent.tsv`). `pso_prebuild` prepared `3,421` of `3,433` shader pairs (`12` left to draws, `0` failed) plus all `419` pipelines (`402` render, `17` compute, `0` failed) from the `589`-line [pso_manifest.tsv.gz](pso_manifest.tsv.gz).

## Mac controls

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and launch with the printed command. Press **A** / **B** to advance past the intro movie and title screen, select **Play** on the lobby clipboard, and press **A** / **B** through the training briefing into the Smooth Moves training warehouse. Set `DM_METAL_HUD=1` for the Metal performance HUD.

## Mac validation

- On 2026-12-20 on an Apple M4 Pro (48 GB, `Mac16,7`) with macOS 27.3 (`26C62`), Xcode 27.3 (`27C47`), and shader chain `00522d5a012b`, the Mac development host (`1920 × 1080` swapchain) booted `1.3.315` (`v327680`) cleanly through the `1920 × 1080` intro movie (`NintendoSDK_movie`), 3D title screen, Smooth Moves lobby, save creation (`meta.save`, `slot1.save`, `userdata`), save reload, 3D training briefing, and Smooth Moves training warehouse.
- **Default 60 fps (`fps_target 60`, permanent profile with no overrides)**: reached `6,000+` frames at `59.8–60.0 fps` in the 3D warehouse (`60.0 fps` across intro, menus, and warehouse frames `4,501–5,400`), flat resident memory (`1,940 MB` resident, `441 MB` GPU allocated at frame `6,000`, down from `1,987 MB` at frame `1,800`), crisp 3D rendering, zero `[RED]` lines, zero `UNIMPL` calls, zero audio underruns across `20,000` FMOD stereo callbacks (`240` frames at `48 kHz`, `0.0 ms` zero-padded), and clean `SIGTERM` exit in `0.000 s`.
- **Native 30 fps & simulation speed**: verified `DM_FPS_TARGET=30` restores locked `30.0 fps` (`33.33 ms` p50 frame time, zero `[RED]` lines, zero audio underruns across `4,000` callbacks). On the same scripted route into the 3D Smooth Moves warehouse (`live30` vs `live60`), both modes reached the boss's intro dialogue at `t ≈ 80 s` (frame `2,400` at 30 fps vs frame `4,800` at 60 fps), confirming `1.0×` real-time pacing, and consecutive 60 fps frames (`5,200 → 5,201 → 5,202`) each rendered distinct animated updates (`0.15%–0.16%` of pixels changed per step).

## Frame rate

Mac development host on Apple M4 Pro (48 GB, `Mac16,7`), macOS 27.3 (`26C62`), rendering at `1920 × 1080` (300-frame host timing windows):

| Mode & scene | Game FPS | Frame time p50 / p95 | GPU p50 / p95 |
|---|---:|---:|---:|
| Native 30 fps — intro movie & title (frames 301–600) | 30.0 | 33.33 / 33.84 ms | 1.82 / 2.89 ms |
| Native 30 fps — Smooth Moves 3D warehouse (frames 1,801–2,700) | 30.0 | 33.31–33.33 / 34.34–34.79 ms | 6.72–7.44 / 10.64–12.26 ms |
| Default 60 fps — intro movie & title (permanent profile, frames 301–1,500) | 60.0 | 16.66–16.67 / 17.41–17.57 ms | 1.88–2.32 / 3.70–3.84 ms |
| Default 60 fps — 3D lobby & briefing (permanent profile, frames 1,801–4,500) | 59.8–60.0 | 16.66–16.67 / 16.75–17.17 ms | 6.60–7.56 / 9.32–11.32 ms |
| Default 60 fps — Smooth Moves 3D warehouse (permanent profile, frames 4,501–5,700) | 59.8–60.0 | 16.67–16.68 / 16.85–17.27 ms | 8.02–8.36 / 10.32–13.22 ms |

## Open

Later Packmore/multiverse levels, local/online co-op, base-only (`v65536`) play, and iOS remain untested. Final Mac app and iOS IPA builds were skipped.
