# Ni no Kuni Wrath of the White Witch (`0100E5600D446000`)

Switch update 1.0.2 (v131072), SDK 9.3.1. The game uses the ARM32 build of the engine (`nino_ee_lumped.nss`), the multimedia module and NVN. The profile selects ahead-of-time AArch64 translation with `arch 32`. The base release (1.0.0) was checked for the timing code only.

## Mac status

On an Apple M4 Pro the development host played the opening movies and presented the title sequence at 1280 × 720 and 60.0 fps. The visible window accepted both offline pages and the next launch read the saved choice. New Game on Normal reached Motorville. With the movement tutorial dismissed, Oliver stood outside the shop at **60.0 fps** over two consecutive 300-frame windows (median 16.67 and 16.66 ms, p95 16.76 and 16.79 ms). The stock baseline was 30.0 fps (median 33.34 ms). No red diagnostics appeared in the 60 fps run.

Remaining validation includes movement, combat, later scenes and iOS. Final Mac and iOS packages were skipped.

## Frame rate

`fps_target 60` selects the [ARM32 Level-5 interval](../../../docs/reference/frame-rate.md#level-5s-arm32-frame-interval). Use `DM_FPS_TARGET=30` for the original timing, including the 60 fps title sequence. Leave `present_interval` at `game`. Forcing display pacing alone doubled the speed of the fade into Motorville. A comparable part of that fade (mean 8-bit luma about 30 to 85) took 12 frames at stock 30 fps, 12 with display pacing alone and 24 with the engine at 60 fps.

The interval load matched once at main+0xb52b18 on 1.0.2 and main+0xa20790 on 1.0.0. Both translated selectors were exercised on Apple silicon with the timing byte on and off for all 65,536 halfword values. Only interval 2 changes, and only when enabled.

## Running

Use the Mac development command printed by `scripts/build_ipa_from_nsp.py --platform mac` with `DM_WINDOW=1`. The shader split needs libzstd with v0.4 support (tested with Homebrew zstd 1.6.0). The two graphics packs and four loose shaders yield 2,163 unique shaders, all compiled on Mac.

On first launch, review the license and privacy pages in the window. Each page enables A (J) after scrolling to the bottom. B (K) declines. Windowless runs cannot show the pages. While the web view has focus the game stops presenting frames, which can trigger the stall diagnostic.

Select New Game and confirm Normal with A. Skip the opening movies and the shop dialogue with Plus then X (Return then U), then press A through the two movement instructions.

## Found on this game

- [ARM32 vector bit tests](../../../docs/reference/rewriter.md#arm32-vector-bit-tests) at main+0xb512e8 during startup. The title and opening scenes also use VPMIN.F32, VMOV.16 and VRINTM.F32.
- [ARM and Thumb interworking](../../../docs/reference/rewriter.md#arm-and-thumb-interworking). 117 BLX sites call the Thumb function at main+0x15e82c. The translator found 3,032 Thumb instructions, including nine table branches.
- [Offline page footer buttons](../../../docs/reference/services.md#offline-page-footer-buttons) for consent and language selection.
- [VFS3 archives with PACK assets](../../../docs/reference/shaders.md#vfs3-archives-with-pack-assets) in `data.vfs`. The two packs contain 394 and 2,922 GLSLC records.
- [ARM32 movie callback mutex ownership](../../../docs/reference/services.md#arm32-movie-callback-mutex-ownership) during the opening movies.
- [Synchronous offline pages on ARM32](../../../docs/reference/services.md#synchronous-offline-pages-on-arm32) on the first license screen.
