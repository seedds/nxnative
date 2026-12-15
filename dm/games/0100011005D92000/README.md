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

The game sets a two-tick interval at 60 Hz with a 1280 × 720 swap chain and drawable. The unmodified development host recorded 30.0 fps at the title (300 intervals in 10.00 s) and 29.9 fps in the Episode 1 opening (frames 4,150–4,390, 240 intervals in 8.03 s). In the opening, frame time was 33.33 ms median, 33.41 ms at p95 and 57.81 ms maximum. These are NVN present calls measured with `DM_NVN_TSV` (`@call_ms`). Metal returned no usable on-screen timestamps.

## Open

Interactive action sequences, later episodes, save resumption, Shadows Edition, online services and base-only play remain untested. Final Mac and iOS packaging and iPhone testing were skipped.
