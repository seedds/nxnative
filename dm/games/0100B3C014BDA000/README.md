# SEGA Genesis – Nintendo Switch Online (`0100B3C014BDA000`)

Update 3.1.1 (`v851968`) uses SDK 18.3.0. The Genesis emulator and its Lua library interface render through NVN. Its title database is `titles/lclassics.titlesdb`, with Genesis data under `titles/`.

## What it needs

The [game profile](game.tsv) loads `main` and `sdk` and uses the standard 4 GiB layout for a title with zero system resource in its NPDM. At boot the game requested a 3.14 GiB heap, within the 3.25 GiB heap region. The shader split finds 17 unique stages (9 vertex and 8 pixel) in GLSLC outputs from `bootapp/` and `sysdata/`. All 17 built for the Mac, and the game used GL depth mode (`near = -w`).

## Mac playtest

From a fresh save, press A on **One Player**, A on **ESWAT: City Under Siege**, then Plus at its title screen. On the Mac keyboard, J is A and Return is Plus. The tested route was `DM_KEYS=7:A,13:A,21:Plus,27:Plus`.

The 48-second development-host run reached ESWAT’s first playable stage on an Apple M6 with macOS 27.2.1. The window used a 1280 × 720 drawable and median frame time was 16.67 ms in both the library and the game. The library’s 48 kHz audio renderer and ESWAT’s stereo `OpenAudioOut` stream both produced non-silent PCM. The standard offline host services were sufficient for this route, with zero `[RED]` lines.

## Open

- The development run covered update 3.1.1 and the opening stage of ESWAT. The base version, other catalogue entries, rewind, suspend points and multiplayer remain untested.
- Final macOS and iOS packages and device testing were skipped.
