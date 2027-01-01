# Cricket 24 (`010026501B4C6000`)

Switch update `1.2.0` (`v131072`) over the base game (`v0`) uses Big Ant Studios' engine, Wwise, Nintendo SDK `16.2.3`, and NVN. The [profile](game.tsv) loads `main` and `sdk` (plus the runtime NRO `nro/party.nro` via `nn::ro`) with no game-specific code patches.

## What it needs

- **Address space**: the NPDM declares 0 MB of system resource (`sys_resource 0x0`), so `IsVirtualAddressMemoryEnabled` is false and the game sets a 3.14 GiB conventional heap inside the 3.25 GiB heap region (`mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`).
- **Near-zero depth (`depth_mode zero`)**: the game calls `nvnDeviceSetDepthMode` with near = 0; setting `depth_mode zero` matches offline pipeline preparation to runtime `main0_z` vertex entries so archived bases are reused at boot.
- **60 fps display pacing (`fps_target 60`, `present_interval display`)**: the game requests present interval 2 (30 fps) on Switch and advances simulation by real elapsed time (verified below). The launcher's **Frame rate** setting also offers 30 fps.

## Shaders

All shaders live inside Big Ant Studios' `BLOB` container (`data/data-0.blobset.nx` indexing `shaders.blob` at `data/e4/5e4095ee55f1e2` by lowercase 64-bit FNV-1a hash), stored as two chunked-Zstd streams: `main` (CPU metadata, 8,402 graphics program entries, 126 compute entries, and 8,484 NVN control sections) and `vram` (the GPU shader code pool).

On 2026-12-19 with Xcode 27.3 (`27C47`), Apple Metal `32023.928` (`metalfe-32023.928.1`), and shader chain `63fece14d19e`, `shader_split.py` found all 8,484 unique shaders (126 compute, 2 geometry, 8,125 pixel, 231 vertex; 8,401 variation pairs) in 5 s with zero `[RED]` lines. `dmsh_build.py` compiled all 8,484 stages for Mac with zero failures, zero unresolved bindings, zero silent losses, 2,990 unbounded `c1` shaders, and 28,545 bounded uniform slots across 8,306 shaders (`cb_extent.tsv`). `pso_prebuild` prepared all 8,401 shader pairs (0 failed).

## Found on this game

- [Big Ant Studios `BLOB` shader archive (`data-0.blobset.nx` / `shaders.blob`)](../../../docs/reference/shaders.md#big-ant-studios-blob-shader-archive-data-0blobsetnx--shadersblob): `shader_split.py` previously found 0 shaders and printed ~56,000 `[RED]` size-prefixed Zstd errors because Big Ant's chunked-Zstd assets prefix each chunk with its compressed size rather than an uncompressed frame length, and `shaders.blob` stores split CPU control sections and a GPU code pool indexed by `data-0.blobset.nx`.

## Mac controls

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and launch with the printed command. Press **A** at the title screen, choose a control preset (**A** to accept), select **PLAY NOW** → **NEW MEN'S MATCH** → **A** (Proceed) → **START MATCH**, then press **A** through the intro/toss into live bowling/batting play (**B** selects standard delivery and releases on the bowling meter). Set `DM_METAL_HUD=1` for the Metal performance HUD.

## Mac validation

- On 2026-12-19 on an Apple M6 (16 GB, `Mac18,5`) with macOS 27.3 (`26C62`), Xcode 27.3 (`27C47`), and shader chain `63fece14d19e`, the Mac development host (`1920 × 1080` swapchain) booted `1.2.0` (`v131072`) cleanly with `nro/party.nro` loaded via `nn::ro`.
- **Native 30 fps (`present_interval game`, interval 2)**: navigated title screen, initial control selection, main menu, team selection (Australia vs England), 3D match lobby, stadium loading, aerial intro, toss, and live 3D gameplay at Sydney Cricket Ground (bowling run-up and delivery), reaching 15,900+ frames with crisp UI/models/stadium rendering, flat in-match memory (`4,218–4,219 MiB` resident, `1,378 MB` GPU allocated across frames 13,800–15,900), zero `[RED]` lines, and zero `UNIMPL` calls. Reloaded the persisted `Profile` / `CasualAutosave` save cleanly with `DM_AUDIO=1` (Wwise stereo, 240 frames at 48 kHz, 0 underruns across 2,000 callbacks, 0.0 ms zero-padded), zero `[RED]` lines, and clean `SIGTERM` exit in `0.162 s`.
- **60 fps (`fps_target 60`, `present_interval display`)**:
  - **Extended 3D match play** (`DM_PRESENT_INTERVAL=display`, `DM_AUDIO=1`): played through Sydney Cricket Ground intro, pitch report, live bowling/batting, and batter transitions past 70,200 frames at a locked `60.0 fps` with flat memory (`4,204–4,210 MiB` resident across frames 34,200–70,200), zero `[RED]` lines, and zero audio underruns across 118,000 callbacks (0.0 ms zero-padded).
  - **Permanent profile with no overrides**: booted the permanent-profile host (`fps_target 60`, `present_interval display`, `DM_AUDIO=1`) to the animated 3D Main Menu at `59.8–60.0 fps` with zero `[RED]` lines, zero audio underruns across 6,000 callbacks, and clean `SIGTERM` exit in `0.058 s`; verified `DM_FPS_TARGET=30` drops back to `30.0 fps` (`33.34 ms` p50, zero `[RED]` lines).
  - **Simulation speed & consecutive frames**: on identical `DM_KEYS="27:A"` runs from `PRESS A TO BEGIN` into the animated 3D Main Menu, 3D cricket-ball seam rotation and floating shard positions matched between 30 fps and 60 fps across both 2.0 s (`960 → 1,020` vs `1,920 → 2,040`: `8.45%` / `MAE 1.368` vs `8.47%` / `MAE 1.359`) and 4.0 s (`960 → 1,080` vs `1,920 → 2,160`: `9.91%` / `MAE 1.997` vs `9.98%` / `MAE 2.048`, cross-mode `MAE 0.296`), confirming `1.0×` real-time pacing. Every consecutive 60 fps frame (`2,160 → 2,163`) differed (`1.92%–3.54%` of pixels changed per step).

## Frame rate

Mac development host on Apple M6 (16 GB, `Mac18,5`), macOS 27.3 (`26C62`), rendering at 1920 × 1080 (300-frame host timing windows):

| Mode & scene | Game FPS | Frame time p50 / p95 | GPU p50 / p95 |
|---|---:|---:|---:|
| Native 30 fps — title & menus (frames 301–900) | 30.0 | 33.34–33.40 / 34.75–34.79 ms | 4.38–4.39 / 4.74–5.10 ms |
| Native 30 fps — Sydney Cricket Ground match play (frames 13,801–15,900) | 29.6–29.9 | 33.34–33.42 / 35.46–37.07 ms | 5.72–6.46 / 8.64–8.97 ms |
| Default 60 fps — title & menus (permanent profile, frames 301–1,800) | 59.8–60.0 | 16.65–16.69 / 17.54–18.90 ms | 1.38–4.10 / 2.71–5.36 ms |
| Default 60 fps — Sydney Cricket Ground intro & pitch (frames 34,201–35,700) | 60.0 | 16.67–16.69 / 19.06–21.07 ms | 5.84–6.34 / 8.41–9.87 ms |
| Default 60 fps — Sydney Cricket Ground live play (frames 69,001–70,200) | 60.0 | 16.63–16.69 / 17.90–18.31 ms | 6.86–7.61 / 10.19–11.19 ms |

## Open

Batting/fielding controls, full overs/Career/Ashes/Cricket Academy modes, online features (offline host), base-only (`v0`) play, and iOS remain untested. Final Mac app and iOS IPA builds were skipped.
