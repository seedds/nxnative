# EA SPORTS FC 26 (`01004FF021942000`)

Update 1.8b.4f9e (`v1835008`), Frostbite 2024.1.2, Nintendo SDK 19.3.3, and NVN. The host loads `main`, `sdk`, and `Engine.Render.Core2.PlatformNvn.nro`, which the NSP script collects from the RomFS. The host mounted the supplied add-on at index 2.

## Memory

The NPDM declares 6 MiB of system resource. The boot asks for a 1.24 GiB heap. The existing SDK-wide address-region rule shrinks the node area for compact layouts. The match on the Mac's full-size alias layout, with that rule enabled for measurement, reached +4.01 GiB. The profile reserves 4.5 GiB of alias space for headroom and retains the measured 1.25 GiB heap region. A headless Mac boot with that layout and pipeline archive writes disabled passed 300 frames without red lines. The 6.25 GiB guest block exceeds the ordinary iOS reservation limit. Compact-layout match play and the iOS reservation remain unverified. [The SDK's address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area)

## Graphics

The shared Frostbite reader extracts `CompiledBytecode` resources from the `Data` and `Patch` superbundles and decodes them with the game's Oodle decoder. Eight shader keys missing from a diagnostic boot matched the packaged shaders after excluding the GLSLC compile metadata at `0x7d0+0x18`. The renderer shares control sections across those metadata variants. Applying the same range when splitting and at runtime reduced the map from 11,240 to 9,710 keys. All 9,710 Mac shader libraries built, and the pipeline prebuild reported zero failures. The game sets the NVN near plane to zero, which the profile also selects for prebuild. [Frostbite superbundles](../../../docs/reference/shaders.md#compiledbytecode-resources-in-frostbite-superbundles) · [Shared control sections](../../../docs/reference/shaders.md#control-sections-shared-among-shaders-that-differ-only-in-their-compile-information)

## Frame rate

The profile defaults to 60 FPS through the shared Frostbite timing path. The host discovers `SimulationTimeSettings` and the frame regulator from Frostbite's reflected names and code structure. The engine's interval readback remains native, and the host presents at the engine target it can apply. `DM_FPS_TARGET=0` restores native 30 FPS pacing. [Frostbite's simulation rate](../../../docs/reference/frame-rate.md#frostbites-simulation-rate-found-by-name)

In 15-second samples of Atlanta United vs. Orlando City at Mercedes-Benz Stadium on an Apple M6 Mac mini (macOS 27.2.1, 1920 × 1080 game render, 2560 × 1440 drawable), the stock port submitted 30.0 FPS and displayed 27.7 FPS. With the new profile default, it submitted 59.3 FPS and displayed 58.5 FPS. Median submission interval went from 33.27 ms to 16.68 ms. The 60 FPS match clock advanced from 1:31 to 2:19 in 6.44 real seconds, consistent with the six-minute half, and the player confirmed the speed felt right. Both runs used the same development shader chain. The stock override also restored 30.0 submitted FPS in the title menu.

## Mac testing

On 2026-12-08, the Mac development build (Xcode 27.2) reached the title and an offline Kick Off match with the Metal HUD. Play reached 21:46 on the match clock between Atlanta United and Orlando City with zero red lines or crashes. The audio device recorded underruns, including 338 ms of padding during one 2,000-callback batch. A full match, the add-on's content, and iOS hardware remain unverified. Final Mac app and iOS IPA packaging were skipped.

## iPhone playtest

- **iPhone 17 Pro Max (iOS 27.2.1), 2026-12-21:** 1.8b.4f9e (`v1835008`) on commit `26f4b039faad`, chain `03ac5fcb11a4`, prepared with `--prepare-xcode --romfs separate` and installed from Xcode with the Increased Memory Limit entitlement. 37.8 GB `romfs.img`, default settings (`DM_FPS_TARGET=60`, docked, 1920 × 1080), Pro Controller over Bluetooth.
- Booted to the menu and played a full Kick Off match (corners, penalties, free kicks) in a 35-minute session with no `[RED]` line or crash. 107,043 frames shown, 99.7% at the hold interval, 537 dropped, most of them beside the 498 pipelines compiled during play. Frame time p99 per 300-frame window 16.67 ms at the median; GPU p50 12.4 ms, p95 14.0 ms.
- Memory: the alias region expanded from 4.50 GB to 16.00 GB and was mapped up to +4.26 GB; footprint peaked at 3,734 MiB. This settles the iOS reservation left open under [Memory](#memory).
- Thermal state reached 2 after 640 s and stayed there for most of the session (plugged in over USB). CPU energy 1.75 W at the median.
- Audio: four batches with underruns after startup (70 to 129 underruns, 340 to 641 ms padded each), heard as light crackling in the half-time menu.
- Not checked: battery use, handheld mode, touch controls, the add-on content.

## LAN play

- **iPhone 17 Pro Max and MacBook Air M5 (macOS 27.2) on the same Wi-Fi, 2026-12-21:** with `DM_NETWORK=lan` on both, the game's local wireless mode found the other device, the phone joined the Mac's room (`ldn: connected to …:11452 (2/2 nodes)`) and a match was played, each device controlling its own side, with no `[RED]` line on either. iPhone: 61,771 frames, 99.94% at the hold interval. Mac: 39,152 frames, 99.66%.
- **Both devices need different users.** With User 1 on both, the session connected but both devices controlled the same player. User 1 has the same UID on every install. Selecting User 2 on one device (`DM_USER=2`, registered in `save.users`) fixed it.
- The game showed its poor-connection warning throughout the match. Play looked in sync on both screens. Neither log has a network error, so the cause is open.
