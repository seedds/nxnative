# SnowRunner (`0400B3E026C64000`)

Nintendo Switch 2 base `v0` (`1.45.1`) uses Saber Interactive's engine, Havok, Nintendo SDK `20.5.15` (Ounce), and NVN2. The host loads `main` and `sdk`. The NPDM declares 256 MiB of system resource (`sys_resource 0x10000000`). Startup requests an `8.94 GiB` heap (`mem_reserve 0x378000000`), and the 15-second address-region check and gameplay reserved no alias regions. The game selects NVN depth near = 0 (`depth_mode zero`). The 51 supplied DLC packages are licence-only records (`0 KB`).

## Mac validation

On an Apple M6 (`16 GB` unified memory, macOS `27.3`, Xcode `27.3` / `27C47`, `1920×1080` native output, `DM_AUDIO=1`), the registered profile booted cleanly through the Focus splash, animated 3D title screen, first-launch notices, main menu, save-slot selection, and the opening Michigan scene (*The Watchtower*) with zero `[RED]` lines, zero missing shaders, zero pipeline link failures, persisted save files (`CompleteSave`, `CommonSslSave`, `user_profile`, `user_settings`), and clean audio (`0` underruns across `86,000`–`122,000` callbacks). Resident memory settled at `4.2–4.3 GB` (`1.1 GB` GPU allocated) on the 3D main menu and `5.7–5.9 GB` (`2.4 GB` GPU allocated) in Michigan.

On first launch, press `A` on the title screen, accept the save-version and ESRB notices (`A`), decline the EULA (`B`) to continue offline and dismiss the offline notice (`A`), decline the Nintendo Switch save-import prompt (`B`), select **New Game** → **New Campaign** → **Slot 1**, and press `X` on the Michigan welcome panel.

## Shaders

- `shader_split.py` extracts `5,235` NVN2 stage records (`5,151` unique shaders: `3,960` pixel, `1,191` vertex) from `paks/shader.pak` across nine `common_ounce64_*.sdc` indexed caches and the combined `shadercacheounce.sdc` cache, skipping the remaining `68 GB` of `.pct`/`.stg` asset ZIP members in `4 s`.
- Single-stage vertex shaders are paired with a 2-shader pixel cover (`46dc4af9997a0f18`, `0713c59ccc54422b`).
- All `5,151` of `5,151` shaders translated and compiled cleanly for Mac on chain `481b9ae9803d` (`0` translation failures, `0` Metal compile failures).
- The bundled prewarm seed list (`pso_manifest.tsv.gz`, `357` render pipelines) prebuilt cleanly with `DM_PSO_PREBUILD=tool` in `2.0 s` (`0` failed).

## Frame rate

The profile targets 60 fps through [shared NVN display pacing](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode) (`fps_target 60`, `present_interval display`, no executable patches). During startup, `main+0x1a39e80` sets NVN's present interval to `2` (30 fps stock cap); `DM_FPS_TARGET=30` restores 30 fps.

Measured in the Mac development host on Apple M6 (`macOS 27.3`, `1920×1080` native output, `DM_WINDOW=0 DM_AUDIO=1`, standing-still truck in *The Watchtower*):

| Scene | Mode / sample | Reported FPS | Frame p50 / p95 | Submit+present p50 | GPU p50 / p95 |
|---|---|---:|---:|---:|---:|
| 3D title / main menu | Default 60 fps target (frames 1,800–2,700 & 15,600–17,700) | 60.0 | 16.62–16.69 / 17.51–17.75 ms | 9.83–10.13 ms | 6.42–6.64 / 7.60–8.72 ms |
| Michigan (*The Watchtower*, stationary) | Stock 30 fps (`interval = 2`, frames 17,100–18,000) | 30.0 | 33.32–33.33 / 34.02–34.28 ms | 11.98–13.45 ms | 9.29–10.80 / 10.74–13.48 ms |
| Michigan (*The Watchtower*, stationary) | Default 60 fps target (frames 23,400–25,500) | 60.0 | 16.64–16.69 / 17.32–17.58 ms | 12.42–13.82 ms | 6.65–7.44 / 7.01–8.10 ms |

## Found on this game

- [Saber's shader caches in padded ZIP archives](../../../docs/reference/shaders.md#sabers-shader-caches-in-padded-zip-archives) — extended to Switch 2 (`common_ounce64_*.sdc`, `ounce64_*.sdc`, `shadercacheounce.sdc`, NVN2 control sections) and filtered Saber `.pak` ZIP jobs to `.sdc` members.

## Open

- Active driving, later regions, save resumption after autosave, DLC, and online features await validation.
- Final Mac `.app` and iOS `.ipa` builds and iOS device testing were skipped.
