# LEGO Horizon Adventures (`010073C01AF34000`)

Update 1.4.0 (`v262144`) over the base game (`v0`), with two licence-only add-on contents (`010073C01AF35001`, `010073C01AF35002`), SDK 16.2.0. Guerrilla / Studio Gobo's Unreal Engine 5 (`Glow`, IoStore, Oodle, Wwise, Bink 2) on NVN. Modules `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk`. Plays on the Mac at 60 fps: PlayStation Studios / Studio Gobo intro logos and Bink 2 movie, initial data-collection prompt, title screen, Save Menu, Difficulty Mode selection, save creation, 3D opening cinematic, and playable 3D prologue in Mother's Heart (movement, camera follow, HUD, objective marker). iOS is untested.

## What it needs

| Setting | Where | Why |
|---|---|---|
| 5 GB layout: `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x1400000` | [`game.tsv`](game.tsv) | the NPDM declares 20 MiB of system resource (virtual address memory) and `main` never sets a heap; the shared Unreal engine-region gate fits the 62 GiB engine region (`main+0x12174`, mapped up to `+0.75 GB` / `0.53 GB` committed in Mother's Heart; 4.06 GiB available on the iPhone layout), and `FMallocBinned3` (`main+0x8d290`, called at `main+0x1218c`) runs on a host malloc zone |
| `depth_mode zero` | `game.tsv` | the game calls `nvnDeviceSetDepthMode(NVN_DEPTH_MODE_NEAR_IS_ZERO)` at boot; offline pipeline bases use `main0_z` |
| `pad_layout full` | `game.tsv` | a 3D action-adventure game using both sticks, shoulders, and face buttons |
| `fps_target 60` | `game.tsv` | the Switch build defaults to 30 fps (`rhi.SyncInterval=2`); Unreal's structurally matched `rhi.SyncInterval` (2 → 1) and frame-rate controls (`ue_cvar.py`, `ue_fixed_rate.py`) run cleanly at 60 fps |

No host changes, tool changes, or game-specific rewriter patches are needed. All engine-wide Unreal structural hooks match automatically on `main` (`ue_cvar.py`: `t.MaxFPS`, `rhi.SyncInterval`, `r.Streaming.PoolSize`; `ue_fixed_rate.py`: `UEngine::FixedFrameRate`; `FMallocBinned3`; and Unreal's engine region).

## Files and shaders

- RomFS: 19 files, 7.17 GB (`Glow/Content` 12 files / 7.16 GB including 3 `.ucas` / 3 `.utoc` IoStore containers, 2 `.pak` archives, and 4 `.bk2` Bink 2 movies). `romfs_marker` is `Glow/Content/Paks/Glow-Switch.pak`.
- Two IoStore shader archives decoded via the game's own Oodle decoder in 2 s: `ShaderArchive-IoStore-4c99307ae54af526.ushaderbytecode` (1,257 shaders) and `ShaderArchive-IoStore-5e56c12a7415a0b6.ushaderbytecode` (19,632 shaders) — 20,889 total, 20,880 unique shaders (1,828 vertex, 18,684 pixel, 368 compute).
- All 20,880 unique shaders compiled cleanly for macOS (0 failures, 0 undecoded bindings, 0 runtime driver-bank reads the replay layer cannot fill, 0 lost-without-failing).
- Prewarm seed list ([`pso_manifest.tsv.gz`](pso_manifest.tsv.gz), 1,071 lines including inbox captures from 1.4.0, 1.3.0, and 1.1.0): 515 matching 1.4.0 lines prebuilt cleanly in 4.7 s (468 render pipelines / 463 bases, 21 compute pipelines, 0 failed), indexing 489 archive entries on startup in 21.1 ms with 0 runtime pipeline base compiles and 0 missing shaders during prologue gameplay.

## Display, input and audio

- The swap chain initializes at 1280×720, upper-left origin, near=0 depth.
- Dual audio output runs at 48 kHz: Horizon `nn::audio` AudioRenderer (`audio #0`, 8 channels, 240 samples/frame, 32 voices) and direct `AudioOut` (`audio #1`, 2 channels), with 0 underruns and 0.0 ms zero-padded across the entire run.
- Both add-on contents (`010073C01AF35001` and `010073C01AF35002`, licence-only) are reported as owned and mounted cleanly (`aoc0:`, `aoc1:`).
- Controller input uses `FullKey`, `JoyDual`, `JoyLeft`, and `Handheld` (`hid supported controller ids 0x3` for 2-player local co-op).

## Frame rate

- Native Switch presentation runs at 30 fps (`rhi.SyncInterval=2`, 33.33 ms period observed in the address-region check boot).
- With `fps_target 60`, the host sets `rhi.SyncInterval` 2 → 1 (game and render threads); `DM_FPS_TARGET=0` restores native 30 fps.
- **Measured on Apple M6 (macOS 27.3, windowed `DM_WINDOW=1 DM_METAL_HUD=1 DM_AUDIO=1`, 1.4.0 / `v262144`):**
  - 60 fps profile (`fps_target 60`):
    - **Mother's Heart 3D prologue gameplay** (frames 54,900–67,800): locked **60.0 fps** — frame time p50 **16.65–16.70 ms**, p95 **16.99–17.38 ms**, p99 **17.28–17.43 ms**, NVN submit+present p50 **2.15–3.08 ms**, GPU p50 **7.90–9.49 ms**, p95 **11.73–13.19 ms**, CPU energy **0.98–1.31 W**.
    - **Opening 3D cinematic** (frames 40,800–43,800): locked **60.0 fps** — frame time p50 **16.66–16.67 ms**, p95 **16.90–17.24 ms**, GPU p50 **4.09–4.24 ms**, CPU energy **0.38–0.91 W**.
    - **Intro Bink 2 video & menus** (frames 600–3,000): **59.8–60.0 fps** — frame time p50 **16.66–16.67 ms**, p95 **16.78–16.91 ms**, GPU p50 **3.71–3.83 ms**, CPU energy **0.46–0.90 W**.
- Memory on Mac: bounded at **2,771–2,808 MB** resident and **1,066–1,070 MB** Metal GPU allocations during Mother's Heart gameplay (0 MB freed-but-alive, alias region mapped up to `+0.75 GB` / `0.53 GB` committed).

## On the Mac

- Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`; its last line runs the game.
- On first launch, after the PlayStation Studios / Studio Gobo intro logos (~35 s), hold **B** (`B~1.5`) on the data-collection prompt (`Limited Data`), press **A** on `New Game`, press **A** on save slot 1, press **A** on `Scout` difficulty, and hold **B** (`B~1.5`) during the opening cinematic to skip straight to playable Aloy in Mother's Heart.

## Testing

- 2026-12-22, Mac (Apple M6, macOS 27.3, Xcode Metal 32023.928), 1.4.0 (`v262144`):
  - `scripts/build_ipa_from_nsp.py --platform mac`: extracted 24 files (7.2 GB) plus 2 DLCs, rewrote `main`, `subsdk0`, and `sdk`, decoded 20,889 shaders from the two IoStore archives in 2 s, split 20,880 unique shaders in 3 s, compiled 20,880 of 20,880 for macOS (0 failures, 0 lost-without-failing), and prebuilt 515 matching `pso_manifest.tsv.gz` lines in 4.7 s (468 render / 21 compute, 0 failed).
  - Verified boot through PlayStation Studios Bink 2 intro, studio logos, data-collection prompt, title screen, Save Menu, Difficulty Mode selection, save creation (`GameUserSettings.ini`, `SaveGameManifest`, `SaveSlot_0`), 3D opening cinematic, and playable 3D Mother's Heart prologue (character movement, camera follow, HUD) across 67,800 frames at locked **60.0 fps**: 0 `[RED]` lines, 0 `UNIMPL` lines, 0 missing shaders, 0 runtime pipeline base compiles in gameplay, 0 audio underruns, and bounded memory (2.77–2.81 GB resident / 1.07 GB GPU).

## Open

- Final Mac `.app` (`--platform mac-app`) and iOS `.ipa` (`--platform ios`) builds were skipped as requested; iOS is untested.
- Combat, bow aiming, village hub, later chapters, and 2-player co-op beyond the Mother's Heart prologue have not been tested.
