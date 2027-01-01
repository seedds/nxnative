# Xenoblade Chronicles 2: Torna - The Golden Country (`0100C9F009F7A000`)

The standalone Switch release was tested at update 2.0.1 (`v262144`). It uses Monolith's engine and NVN. Its Nintendo SDK 3.5.0 `sdk` and `subsdk0` movie modules are byte-for-byte identical to the ones in Xenoblade Chronicles 2 2.1.0. [Xenoblade Chronicles 2 notes](../0100E95004038000/README.md)

## What it needs

- Torna loads `main`, `subsdk0` and `sdk` and opens a 3.14 GiB heap. Its NPDM declares zero system resource, so it uses the standard layout for games without virtual address memory. [Game profile](game.tsv)
- The Monolith shader splitter finds 8,341 unique shaders in `ira.arh` / `ira.ard` and six in `main`. All 8,347 compiled for Mac and iOS. The game keeps NVN's default GL depth mode. [Monolith shader containers](../../../docs/reference/shaders.md#monolith-arh1-xbc1-and-hcpsslct-shader-containers)

## Mac playtest

On a fresh save, confirm the auto-save notice, press **A** at the title screen and select **New Game**. Accept the difficulty and its confirmation. The opening movie plays. Press **+**, then **A** to skip to the Cursed Bulofo tutorial. Press **A** to close the tutorial message.

On an Apple M6 with macOS 27.2.1 and Xcode 27.2, the movie decoded and rendered, and the opening fight displayed Lora, Jin, the enemy and the combat HUD. The run wrote `iraoption.sav` and produced non-silent game audio. The Mac playtest used `DM_PSO_ARCHIVE=off` after stopping the optional prebuild while it was waiting in Apple's Metal archive serializer.

## Frame rate

The profile defaults to 60 fps. The launcher offers 30 and 60 fps, and `DM_FPS_TARGET=0` leaves the interval to the game. Monolith's native interval paces `ml::DevGraph::wait`; the shared matcher finds the setter, duration getter and waiter in the 1.0.0 base and 2.0.1 update, with a different interval address in each. [Monolith's native frame interval](../../../docs/reference/frame-rate.md#monoliths-native-frame-interval)

Like Xenoblade Chronicles 2 ([#4277](https://github.com/seedds/nxnative/issues/4277)), standalone Torna uses BF2's fixed `30.0f` `FieldManager::preUpdate`, 30 Hz `SceneView::setTimeScale`, 30 Hz camera orbit step and integer 30 Hz `evt::` cutscene player. It opts into the same two required structural rules (`bf2_camera_step` and `bf2_simulation_step`) to scale `FieldManager`, `SceneView` and player camera to a one-vsync interval while holding active `EventManager` scenes at two vsyncs (30 fps) and leaving 30 fps / stock mode unchanged. Both 1.0.0 and 2.0.1 match structurally; a build without both matches keeps its original frame rate. [Timing corrections](patches.py)

Earlier M6 runs in the Cursed Bulofo tutorial measured 33.24 ms median frame time at 30 fps and 16.62 ms at 60 fps, 45° per half-second right-stick hold in both modes, and 20.00 s wall time for 20.00 s of the 30 fps opening movie. The 1.0.0 and 2.0.1 rewrites with `bf2_simulation_step` were verified offline, and the shared simulation/cutscene transition was verified live on Xenoblade Chronicles 2 2.1.0; live Torna 2.0.1 movement/cutscene retesting remains open.

## Open

- The title screen logs the same `da21866ffe3a9d7a` 2D/3D texture mismatch as Xenoblade Chronicles 2. The logo and menu rendered in the playtest. The warning's visual effect is unknown. [Xenoblade Chronicles 2 rendering notes](../0100E95004038000/README.md#rendering)
- The unsigned IPA built and passed the archive check. Later areas, story save and reload, and iPhone and iPad gameplay remain untested.
