# ENDER MAGNOLIA: Bloom in the Mist (`0100EF901E552000`)

Switch update 1.1.1 (`v393216`) uses Unreal Engine 5.4.4, FMOD audio and NVN 55.15 from Nintendo SDK 18.3.1. The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## Build and boot

The NSP script decoded 25,927 shader records from the four Oodle-compressed IoStore libraries and built all 21,494 unique stages for the Mac. The game selects the near-zero NVN depth mode. The profile uses the same mode for pipeline prebuilds.

The NPDM declares 80 MiB of system resource. The first 15 seconds in `nnMain` mapped 247 MiB within the first 332 MiB of Unreal's 62 GiB address region. The shared Unreal rules route FMallocBinned3 through the host allocator and would size the engine region to 4.06 GiB under the profile's iPhone layout. [Unreal's engine address region](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options)

## Found on this game

- The host rejected vertex shader `7744cdde154fd37b` on starting a new game. All 350 vertex shaders that use these buffer-texture arrays read the separate texture slots 0–10 and sampler slots 0–3 in `c2`. The profile enables `tex_dyn_slots` to bind those arrays through the host's existing slot mapping. The retest used that shader in the opening without a reflection error. [Texture slots picked at run time](../../../docs/reference/shaders.md#texture-slots-picked-at-run-time)

## Mac testing

The development host reached the title, played the intro, created a save and reached player control in the first room. The retest exited cleanly with audio enabled and no missing shaders or `[RED]` lines. It used an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2 build 27B52), a 60 Hz display, a 1920×1080 game output, and a window with the Metal HUD. The game uses its original frame pacing.

| Scene | Sample | On-screen FPS |
| --- | ---: | ---: |
| Title screen | 6.63 s | 59.7 |
| First playable room, standing still | 10.00 s | 60.0 |

The base version, later areas, combat, save reload and iOS remain unverified. Final Mac and iOS packages were skipped.

## Running on the Mac

Use `--platform mac` with the NSP script and run the command it prints. Confirm the language, choose Start and an empty slot, select New Game, then press A through the dialogue after the intro. [NSP build script](../../../scripts/build_ipa_from_nsp.py)

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports **60 fps** on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main` (title, menu or intro only; gameplay remains untested).
