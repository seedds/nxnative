# Risk of Rain (`0100AAA00ACBE000`)

Switch update 1.0.3 (`v196608`) uses Nintendo SDK 4.5.0 and NVN. The Mac development build booted from a fresh save, reached survivor selection and started a Commando run in Dried Lake. The game committed a save, and the audio output reported zero underruns in its first 8,000 device callbacks.

## What it needs

- [`game.tsv`](game.tsv) registers the update and its three modules, `main`, the SDK's GLSLC module `subsdk0`, and `sdk`. The NPDM declares zero system resource, so the SDK took a 3.14 GB heap within the 3.25 GB heap region.
- The four `nx/*.nvn` files supply [five shaders](shader_map.tsv), one vertex and four pixel. The standard splitter and Mac shader build handled all five, and the registered tables match the split byte for byte.
- The game uses the existing SDK 4 and NVN paths.

## Frame rate

On an Apple M6 with macOS 27.2.1 and a 60 Hz window, the game submitted **60.0 fps** over 12.5 seconds standing still in Dried Lake. Median frame time was **16.67 ms** (p95 **16.86 ms**). The display link scheduled 60.0 fps in the same interval. The compositor returned no actual presentation timestamps in this session. All verification screenshots were taken after the measurement window.

On the Mac keyboard, use J (A) to advance through the intro and menus, then Return (+) to start from survivor selection. The test used `DM_KEYS=f480:A~f12,f660:A~f12,f780:A~f12,f960:Plus~f12` from a fresh save.

## Open

- Some direct swapchain screenshots contained black tiles or came out fully black. With the display link disabled, all 14 direct captures in the first stage were clean. With the default display link and `DM_NVN_SHOT_OUT=960x540`, which draws through the present pass before readback, all 14 captures were also clean. The exact cause of the raw capture artifact is open. The visible window could not be captured independently in this session.
- The base NSP without the update, later stages, co-op and iOS gameplay await verification.
