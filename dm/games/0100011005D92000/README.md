# Batman: The Telltale Series (`0100011005D92000`)

Update 1.0.4 (`v196608`) over the base game (`v0`) uses Telltale Tool, Nintendo SDK 8.2.1, NVN and FMOD. The host loads `main` and `sdk`. The NPDM declares no system resource. The shared rewriter matches the SDK's address region functions and makes no game-specific cuts in `main`.

## Shaders

The [Telltale effect pack reader](../../../docs/reference/shaders.md#telltale-effect-packs-in-ttarch2-archives) found 62,727 unique shaders across the merged RomFS. The map takes 60,687 from `BM_nx_Shaders_mem.ttarch2` and 2,040 from `BAT_nx_ShadersNoirPatch.ttarch2`. All 337 vertex and 889 pixel shader keys referenced by the existing 1,881 render pipelines match the map and their stages.

The Mac development build compiled all 6,372 vertex and 56,355 pixel shaders with chain `66275447bbe9`. The pipeline prebuild reported zero failures. At boot the host prepared all 1,881 pipelines in 215 ms from the archive.

## Mac validation

On December 15, 2026, the development host ran on an Apple M6 with macOS 27.2.1 (`26B131`) and Xcode 27.2 (`27B52`). The game requested a 3.14 GiB heap in the standard 3.25 GiB heap region. The windowed run with audio and the Metal HUD enabled reached the Gotham skyline in Episode 1 and wrote a slot 1 autosave. No crash or missing shader was logged.

From a fresh save, press A at the title screen, wait for the menu, then choose **Play Classic Edition** and **Start Episode 1**. Confirm the brightness setting and select a Bat-Tech color. The test used the default brightness and blue.

Two startup diagnostics were checked in a second run.

- **Color clear.** The only red line was `[RED] color clear target 1 invalid`. On each of the first two frames, the game binds one color target and a depth target, then clears color slots 0 through 3 on the same command buffer (return addresses `main+0x686c`, `+0x68a8`, `+0x68e4`, `+0x6920`). The host clears slot 0 and ignores the three unbound slots. No image defect was apparent.
- **Audio.** The first run logged 98 underruns in the initial ten seconds and zero in all later reports. The diagnostic run counted all 122 of its underruns before the first nonzero PCM block (buffer 280, counting from zero). The initial queue emptied while the game was supplying silence.

## Frame rate

The game requests two display ticks per frame at 60 Hz. The profile uses [display pacing](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode) with `fps_target 60` to present every tick by default. The launcher's **Frame rate** setting also offers 30 fps. The timing check applies to Batman. Neither the SDK version nor the Telltale archive format establishes how other games advance their simulation. No build-specific patch is needed.

On the M6 above at 1280 × 720, the title screen went from 30.0 to 60.0 fps. The first 8.03 s of Classic Edition's Gotham opening went from 29.9 fps (240 intervals) to 59.8 fps (480 intervals). These measurements use NVN present calls (`DM_NVN_TSV`, `@call_ms`). Metal returned no usable on-screen timestamps.

The opening kept its speed. Matching scene transitions by draw count, the intro (630 then 628 draws per frame) took 14.00 s at both rates, spanning 417 and 840 frame intervals respectively. The first Gotham camera move (from the 262-draw sequence to the 302-draw sequence) took 5.48 s at 30 fps and 5.44 s at 60 fps.

Three 60 fps runs reached City Hall. The trial with environment overrides averaged 59.8 fps over 16.33 s. The first run with the rebuilt profile averaged 31.3 fps over 27.36 s, including an 8.81 s frame with 8.70 s in pipeline preparation. Two Metal residency commits exceeded 300 ms and audio callbacks stopped twice. The host reported 9,086 MB wired and 5,942 MB compressed on the 16 GB Mac near the stall. Its cause is unconfirmed.

Repeating the same route with the same profile and a fresh save averaged 59.6 fps over 26.09 s (frames 5,345–6,899, median 16.67 ms, p95 16.85 ms, maximum 77.54 ms). The long stall and audio interruptions did not recur. Frames 6,900–6,903 were captured separately and all four pictures differed.

## Open

Interactive action sequences, later episodes, save resumption, Shadows Edition, online services and base-only play remain untested. Final Mac and iOS packaging and iPhone testing were skipped.

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports **60 fps** on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main` (title, menu or intro only; gameplay remains untested).
