# Hades II – Nintendo Switch 2 Edition (`0400A00019DE0000`)

Switch 2, display version 1.0.132876 from the NUP's `v0` record (file labelled `v327680`, plus a licence-only add-on `0100A00019DE1001`). Supergiant Games' engine with FMOD on Nintendo SDK 20.5.15 (`Ounce`, the same `sdk` build ID as [Resident Evil Village Gold Edition](../0400B78024F7E000/README.md) and [FINAL FANTASY VII REMAKE INTERGRADE](../040093D0233B0000/README.md)) and NVN2 API 231.30. The [profile](game.tsv) uses the shared host and rewriter with no game-specific cuts or host patches.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `modules main sdk` | [`game.tsv`](game.tsv) | These modules and the host's hooks supply all of `main`'s imports; `rtld` is replaced by the host. |
| `mem_reserve 0x270000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x0` | `game.tsv` | The NPDM declares no system resource; `nninitStartup` requests an 8.94 GiB heap inside the 9 GiB Switch 2 application pool. |
| `pad_layout full` | `game.tsv` | Matches the Switch 1 edition ([0100A00019DE0000](../0100A00019DE0000/README.md)): the right stick aims `ManualAiming` weapons. |
| `shader_groups /Shaders/=shaders` | `game.tsv` | All 84 unique NVN2 shaders live in `Shaders/NVN2/bin` (87 BNSH files: 63 `.frag`, 24 `.vert`). |

## Mac validation

Tested on an Apple M6 (16 GB, macOS 27.3, Xcode 27.3, 1920×1080 @ 60 Hz display) with `DM_ALIAS_SIZE=0x10000000 DM_STACK_SIZE=0x10000000` (matching the profile's address layout) and 48 kHz stereo audio.

- **Boot and gameplay:** Reached the title screen (`V1.132876`), created a new save (`Profile1.sav`), entered Erebus (`F_Opening01`), played into `F_Combat01` (Depth 2, Apollo boon), and reloaded cleanly back into the Crossroads hub at native **1920×1080**.
- **Frame rate:** Locked **60.0 fps** on the 60 Hz display across steady-state 300-frame windows:
  - Title screen (headless and windowed): **60.0 fps** (frame time p50 **16.66–16.78 ms**, GPU p50 **0.72 ms**).
  - Erebus (`F_Opening01` / `F_Combat01`, frames 10200–15900): **60.0 fps** (frame time p50 **16.66–16.67 ms**, p95 **16.74–16.76 ms**, NVN submit+present p50 **0.41–0.47 ms**, GPU p50 **3.62–5.33 ms**).
  - Crossroads hub (save reload, frames 900–1500): **59.2–60.0 fps** (frame time p50 **16.66 ms**, p95 **17.06–17.09 ms**, GPU p50 **5.19–5.24 ms**).
  - The game sets `extended swap interval (120 Hz ticks): 0 → 1` at startup, so on a 120 Hz display the shared `native_120()` path will pace it at up to 120 fps (not yet measured on a 120 Hz display).
- **Audio:** 48 kHz stereo (`240` frames/callback), **0 underruns** across >60,000 callbacks in the gameplay session and 4,000 callbacks in the reload check.
- **Memory:** Leveled off at **7,038–7,045 MB** resident (**5,833–5,849 MB** GPU allocated) across 6,000 steady-state gameplay frames (frames 9900–15900), and **6,250–6,341 MB** resident (**5,399–5,496 MB** GPU allocated) on reload in the Crossroads, with zero memory pressure events.
- **Shaders and pipelines:** All **84 of 84** NVN2 shaders compiled on chain `8c76fb9e5c5b` (`metalfe-32023.928.1`) with 0 failures. The committed `pso_manifest.tsv.gz` (34 render pipelines) hit the archive on every lookup during the reload run (`0` bases compiled, `0` missing shaders, `0` `[RED]` lines).

## Mac routes

- `DM_KEYS="f600:A,f900:A,f1200:A,f1500:A,f1800:A,f2100:A,f2500:A,f2900:A,f3300:A"` starts a new save and enters Erebus (`F_Opening01`).
- `DM_KEYS="f450:A,f650:A"` reloads an existing save from the title screen.

## Open

- 120 Hz display measurement (the game requests 120 Hz extended swap interval, but this test ran on a 60 Hz display).
- Longer playthroughs beyond Erebus / Crossroads, final Mac `.app` and iOS `.ipa` builds, and iOS device testing remain open.
- One transient 10.7 s stall warning (`[RED] freeze: no frame presented for 10.7 s while focused (frames 8448)`, `whole frame 31374.6 ms` while `LoadTaskScheduler` decoded Bink frames) and one `108.1 ms` residency commit (`#1`) occurred during the initial unscripted windowed session before recovering cleanly; neither reproduced during the headless run or the save-reload run.
