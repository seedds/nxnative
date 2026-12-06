# Tomodachi Life: Living the Dream (`010051F0207B2000`)

Original Switch release with updates 1.0.2 (`v131072`, main `a1efe1b6…`) and 1.0.4 (`v262144`, main `b39fef37…`) over the base cartridge dump. The game uses Nintendo SDK 20.5.3, Nintendo EPD's sead, agl and gsys components, and NintendoWare G3d2, Ui2d and Vfx2. The host loads `main` and `sdk`.

## Memory and graphics

- The NPDM declares zero system resource. The game requests a 3.14 GB heap at startup, within the profile's 3.25 GB heap region.
- The game uses NVN 55.15, an upper-left origin and GL depth (`near = -w`). It creates a 1920 × 1080 swap chain.
- Most shaders come from the compressed `Shader`, `Lib`, `Effect` and `Layout` resources. The executable carries additional programs, including compute shaders whose code areas are referenced by relocated descriptors.
- The full Mac and iOS builds each translated 14,469 shaders with zero failures after the descriptor reader was fixed. The 1.0.4 build also splits 14,469 shaders, including the 10 keys that encode user-generated textures at save (see [User-generated textures](#user-generated-textures)).
- The iOS profile defaults to the full touchscreen controller. The island tutorial uses both sticks.

## Frame rate

The profile targets 60 fps. The game normally asks NVN to present every two refreshes, and its update clock advances by the same two ticks. Forcing one refresh only at NVN doubled game speed. Lowering the game's own minimum gave 60 fps at normal speed on the test Mac, but the native controller kept advancing one tick under injected present delays because it measured CPU time before present.

The game's interval controller now takes the [host's frame step](../../../docs/reference/frame-rate.md#a-fixed-frame-step-plays-in-slow-motion-on-a-slow-mac) and applies it through its existing interval store. The same value reaches the game's update clock, including when the host falls back to longer intervals. `DM_FPS_TARGET=0` selects the game's original controller. The rewrite finds the same function in 1.0.0 and 1.0.2 without a build ID or fixed module offset. Builds without a match keep the original pacing. The 1.0.4 profile keeps `fps_target 60`; its frame-step function does not match the patch, and three 300-frame island samples ran at 30.0 fps (frame time p50 34.70 ms, every interval two refreshes). A new match is needed for 60.

On the M4 Pro, version 1.0.2 held 59.7 fps over ten settled seconds on the island tutorial, up from 30.0 fps at the stock cap. Median on-screen intervals went from 33.33 to 16.67 ms. The signed Mac app advanced 30.00 s of game time in 30.00 s of wall time over 1,800 settled frames. An injected 25 ms delay before each present brought the output to 30.0 fps and the update clock took two ticks per frame, keeping pace with wall time. The 1.0.0 match was verified offline.

## User-generated textures

The face paint, food, cloth and other UGC textures are BC1 `Ugc/*.ugctex.zs` files encoded at save by 10 compute shaders in `main`. A build packed with a stale 14,455-shader map that lacks those keys writes a 28-byte, fully transparent `.ugctex`; the 3D Mii and the in-game item sample it as the paint mask and show nothing, while the `.canvas` and the thumbnail are correct. The save log names the keys as `[RED] shader … is not in the shader map` before the save commit. The 1.0.4 split finds 14,469 shaders including the encoder. Rebuilding with the current profile fixes new saves; an item already baked by the old build needs one open/save to rewrite its `.ugctex` (4303 bytes for the face paint test). No game code change. See the [reference entry](../../../docs/reference/shaders.md#ugc-textures-saved-empty-by-a-stale-shader-map).

## Mac verification

The initial port rendered the first-run clock and region screens and the interactive island tutorial in a window with the Metal HUD on an Apple M4 Pro with macOS 27.2.1 and Xcode 27.2 (27B52). The displayed clock matched the Mac's local time and the host recorded a save commit. At the stock cap, settled 300-frame samples on the island held 30 fps with 33.33 ms p99 on-screen intervals and about 2.4 GiB of process footprint.

The ad-hoc-signed Mac app passed signature verification, loaded its bundled shader library and M4 Pro pipeline archive, and reached the island in the same setup route. The app logged an initial audio underrun burst during concurrent IPA packing. The next three 2,000-callback samples recorded zero underruns, including on the island.

On the M4, the rebuilt 1.0.0 app (current 14,469-shader map) with the existing 1.0.0 save renders the saved face paint and the re-saved food and cloth items; its save writes `UgcFacePaint000.ugctex.zs` as 4303 bytes. The 1.0.4 app built from the base and the 1.0.4 update loads a native 1.0.4 save (the pre-work backup) through the island and resident screens; re-saving the face paint in that app wrote `UgcFacePaint000.ugctex.zs` as 4303 bytes (was 28) and the 3D Mii shows it. A save written by the 1.0.0 app does not load directly in 1.0.4: the loading screen hangs (1.0.1 hangs too); loading and saving it once in 1.0.2 makes a save that 1.0.4 loads, and 1.0.4 then writes the 1.0.4 `Player.sav` layout (1,325,368 bytes, header `+8` 0x7838; the 1.0.0 save is 1,325,148/0x7830).

J confirms a selection on the Mac keyboard and K goes back. WASD moves the cursor and Shift with the arrow keys moves the camera, equivalent to the controller's left and right sticks.

## iOS build

The unsigned IPA targets arm64 devices running iOS 26.0 or later. It includes the game image and iOS shader library. The 1.0.4 iOS build and device validation remain open.

## Found on this game

- [Control-first shader descriptors in main](../../../docs/reference/shaders.md#control-first-shader-descriptors-in-main).
- [The same texture attached at two colour slots](../../../docs/reference/rendering.md#the-same-texture-attached-at-two-colour-slots) (active-owner switching for `c0` = `c1` passes writing `c1` alone).
- Prior bring-up found a [jump-table register tracking error in 1.0.0](../../../docs/reference/rewriter.md#vector-registers-read-as-writes-of-the-jump-table-index) and an [adjustable clock snapshot crash](../../../docs/reference/services.md#steady-clock-clock-snapshots-and-user-clocks). Version 1.0.2 rewrites and reaches clock confirmation with the shared implementations.
- The island tutorial reaches the existing [Metal texture mip limit](../../../docs/reference/rendering.md#texture-fields-metal-refuses). A 128 × 256 texture requests 15 levels and the host keeps the nine that Metal supports. The captured island frame renders, with no visual comparison against the console for this texture.
- [A game restart reports a user clock change](../../../docs/reference/services.md#a-game-restart-reports-a-user-clock-change) (next-day and post-reboot launches on 1.0.4, reported in [PR #3713](https://github.com/seedds/nxnative/pull/3713)).
- [UGC textures saved empty by a stale shader map](../../../docs/reference/shaders.md#ugc-textures-saved-empty-by-a-stale-shader-map): face paint and custom items stayed invisible until the app was rebuilt with the 14,469-shader map and each already-baked item was saved once.

## Open

- Direct 1.0.0 -> 1.0.4 save migration hangs on the loading screen; 1.0.2 is the working bridge (1.0.1 hangs at the same loader). The 1.0.4 frame-step match (30 fps today) and iOS build remain open.
- Standalone 1.0.0 startup, Mii creation and later gameplay, and iOS device validation remain open.
