# Ikaruga (`01009F20086A0000`)

The [profile](game.tsv) registers Switch update 1.0.2 (`v131072`) over base `v0`. Ikaruga runs on Treasure's engine with NintendoWare Atk audio, NVN (device API 53.313, upper-left window origin, near=0 depth mode), and Nintendo SDK 3.5.0.

## Build and boot

The NPDM declares 0 MiB of system resource (`sys_resource 0x0`, virtual address memory off). The game sets a 3.14 GiB heap inside the 3.25 GiB heap region (`mem_reserve 0x100000000`, `mem_alias 0x10000000`, `app_pool 0xCD500000`).

All 365 shaders (174 vertex, 191 pixel) live as GLSLC compiler outputs embedded in `main`; all 365 translate and compile cleanly on Mac with zero failures. The RomFS's three `.arc` archives (`bin.arc`, `obj.arc`, `tex.arc`) use Treasure's own `NARC` header (`NARC` followed by `<III` counts/offsets, without Nitro's `0xFFFE` BOM) and contain no shaders. The [prewarm seed list](pso_manifest.tsv.gz) records 27 render pipelines captured across boot, logos, title, menus, and Chapter 1 gameplay.

## Mac verification

Run the Mac development host printed by `scripts/build_ipa_from_nsp.py --platform mac` (or `make -C dm/host GAME=01009F20086A0000 dmhost`). On a fresh save, confirm the APPENDIX unlock prompt with A, press A at **PRESS ANY BUTTON**, select **1 PLAYER GAME** → **ARCADE MODE** → **NORMAL** to start Chapter 1.

The Mac development host verified:
- Initial system save creation and atomic commits (`sys2.save`, `usr.save`), APPENDIX unlock prompt, Treasure logo, title screen, **MAIN MENU**, **SELECT GAME MODE**, and **ARCADE MODE** difficulty selection.
- Chapter 1 orbital launch cutscene, 3D tower/bridge environment, Ikaruga ship with polarity shield aura, enemy formations, firing, polarity switching, HUD (score, chain status, energy gauge, lives, high score, achievements), and side-border artwork.
- Audio via `audren` (48 kHz, 240 samples/frame, SDK 4 DeviceSink ID `0xf` auto-detected): active non-silent audio with 0 underruns and 0.0 ms zero-padded across 10,000 callbacks.
- Flat ~640 MB resident memory (632 MB GPU allocated) across Chapter 1 gameplay, zero missing shaders, and zero `[RED]` log lines.

Final Mac app and iOS IPA builds were skipped. Later chapters, 2-player mode, standalone base version `v0`, and iOS runtime are unverified.

## Frame rate

Measured on an Apple M4 Pro MacBook Pro (`Mac16,7`, macOS 27.2.1, Xcode 27.2 build 27B52) at 1920 × 1080 with audio enabled and screenshots disabled (300-frame host timing windows).

| Scene | Frame time (p50 / p95 / max) | GPU time (p50 / p95 / max) | FPS |
|---|---:|---:|---:|
| Title / main menu (frames 301–900) | 16.67 / 16.68 / 16.69 ms | 0.26–0.50 / 1.28–1.30 / 2.67 ms | 60.0 |
| Chapter 1 gameplay (frames 2401–3000) | 16.67 / 16.68 / 16.73 ms | 1.21–1.52 / 2.68–3.46 / 5.35 ms | 60.0 |

## Found on this game

- [Non-Nitro NARC archives rejected by the NARC shader scanner](../../../docs/reference/shaders.md#non-nitro-narc-archives-rejected-by-the-narc-shader-scanner) gated `shader_split.py`'s Nitro NARC dispatch on the `0xFFFE` byte-order mark prefix so Treasure's `bin.arc`, `obj.arc`, and `tex.arc` are no longer reported as unreadable `[RED] ...: no BTAF or GMIF` archives.
