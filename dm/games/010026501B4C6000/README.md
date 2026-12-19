# Cricket 24 (`010026501B4C6000`)

Switch update `1.2.0` (`v131072`) over the base game (`v0`) uses Big Ant Studios' engine, Wwise, Nintendo SDK `16.2.3`, and NVN. The [profile](game.tsv) loads `main` and `sdk` (plus the runtime NRO `nro/party.nro` via `nn::ro`) with no game-specific code patches.

## What it needs

- **Address space**: the NPDM declares 0 MB of system resource (`sys_resource 0x0`), so `IsVirtualAddressMemoryEnabled` is false and the game sets a 3.14 GiB conventional heap inside the 3.25 GiB heap region (`mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`).
- **Near-zero depth (`depth_mode zero`)**: the game calls `nvnDeviceSetDepthMode` with near = 0; setting `depth_mode zero` matches offline pipeline preparation to runtime `main0_z` vertex entries so archived bases are reused at boot.
- **Native 30 fps**: the game runs at 1920 × 1080 with present interval 2 (`game` pacing) by default, so no `fps_target` or `present_interval` override is set. (Menus ran at 60.0 fps with `DM_PRESENT_INTERVAL=display`, but in-match simulation speed at 60 fps was not verified.)

## Shaders

All shaders live inside Big Ant Studios' `BLOB` container (`data/data-0.blobset.nx` indexing `shaders.blob` at `data/e4/5e4095ee55f1e2` by lowercase 64-bit FNV-1a hash), stored as two chunked-Zstd streams: `main` (CPU metadata, 8,402 graphics program entries, 126 compute entries, and 8,484 NVN control sections) and `vram` (the GPU shader code pool).

On 2026-12-19 with Xcode 27.3 (`27C47`), Apple Metal `32023.928` (`metalfe-32023.928.1`), and shader chain `63fece14d19e`, `shader_split.py` found all 8,484 unique shaders (126 compute, 2 geometry, 8,125 pixel, 231 vertex; 8,401 variation pairs) in 5 s with zero `[RED]` lines. `dmsh_build.py` compiled all 8,484 stages for Mac with zero failures, zero unresolved bindings, zero silent losses, 2,990 unbounded `c1` shaders, and 28,545 bounded uniform slots across 8,306 shaders (`cb_extent.tsv`). `pso_prebuild` prepared all 8,401 shader pairs (0 failed).

## Found on this game

- [Big Ant Studios `BLOB` shader archive (`data-0.blobset.nx` / `shaders.blob`)](../../../docs/reference/shaders.md#big-ant-studios-blob-shader-archive-data-0blobsetnx--shadersblob): `shader_split.py` previously found 0 shaders and printed ~56,000 `[RED]` size-prefixed Zstd errors because Big Ant's chunked-Zstd assets prefix each chunk with its compressed size rather than an uncompressed frame length, and `shaders.blob` stores split CPU control sections and a GPU code pool indexed by `data-0.blobset.nx`.

## Mac controls

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and launch with the printed command. Press **A** at the title screen, choose a control preset (**A** to accept), select **PLAY NOW** → **NEW MEN'S MATCH** → **A** (Proceed) → **START MATCH**, then press **A** through the intro/toss into live bowling/batting play (**B** selects standard delivery and releases on the bowling meter). Set `DM_METAL_HUD=1` for the Metal performance HUD.

## Mac validation

- On 2026-12-19 on an Apple M6 (16 GB, `Mac18,5`) with macOS 27.3 (`26C62`), Xcode 27.3 (`27C47`), and shader chain `63fece14d19e`, the Mac development host (`1920 × 1080` swapchain) booted `1.2.0` (`v131072`) cleanly with `nro/party.nro` loaded via `nn::ro`.
- **Menu & match play**: navigated title screen, initial control selection, main menu, team selection (Australia vs England), 3D match lobby, stadium loading, aerial intro, toss, and live 3D gameplay at Sydney Cricket Ground (bowling run-up and delivery), reaching 15,900+ frames with crisp UI/models/stadium rendering, flat in-match memory (`4,218–4,219 MiB` resident, `1,378 MB` GPU allocated across frames 13,800–15,900), zero `[RED]` lines, and zero `UNIMPL` calls.
- **Audio, save reload & shutdown**: reloaded the persisted `Profile` / `CasualAutosave` save cleanly with `DM_AUDIO=1` (Wwise stereo, 240 frames at 48 kHz, 0 underruns across 2,000 callbacks, 0.0 ms zero-padded), zero `[RED]` lines, and clean `SIGTERM` exit in `0.162 s`.

## Frame rate

Mac development host on Apple M6 (16 GB, `Mac18,5`), macOS 27.3 (`26C62`), rendering at 1920 × 1080 (300-frame host timing windows):

| Mode & scene | Game FPS | Frame time p50 / p95 | GPU p50 / p95 |
|---|---:|---:|---:|
| Native 30 fps — title & menus (frames 301–900) | 30.0 | 33.34–33.40 / 34.75–34.79 ms | 4.38–4.39 / 4.74–5.10 ms |
| Native 30 fps — Sydney Cricket Ground match play (frames 13,801–15,900) | 29.6–29.9 | 33.34–33.42 / 35.46–37.07 ms | 5.72–6.46 / 8.64–8.97 ms |
| `DM_PRESENT_INTERVAL=display` — title & menus (frames 301–900) | 59.8–60.0 | 16.67–16.68 / 17.62–17.86 ms | 4.57–4.59 / 6.11–6.15 ms |

## Open

Batting/fielding controls, full overs/Career/Ashes/Cricket Academy modes, online features (offline host), 60 fps in-match simulation speed, base-only (`v0`) play, and iOS remain untested. Final Mac app and iOS IPA builds were skipped.
