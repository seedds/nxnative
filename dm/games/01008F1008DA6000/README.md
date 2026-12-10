# Darkest Dungeon (`01008F1008DA6000`)

Update 1.3.0 (`v393216`), AArch64, SDK 22.2.5. Red Hook's engine uses desktop OpenGL 4.5 through EGL and FMOD for audio. The [profile](game.tsv) loads `main`, Nintendo's movie module (`subsdk0`) and `sdk`. The host's EGL and OpenGL implementations supply the graphics calls, so the Nintendo OpenGL driver (`subsdk1`) stays unloaded. The NPDM declares zero system resource.

## Shaders

The 19 RomFS `.glsl` files each contain two `#version 120` blocks. Standalone translation reports preprocessor errors when it feeds both blocks to one stage. The engine supplies the stages separately, and the existing [runtime capture path](../../../docs/reference/rendering.md#embedded-main-glsl-or-glsl-templates-suppressing-dm_gl_capture) picks them up at boot. The [capture list](gl_capture.tsv) plus three embedded stages from `main` produced 38 Mac shader entries. The smoke test reported no missing shaders or dropped draws.

## Mac smoke test

An Apple M6 Mac mini on macOS 27.2.1 reached the title screen, played both opening movies, mounted all five supplied DLC images and saved a new Radiant estate with DLC enabled. With the Metal HUD on and the game rendering at 1280×720, the title screen and the party standing at the start of The Old Road each displayed **60.0 FPS** over a 15-second sample. The host's drawable callbacks counted 900 frames in each sample. The movies decoded at 30 pictures per second. The audio log showed one cluster of 14 underruns on the game's main output during the campaign intro and zero during steady gameplay.

Choose a local user in the Mac dialog. Press A on **Campaign**, select an empty estate, and use Down to reach the confirmation button in **Activate DLC**. After choosing a difficulty and naming the estate, press A to begin and dismiss The Old Road's loading screen. The Mac keyboard's J maps to A.

## Open

- Combat, later areas and individual DLC gameplay remain unverified. Final Mac app packaging, the iOS build and device testing were skipped for this bring-up.
