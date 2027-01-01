# Travis Strikes Again: No More Heroes (`010011600C946000`)

The [profile](game.tsv) registers update 1.2.1 (`v393216`) over base `v0`. It uses Unreal Engine 4.20, Nintendo SDK 5.3.0, NVN 53.209 and NintendoSDK_movie (`subsdk0`). The host mounted both supplied add-ons, indexes 1 and 2.

## Running on the Mac

Run [the NSP script](../../../scripts/build_ipa_from_nsp.py) on the game folder with `--platform mac`, then use the command it prints. Set `DM_METAL_HUD=1` for the HUD. Hold Plus (Return) to skip each opening movie. Press A (J) at the campfire title screen and through Electric Thunder Tiger's start screen to reach the road tutorial.

## Found on this game

- [The SDK's address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area). With `DM_ALIAS_SIZE=0x118000000` on Mac, the host sized Unreal's 16 GiB request to 4.0625 GiB, but the SDK still reserved 1,022 MiB first. Startup aborted at `main+0x822d44` before `nnMain`. The SDK rule now matches the constructor at `sdk+0xb1650` and reduces both the limit and occupied length at `+0xb1668` and `+0xb1704` to 62 MiB. With the existing alignment rule, the reservation started at 64 MiB and the same layout reached gameplay.
- [Unreal carries a negative frame interval into the next movie](../../../docs/reference/movies.md#unreal-carries-a-negative-frame-interval-into-the-next-movie). See [Movies](#movies) for the measurements.

## Movies

After `BlackMovie.mp4`, subtitles advanced over black. Probes at `main+0x27babd0` and `+0x27bac08` showed the zero-time end marker writing −1,034,366 µs to the shared interval at `main+0x6b9d380`. Adding it to 33,333 µs put the next picture beyond the advancing clock in the unsigned comparison at `main+0x27bbce0`. Trying 32 and 64 output slots still left `DD2_GameIn.mp4` black.

The engine rule locates the output handler at `main+0x27bab30` (1.2.1) and `main+0x27826d0` (0.1) structurally and sends end markers straight to the queue at their original time. With the original 16 slots, the same route went from 16 outputs held in each movie to 366 outputs for `MV_TitleMovie_01.mp4` and 297 for `DD2_GameIn.mp4`. Captures showed the animation with subtitles and the transition into the game.

## Mac verification

On Apple M6, macOS 27.3 (26C62), Xcode 27.3 (27C47), a fresh save reached the playable Electric Thunder Tiger road. The 1280×720 picture showed Travis, the forest, road, weapon effects and HUD. Stereo audio opened at 48 kHz. The host exited cleanly.

The split found 73,936 distinct shader stages in cooked Unreal packages. All 309 stages selected for the opening built, with no missing shaders or pipeline failures on replay. The partial library lacks a full-build stamp and constant-buffer tables. The game sets the near depth to zero. The rewriter left three dynamic buffer copies intact because it could not verify the [lock rotation](../../../docs/reference/rendering.md#black-shapes-on-sprites-when-unreals-gpu-work-runs-late). No corresponding artifacts were apparent in the opening.

## Frame rate

With Travis standing still and the Metal HUD enabled, the host averaged **59.8 FPS** over frames 4,801–6,600 (30.10 s). Median frame time was 16.66 ms and the 95th percentile was 17.24 ms. These are `DM_NVN_TSV` host intervals at the game's own pacing. Metal supplied no usable on-screen timestamps. Logs, screenshots and timings are under `<NSP folder>/010011600C946000-work/run/verified/`.

The base alone, combat, later stages, DLC gameplay and iOS remain untested. The full shader library and final Mac and iOS packages were skipped.
