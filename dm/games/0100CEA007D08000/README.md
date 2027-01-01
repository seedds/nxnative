# Crypt of the NecroDancer (`0100CEA007D08000`)

Switch update `4.2.1-b5668` (`v720896`), Brace Yourself Games / Vortex Buffer engine (`WOSApplication`, Lua, `WSP1` archives) with bgfx on Vulkan 1.1, Nintendo SDK `21.4.0`. The [game profile](game.tsv) loads `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk`; `subsdk1` (`NintendoSDK_OpenGL`) and `subsdk2` (`NintendoSDK_Vulkan`) stay unloaded because the host answers Vulkan directly.

All 17 SPIR-V shaders (11 bgfx built-in debug/clear shaders in `main` plus all 6 `*.spirv.bin` game shaders in `NecroDancer.wsp`: `array`, `default`, and `ycbcr` vertex/fragment pairs) are loaded before frame 1, captured at boot ([vk_capture.tsv](vk_capture.tsv)), and translated cleanly by `vk_shaders.py`.

## Mac bring-up and gameplay check

Verified on an Apple M4 Pro MacBook Pro (macOS 27.2, Xcode 27.2) in the Mac development host at 1920×1080 in a 2560×1440 drawable with `DM_AUDIO=1` and `DM_METAL_HUD=1`:

- **Boot, DLC, and video:** all three DLC packages mounted cleanly (`Synchrony` licence-only `0100CEA007D09001`, `Coldsteel` `0100CEA007D09002`, `Goldman` `0100CEA007D09003`), along with packed mods (`Patch v4.2.1`, `Amplified`, `CharacterSkins`, `Coldsteel`, `DynChar`, `Goldman`, `Synchrony`, `quirks`). The 1920×1080 H.264 intro movie decoded cleanly through VideoToolbox (average 1.52–2.72 ms/packet). Save creation and atomic commit succeeded (`clone + swap` ~461 µs).
- **Audio:** SDK 21 `nn::audio` renderer (`48000 Hz`, 240 samples/frame) ran at 0.01–0.02 ms mean / 0.05–0.08 ms max per 5 ms budget, with 0 underruns across 8,000 callbacks.
- **Gameplay:** reached the seizure warning, splash screen, intro video, title screen, latency calibration, pause menu, and tutorial dungeon room with crisp 1080p pixel-art rendering, animated torches/beat bars/heart, zero `[RED]` lines, zero skipped draws, and no extra SPIR-V shaders created beyond the 17 captured at boot.

## Frame rate and memory

Measured on Apple M4 Pro with audio and Metal HUD enabled:

- **Displayed FPS:** **59.6 fps** (1,200 presented frames over 20.12 s across latency calibration, pause menu, and tutorial dungeon gameplay; native 60 fps vsync pacing, 0 dropped frames, present pass GPU time p50 0.10–0.18 ms).
- **Memory footprint:** flat at **1,541–1,574 MB** (`IOAccelerator (graphics)` flat at **93 MB** across 18–42 s, 0 leaked buffers over 20 s) after fixing the `vkMapMemory` autorelease leak below. Before the fix, `IOAccelerator (graphics)` grew at ~6.5 MB/s (+60 regions/s, 515 → 711 MB in 30 s).

## Mac controls

Press `J` (`A`) or `K` (`B`) to advance past the seizure warning, intro video, and title screen; on first launch press `K` (`B`), `Up`, `J` (`A`), `Down`, `Down`, `J` (`A`) to skip latency calibration into the tutorial dungeon. Move on the beat with the arrow keys or D-pad; press `Enter` (`+`) for the pause menu / Skip Tutorial.

## Found on this game

- **Resolved: `IOAccelerator (graphics)` memory grew at ~6.5 MB/s (~60 `MTLBuffer` regions/s) during gameplay.** [Vulkan vkMapMemory leaks transient MTLBuffer allocations on guest threads](../../../docs/reference/rendering.md#vulkan-vkmapmemory-leaks-transient-mtlbuffer-allocations-on-guest-threads)

## Open

- Deeper dungeon zones, boss fights, DLC character runs, and save reload were not exercised in the brief Mac gameplay pass.
- Final Mac app (`--platform mac-app`) and iOS IPA builds were skipped per request; iOS device behavior remains unverified.
