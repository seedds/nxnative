# Xenoblade Chronicles 2: Torna - The Golden Country (`0100C9F009F7A000`)

The standalone Switch release was tested at update 2.0.1 (`v262144`). It uses Monolith's engine and NVN. Its Nintendo SDK 3.5.0 `sdk` and `subsdk0` movie modules are byte-for-byte identical to the ones in Xenoblade Chronicles 2 2.1.0. [Xenoblade Chronicles 2 notes](../0100E95004038000/README.md)

## What it needs

- Torna loads `main`, `subsdk0` and `sdk` and opens a 3.14 GiB heap. Its NPDM declares zero system resource, so it uses the standard layout for games without virtual address memory. [Game profile](game.tsv)
- The Monolith shader splitter finds 8,341 unique shaders in `ira.arh` / `ira.ard` and six in `main`. All 8,347 compiled for Mac and iOS. The game keeps NVN's default GL depth mode. [Monolith shader containers](../../../docs/reference/shaders.md#monolith-arh1-xbc1-and-hcpsslct-shader-containers)

## Mac playtest

On a fresh save, confirm the auto-save notice, press **A** at the title screen and select **New Game**. Accept the difficulty and its confirmation. The opening movie plays. Press **+**, then **A** to skip to the Cursed Bulofo tutorial. Press **A** to close the tutorial message.

On an Apple M6 with macOS 27.2.1 and Xcode 27.2, the movie decoded and rendered, and the opening fight displayed Lora, Jin, the enemy and the combat HUD. Once loaded, the fight ran at about 30 fps (33.24 ms median frame time in a 300-frame sample). The run wrote `iraoption.sav` and produced non-silent game audio. The Mac playtest used `DM_PSO_ARCHIVE=off` after stopping the optional prebuild while it was waiting in Apple's Metal archive serializer.

## Open

- The title screen logs the same `da21866ffe3a9d7a` 2D/3D texture mismatch as Xenoblade Chronicles 2. The logo and menu rendered in the playtest. The warning's visual effect is unknown. [Xenoblade Chronicles 2 rendering notes](../0100E95004038000/README.md#rendering)
- The unsigned IPA built and passed the archive check. Later areas, story save and reload, and iPhone and iPad gameplay remain untested.
