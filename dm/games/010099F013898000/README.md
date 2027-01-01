# World War Z (`010099F013898000`)

The Switch 1.0.8 update (`v458752`) uses Saber Interactive's engine, Havok, FMOD, NVN and Nintendo SDK 10.4.1. The host loads `main`, `subsdk0` (GLSLC) and `sdk`. The rewriter collects both registered RomFS modules, `hydra5-NX64.nro` and `wwz_server_dllRetail.nro`. Both loaded during the Mac boot check.

## Profile

The NPDM declares 32 MiB of system resource. During the 15-second Mac address check, StandardAllocator requested 8 GiB at `main+0xca0ce0` and mapped 26.25 MiB. Later reservations needed 3.17 GiB. The profile limits that allocator's reservation to 896 MiB to fit the 4.375 GiB alias region. The game sets NVN depth to near = 0.

The shader split reads 47 indexed caches from `preload/paks/client/initial.pak`. The 30-second capture boot produced no new GLSLC output. All 87 shader keys it submitted were in the offline map.

## Found on this game

- [Saber's shader caches in padded ZIP archives](../../../docs/reference/shaders.md#sabers-shader-caches-in-padded-zip-archives)
- [Numeric IPv4 host entries offline](../../../docs/reference/services.md#numeric-ipv4-host-entries-offline)
- [Saber visibility tests race compaction](../../../docs/reference/rendering.md#saber-visibility-tests-race-compaction)

## Offline campaign

**Resolved.** The embedded server parses `ipv4://0.0.0.0:48800-48999` at `nro1+0xc861a8`. Previously this failed before socket creation. The main thread then waited for a server-ready event and the lobby stayed on “Starting game”. The local server now starts with guest networking off.

**Resolved.** Before the visibility fix, a menu could alternate between 159 and 94 draws on consecutive frames. The rooftop could lose all the buildings. The pass dump shows `04297aa0af6238f5` writing the 786,432-byte buffer that `1d99e30a83222abc` immediately reads. The function matcher found the call at `main+0x1c88030` in the visibility pass at `main+0x1c87b78`. The inserted barrier covers both the static and dynamic object lists.

**Resolved on the Mac in this scene.** With only that barrier, a teammate still disappeared for one frame twice after control passed to the player on the rooftop. Draw counts fell from 566 to 515 and from 563 to 516. The earlier clear (`cb6b5be14c70bb1a` at `main+0x1c87f84`) and the first atomic ORs (`5aacbcbde96baac9`) use the same visibility buffer. In alternating 120-frame intervals, six isolated drops of 24–33 draws occurred in 960 frames without ordering the clear and none in 960 frames with it. With both barriers in the rewritten game and diagnostic overrides off, a scan of 1,260 consecutive frames starting at the transition to player control found no single-frame character disappearances. The game selected a different playable character for that run.

## Frame rate

The default is 60 fps. Choose 30 fps in the launcher's **Frame rate** setting or set `DM_FPS_TARGET=30` for the original rate. The game asks NVN for two ticks per frame on a 60 Hz clock. The profile uses [shared NVN display pacing](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode) to present every tick at 60 or every other tick at 30. These settings also apply to derived profiles. They require no executable patch.

In 1.0.8 the update loop at `main+0x14ca198` subtracts the previous system tick from `nn::os::GetSystemTick()` and divides by the tick frequency. It applies the game's time scale, smoothing and limits before storing the step at `main+0x14ca6a0` and adding it to the game clock at `main+0x14ca6c4`.

On the New York rooftop, the M6 Mac rendered 600 frames at the default and 300 with the 30 fps option over matching 10-second windows without screenshots. Metal recorded 599 and 300 displayed frames respectively. Over 10.001 seconds of real time the game clock advanced 10.000 seconds at 60 fps and 10.004 seconds at 30 fps. A separate burst of 60 consecutive captures at the new default showed 60 distinct frames. These are standing-still results. Loading and first-time pipeline creation still cause pauses.

## Mac validation

The Mac development build on Apple M6 (macOS 27.2.1, Xcode 27.2) compiled all 44,040 shader stages with no unresolved bindings.

On first launch, Saber's licence agreement and the separate privacy agreement are required for offline play. The test used an isolated save. Press A at the title, wait for the connection attempt to finish, dismiss the offline notice with B, then select Campaign → Offline → Episode 1 New York → Descent → Ready.

At the original 30 fps cap on the M6 Mac, the 1280 × 720 licence screen ran at 30.0 fps. The game joined the local server, played the opening sequence and reached “Find a way down” with the city, rooftop, teammates and HUD visible. Consecutive captures of the main menu, lobby and rooftop no longer showed the alternating disappearance. Standing still on the rooftop, the host measured 540 frames over 18 seconds without screenshots (30.0 fps, median 33.33 ms, 95th percentile 33.39 ms, median GPU time 11.66 ms). Including screenshot captures, the 30-second window averaged 29.9 fps (896 frames).

With both visibility barriers, the host again rendered 540 frames in 18 seconds. That capture run lacked usable display timestamps. A separate run placed the previously missing teammate under player control. She remained visible in samples at the handoff. Metal recorded 360 displayed frames in 12 seconds without screenshots on the rooftop (30.0 fps, 95th percentile display interval 33.33 ms, no drops).

## Open

- One run paused four times for 6.4–10.5 seconds around the title screen, then reached gameplay. The same frames took at most 34.1 ms in five other runs, including one with both barriers. The cause is unknown.
- Combat, later levels, the base release, DLC, online play and iPhone behaviour are untested. Final Mac and iOS packaging was skipped.
