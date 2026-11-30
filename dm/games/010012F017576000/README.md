# Game Boy Advance – Nintendo Classics (`010012F017576000`)

The supplied NSPs use the older **Game Boy Advance – Nintendo Switch Online** name. Update 3.2.0 (`v983040`) uses Nintendo SDK 20.5.3. Nintendo's Game Boy Advance emulator and its Lua library interface render through NVN.

## What it needs

The [game profile](game.tsv) uses the shared host and rewriter. It loads `main`, `subsdk0` (NintendoSDK_movie), `subsdk1` and `sdk` in Horizon order. The last two modules are byte-identical in this update. The NPDM declares zero system resource, and the game's 3.14 GiB heap request fits in the standard 3.25 GiB heap region for that layout.

The shader split finds 21 stages in GLSLC containers under `bootapp/resources/shaders/` and `sysdata/shaders/`. All 21 compile for macOS and iOS. Rendering uses NVN's default GL depth range. The bundled prewarm list has 10 render pipelines recorded in the library and while launching **F-Zero: GP Legend** and **Mario vs. Donkey Kong**.

## Mac playtest

Choose **One Player**, then select a title in the library and press A to launch it. On the Mac keyboard, the arrow keys move the selection, J is A, K is B and Return is Plus. Z and C together open the Suspend Menu during play. The boot and title-launch routes use the host's standard offline behavior.

On an Apple M4 Pro running macOS 27.2.1, the packaged app loaded the library and ran the opening of **Mario vs. Donkey Kong** at about 60 fps (16.67 ms median frame time) at 1920 × 1080 guest output. The log showed all 10 prewarm pipelines, the in-game audio renderer and a local save commit with zero `[RED]` lines. The earlier bring-up also reached the opening of **F-Zero: GP Legend**.

## Open

- Extended gameplay, suspend points, rewind and multiplayer.
- The unsigned iOS archive passed verification. iPhone and iPad gameplay remain open.
