# Cave Story+ (`0100B7D0022EE000`)

The [profile](game.tsv) registers Switch update 1.3 (`v196608`) over the base game. The native C++ game uses NVN with Nintendo SDK 11.4.3. The standard rewriter handles all four modules without game-specific patches.

## Profile and shaders

The NPDM declares no system resource memory. Startup takes a 3.14 GiB heap in the 3.25 GiB heap region. The game imports GLSLC from `subsdk0` and the SDK movie library from `subsdk1`.

The packer's normal boot capture collects all seven GLSLC outputs from the sources in `main`. All three vertex and four pixel shaders compiled for Mac on chain `52ce8b6964cb`. The opening dialogue and Start Point runs recorded identical sets of seven render pipelines. The Mac prebuild tool built all seven from the [prewarm list](pso_manifest.tsv.gz) in 0.8 seconds.

## On the Mac

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`. Use **A** (Mac **J**) to confirm a new slot. On the difficulty screen leave **Original** selected, press **Down** to highlight **Start Game**, then confirm **Single Player** and advance the dialogue. From a fresh save the following input reached Start Point by frame 2,470.

```sh
export DM_KEYS='f180:A,f330:A,f470:A,f610:A,f750:A,f890:Down,f950:A,f1070:A,f1190:A,f1320:A*42/27'
```

On Apple M6 with macOS 27.2.1, the development host ran at 1920 × 1080 with audio and the Metal HUD enabled. Standing still in Start Point, the display timestamps gave 60.0 and 59.9 fps over frames 2,550–3,150 and 3,350–3,950. Both samples had a 16.67 ms median and 95th percentile. These samples exclude screenshots and the first-use pipeline builds in the menus. The host committed save data and logged no audio underruns or runtime `[RED]` lines.

## Open

The base game alone, later rooms, two-player mode, save reloads and iOS remain untested. The test used the Mac development host only.
