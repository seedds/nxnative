# Hitman: Absolution (`010037C022390000`)

Update `v131072` displays version `1.4_107768`. The game uses IO Interactive's Glacier 2 engine (Switch port by Feral Interactive), FMOD, Nintendo SDK 22.2.0 (`nnSdk-22_2_0-Release`), and NVN 55.15 (GLSLC API 17.24). The [profile](game.tsv) loads `main`, `subsdk0` (`NintendoSDK_movie`), `subsdk1` (`GLSLC`), and `sdk` through the standard rewriter with no game-specific code patches.

## What it needs

- **Memory and alias space:** The NPDM declares 32 MiB of system resource (virtual address memory). The shared [SDK address-region node-area cut](../../../docs/reference/memory.md#the-sdks-address-region-node-area) matches `sdk` automatically (`0x14df00`, `0x14df6c`). At startup, `StandardAllocator::Initialize` (`main+0xab9a70`) reserves 6.23 GiB (`0x18e800000`) and `SwitchFeralPOSIXVirtualMemory` (`main+0x2036af4`) reserves 4.00 GiB + 64 KiB (`0x100010000`, mapping ~47 MiB), followed by 16–32 MiB regions from `main+0x478df0`. Gameplay reaches alias `+11.00 GiB` with `1.53 GiB` mapped.
  - On macOS (64 GiB alias) and entitled iOS (`com.apple.developer.kernel.increased-memory-limit`, which automatically expands `mem_alias` to 16 GiB via `ios_alias_expand_allowed`), all reservations fit untouched (`DM_ALIAS_SIZE=0x400000000` verified to boot cleanly at 60 fps, reaching `+10.75 GiB` of `16.00 GiB`).
  - **Open (unentitled iOS):** Under unentitled iOS's 4.375 GiB fallback alias region (`DM_ALIAS_SIZE=0x118000000`), `SwitchFeralPOSIXVirtualMemory`'s 4.00 GiB + 64 KiB reservation cannot fit beside `StandardAllocator` and fails with `err::ShowError Result=0x1803` (`2003-0012`, `ResultOutOfAddressSpace`).
- **Graphics and shaders:** The game sets NVN depth mode `near = 0` and window origin upper-left, recorded as `depth_mode zero` so offline pipeline bases use `main0_z`. The standard shader split reads 2,138 stages from `resources/nvn_shader_cache` plus 11 runtime-captured GLSLC shaders (and 2 others) for **2,151 shaders** total (266 vertex, 1,882 pixel, 3 compute; 2,359 variation pairs). All 2,151 translate and compile with zero failures, all 2,359 variation bases build with zero failures, and all 1,604 lines in `pso_manifest.tsv.gz` prewarm cleanly (1,575 render + 3 compute, 0 missing shader keys, 0 failures).
- **Harmless debug symbol probe:** At boot the game probes `llgdIsConnected`, `llgdBeginCapture`, and `llgdEndCapture` via `ro::LookupSymbol`, logging one `[RED] ro::LookupSymbol cannot find llgdIsConnected (first case)` line (the same retail graphics-debug probe seen on Feral's [GRID Autosport](../0100DC800A602000/README.md#found-on-this-game)).

## Frame rate

The [build defaults](feral_defaults.tsv) set Feral's unconditional `IdleFPS` and `ResponsiveFPS` values in `resources/specifications.xml` to 60. New saves take their values from that specification. The game's hardware presets and specification UUID stay as shipped. Saves that have already applied that UUID keep their preferences.

The NSP packer applies the defaults even when the title uses a provisional profile. It matches the XML registry path and names across versions. If either entry is absent or ambiguous, the packer logs it and uses the original image.

On an M4 Pro with build `1.4_107768` (`v131072`), the opening sequence went from 30.0 to 59.8 fps at NVN interval 1. Standing still at the first playable checkpoint averaged 60.0 fps.

## Mac testing

Tested on an Apple M4 Pro MacBook Pro running macOS 27.2.1 (`26B131`) with Xcode 27.2 (`27B52`) at 1920×1080 (2560×1440 drawable).

- **Windowed gameplay (`DM_WINDOW=1 DM_METAL_HUD=1 DM_AUDIO=1`, fresh save):** Verified `feral_defaults.tsv` wrote `IdleFPS=60` and `ResponsiveFPS=60` into the new save's `preferences`. Booted through opening movies and title screen (`L + R`), Mode Select (`Absolution`), Main Menu (`New Game` → `Normal`), opening cutscenes, and into live 3D gameplay in the Prologue (*A Personal Contract*), verifying lighting, god rays, foliage, water, HUD, walking, and camera control across 33,900 frames.
- **Frame rate:**
  - Opening / menus: **59.8–60.0 fps** (frame time p50 16.67 ms, p95 16.67–16.71 ms, GPU p50 0.19–0.97 ms).
  - Prologue (*A Personal Contract*) 3D gameplay (standing still and movement): locked **60.0 fps** with 0 dropped frames across 2,100+ consecutive frames (frame time p50 16.67 ms, p95 16.67–16.68 ms, max 16.69–16.73 ms; NVN submit+present p50 0.93–1.21 ms; GPU p50 6.21–8.75 ms, p95 7.65–14.00 ms).
- **Memory, audio, and logs:** Memory stayed flat in Prologue gameplay (~2,919–2,922 MiB footprint, 1,282 MB GPU allocated, 1.53 GiB alias mapped). Stereo 48 kHz audio had **0 underruns** (`0.0 ms` zero-padded) across 110,000 callbacks. Zero crashes, zero missing shaders, and no `[RED]` lines other than the expected `llgdIsConnected` probe.
- **Entitled iOS alias check (`DM_ALIAS_SIZE=0x400000000`):** Booted cleanly into the frame loop at 60 fps (`frame time p50 16.67 ms`), reaching alias `+10.75 GiB` of `16.00 GiB`.
- **Remaining validation:** Contracts mode, later chapters, standalone base build (`v0`), unentitled iOS 4.375 GiB alias support, final Mac app and iOS IPA packages, and on-device iOS testing remain untested.

## Running on the Mac

Run [`scripts/build_ipa_from_nsp.py`](../../../scripts/build_ipa_from_nsp.py) with `--platform mac` on the NSP folder, then start the printed launch command with `DM_WINDOW=1 DM_METAL_HUD=1 DM_AUDIO=1`. Press `Q + E` (`L + R`) at the title screen, confirm with `J` (`A`), and cancel/close overlays with `K` (`B`).
