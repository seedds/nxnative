# Ni no Kuni Wrath of the White Witch (`0100E5600D446000`)

Switch update 1.0.2 (v131072), SDK 9.3.1. The game uses the ARM32 build of the engine (`nino_ee_lumped.nss`), the multimedia module and NVN. The profile selects ahead-of-time AArch64 translation with `arch 32`. The base release (1.0.0) is also ARM32 and has not been tested.

## Mac status

On an Apple M4 Pro the development host played the opening movies and presented the title sequence at 1280 × 720 and 60.0 fps. The visible window accepted both offline pages and the next launch read the saved choice. New Game on Normal reached Motorville. After dismissing the movement tutorial, Oliver stood outside the shop at **30.0 fps** in two consecutive 300-frame windows (median 33.34 ms, p95 33.49 and 33.48 ms). The game sets present interval 2 at 60 Hz. No missing shaders, runtime instruction fallbacks or red diagnostics appeared in that run.

Remaining validation includes movement, combat, later scenes and iOS. Final Mac and iOS packages were skipped.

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
