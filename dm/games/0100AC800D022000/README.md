# THE LAST REMNANT Remastered (`0100AC800D022000`)

Switch update `1.0.1` (`v65536`) over the base game (`v0`) uses Unreal Engine `4.20` (`++UE4+Release-4.20`, version 5 pak with inline shaders), SwitchAudio on the audio renderer, `NintendoSDK_movie` (`subsdk0`), Nintendo SDK `6.5.0`, and NVN (`53.310`). The `sdk` (`b2872a7b…`) and `subsdk0` (`b9c00c02…`) builds are already shared with existing SDK 6.5.0 profiles. The [profile](game.tsv) loads `main`, `subsdk0`, and `sdk` with no game-specific code patches.

## What it needs

- **Address space**: the NPDM declares `16 MiB` of system resource (`sys_resource 0x1000000`) and Unreal Engine 4.20 reserves one `16 GiB` engine address region in `nninitStartup` without setting a conventional heap (`mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`). The shared Unreal engine-region gate (`dm/tools/ue_region.py`, matched at `main+0x6340b4` in `nninitStartup`'s `0x6337d0`, size store `main+0x6340a4`) sizes the reservation to the `4.06 GiB` available in the `4.375 GiB` iOS alias region, while the shared SDK 6 cuts in `dm/tools/sdk_patches.py` shrink `AddressRegionManager`'s node area from `1 GiB` to `62 MiB` (`sdk+0x320198`, `sdk+0x320234`) and align `4 MiB+` regions to `2 MiB` (`sdk+0x320394`, `sdk+0x32039c`, `sdk+0x3203a0`). Guest alias usage peaked at `1.75 GB` mapped (up to `+1.76 GB`) through the title screen, opening movie, and opening 3D battle.
- **Near-zero depth (`depth_mode zero`)**: Unreal calls `nvnDeviceSetDepthMode` with near = 0; setting `depth_mode zero` matches offline pipeline preparation to runtime `main0_z` vertex entries so archived bases are reused at boot.
- **Shared Unreal matchers**: `dm/tools/patch_nso.py` automatically matches the UE4 Switch `movie::Decoder::AcquireOutputBufferIndex` end-marker stub (`main+0x31de120`) and the Unreal console variables (`t.MaxFPS` at `main+0x741e760`, `rhi.SyncInterval` at `main+0x72fbc08`, `r.Streaming.PoolSize` at `main+0x741c9a8`). The rewriter found `nvn.NumBufferedFrames=3` without a verified slot-rotation lock and left its 3 dynamic buffer copies intact; opening renders showed no black silhouettes.
- **Full gamepad (`pad_layout full`)**: 3D RPG using D-pad, right stick camera, and L3 / R3 on the iPhone's virtual gamepad.

## Shaders

All shaders live inside `TLR/Content/Paks/TLR-Switch.pak` (version 5 pak, `212,877` entries): engine global shaders in `Engine/GlobalShaderCache-GLSL_SWITCH.bin` (`1,247` stages), engine materials under `Engine/` (`650` stages), and game materials inline in cooked packages under `TLR/` (`42,054` stages).

On 2026-12-20 with Xcode `27.3` (`27C47`), Apple Metal `32023.928` (`metalfe-32023.928.1`), and shader chain `77c1752da8cd`, `shader_split.py` extracted all `43,951` unique shaders (`410` compute, `23` geometry, `42,355` pixel, `1,163` vertex; `1,163` single-stage cover pairs) in `2m08s` with zero `[RED]` lines. `dmsh_build.py` compiled all `43,951` stages for Mac (`20m08s`, `2,914` reused + `41,168` compiled Metal libraries) with zero failures, zero unresolved bindings, zero silent losses, `48` unbounded `c1` shaders, and `166,285` bounded uniform read slots across `43,761` shaders (`cb_extent.tsv`). `pso_prebuild` prepared `441` render pipelines (`424` bases compiled) and `3` compute pipelines (`0` failed) in `4.6 s` from the `452`-line [pso_manifest.tsv.gz](pso_manifest.tsv.gz), with `0` unmatched keys.

## Mac controls

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and launch with the printed command. On the title screen press **A** for **NEW GAME**, press **Up** then **A** on the initial Configuration screen to confirm **OK**, and press **Plus** (or wait through the opening movie) to reach the opening 3D battle on Yamarnas Plain. Set `DM_METAL_HUD=1` for the Metal performance HUD.

## Mac validation

- On 2026-12-20 on an Apple M4 Pro (`48 GB`, `Mac16,7`) with macOS `27.3` (`26C62`), Xcode `27.3` (`27C47`), and shader chain `77c1752da8cd`, the Mac development host (`1920 × 1080` swapchain, present interval `1`) booted `1.0.1` (`v65536`) cleanly through the logos, title screen, initial Configuration screen, `1920 × 1080` `30 fps` H.264 + 6-channel `48 kHz` AAC opening movie (`NintendoSDK_movie`), and the opening 3D battle (David's Division, Blocter, Torgal, Emma's Squad, and Pagus's Squad vs. Jhana Fighters on Yamarnas Plain).
- **Rendering, audio, and memory**: crisp 3D characters, monsters, terrain, shadows, rim-lighting highlights, portraits, minimap, and HUD with zero `[RED]` lines, zero missing shaders, zero `UNIMPL` calls, and clean `SIGTERM` exit in `0.001 s`. `SwitchAudio` (`audren`, `32 kHz` resampled to `48 kHz`, SDK 6 command headers) rendered actively (`mean 0.11 ms / max 0.18 ms` per `5 ms` frame budget). Resident memory stayed flat across `2,700` frames of active 3D battle (`2,879 MB` at frame `3,900` → `2,884 MB` at frame `6,600`, `1,040 MB` GPU allocated; guest alias peak `1.75 GB`).

## Frame rate

The game runs at **60 fps** natively (`r.VSync=1`, `InitialAverageFrameRate=0.016667`, swapchain present interval `1`) and needs no frame-rate patch. Mac development host on Apple M4 Pro (`48 GB`, `Mac16,7`), macOS `27.3` (`26C62`), rendering at `1920 × 1080` (300-frame host timing windows):

| Scene | Game FPS | Frame time p50 / p95 | GPU p50 / p95 |
|---|---:|---:|---:|
| Title screen & Configuration (frames 301–1,500) | 60.0 | 16.62–16.65 / 18.18–18.35 ms | 2.59–2.87 / 5.90–7.96 ms |
| Opening movie (`NintendoSDK_movie`, frames 1,801–2,700) | 60.0 | 16.61–16.62 / 17.56–17.67 ms | 3.13–3.31 / 7.42–7.89 ms |
| Opening 3D battle (Yamarnas Plain, frames 4,501–6,600) | 59.9–60.0 | 16.46–16.64 / 18.80–20.11 ms | 6.37–7.52 / 10.18–13.43 ms |

## Open

Later towns, field exploration, battle actions, save/load round-trips, base-only (`v0`) play, heavy GPU load (`nvn.NumBufferedFrames=3`), and iOS remain untested. Final Mac app and iOS IPA builds were skipped.
