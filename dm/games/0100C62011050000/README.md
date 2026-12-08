# Game Boy – Nintendo Classics (`0100C62011050000`)

Update 3.1.0 (`v1376256`) over the base game, SDK 20.5.3. Nintendo's own Game Boy and Game Boy Color emulator app: a Lua UI (`bootapp/`) over its own NVN renderer, one `.gb` or `.gbc` per game under `titles/`, UI sound through an audio renderer and emulated Game Boy audio through `nn::audio::OpenAudioOut`. NPLN / gRPC, Mnpp, Pia, LDN, BCAT, `NintendoSDK_movie` and the friends and account clients are linked in. Modules `main`, `subsdk0` (`NintendoSDK_movie`), `subsdk1` (byte-identical copy of `sdk`) and `sdk`.

## What it needs

| Setting | Where | Why |
|---|---|---|
| 4 GB layout: `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0` | [`game.tsv`](game.tsv) | no system resource in the NPDM; `main` sets a heap of at most the pool − 64 MB (3.14 GB requested) |
| `modules main subsdk0 subsdk1 sdk` | `game.tsv` | `subsdk0` is `NintendoSDK_movie` and `subsdk1` is a byte-identical copy of `sdk` (the same build ID); all four are loaded in Horizon order |
| `shader_groups` (`/bootapp/`, `/titles/`, `/sysdata/`) | `game.tsv` | the shader split's groups |

The provisional profile worked as generated with no game-specific host or rewriter changes.

## Online services

- Offline the app answers as every other offline game does: no network (`nifm`), no network service account, the friends calls unavailable, sockets failing with ENETDOWN, `mnpp:app` mission events accepted and never sent. Nothing asked for a Nintendo Switch Online membership on these routes: the sidebar, settings, game list, Game Boy and Game Boy Color games, suspend points and rewind all work offline. No access check was patched or answered specially.

## Rendering

- 21 stage shaders, all GLSLC outputs: 16 stages in `bootapp/resources/shaders/*.nvnc` (screen filters including `bicubicsmooth`, `antialias`, `blur`, `alphamask` and the dot-matrix LCD `grid` filter for **Reproduce classic feel**) and 5 unique stages in `sysdata/shaders/*.glslc` (`mesh`, `sprite`, `yuv`). Lower-left window origin (GL) and GL depth mode (`near = -w`). All 21 compile cleanly for macOS and iOS.

## Audio

- Two outputs: `audio #0`, a 48 kHz 16-voice `AudioRenderer` opened at boot for UI sounds, and `audio #1`, a 48 kHz stereo `OpenAudioOut` stream opened when a title launches for the emulated Game Boy APU. Both produced non-silent PCM across the tested route (`DM_AUDIO_DUMP`: UI renderer 1,333 / 13,998 5 ms frames non-silent, peak 13,010; Game Boy `AudioOut` 5,031 / 9,203 5 ms frames non-silent, peak 11,107).

## Frame rate and memory

- Tested on an Apple M4 Pro running macOS 27.2.1 (1920 × 1080 guest output): steady 60 fps in the menu, settings, **Balloon Kid** (with and without the **Reproduce classic feel** LCD filter) and **Survival Kids** (frame time p50 16.67 ms, p99 16.69–16.73 ms, GPU 0.4–2.6 ms).
- Resident memory stayed flat at 1.08–1.12 GB (1.03–1.06 GB GPU allocated) over 70 seconds (4,000+ frames) with zero `[RED]` log lines.

## Input

- Docked, the 2D pad layout. On first launch, press A on **One Player** to open the game grid (or navigate down to **Settings** for **Game Boy** / **Game Boy pocket** / **Game Boy Color** display modes and **Reproduce classic feel**). In the grid: D-pad moves, A starts the selected game, X opens details, Y moves/sorts. In a game: Plus is Start, Minus is Select, A/B are Game Boy A/B; tap ZL + ZR for the Suspend Menu (create/load suspend points, controls, reset, return to game selection) or press and hold ZL + ZR to rewind.

## Mac routes

- From a fresh save, `DM_KEYS=7:Down,8:Down,9:Down,10:A,12:Down,13:Down,14:Down,15:A,17:B,18:Up,19:Up,20:Up,21:A,24:A,30:Plus,33:Plus,36:Plus,39:Right~2,42:B,45:ZL+ZR~0.1,49:A,52:A,56:ZL+ZR~0.5,60:B` enables **Reproduce classic feel** in Settings, opens the game grid, launches **Balloon Kid**, enters Stage 1, moves and jumps, opens the Suspend Menu, continues and tests rewind.
- From a fresh save, `DM_KEYS=7:A,10:Down,11:Right,12:Right,13:A,21:Plus,24:Plus,27:ZL+ZR~0.1,30:Down,31:Down,32:A,34:A` launches **Survival Kids** (Game Boy Color), advances to Select Player and saves a suspend point in Save slot 1.
- The 11 render pipelines in `pso_manifest.tsv.gz` cover both routes (all 8 `.nvnc` screen/UI shaders plus `sprite` / `mesh`).

## Open

- An unsigned arm64 IPA packs and passes archive verification; iPhone and iPad playtests remain open.
- Local multiplayer, online play, secret boot `.mp4` animations (`NintendoSDK_movie` / `yuv.glslc`) and other titles in the catalogue remain open.
