# Double Dragon Gaiden: Rise of the Dragons (`01005D001AE48000`)

Update `v983040` displays version 1.0.15. The game uses Unity 2021.3.16f1 IL2CPP, FMOD, Epic Online Services (`Plugins/EOSSDK-Switch-Shipping.nro`, registered by `dynamic.nrr`), Nintendo SDK 14.3.1, and NVN 55.15. The [profile](game.tsv) loads `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk`.

## What it needs

- **Memory and alias space:** The NPDM declares 16 MiB of system resource (virtual address memory). The shared [SDK address-region cuts](../../../docs/reference/memory.md#the-sdks-address-region-node-area) match `sdk` automatically. Without a cap, `StandardAllocator::Initialize` (`main+0x94fc70`) reserves 3.14 GiB and Unity's own virtual-address pools push alias reach to +4.27 GiB on the title screen and +7.03 GiB in Stage 1, past unentitled iOS's 4.375 GiB `mem_alias` ceiling. Setting `stdalloc_cap 0x40000000` (1 GiB) uses the [existing allocator gate](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space) to keep title-screen alias reach at +2.26 GiB and Stage 1 (Killers' Fortress) at +4.31 GiB (2.51 GiB mapped of the 3.21 GiB application pool) under `DM_ALIAS_SIZE=0x118000000`. This works around unentitled iOS's address-space limit; Mac uses 64 GiB and entitled iOS expands to 16 GiB.
- **Graphics and shaders:** The game calls `nvnDeviceSetDepthMode` with `near = 0`, recorded as `depth_mode zero` so offline pipeline bases use `main0_z`. The standard Unity shader split and translator build all 5,525 stages (2,732 vertex, 2,736 pixel, 56 compute, 1 geometry) from Unity data and `main`'s 11 GLSLC outputs with zero failures, prebuilding 2,716 of 2,729 variation pairs into the Metal 4 archive. All 46 prewarm entries in `pso_manifest.tsv.gz` (inbox captures from 1.0.12) match 1.0.15 with zero missing shader keys.

## Mac testing

Tested on an Apple M4 Pro MacBook Pro running macOS 27.2.1 (26B131) with Xcode 27.2 (27B52) at 1920×1080.

- **Windowed gameplay (`DM_WINDOW=1 DM_METAL_HUD=1 DM_AUDIO=1`):** Booted cleanly to the title screen, dismissed the expected offline leaderboard notice (`CANNOT ACCESS LEADERBOARD.`), stepped through Main Menu → Play Local → Story Mode → Save Slot A → New Game Modifier → Character Select (Billy Lee and Jimmy Lee, including Move List and primary/secondary toggle) → Mission Select → Stage 1 (Killers' Fortress), and exercised movement, attacks, and tag swap. Zero `[RED]` diagnostics or crashes across 47,700 frames; memory stayed flat in Stage 1 (~3,171 MB resident, ~2,139 MB GPU allocated). Stereo 48 kHz FMOD audio had 2 brief underruns (9.7 ms) during initial startup load and 0 underruns across steady-state menus and Stage 1.
- **Frame rate:** Native 60 fps (`present interval 1`, no frame-rate patch needed). Settled menus ran at **60.0 fps** (frame time p50 16.66 ms, p95 16.76–17.23 ms, GPU p50 0.43–0.44 ms). Stage 1 combat ran at **59.8–60.0 fps** (frame time p50 16.67 ms, p95 16.71 ms, NVN submit+present p50 0.45–0.47 ms, GPU p50 1.47–5.11 ms).
- **Unentitled iPhone alias-limit check (`DM_ALIAS_SIZE=0x118000000`, `stdalloc_cap 0x40000000`):** Reached Stage 1 (Killers' Fortress) cleanly at **60.0 fps** (frame time p50 16.61–16.69 ms, GPU p50 2.21–2.53 ms), peaking at +4.31 GiB of the 4.375 GiB alias region (2.51 GiB mapped, ~2,986–3,118 MB resident, ~2,078–2,142 MB GPU allocated).
- **Remaining validation:** Survival Mode, Versus Mode, co-op, online/EOS features, later stages and bosses, final Mac app and iOS IPA builds, and on-device iOS testing remain untested.

## Running on the Mac

Run [`scripts/build_ipa_from_nsp.py`](../../../scripts/build_ipa_from_nsp.py) with `--platform mac` on the NSP folder, then start the printed launch command with `DM_WINDOW=1 DM_METAL_HUD=1 DM_AUDIO=1`. At the title screen press A (`J`), dismiss the offline leaderboard dialog with A, then choose **Play Local** → **Story Mode** → save slot **A** → **Start Game** → confirm characters (A, Left, A) → select a mission with A.
