# The World Ends with You -Final Remix- (`0100C1500B82E000`)

Base release 1.0.0 (`v0`), Nintendo SDK 4.4.1. Unity 2017.2.1p3 IL2CPP uses NVN (device API 53.313). The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie), and `sdk`.

## What it needs

| Setting | Why |
|---|---|
| `op_mode handheld`, `pad_layout touch` | Handheld mode uses the touch screen. The Mac maps clicks and drags in the window to touch, and the iOS virtual gamepad defaults to the Tap layout. |
| `depth_mode zero` | The game selects near-zero depth at NVN initialization. The profile gives the offline pipeline builder the same convention. |
| `sys_resource 0x0` | The NPDM declares no system resource. The game requests a 3.14 GiB heap in the standard 4 GiB layout. |

The shader split reads the Unity assets and programs in `main`. All 470 shaders (232 vertex, 226 pixel, 12 compute) compiled for the Mac development host.

## Mac verification

On an Apple M6 with macOS 27.2.1 and Xcode 27.2, the development host booted to the title, committed a fresh save, and accepted taps through the first-run tips, **New Game**, and the opening Shibuya dialogue. The opening movies produced video and audio. The observed median frame time was 16.67 ms at the title. The game uses present interval 1 and crops its 1920 × 1080 swapchain to 1280 × 720 in handheld mode. The run logged no `[RED]` lines.

To start, click **TAP: NEXT**, advance the first-run tips with the lower-right arrow and **OK**, and select **New Game**. Keep the controller mode on handheld for mouse input.

## Open

- Extended gameplay, docked Joy-Con and co-op controls, and reloading saves.
- Standalone Mac packaging and iOS build and device testing.
