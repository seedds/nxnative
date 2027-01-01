# PowerSlave Exhumed (`01008E100E416000`)

Switch update 1.0.1624 (`v131072`), SDK 13.3.2, Nightdive's KEX Engine. The [profile](game.tsv) loads `main subsdk2 sdk`. The 3.25 GiB heap region fits the 3.14 GiB startup request. The NPDM declares 2 MiB of system resource memory.

## Renderer selection

KEX defaults to Vulkan. At the Tomb entrance the sky, flames and HUD drew over black where the courtyard should be. The host reported unsupported geometry stage `0x8`. SPIR-V module `98d337a6037a8bcd`, shared by ten programs in `PowerslaveEX.kpf`, culls triangles and transforms positions into view and clip space. The Vulkan translator only handles a geometry shader that forwards vertices and selects a viewport. Omitting this stage loses the level transforms.

The game ships a second renderer and its shaders in `switch.kpf`. The profile passes `-setvar r_rhirenderfamily nvn` to KEX. This game-specific workaround uses the host's existing NVN geometry compute path. The Vulkan limitation remains. No code addresses or rewriter patches are needed.

NVN 55.15 selected upper-left origin and zero-to-one depth. All 58 shader keys compiled for Mac (19 vertex, 38 pixel, one geometry). The prewarm list covers 14 render pipelines from startup, menus and Tomb.

## Mac verification

Apple M6, macOS 27.3, windowed Mac development host with audio and the Metal HUD enabled. Press Plus to skip the intro, then use A to choose New Game, an empty slot and Normal difficulty. Advance through the opening with A. The game wrote the slot and loaded `maps/TOMB.MAP`. The entrance, walls, floor, torches, blade and HUD rendered. The NVN run logged no `[RED]` lines.

Standing still at the entrance at 1920 × 1080 averaged **59.5 fps** at default settings. The display link advanced 900 frames in 15.117 s (frames 5,100 to 6,000). Seven frames took two display ticks. No presents were dropped during the sample.

Combat, later levels, save reload, the base version alone and iOS remain untested. Final Mac and iOS packaging was skipped.
