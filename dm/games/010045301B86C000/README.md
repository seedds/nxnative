# Romancing SaGa 2: Revenge of the Seven (`010045301B86C000`)

Update 1.1.0 (`v196608`) over the base cartridge. Unreal Engine 4.27, Nintendo SDK 16.2.6 and NVN 55.15. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. RomFS has IoStore containers, two paks and Bink 2 movies. The supplied add-on is reported and mounted as DLC index 1.

## Memory and graphics

- The NPDM declares 100 MiB of system resource. The game requests a 62 GiB engine region on startup. In a Mac probe with `DM_ALIAS_SIZE=0x118000000`, the existing Unreal rules gave it 4.06 GiB and ran `FMallocBinned3` on a host malloc zone. The probe reached frame 300 and ran for the full 18 seconds. The [engine region](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options), [allocator replacement](../../../docs/reference/memory.md#unreals-fmallocbinned3-replaced-by-the-host-allocator) and [SDK node-area rule](../../../docs/reference/memory.md#the-sdks-address-region-node-area) apply by engine or SDK code.
- The game selects near-zero depth and an upper-left origin. Its default present interval is two refreshes at 60 Hz.
- The [shared LZ4 shader reader](../../../docs/reference/shaders.md#unreal-engine-427-shader-code-archives-lz4) decoded 28,391 entries from the global and two material archives. The split yielded 26,811 unique shaders: 5,740 vertex, 19,706 pixel, 1,362 compute and three geometry. The full Mac build reported 26,811 ready and zero lost accesses with Xcode 27.2 (27B52), Metal 32023.922.

## Mac verification

- On an Apple M6 with macOS 27.2.1, the full shader library rendered the opening movie, title, brightness and difficulty menus, character selection and the minstrel's tavern scene with the Metal HUD enabled. The six-channel AudioOut and both AudioRenderer streams opened real output. The first-area run reported intermittent underruns, with none in the last two 2,000-callback samples for each stream.
- The opening movie held 30.0 fps over a 300-frame settled sample, with a 33.36 ms median and 34.48 ms p95 frame time. Open a window with `scripts/build_ipa_from_nsp.py <game folder> -k <prod.keys> --platform mac` and add `DM_METAL_HUD=1` to the run command it prints. A confirms the autosave notice and advances the character setup.
- Keep the window focused through name entry. In a backgrounded scripted run the game displayed the name but stayed at that screen. A foreground scripted run with `DM_FOCUS_KEEP=1` and the keyboard applet held open for 700 ms logged both applet focus transitions and advanced to the tavern.
- A second foreground run with the iPhone-sized address layout advanced through the opening dialogue to Sealed Cave – Outer Depths, rendered the first controllable scene and wrote an autosave. The 300 frames after reaching the cave had a 33.43 ms median and 37.45 ms p95 frame time, with a 3,327 MiB process footprint. The run had no runtime `[RED]` lines.
- The ad-hoc signed Mac app passed signature verification and reloaded a copy of that autosave in the cave with the HUD enabled. It used the bundled shader library and opened the `applegpu_g18g` pipeline archive.

## iOS build

Xcode 27.2 built an unsigned arm64 IPA for iOS 26.0 or later. All 26,811 shader entries were ready. The archive contains the executable, RomFS, iOS shader library and DLC image, and all members passed the archive integrity check.

## Open

- Combat, later areas, standalone base-game startup and play on an iPhone remain to be checked.
