# CHRONO CROSS (`0100AC20128AC001`)

Program 1 of [CHRONO CROSS: THE RADICAL DREAMERS EDITION](../0100AC20128AC000/README.md), tested with update 1.0.3. The [profile](game.tsv) uses the collection's existing program handoff. Movie assets are loose Bink 2 files, and the shader split reads GLSLC outputs.

## Found on this game

- [Register moves between shader copy arguments](../../../docs/reference/shaders.md#register-moves-between-shader-copy-arguments) prevented the splitter from recovering one embedded pixel shader.

## Mac input

Press A at the title and through first-run options. Choose Confirm on the name screen, then advance the opening dialogue with A. The Mac smoke test reached the first room and moved Serge with Down. It then held L+R+ZL+ZR+Plus to return to the collection menu.

## Open

- The return shortcut logged `[RED] BeginRecording re-entered` once just before `oe::ExecuteProgram(0)`. The program switch completed and the menu accepted input. The command-buffer diagnostic's cause is unconfirmed.
