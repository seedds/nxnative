# Shantae (`0100430013120000`)

Switch update 1.0.1 (`v65536`), Nintendo SDK 10.4.1. Limited Run Games' [Carbon Engine](https://limitedrungames.com/de/blogs/news/bringing-new-life-to-games-with-carbon) runs the Game Boy Color game and its GBA-enhanced mode. The intro movie uses NVN and the collection switches to desktop OpenGL through EGL.

## What it needs

The [profile](game.tsv) loads `subsdk0` for GLSLC and `subsdk2` for the SDK movie player. The host supplies OpenGL in place of the SDK's NVIDIA driver (`subsdk1`). The boot does not request an SVC heap. The game uses its own BSS and the NPDM declares zero system resource.

The packer captures two NVN stages for the movie and seven OpenGL stages when the renderer starts. The [OpenGL capture list](gl_capture.tsv) gives the packer the names to wait for. Both libraries compiled for macOS and iOS.

## Mac playtest

Skip the intro with A, then choose **Shantae** for the Game Boy Color mode. Press Plus at the pixel-art title to reach the game's file select. On a Mac keyboard, J is A and Return is Plus.

On Apple M6 with macOS 27.2.1, the Mac host rendered the collection menu and the original game's title and file select at 1280 × 720 with both host audio paths active. The test ran past 5,400 OpenGL frames without a new `[RED]` line. Between frames 1,800 and 5,400, process footprint was 1,170–1,178 MB and Metal allocations were 128–132 MB. The run ended at its time limit.

## Found on this game

- [GL named textures and uniforms](../../../docs/reference/rendering.md#gl-named-textures-and-uniforms) resolved the crash when entering the collection menu.
- [GL texture dimensions outside the supported range](../../../docs/reference/rendering.md#gl-texture-dimensions-outside-the-supported-range) resolved the allocation abort when starting the original mode. `rom:/assets/ingameTopMenu.png` is absent from the supplied RomFS. The game still reaches the file select with the GL error recorded for invalid dimensions.

## Open

- Gameplay past file select, the GBA-enhanced mode and iPhone and iPad play remain untested. The final texture validation change was tested in the Mac host. The Mac app and unsigned IPA built before that change.
