# Maestro (`0100E1C0252F8000`)

Base title ID `0100E1C0252F8000`, update 1.0.4 (`v262144`), Unreal Engine 4.27.2, PhysX 3.4, Oodle, Nintendo SDK 20.5.15, and NVN 55.15. The [profile](game.tsv) loads `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk` through the standard rewriter with no game-specific code patches (`subsdk0` and `sdk` are the same SDK 20.5.15 builds shipped by [Dispatch](../01008BA02525A000/README.md)).

## Current status

Verified on an Apple M6 Mac (16 GB, macOS 27.3.1, Xcode 27.3 / Metal 32023.928) in the Mac development host (2560×1440 window drawable, 1920×1080 swapchain, upper-left window origin, near-zero depth, native 60 fps `interval 1`) with zero `[RED]` or `UNIMPL` lines and zero missing shaders:

- Boots cleanly through the Double Jack logo, the first-launch Welcome screen (language and baton hand selection), the Joy-Con calibration modal, and into the 3D Masterclass concert hall and conductor podium (volumetric lighting, depth-of-field blur, sheet music, animated tempo guide, and gloved conductor hand with baton).
- **Frame rate (65 s windowed run with Metal HUD and audio enabled, 3,300+ frames):**
  - Intro and Welcome screen (frames 601–1200): **59.8–60.0 fps** (`frame time` p50 16.70–16.73 ms, p95 16.95–17.00 ms; NVN submit+present p50 0.20–0.21 ms; GPU p50 0.48–1.09 ms).
  - Transition / Masterclass level load (frames 1201–1500): **56.5 fps** (`frame time` p50 16.71 ms, max 224.33 ms during scene load; GPU p50 0.64 ms).
  - 3D Masterclass concert hall and podium (frames 1501–3300, ~30 s across six 300-frame windows): **59.0–60.0 fps** (mean **59.5 fps**; `frame time` p50 16.67–16.72 ms, p95 16.82–17.20 ms; NVN submit+present p50 0.27–0.30 ms; GPU p50 0.98–1.54 ms; CPU 20–23% of one core, 0.60–0.66 W).
- **Audio:** Stereo `nn::audio` (`SwitchAudioMixer`, 48 kHz, 240 frames/callback) with 0 underruns and 0.0 ms zero-padded across 12,000 callbacks.
- **Memory:** Resident footprint stabilized at 2,374–2,388 MiB (575 MiB GPU allocated) in the 3D Masterclass scene with no growth across frames 2700–3300; alias region mapped up to +1.00 GiB (0.75 GiB mapped of 3.21 GiB app pool) and Unreal host malloc zone up to 0.76 GiB.
- **Saves and add-on content:** Transactional saves (`GameUserSettings.ini`, `MaestroSave`) committed cleanly; the host reported and mounted all four add-on content indices `{5, 6, 7, 8}` (`aoc0:`–`aoc3:`).

Open / not yet tested: active motion conducting past the Masterclass podium tap prompt (requires Joy-Con / motion gesture input), concert songs and DLC packs, standalone base version `v0`, final Mac `.app` and iOS IPA builds, and iOS device testing.

## What it needs

- **Memory and Unreal matchers:** The NPDM declares 256 MiB of system resource (`sys_resource 0x10000000`). The existing Unreal matchers automatically replace `FMallocBinned3` with the host malloc zone and clamp the engine's 62 GiB virtual address reservation (`main+0x5e3f84`) to the 4.06 GiB available inside the 4.375 GiB iOS alias region (`mem_alias 0x118000000`).
- **Graphics:** The game calls `nvnDeviceSetDepthMode` with near = 0 at startup, so `depth_mode zero` matches pipeline prebuild to runtime. It runs natively at 60 fps (`present_interval` left at default `game`; no frame-rate patch needed).
- **Controls:** The game calls `SetSupportedNpadStyleSet(0x4)` (Joy-Con pair / `JoyDual` only), which the host selects automatically. Stick and button navigation (`L` stick, `A`, `X`, `B`) work in menus; active conducting in songs requires motion input.
- **Languages:** `en-US`, `en-GB`, `ja`, `fr`, `de`, `es`, `it`, `ru`, `ko`, `zh-Hant`, `zh-Hans`.

## Files and shaders

- Merged 1.0.4 RomFS: 14 files (~2.91 GB), consisting of 10 Unreal pak archives under `Maestro/Content/Paks/` plus metadata files.
- Five LZ4 shader code archives (`Global` plus `Maestro_Chunk0`, `Chunk4`, `Chunk6`, `Chunk8`) hold 12,342 entries. The full split produced 11,651 unique shaders (2,863 vertex, 8,074 pixel, 31 geometry, 683 compute; 1,537 global, 10,114 game), and all 11,651 compiled cleanly for Mac with 0 failures and 0 losses.
- The committed `pso_manifest.tsv.gz` (from 1.0.4 inbox recordings) holds 749 entries; 684 match 1.0.4 and prebuilt into 638 render pipelines (602 bases) and 10 compute pipelines in 8.9 s with 0 failures and 0 new `pso_user.tsv` entries across boot, menus, and the Masterclass hall.

## Running on the Mac

Run [`scripts/build_ipa_from_nsp.py`](../../../scripts/build_ipa_from_nsp.py) with the game's NSP folder and `--platform mac`, then run the command it prints (add `DM_METAL_HUD=1` to show the HUD). On first launch, confirm the Welcome screen with **A** on the arrow button, then press **X** at the Joy-Con calibration screen to enter the Masterclass hall.
