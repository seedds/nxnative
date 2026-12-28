# Tetris Forever (`0100FAA020246000`)

Switch update 1.0.7 (`v458752`), SDK 21.4.2. Digital Eclipse's Bakesale Engine draws with NVN and uses NintendoSDK_movie for WebM playback.

On an Apple M6 with macOS 27.2.1 and Xcode 27.2 (27B52), the development build displayed the opening movies, the first timeline chapter, the game library and Tetris Time Warp. A standing check reached the live Time Warp Score Attack board and paused it with Plus. Median frame time in the menu and around the board was 16.67 ms. The stereo 48 kHz output reported no underruns during the check. Host-reported resident memory settled near 1.5 GiB with roughly 1 GiB of Metal allocations in Time Warp.

## What it needs

| Setting | Why |
|---|---|
| `modules main subsdk0 subsdk2 sdk` | `subsdk0` is NintendoSDK_movie and `subsdk2` is GLSLC. The packer recognises the NVN renderer from its imports and GLSLC sources, and excludes the unused `subsdk1` OpenGL driver. |
| `sys_resource 0x0` and the standard non-VA memory partition | The NPDM declares no system resource. The game requests 3.14 GiB at boot, within the 3.25 GiB heap region. |

The game compiles GLSL with its own compiler (GLSLC API 17.24, GPU code version 1.16). Its RomFS has 22 RIFF `SHDR` shader files with `gl43` GLSL chunks. The [standard boot capture](../../../docs/reference/shaders.md#built-in-shaders-compiled-with-the-games-own-glslc) recorded 20 distinct GLSLC outputs and all 40 resulting stages translated for the Mac. The run through the Time Warp board recorded the same 20 outputs and reported no missing shaders. The profile uses the shared host and rewriter with no game-specific code patches.

## Mac route

From a fresh save, wait through or advance the opening with A. Open the first chapter with A, then use Y to open the game library. Select Tetris Time Warp, then Single Player, Time Warp Score Attack and Start with A. Plus pauses the board.

## Open

- One Mac run stopped in the timeline after the window was covered and uncovered. A one-second `nvnSyncWait` on a deferred acquire expired, and the game logged `gfx_ngfx.cpp:863:Sync() failed`. The failure did not recur during three 1.4-second cover cycles at boot, twelve shorter cycles in Time Warp, or a separate forced two-second display-link stall during boot. The cause of the original timeout remains unknown. In a test, the same call [ran out whenever the display link stayed silent](../../../docs/reference/frame-rate.md#a-finite-nvnsyncwait-runs-out-while-the-display-link-is-silent), which is fixed; that does not explain why the forced stall at boot passed, and the timeline has not been run again since.
- The base version by itself, other games in the collection, other play modes, and iOS remain untested. Final Mac and iOS packages were skipped.
