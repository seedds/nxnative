# OlliOlli World (`0100C5D01128E000`)

Update 1.3.1b (`v393216`) over the base game, with four licence-only DLC (`0100C5D01128F001`–`0100C5D01128F004`, indices 1–4), SDK 13.3.0, NVN API 55.15. Unity 2020.3.22f1 IL2CPP with FMOD on NVN. Modules `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk`. No host change or game-specific patch was needed; the NSP script's provisional profile worked as generated.

Plays on the Mac at 60.0 fps (the game's native rate, present interval 1): title screen, Terms of Service / EULA / Privacy Policy, opening intro animation, character customisation, Radlandia opening cutscene, first-level pier skateboarding tutorial, save persistence, and the Radlandia overworld map (with Sunshine Valley zoom-in and DLC unlocks including V.O.I.D. Solar Flares, Cow Collector, and Finding the Flowzone).

## What it needs

| Setting | Where | Why |
|---|---|---|
| Node area 1 GB → 62 MB and regions of 4 MB and more aligned to 2 MB (as SDK 20) | `dm/tools/sdk_patches.py`, SDK-wide rules on `sdk` build `2bf35192…` (`sdk+0x37bcf0` / `+0x37bd8c` and `sdk+0x37bee4` / `+0x37beec` / `+0x37bef0`) | matched automatically for this SDK 13.3.0 build |
| `sys_resource 0x1000000` | [`game.tsv`](game.tsv) | the NPDM's 16 MB of system resource: virtual address memory |
| 5 GB guest layout: `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `stdalloc_cap 0x40000000` | `game.tsv` | hardware application pool with a 1 GB cap on `StandardAllocator` (`main+0x3a1450`) so Unity's address regions fit the compact alias layout; see [Memory](#memory) |
| `shader_groups /Data/=data` | `game.tsv` | all serialized assets and UnityFS bundles live under `Data/` |
| `depth_mode zero` | `game.tsv` | Unity calls `nvnDeviceSetDepthMode` with near = 0; offline pipeline bases are built for that mode |

No code of `main` or `subsdk0` is cut. `dm/tools/unity_fps.py` automatically locates Unity's `targetFrameRate` (`main+0x48e5858`) and `vSyncCount` (`[[main+0x4c48a60]+0x30] + [[main+0x4c48a60]+0x4c] * 0xa8 + 0x68`).

## Memory

- The NPDM declares 16 MB of system resource (`IsVirtualAddressMemoryEnabled` is true); `nninitStartup` hands the pool to `StandardAllocator` (`main+0x3a1450`) as address regions and sets no heap. Without `stdalloc_cap`, boot reached +4.25 GB of 4.38 GB; `stdalloc_cap 0x40000000` caps `StandardAllocator` to 1.00 GB while keeping the 3.21 GB hardware pool (`app_pool 0xCD500000`).
- **Address region check (15 s into `nnMain`):** reached alias +3.54 GB of 4.38 GB (`StandardAllocator` mapped 0.29 GB of its 1.00 GB region).
- **Gameplay run (Mac 64 GB alias region, 101,100 frames through intro, character customisation, cutscene, and pier tutorial):** 2.25 GB mapped in the alias region (high-water mark +4.77 GB), steady 2,900–2,902 MB resident, 581 MB GPU allocated, 55 memory pools (7 resident), 0 texture re-uploads; flat across frames 89,100–101,100.
- **Compact iPhone alias check (`DM_ALIAS_SIZE=0x118000000`, 4.38 GB):** booted from the saved state to the Radlandia overworld map and Sunshine Valley zoom-in with zero `[RED]` lines, 1.76 GB mapped, and alias high-water mark +3.75 GB of 4.38 GB.

## Files and shaders

- RomFS: 2,989 files, 3.66 GB, all under `Data/` (1,460 UnityFS `.bundle` files, 587 `.assets`, 218 `.ress`, 124 `.resource` FMOD banks).
- 5,827 shaders: 2,855 vertex, 2,859 pixel, 107 compute, and 6 geometry (5,816 under `Data/`, 11 GLSLC outputs in `main`), 2,833 variation pairs (+ 6 cover). All 5,827 compiled cleanly for macOS (chain `14a987267e99`, 0 unresolved bindings, `lost without failing: nothing`). Pipeline prebuild built 2,821 of 2,833 pairs in 18.3 s (12 left to draws, 0 failed).
- `pso_manifest.tsv.gz` holds 98 unique entries (97 render, 1 compute) recorded from the Mac playtest covering title, legal screens, intro, character customisation, Radlandia cutscene, and pier tutorial gameplay.
- The four DLC (`0100C5D01128F001`–`0100C5D01128F004`) are licence-only (no content). The host reports all four indices (`{1,2,3,4}`), and the game unlocks the add-on content on the Radlandia map (Finding the Flowzone, V.O.I.D. Solar Flares, Cow Collector).
- Languages in `control.nacp`: `en-GB` (default; no `en-US`), `ja`, `fr`, `de`, `es`, `it`, `ru`, `ko`, `zh-Hant`, `zh-Hans`, `pt-BR`.

## Frame rate

- **Current:** native **60.0 fps** (the game sets present interval 1, Unity `vSyncCount` 1; no frame-rate override needed).
- Measured on Mac (`Mac18,5`, Apple M6, macOS 27.3, Xcode 27.3 / metal `32023.928`):
  - **Pier tutorial gameplay** (steady 300-frame windows across frames 92,400–97,200, ~142–153 draws/frame): **60.0 fps**, frame time p50 16.66–16.67 ms / p95 16.70–16.83 ms / max 16.76–18.88 ms, NVN submit+present p50 0.27–0.44 ms, GPU p50 7.63–8.59 ms / p95 9.25–10.15 ms, CPU 23–35% of one core.
  - **Radlandia overworld map / Sunshine Valley** (`DM_ALIAS_SIZE=0x118000000`, frames 1,200–1,800): **58.1–60.0 fps** (60.0 fps steady on the map), frame time p50 16.66–16.67 ms / p95 16.73–17.17 ms, GPU p50 1.86–4.27 ms.

## Audio

- One stereo `AudioOut` at 48,000 Hz (opened from `main+0x3a1120`, started from `main+0x118b728`). Across 324,000 callbacks (240 frames each, 4.5 blocks queued on average) in the Mac gameplay session: 0 underruns and 0.0 ms zero-padded.

## Mac routes

- Build with `scripts/build_ipa_from_nsp.py "/Volumes/S790/nsp/OlliOlli World" -k <prod.keys> --platform mac`; its final line runs the game (`DM_LANG=en-GB`).
- On a fresh save, the title (`A`) leads through three Take-Two legal screens (Terms of Service, EULA, Privacy Policy — each requires scrolling to the bottom with `LDown` before `A` activates), the opening animation, character customisation (`B`, `B`, `A` to confirm "Ready to Roll?"), and the Radlandia pier cutscene (`A`) into active skateboarding gameplay.
- On an existing save (`P6Data`), `DM_KEYS="8:A,12:A,18:A,21:A"` reaches the Radlandia overworld map and zooms into Sunshine Valley.

## Testing

- 2026-12-22, Mac (`Mac18,5`, Apple M6, macOS 27.3, Xcode 27.3 / metal `32023.928`):
  - Full development build (`scripts/build_ipa_from_nsp.py --platform mac`): 5,827 / 5,827 shaders compiled, 2,821 / 2,833 pipeline bases prebuilt (0 failed).
  - Gameplay run (101,100 frames, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`): verified title, legal screens, intro, character customisation, Radlandia cutscene, pier tutorial skating, save creation (`P6Data`), flat memory (2,900 MB resident / 581 MB GPU), 60.0 fps, 0 audio underruns, and only one non-fatal `[RED]` line (a single 103.7 ms residency commit during initial scene load; zero missing shaders or unimplemented host calls).
  - Compact alias layout check (`DM_ALIAS_SIZE=0x118000000`): verified save reload, Radlandia overworld map with all 4 DLCs unlocked, and Sunshine Valley zoom-in at 60.0 fps with zero `[RED]` lines (+3.75 GB of 4.38 GB alias high-water mark).

## Open

- Long-session gameplay across later biomes, level transitions under the compact 4.38 GB alias layout (`DM_ALIAS_SIZE=0x118000000`), and physical iPhone testing (the 64 GB Mac gameplay run reached an alias high-water mark of +4.77 GB with 2.25 GB mapped; iOS alias reuse during level entry is unverified on device).
- Final Mac `.app` and iOS `.ipa` packaging (skipped per request during this Mac development bring-up).
- Built with Xcode 27.3's Metal compiler (`32023.928`), not the lock's recommended Xcode 27.2 (`32023.922`); rendering looked clean in all checked scenes.

## Found on this game

No host, graphics, or tool change was needed.
