# Life is Strange Remastered (`0100DC301186A000`)

Switch update `1.0.1` (`v65536`) over the base game (`v0`) uses Unreal Engine `4.24` (version 8 Zlib-compressed paks with inline shaders), Wwise audio (`nn::audio` AudioOut + `audren`), `NintendoSDK_movie` (`10.4.8`, `subsdk0`), Nintendo SDK `10.4.1`, and NVN (`53.313`). The `sdk` build (`d9add76f…`) is already shared with existing SDK 10.4.1 profiles. The [profile](game.tsv) loads `main`, `subsdk0`, and `sdk` with no game-specific code patches.

## What it needs

- **Address space and allocator**: the NPDM declares `80 MiB` of system resource (`sys_resource 0x5000000`) and Unreal Engine 4.24 reserves an engine address region in `nninitStartup` without setting a conventional heap (`mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`). The shared [Unreal engine-region gate](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options) (`dm/tools/ue_region.py`, matched at `main+0x7cfc8c` in `nninitStartup`'s `0x7cf770`, size store `main+0x7cfc88`) sizes the reservation to fit the `4.375 GiB` iOS alias region, while the shared [FMallocBinned3 replacement](../../../docs/reference/memory.md#unreals-fmallocbinned3-replaced-by-the-host-allocator) (`dm/tools/ue_malloc.py`, constructor `main+0x67cca0`, call `main+0x7d0068`, vtable `main+0x4e47e00`, slot 17) runs the Unreal heap on a host malloc zone. The shared SDK 10 cuts in `dm/tools/sdk_patches.py` shrink `AddressRegionManager`'s node area from `1 GiB` to `62 MiB` (`sdk+0x340ea0`, `sdk+0x340f3c`), align `4 MiB+` regions to `2 MiB` (`sdk+0x341094`–`0x3410a0`), and pack regions into the lowest fitting hole (`sdk+0x3410c4`–`0x34113c`). Guest alias usage reached `+0.55 GB` during the 15-second address-region check and peaked at `+1.75 GB` (`0.50–0.75 GB` active in the application pool) through the title screen and Episode 1 opening storm gameplay.
- **Near-zero depth (`depth_mode zero`)**: Unreal calls `nvnDeviceSetDepthMode` with near = 0 at startup; setting `depth_mode zero` matches offline pipeline preparation to runtime `main0_z` vertex entries so archived bases are reused at boot.
- **Shared Unreal matchers**: `dm/tools/patch_nso.py` automatically matches the Unreal console variables (`t.MaxFPS` at `main+0x67758b0`, `rhi.SyncInterval` at `main+0x6663da0`, `r.Streaming.PoolSize` at `main+0x6773538`) and `nvn.NumBufferedFrames` (`main+0x52bc8e8`, loaded at `main+0x2511414`, lock rotation `main+0x2511c4c`: `4` copies).

## Shaders

All shaders live inline inside `LIS/Content/Paks/pakchunk0-Switch.pak` (version 8 pak, Zlib, `28,316` entries): `1,308` engine global shaders in `Engine/GlobalShaderCache-GLSL_SWITCH.bin`, `690` engine material shaders under `Engine/`, and `10,153` game material shaders under `LiS/`.

On 2026-12-20 with Xcode `27.3` (`27C47`), Apple Metal `32023.928` (`metalfe-32023.928.1`), and shader chain `77ea26e83624`, `shader_split.py` extracted all `12,151` unique shaders (`384` compute, `24` geometry, `10,043` pixel, `1,700` vertex; `1,700` single-stage cover pairs) in `17 s` with zero `[RED]` lines. `dmsh_build.py` compiled all `12,151` stages for Mac (`4m50s`, `2,065` reused + `10,225` compiled Metal libraries) with zero failures across all variants (`5,457` readable-tile `_bf`, `325` shadow-input `_bv`, `10,027` alpha-test/logic-op `_bx`, `1,682` pulling `_bp`), zero unresolved bindings, `112` unbounded `c1` shaders (`c1_full.tsv`), and `38,667` bounded uniform read slots across `11,931` shaders (`cb_extent.tsv`). `pso_prebuild` prepared `194` render pipelines (`191` bases compiled) and `3` compute pipelines (`0` failed) in `6.2 s` from the `206`-line [pso_manifest.tsv.gz](pso_manifest.tsv.gz), with zero unmatched keys.

## Mac controls

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and launch with the printed command. On first launch accept the Square Enix Privacy Policy and Terms of Service (**A**, **Down**, **A**, **Down**, **A**), then select **Episodes** → **Episode 1: Chrysalis** (**A**, **A**). Move Max with the left stick and rotate the camera with the right stick. Set `DM_METAL_HUD=1` for the Metal performance HUD and `DM_FPS_TARGET=0` (or `30`) for stock 30 fps pacing.

## Mac validation

- On 2026-12-20 on an Apple M4 Pro (`48 GB`, `Mac16,7`) with macOS `27.3` (`26C62`), Xcode `27.3` (`27C47`), and shader chain `77ea26e83624`, the Mac development host (docked `1600 × 900` swapchain per `SwitchConsole DeviceProfile` `r.setres=1600x900`) booted `1.0.1` (`v65536`) cleanly through the auto-save screen, EULA dialog, 3D Arcadia Bay title screen, Episodes menu, Episode 1 Polaroid loading screen, opening storm cutscene, and playable third-person 3D storm path (left-stick movement and right-stick camera rotation verified, plus save persistence across restarts).
- **Rendering, audio, and memory**: crisp 3D characters, rain/wetness shaders, lighting, fog, foliage, subtitles, and UI with zero `[RED]` lines, zero missing shaders, zero `UNIMPL` calls, and clean `SIGTERM` exit (`0.109 s` on the 30 fps run saving 24 new pipeline bases; `0.009 s` on the 60 fps run). Wwise audio output (`OpenAudioOut`, 2-channel `48 kHz`) and `audren` ran cleanly (`0` underruns, `0.0 ms` zero-padded across `64,000+` callbacks; `audren` render time `mean 0.03 ms / max 0.06–0.09 ms`). Resident memory stayed flat during active 3D storm gameplay (`2,185–2,250 MB` across `3,600` frames at 30 fps and `2,250–2,291 MB` at 60 fps, `765–805 MB` GPU allocated; guest alias peak `+1.75 GB`).

## Frame rate

The Switch build defaults to **30 fps** (`rhi.SyncInterval=2`, `r.DynamicRes.FrameTimeBudget=33.33` in `LIS/Config/Switch/SwitchDeviceProfiles.ini`). The profile targets **60 fps** (`fps_target 60`) via the [shared Unreal frame-rate limiter](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name), which locates `t.MaxFPS` and `rhi.SyncInterval` by name and sets `rhi.SyncInterval` from `2` to `1` on both game and render threads with no build-specific addresses. Scene pacing stays 1.0× real time at 60 fps; set `DM_FPS_TARGET=0` (or select 30 fps in the launcher) for stock timing.

Mac development host on Apple M4 Pro (`48 GB`, `Mac16,7`), macOS `27.3` (`26C62`), rendering at `1600 × 900` (300-frame host timing windows):

| Scene & mode | Game FPS | Frame time p50 / p95 | GPU p50 / p95 |
|---|---:|---:|---:|
| Title screen & menus, stock 30 fps (`DM_FPS_TARGET=0`, frames 301–2,100) | 29.9–30.0 | 33.32–33.34 / 33.92–34.01 ms | 8.18–9.01 / 13.68–14.22 ms |
| Episode 1 storm gameplay, stock 30 fps (`DM_FPS_TARGET=0`, frames 7,801–9,300) | 29.5–30.0 | 33.29–33.35 / 34.33–34.55 ms | 9.33–13.07 / 15.02–17.34 ms |
| Title screen & menus, `fps_target 60` (`DM_FPS_TARGET=60`, frames 3,301–5,400) | 59.8–60.0 | 16.66–16.67 / 17.27–17.95 ms | 7.27–7.69 / 9.26–12.23 ms |
| Episode 1 storm opening & gameplay, `fps_target 60` (`DM_FPS_TARGET=60`, frames 8,701–9,300) | 59.6–60.0 | 16.66–16.67 / 17.36–17.41 ms | 7.09–7.31 / 9.99–11.33 ms |

## Open

Later Episode 1 scenes (classroom, rewind power, Blackwell campus), Episodes 2–5, `.mp4` movie playback (`NintendoSDK_movie`), handheld (`1280 × 720`) mode, base-only (`v0`) play, and iOS remain untested. Final Mac app and iOS IPA builds were skipped.
