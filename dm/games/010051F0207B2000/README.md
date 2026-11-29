# Tomodachi Life: Living the Dream (`010051F0207B2000`)

Original Switch release with update 1.0.2 (`v131072`) over the base cartridge dump. The game uses Nintendo SDK 20.5.3, Nintendo EPD's sead, agl and gsys components, and NintendoWare G3d2, Ui2d and Vfx2. The host loads `main` and `sdk`.

## Memory and graphics

- The NPDM declares zero system resource. The game requests a 3.14 GB heap at startup, within the profile's 3.25 GB heap region.
- The game uses NVN 55.15, an upper-left origin and GL depth (`near = -w`). It creates a 1920 × 1080 swap chain and changes the present interval to two refreshes at 60 Hz.
- Most shaders come from the compressed `Shader`, `Lib`, `Effect` and `Layout` resources. The executable carries additional programs, including compute shaders whose code areas are referenced by relocated descriptors.
- The full Mac and iOS builds each translated 14,469 shaders with zero failures after the descriptor reader was fixed.
- The iOS profile defaults to the full touchscreen controller. The island tutorial uses both sticks.

## Mac verification

On an Apple M4 Pro with macOS 27.2.1 and Xcode 27.2 (27B52), the game rendered the first-run clock and region screens and the interactive island tutorial in a window with the Metal HUD. The displayed clock matched the Mac's local time and the host recorded a save commit. Settled 300-frame samples on the island held 30 fps with 33.33 ms p99 on-screen intervals and about 2.4 GiB of process footprint.

The ad-hoc-signed Mac app passed signature verification, loaded its bundled shader library and M4 Pro pipeline archive, and reached the island in the same setup route. The app logged an initial audio underrun burst during concurrent IPA packing. The next three 2,000-callback samples recorded zero underruns, including on the island.

J confirms a selection on the Mac keyboard and K goes back. WASD moves the cursor and Shift with the arrow keys moves the camera, equivalent to the controller's left and right sticks.

## iOS build

The unsigned IPA targets arm64 devices running iOS 26.0 or later. It includes the game image and iOS shader library.

## Found on this game

- [Control-first shader descriptors in main](../../../docs/reference/shaders.md#control-first-shader-descriptors-in-main).
- Prior bring-up found a [jump-table register tracking error in 1.0.0](../../../docs/reference/rewriter.md#vector-registers-read-as-writes-of-the-jump-table-index) and an [adjustable clock snapshot crash](../../../docs/reference/services.md#steady-clock-clock-snapshots-and-user-clocks). Version 1.0.2 rewrites and reaches clock confirmation with the shared implementations.
- The island tutorial reaches the existing [Metal texture mip limit](../../../docs/reference/rendering.md#texture-fields-metal-refuses). A 128 × 256 texture requests 15 levels and the host keeps the nine that Metal supports. The captured island frame renders, with no visual comparison against the console for this texture.

## Open

- Standalone 1.0.0 startup, Mii creation and later gameplay, and iOS device validation remain open.
