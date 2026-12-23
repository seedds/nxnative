# BUSTAFELLOWS season2 (`0100F6F0207CC000`)

The [profile](game.tsv) registers Switch update 1.0.3 (`v196608`) over the base XCI (`v0`). It uses Unity 6000.0.25f1 IL2CPP, FMOD, Nintendo SDK 18.3.5 and NVN 55.15. `subsdk0` is `NintendoSDK_movie` (same `sdk` and `subsdk0` builds as [Donkey Kong Country Returns HD](../01009D901BC56000/README.md)).

## What it needs

- The NPDM declares 16 MiB of system resource and Unity 6 reserves its own address regions without setting a heap. The shared SDK address-region matchers (`AddressRegionManager node area 1 GB → 62 MB` at `sdk+0x13be4c` / `0x13bee0`, and `AllocateAddressRegion: regions of 4 MB and more aligned to 2 MB, as SDK 20` at `sdk+0x13c034` / `0x13c03c` / `0x13c040`) matched automatically. [The SDK's address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area)
- The 15-second address-region boot check reached +1.74 GiB; the opening gameplay run reached +1.76 GiB in the default Mac layout, and a 105-second compact-alias check (`DM_ALIAS_SIZE=0x118000000`, `DM_KEEP_ALIAS_CUTS=1`) peaked at +1.75 GiB (1.49–1.50 GiB mapped) within the 4.375 GiB compact alias region.
- The game sets NVN `depth_mode zero`, which the profile matches for offline pipeline bases. No game-specific code patches or host overrides are needed.

## Graphics

The splitter extracted 800 shader stages (67 compute, 1 geometry, 368 pixel, 364 vertex; 789 from `Data/` and 11 GLSLC outputs from `main`). All 800 compiled for the Mac development host on shader chain `b8e43bbd5791` with zero undecoded bindings. Pipeline prebuild produced 348 bases from 361 variation pairs with zero failures (13 left to draws). `pso_manifest.tsv.gz` records the 20 render pipelines seen across the splash screens, 1080p opening movie, title screen, ANIMA LOGIN, and opening prologue dialogue.

## Mac validation

Tested on an Apple M4 Pro Mac (48 GB, macOS 27.3 build `26C62`, Xcode 27.3 build `27C47`, 1920 × 1080 game image in a 2560 × 1440 drawable window) with `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1`. From a fresh save, the game booted cleanly through the EXTEND / Karakurism / PQube logos and the 1080p 30 fps opening movie (`NintendoSDK_movie`, H.264 + stereo 48 kHz AAC) to the title screen, committed global save data (`bfsavedata:/glb`), completed `ANIMA LOGIN` name entry (`swkbd` default `Teuta`) and the secret question (`Cat's name?`), transitioned through the beach-to-park opening pan, and rendered animated character portraits and typewriter dialogue with Limbo at the waterfront park. Resident memory held flat at 2,236–2,240 MB (GPU allocated 494 MB) across frames 5,400–5,700 in the compact-alias run and 2,265–2,273 MB (GPU allocated 508–542 MB) in the dialogue run. Stereo 48 kHz audio ran with zero underruns after startup across 20,000 callbacks. Both the default-layout dialogue run and the 105-second compact-alias prologue run finished with zero `[RED]` lines, zero unimplemented calls, and no crashes.

On the default Mac keyboard (`J` = A, `K` = B, arrows = D-pad), press A on **GAME START** at the title screen, press Right then A on **SIGN IN** (or A on the name field to open `swkbd`), press Left then A to confirm **YES** (the prompt defaults to **NO**), press A to dismiss the security check notice, press Down to highlight an answer to **Cat's name?**, press A to confirm, and press A to advance dialogue.

## Frame rate

The game runs natively at 60 fps (`vSyncCount 1`, present interval 1; no frame-rate patch needed). On the Apple M4 Pro Mac window, the settled opening movie, title screen, ANIMA LOGIN, and prologue waterfront scene held **60.0 fps** (frame time p50 16.66–16.67 ms, p95 16.70–16.98 ms, GPU p50 0.37–0.69 ms in the opening scene and 1.76–5.64 ms on the animated ANIMA LOGIN overlay, CPU 16–21% of one core, 0.25–0.46 W CPU energy). Intervals including synchronous PNG screenshot readbacks measured **59.2–59.6 fps**.

## Open

- Final Mac app (`--platform mac-app`) and iOS IPA (`--platform ios`) builds were skipped.
- The base-only package (`v0`), gameplay beyond the opening prologue dialogue, and iOS runtime remain unverified.
