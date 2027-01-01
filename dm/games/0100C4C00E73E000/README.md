# Moving Out (`0100C4C00E73E000`)

Switch update `1.0.6` (`v393216`, shown in-game as `v1.3.4833.60`) over the base game (`v0`) uses Unity `2018.4.21f1` IL2CPP, FMOD, Nintendo SDK `9.4.1`, and NVN (`53.313`). The [profile](game.tsv) loads `main`, `subsdk0` (`NintendoSDK_movie`, shared build with [Two Point Hospital](../010031200E044000/README.md) and [Aokana](../0100990011866000/README.md)), and `sdk` with no game-specific code patches.

## What it needs

- **Address space**: the NPDM declares 16 MiB of system resource (`sys_resource 0x1000000`), so Unity uses SDK virtual address regions and leaves the conventional heap unset (`mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`). The startup `StandardAllocator` opens a 3.14 GiB span and reaches alias `+3.21 GB` within the 4.38 GiB alias region in the first 15 s in `nnMain`.
- **Near-zero depth (`depth_mode zero`)**: Unity calls `nvnDeviceSetDepthMode` with near = 0; setting `depth_mode zero` matches offline pipeline preparation to runtime `main0_z` vertex entries.
- **60 fps target (`fps_target 60`)**: Switch menus run at 60 fps (`QualitySettings.vSyncCount = 1`) and 3D gameplay drops to 30 fps (`vSyncCount = 2`, present interval 2). The shared Unity matcher (`dm/tools/unity_fps.py`) locates `Application.targetFrameRate` at `main+0x412d940` and `QualitySettings.vSyncCount` at `[[main+0x4500798]+0x30] + [[main+0x4500798]+0x4c] * 0xa0 + 0x68` (using the LR-only `str x30` manager getter shape), holding `vSyncCount` at `1` for 60 fps while keeping `present_interval game`. `DM_FPS_TARGET=0` restores stock pacing (60 fps menus / 30 fps gameplay).
- **Add-on content**: both supplied DLC packages mount cleanly (`1.img` as `DlcPreorder:` license, `2.img` as `DlcTropical:` / *Movers in Paradise* expansion with 43 files including `dlc_tropical_art.abundle`).

## Found on this game

- [Unity's vSyncCount and targetFrameRate, found through the internal-call table](../../../docs/reference/frame-rate.md#unitys-vsynccount-and-targetframerate-found-through-the-internal-call-table): Unity `2018.4.21f1` compiles `GetManagerFromContext` wrappers without a frame pointer (`str x30, [sp, #-16]!; mov w0, #K; bl H; ldr x30, [sp], #16; ret`); extending `context_global` in `dm/tools/unity_fps.py` lets the shared Unity limiter read `QualitySettings.vSyncCount` cleanly with zero `[RED]` lines during rewrite.

## Shaders

Shaders live in UnityFS `.abundle` bundles and Unity built-in resources under `Data/` (`17,277` stages), DLC 2's `dlc_tropical_art.abundle` (`1,278` stages), and `main` (`5` GLSLC outputs).

On 2026-12-20 with Xcode 27.3 (`27C47`), Apple Metal `32023.928` (`metalfe-32023.928.1`), and shader chain `7b3f95b52651`, `shader_split.py` found all `18,560` unique shaders (`50` compute, `19` geometry, `8,257` pixel, `10,234` vertex; `1` variation pair + `1` single-stage cover pair) in 3 s with zero `[RED]` lines. `dmsh_build.py` compiled all `18,560` stages for Mac with zero failures, zero unresolved bindings, zero silent losses, `11` unbounded `c1` shaders (`c1_full.tsv`), and `18,341` bounded uniform read slots across `18,289` shaders (`cb_extent.tsv`). [pso_manifest.tsv.gz](pso_manifest.tsv.gz) seeds `101` unique pipelines captured during the Mac run.

## Mac controls

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and launch with the printed command. Press **A** at the title screen to enter the main menu, dismiss the *Movers in Paradise* unlock notice, confirm **Coworker Select**, and watch or advance past the VHS training video into the Smooth Moves training facility. Set `DM_METAL_HUD=1` for the Metal performance HUD.

## Mac validation

- On 2026-12-20 on an Apple M4 Pro (48 GB, `Mac16,7`) with macOS 27.3 (`26C62`), Xcode 27.3 (`27C47`), and shader chain `7b3f95b52651`, the Mac development host (`1920 × 1080` swapchain) booted `1.0.6` (`v393216`) cleanly through the legal/logo screens, two `1920 × 1080` intro movies (`NintendoSDK_movie` AVC + AAC via `audren`), 3D title screen, main menu, *Movers in Paradise* DLC unlock popup, Coworker Select, save creation (`SaveFile_v6`) and reload, the VHS training movie, and 3D gameplay in the Smooth Moves training facility (character movement, camera follow, occlusion silhouette shader, interactive door cue).
- **Default 60 fps (`fps_target 60`, permanent profile)**: reached `6,900` frames at `59.8–60.0 fps` in the 3D Smooth Moves training facility (`60.0 fps` steady in frames `5,701–6,900`, `300/300` frames on-screen with `0–1` dropped), flat resident memory (`1,981 MiB` resident from frame `4,500` to `6,900`), zero `[RED]` lines, zero `UNIMPL` calls, zero audio underruns across `24,000` FMOD stereo callbacks (`240` frames at `48 kHz`, `0.0 ms` zero-padded), and clean `SIGTERM` exit.
- **Stock baseline (`DM_FPS_TARGET=0`)**: held `59.8–60.0 fps` in intro movies/menus and dropped to `29.8–30.0 fps` (`33.33–33.34 ms` p50 frame time) in the 3D Smooth Moves training facility, with zero `[RED]` lines, zero `UNIMPL` calls, and zero audio underruns across `22,000` callbacks. Dialogue pacing and scripted stick movement ran at real-time speed in both modes.

## Frame rate

Mac development host on Apple M4 Pro (48 GB, `Mac16,7`), macOS 27.3 (`26C62`), rendering at `1920 × 1080` (300-frame host timing windows):

| Mode & scene | Game FPS | Frame time p50 / p95 | GPU p50 / p95 |
|---|---:|---:|---:|
| Stock (`DM_FPS_TARGET=0`) — intro movies & menus (frames 301–3,300) | 59.8–60.0 | 16.67–16.68 / 16.79–16.96 ms | 0.25–4.34 / 0.61–5.43 ms |
| Stock (`DM_FPS_TARGET=0`) — Smooth Moves 3D training facility (frames 4,201–5,100) | 29.8–30.0 | 33.33–33.34 / 33.62–33.70 ms | 3.63–3.64 / 3.78–4.68 ms |
| Default 60 fps (`fps_target 60`) — intro movies & menus (frames 301–2,700) | 59.4–60.0 | 16.66–16.67 / 16.77–16.86 ms | 0.25–2.42 / 0.59–2.80 ms |
| Default 60 fps (`fps_target 60`) — Smooth Moves 3D training facility (frames 5,701–6,900) | 59.8–60.0 | 16.66–16.67 / 17.01 ms | 3.88–3.96 / 4.82–4.90 ms |

## Open

Later Packmore houses, *Movers in Paradise* DLC levels, local co-op, base-only (`v0`) play, and iOS remain untested. Final Mac app and iOS IPA builds were skipped.
