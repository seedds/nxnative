# Plants vs. Zombies: Battle for Neighborville (`0100C56010FD8000`)

Update 1.0.4 (`v262144`) uses SDK 10.4.0 and NVN. The build information NRO identifies Frostbite 2018.2. The profile registers the update only. The supplied add-on is a licence with no game content.

## Memory

The NPDM requests 16 MiB of system resource and the game sets a heap of about 0.02 GiB. Three 2 GiB reservations from `main+0x359b20` contribute to a peak above alias +10 GiB during startup. The Mac test used the profile's 16 GiB alias region. Mappings reached alias +10.53 GiB in Town Center. A phone would need extended virtual addressing. No iOS build or device test was made.

## Found on this game

- [Split exclusive windows](../../../docs/reference/rewriter.md#split-exclusive-windows-across-an-unconditional-branch) resolved the rewrite failure without a game cut.
- [Frostbite superbundles](../../../docs/reference/shaders.md#compiledbytecode-resources-in-frostbite-superbundles) yielded 50,552 stored bytecode resources and 22,863 shader keys. The game selects zero near depth.
- [Maxwell pixel coverage](../../../docs/reference/shaders.md#maxwell-pixel-coverage-mask) restored the title background. Pixel shader `97e1af0835e4a8e9` was one of the shaders that discarded every fragment.
- [Recording missing shaders](../../../docs/reference/packing.md#recording-missing-shader-keys-stalled-replay) blocked queue replay during partial-library runs.

## Mac testing

Press Y (I on the Mac keyboard) for Play Offline. On first launch the game presents the EA User Agreement. Use A (J) to advance Major Sweetie's dialogue, choose Single Player Adventure and launch Sundrop Hills. The Mac development host reached Town Center as Peashooter with health, abilities and the “Report to Major Sweetie” objective visible. Testing covered standing still at spawn.

The game sets present interval 2. The host's optional Frostbite frame-rate override cannot locate the settings fields in this version. The profile keeps native pacing. Testing used partial Mac shaders. The full shader library and final packages were not built.

Reloading the save brought Peashooter to Giddy Park after Major Sweetie's welcome. On an Apple M6 running macOS 27.2.1 (1920 × 1080 game image, 1280 × 720 drawable), the following samples include first-use stalls. FPS measures submitted frames (`@frame_ms`). Metal returned no display timestamps.

| Scene | Frames | FPS | Median ms | 95th percentile ms |
|---|---|---:|---:|---:|
| Animated title | 350–1099 | 29.0 | 33.33 | 33.73 |
| Sundrop Hills, first spawn before the lock change | 4500–4949 | 27.9 | 33.33 | 33.85 |
| Sundrop Hills, first spawn after the lock change | 3600–4049 | 29.9 | 33.31 | 33.79 |
| Giddy Park, reload | 3240–3689 | 29.7 | 33.34 | 33.99 |
| Giddy Park, repeat | 2250–2699 | 29.0 | 33.33 | 34.18 |

Sundrop Hills frame 4529 took 664 ms. Submission took 653 ms wall time and 2.8 ms CPU, with 11.7 ms GPU time and no new pipelines, libraries or uploads. It coincided with missing pixel shader `c9886ef42c1fbea1`. There was no stack sample for that frame. The likely cause is the same wait reproduced on nearby shaders when replaying a copy of the pre-spawn save with the original 1,633-shader library and startup pipeline cache. Two frames of 186 and 190 ms spent 164 and 174 ms in `want_note` waiting for background writes of 166 and 176 ms.

After the lock change, four duplicate reports on the replay thread finished in under 1 µs each during a 43.7 ms write. The slowest frame of the spawn sample took 67 ms. First-use pipeline builds varied between runs, so the FPS difference includes that variation. A later 168 ms frame spent 164 ms on pipelines and libraries. A 234 ms frame on the Giddy Park repeat spent 221 ms there. These measurements cover partial libraries and idle play only.
