# Kingdom Hearts HD 1.5 + 2.5 ReMIX (`010090C022978000`)

The Switch collection's base release (`v0`, display 1.0.0) has six AArch64 programs on Nintendo SDK 20.5.24. All use Vulkan through the host's Metal backend. Each profile loads `main`, `subsdk1` (NintendoSDK_movie) and `sdk`.

| Index | Program | Title ID |
|---|---|---|
| 0 | Collection launcher | `010090C022978000` |
| 1 | [Kingdom Hearts Final Mix](../010090C022978001/README.md) | `010090C022978001` |
| 2 | [Kingdom Hearts Re:Chain of Memories](../010090C022978002/README.md) | `010090C022978002` |
| 3 | [Kingdom Hearts II Final Mix](../010090C022978003/README.md) | `010090C022978003` |
| 4 | [Kingdom Hearts Birth by Sleep Final Mix](../010090C022978004/README.md) | `010090C022978004` |
| 5 | [Theater](../010090C022978005/README.md) | `010090C022978005` |

## Mac testing

The collection opens at its launcher. Press A on the title screen. On a fresh offline save, select **Yes** at the game's prompt to play without converting a Cloud Version save. Use the directional controls and A to select a title. The collection shares its save across programs.

The registered build captured and translated 46 startup shaders for each program. All five child captures mounted the launcher's RomFS and reached the frame loop. The launcher handed off to Final Mix through `oe::ExecuteProgram(1)`, sharing the scratch save. The checks used an Apple M6 Mac mini with 16 GB of memory, macOS 27.2.1 and Xcode 27.2. Final Mac packaging and iOS builds were skipped.

| Scene | Measured FPS |
|---|---:|
| Collection menu | 60 |
| Final Mix New Game setup | 60 |
| Final Mix opening movie | 30 |
| Final Mix opening 3D tutorial scene | 60 |
| Re:Chain of Memories title sequence and menu | about 60 |
| Kingdom Hearts II Final Mix title sequence and menu | about 60 |
| Birth by Sleep first-run system-data prompt | about 60 |
| Theater chapter selector | 60 |

Frame rates come from intervals between Vulkan frame counters in the development host. The opening 3D measurement covers 300 frames in 5.000 seconds after the intro skip, with no skipped draws. The checks covered the opening screens and one short Final Mix 3D sample. Longer play, the individual 358/2 Days and Re:coded movie routes, and iOS remain unverified.

## Found on this game

- [A shader capture cannot mount the launcher's RomFS](../../../docs/reference/packing.md#a-shader-capture-cannot-mount-the-launchers-romfs). When `rom0:` fell back to the child's RomFS, the SDK faulted at `sdk+0x59c6e0` while loading `rom0:/SettingMenu`. Supplying the launcher's RomFS let the child open `SettingMenu.hed` and `SettingMenu.pkg` and reach the frame loop.
- [Vulkan triangle fans](../../../docs/reference/rendering.md#vulkan-triangle-fans) in Kingdom Hearts II Final Mix's Gummi missions. [Issue #1026](https://github.com/seedds/nxnative/issues/1026) also reports intermittent resource-loader races in later KH II gameplay. The short port checks do not establish their status on current main.
