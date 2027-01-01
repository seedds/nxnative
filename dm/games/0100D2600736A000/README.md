# Fe (`0100D2600736A000`)

The base release, version `1.0.0` (`v0`), uses Unity `2017.1.2p4` IL2CPP (`Data/Resources/unity default resources` carries `2017.1.1p5`), FMOD, Nintendo SDK `3.6.0` (NVN API `53.313`), and NVN. The host loads `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk`. The shared SDK rewriter matches the older `VammManager` node area and large-region alignment cuts (`0x8cc60`, `0x8ccf4`, `0x8ce48`). Fe needs no game-code patch. [Game profile](game.tsv)

## Memory and shaders

The NPDM declares `0 MB` of system resource (`sys_resource 0x0`), so `IsVirtualAddressMemoryEnabled` is false and `main` reserves a `3.14 GiB` heap inside the `3.25 GiB` heap region (`mem_reserve 0x100000000`, `app_pool 0xCD500000`).

Fe ships stripped serialized files under `Data/` with no UnityFS bundles to lend a `Shader` type tree. Registering Unity 2017.1's `Shader` layout (`SHADER_2017_1`, hash `5d6434c04f879e08410f59355c6dfe0a`) in `dm/gfx/tools/unityfs.py` decodes all 123 `Shader` objects to their exact ends (14,492 subprograms), while its stripped `ComputeShader` object in `Data/resources.assets` matches `COMPUTE_2017_4` (`20291e020d10074c35d8286f5191593f`).

The shader split finds 10,041 unique stage shaders (5,390 vertex, 4,634 pixel, 15 compute, 2 geometry; 10,025 from `Data/` and 16 from `main`). All 10,041 compile cleanly for Mac on shader chain `00522d5a012b`. NVN selects near-zero depth (`depth_mode zero`). The bundled prewarm seed list holds 752 render pipelines recorded from boot through the animated title menu and opening forest gameplay. [Prewarm list](pso_manifest.tsv.gz)

## Mac verification

Build with `scripts/build_ipa_from_nsp.py` and `--platform mac`, then run the printed `dmhost` command (the game ships `en-GB`, `ja`, `fr`, `de`, `es`, `it`; no `en-US`). On 2026-12-20 on an Apple M4 Pro (`Mac16,7`, 48 GB, macOS `27.3` `26C62`, Xcode `27.3` `27C47`, `1920 × 1080` swapchain):

- **Boot, save, and opening gameplay**: booted through the Zoink! and Unity splash screens to the animated 3D forest title menu, selected **Play Game** with A, created and persisted `systemSettings` and `savedata1`, reloaded `Game 1` cleanly on subsequent boots, played through the mother-tree opening cutscene, and verified live 3D forest movement, jumping, boulder climbing, and singing (`ZR`).
- **Stability, audio, and memory**: zero `[RED]` lines across all runs; stereo audio output (`OpenAudioOut`, 240 frames at 48 kHz) ran with 0 underruns across 18,000 callbacks (`0.0 ms` zero-padded); memory footprint stayed flat in 3D forest gameplay at `3,106–3,116 MiB` resident (`864 MB` GPU allocated).

## Frame rate

Fe initializes its NVN swapchain with present interval 2 (30 FPS) and advances gameplay by real elapsed time. Setting `fps_target 60` and `present_interval display` unlocks 60 FPS with zero game-code patches, while the launcher's **Frame rate** setting (`DM_FPS_TARGET=30`) restores 30 FPS.

Measured on the Apple M4 Pro development host with audio, Metal HUD, and a `1920 × 1080` game image:

| Scene | Stock (`present_interval game`) | 60 FPS profile (`present_interval display`, `fps_target 60`) |
|---|---:|---:|
| Animated 3D title menu | `29.8–30.0 FPS` (`33.33 ms` p50, GPU `7.5–8.3 ms` p50) | `60.0 FPS` (`16.67 ms` p50) |
| Opening 3D forest gameplay (standing & moving) | `29.7–29.9 FPS` (`33.34 ms` p50, GPU `6.3–7.1 ms` p50) | `59.2–60.0 FPS` (`16.66–16.67 ms` p50, `16.81–16.84 ms` p95, GPU `6.3–7.8 ms` p50) |

Identical scripted left-stick holds (`LUp~2.0`, `LRight~2.0`) from the same `Game 1` spawn placed the cub on the same mossy boulder at both 30 FPS and 60 FPS, confirming `1.0×` simulation speed.

## Found on this game

- **Unity 2017.1 stripped `Shader` layout** (`SHADER_2017_1`, hash `5d6434c04f879e08410f59355c6dfe0a`): [Unity Shader layouts written out for players without bundles](../../../docs/reference/shaders.md#unity-shader-layouts-written-out-for-players-without-bundles).

## Open

- Later areas, full playthrough, and iOS device runtime remain unverified. Final Mac `.app` and iOS `.ipa` builds were skipped during bring-up.
