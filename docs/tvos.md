# Apple TV

`scripts/build_ipa_from_nsp.py --platform tvos` builds a game into an Apple TV app, signs it, and with `--install` puts it on the Apple TV. It takes the iPhone build's steps up to the shaders (extraction, rewrite, shaders), then makes the Apple TV project instead of the IPA. The target started from [TVPort](https://github.com/68hctmzzjf-svg/TVPort)'s, and runs on the **Apple TV 4K (1st generation, A10X)** and later.

```
python3 scripts/build_ipa_from_nsp.py ~/Games/Test -k ~/keys/prod.keys --platform tvos --install --launch
```

`scripts/tvos_wizard.sh` asks for the options one by one and shows the command before running it.

## Steps

1. **prepare**: the iPhone build's steps, in `<title ID>_build` beside the game files. The first build of a game takes 30 to 60 minutes; later ones reuse what did not change. `--skip-prepare` reuses the prepared game as it is, with no checks, and goes straight to step 2.
2. **prepare Xcode**: `dm/ios/tools/build_ipa.sh --prepare-xcode` with `DM_TVOS=1` makes the project in `<title ID>_build/tvos-xcode` from `dm/ios/project_tv.yml`.
3. **Apple TV build**: `xcodebuild`, signed automatically for the team, into `<title ID>_build/tvos-derived`.
4. **install** (with `--install`): the app with `devicectl`, then, with `--romfs separate`, the game files (`RomFS.img`) into the app's `Library/Caches` when they changed.

The signing team and the Apple TV are settled before step 1, so a missing team or Apple TV stops the build at once. Logs: `<title ID>_build/logs/tvos_project.log` and `tvos_xcodebuild.log`.

## Options

| Option | |
|---|---|
| `-k prod.keys` | Needed for a game's first build, and after a game update |
| `--install` / `--install=UDID` | Install on the only paired Apple TV, or on that one |
| `--launch` | Start the game after installing |
| `--clean` | Uninstall the app before installing. **This deletes its saves** |
| `--team-id TEAMID` | Signing team. Default: `TEAM_ID`, `DM_TEAM_ID`, else the team of the *Apple Development* certificate in the keychain, else the Xcode account's |
| `--unsigned` | Build without signing (it cannot be installed) |
| `--skip-prepare` | Reuse the prepared game as it is |
| `--mode docked\|handheld` | Console mode, default docked. In handheld mode player 1 is the console's own controller, so a split-screen game asks to detach the Joy-Cons |
| `--romfs bundle\|separate` | `bundle` (default): the game files are in the app, safe from tvOS clearing `Library/Caches`, and every install sends them again. `separate`: sent once into `Library/Caches`, for quicker reinstalls, but tvOS may delete them when storage runs low |
| `--env KEY=VALUE` | A launch switch for the app (repeatable), over the profile's `tvos_env.txt` |
| `--save-files PATH...` | Files bundled in the app and copied into the game's save at its start ([Files for the save](#files-for-the-save)). `--addons` is the same |
| `--icon image` | The icon art (default: the game's icon). Wide art fills the icon; square art sits on a blurred copy of itself |
| `--iconbg image\|#RRGGBB` | The icon's back layer, an image filling it or a colour. The `--icon` art then sits whole on top, so the parallax moves it |
| `--shelf image` | The Top Shelf banner, filled and cropped (default: made from the icon) |
| `--bundle-id id` | The app's bundle ID. Default: `org.nxnative.<title ID>`. Another ID installs a second, separate app with its own saves |
| `--show-fps` | Frame-rate counter (off by default on the Apple TV) |
| `--invert-ab`, `--invert-xy` | Swap A and B, or X and Y, on physical controllers |

## Launch switches

The app's bundled `dm/env.txt` is made from, later ones winning: `--env-file`, `DM_OPMODE` from `--mode`, the game profile's `tvos_env.txt` (`dm/games/<title ID>/tvos_env.txt`: what the game needs on an Apple TV), then each `--env`. The build prints the result (`app switches: ...`).

## Files for the save

`--save-files` takes folders, files and Minecraft packs. They are laid out as the save holds them (`scripts/tv_save.py`) in the project's `Gen/dm/save-files`, which the app copies into the save at each start, after save sync (`SourcesTV/TVSaves.m`, `front_save_seed`):

- a **folder**'s contents land at the same paths in the save;
- a **file** lands at the save's top level;
- a **Minecraft pack** (`.mcpack`, `.mcaddon`, `.mctemplate`, a `.zip` or folder holding a `manifest.json`) goes to `games/com.mojang/<resource_packs|behavior_packs|skin_packs|world_templates>/`. Turn it on in the world's settings.

A file is copied when it is missing from the save, and every file again when a build bundles another set. Since they are in the app, they come back after tvOS clears `Library/Caches`.

To copy files into the save of an app already installed, without building:

```
python3 scripts/tv_save.py push Pack.mcpack MyFolder/
python3 scripts/tv_save.py list games/com.mojang/resource_packs
```

It closes the game first: the game runs from a copy of the save made at its start, and files written meanwhile would be lost.

## What the target changes

- **tvOS target** (from TVPort): `dm/ios/project_tv.yml` and `dm/ios/SourcesTV/`: the "Who's playing?" picker, saves kept in the app's preferences (`TVSaves.m`), `tv_compat.h` and stubs for the iPhone app's Swift parts. `DM_TVOS=1` in `build_ipa.sh`, and the layered icon (`dm/ios/tools/tv_icon.swift`).
- **A10X CPU**: compiled for `-mcpu=apple-a10` (ARMv8.0). LSE atomics and RCpc loads are each a SIGILL on that chip.
- **No Metal 4**: on GPUs without it, frames are drawn to the screen on a classic Metal queue (`classic_present` in `nvn_mtl.m`). Vulkan and GL games use it. The NVN layer still needs Metal 4 and BC textures, so NVN games need an Apple TV 4K (3rd generation, A15).
- **Apple3 GPU**: cube-array textures are made as 2D arrays (`hle_vk.m`).
- **tvOS SDK**: no WebKit, IOKit, iCloud save sync, notification text, EDR, hinge or rotation. Those parts are compiled out with `TARGET_OS_TV`.
- **LAN play**: the Info.plist has `NSLocalNetworkUsageDescription` and `NSBonjourServices` (`_http._tcp`), as the iPhone app's ([LAN play](frontends.md#lan-play)). Set `DM_NETWORK=lan` (`--env` or the profile's `tvos_env.txt`) and allow local network access when tvOS asks.
- **Memory**: the entitlements ask for Increased Memory Limit and Extended Virtual Addressing. Xcode keeps only Extended Virtual Addressing for tvOS (when the app ID has it), so the memory limit stays about 2 GB on an Apple TV 4K (1st generation); the guest's memory goes into files (`DM_GUEST_FILE`), which need free storage.

## Games

| Game | Device | Notes |
|---|---|---|
| Minecraft 1.26.62 (`0100D71004694000`) | Apple TV 4K (1st generation) | Plays, split screen with two controllers, LAN play hosts a world. `tvos_env.txt`: a 4.25 GB alias region (tvOS refused the profile's 5 GB reservation without Extended Virtual Addressing; 3 GB runs out in a world), a 256 MB disk floor for the guest memory files, and `DM_NETWORK=lan` |

## Limits

- tvOS can clear an app's `Library/Caches`, which holds the working save (and the game files with `--romfs separate`). The app keeps a copy of the save in its preferences (`TVSaves.m`) and brings it back at the next start. Deleting the app deletes that copy too.
- On a 32 GB Apple TV, free storage is often under 2 GB. The guest memory files then stop the game when less than `DM_GUEST_FILE_MIN_FREE` would remain: free storage on the Apple TV.
- A free Apple ID's installs stop opening after 7 days. Build again to renew.
