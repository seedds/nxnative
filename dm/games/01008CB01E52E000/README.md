# DOOM + DOOM II (`01008CB01E52E000`)

Switch update 1.0.6 (`v393216`), SDK 17.5.3, Nightdive's KEX Engine. The game uses NVN 55.15 with an upper-left window origin and a zero-to-one depth range. Campaigns are in WAD files. `Common.kpf` holds shared assets and `switch.kpf` holds the precompiled Switch shaders.

## What it needs

| Setting | Why |
|---|---|
| `modules main subsdk2 subsdk3 sdk` | Keep the SDK's shader compiler and movie module. The host supplies the imports needed from `subsdk0` and the NVIDIA OpenGL driver `subsdk1`. The packer also rewrites the three registered RomFS NROs. |
| `mem_reserve 0x140000000`, `mem_alias 0x60000000` | The game's startup heap request is `0xb8c00000` bytes (2.89 GiB). The 5 GiB reservation gives it a 3 GiB heap region and a 1.5 GiB alias region. The boot probe reached 0.08 GiB into the alias region. |
| `depth_mode zero` | Use the game's observed depth range when preparing pipelines offline. |

The port uses the standard rewriter and host. The ZIP shader splitter reads all 101 GLSLC binaries in `switch.kpf` and produced 63 distinct shader keys. All 63 compiled for the Mac.

## Mac verification

Apple M6, macOS 27.2.1, Xcode 27.2. A windowed development build with the Metal HUD enabled passed the first-run menus and entered DOOM's Hangar (`E1M1`) and DOOM II's Entryway (`MAP01`). Both rendered the opening scene and HUD. The audio trace confirmed non-silent output and the game accepted DOOM's quick save. Neither run reported a crash, a `[RED]` line or a missing shader.

On the first run, complete the accessibility and soundtrack prompts. Press A at the title, choose a campaign, then select Single Player and New Game. DOOM also asks for an episode. Plus opens the pause menu.

The game's online service reported `NoInternetConnection` during boot. Online play, the stand-alone base game, later levels, other campaigns and iOS are untested. Final Mac and iOS packaging was skipped.

## Found on this game

- **The packer selected OpenGL from linked symbols.** The Switch shader archive disambiguates the renderer after extraction. [An OpenGL capture finds no shaders in a game that boots with NVN](../../../docs/reference/packing.md#an-opengl-capture-finds-no-shaders-in-a-game-that-boots-with-nvn).
