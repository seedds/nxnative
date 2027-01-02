# nxnative

Play your own Nintendo Switch and Switch 2 games natively on Apple silicon Macs, iPhone and iPad. One script packs your game into a Mac app or an unsigned IPA that you sideload.

It is not an emulator: the game's own code runs directly on the Apple chip, with Switch graphics rebuilt on Metal. Nothing from any game is in this repository, and the project is not affiliated with Nintendo or any game publisher.

[Games](#games) · [Community front ends](#community-front-ends) · [Requirements](#requirements) · [How to play](#how-to-play) · [Discussions](#discussions) · [For developers](#for-developers)

## Games

Browse the community [Game Compatibility List](https://heyflorin.github.io/nx-game-list/) ([source](https://github.com/heyflorin/nx-game-list)) to filter games by platform and status or check your own games folder against the expected updates.

The full [tested games table](dm/games/README.md#games) includes original Switch games, tested builds, engines and graphics APIs. Each game's note records its tested platforms, progress and known issues.

These Switch 2 games have passed Mac gameplay testing. Build them from a [`.nup` file or a dump folder](#switch-2-games):

- [Animal Crossing: New Horizons – Nintendo Switch 2 Edition](dm/games/04006F8002326000/README.md)
- [Assassin's Creed Shadows](dm/games/04008150213A2000/README.md) — Animus Hub and opening Kyoto sequence tested with the Mac development build
- [Back to the Dawn](dm/games/040055202608A000/README.md) — title, character setup and opening sequence tested with the Mac development build
- [Bravely Default Flying Fairy HD Remaster](dm/games/0400DC401FCE6000/README.md)
- [BRIGANDINE ABYSS](dm/games/040010002804A000/README.md) — title, Story Mode opening and first tactical hex battle tested with the Mac development build
- [Bubsy 4D](dm/games/0400F9E025342000/README.md) — opening cutscene and 3D spaceship hub gameplay tested with the Mac development build
- [Clive Barker's Hellraiser: Revival](dm/games/04001A3028890000/README.md) — title, opening sequence and Prologue first-person gameplay tested with the Mac development build
- [Clubhouse Games: 51 Worldwide Classics](dm/games/040047700D540000/README.md) — title, first-run setup and Mancala tested with the Mac development build
- [Cronos: The New Dawn](dm/games/040023502410A000/README.md) — opening sequence and third-person gameplay tested with the Mac development build
- [Cyberpunk 2077](dm/games/0400DDB020648000/README.md)
- [DAVE THE DIVER – Nintendo Switch 2 Edition](dm/games/040097F018538001/README.md) — title, boat and opening Blue Hole dive tested with the Mac development build
- [DELTARUNE](dm/games/0400303021AAC000/README.md)
- [Devil May Cry 5](dm/games/0400CA902660C000/README.md)
- [Donkey Kong Bananza](dm/games/040074A01BF12000/README.md)
- [Drag x Drive](dm/games/040041601D83A000/README.md) — title, 3D arena flyover and opening Practice tutorial tested with the Mac development build (dual-mouse rolling requires Joy-Con 2 controllers)
- [Dragon’s Dogma 2: Dark Arisen](dm/games/0400BB80271AE000/README.md) — title, Character Creator, and opening Gaol gameplay tested with the Mac development build
- [DYNASTY WARRIORS 3: Complete Edition Remastered](dm/games/040081702541E000/README.md) — opening movie, menus, and Stage 1 (Battle of Chang Ban) gameplay tested with the Mac development build
- [DYNASTY WARRIORS: ORIGINS](dm/games/0400617024E42000/README.md) — opening cutscene and playable village sequence tested with the Mac development build
- [EA SPORTS FC 26](dm/games/0400C460219B2000/README.md)
- [EA SPORTS FC 27](dm/games/0400CE0025D42000/README.md) — opening, 3D menus and Kick Off Classic Match tested with the Mac development build
- [eFootball Kick-Off!](dm/games/0400984020BE8000/README.md)
- [ELDEN RING Tarnished Edition](dm/games/0400F5802371E000/README.md)
- [Fallout 4 Anniversary Edition](dm/games/0400B7A02454A000/README.md) — character-creation mirror and opening Sanctuary Hills tested with the Mac development build
- [Fast Fusion](dm/games/040041E0212AE000/README.md)
- [FATAL FRAME II: Crimson Butterfly REMAKE](dm/games/04005550254B8000/README.md) — opening cutscene and forest path tested with the Mac development build
- [FINAL FANTASY VII REBIRTH](dm/games/04008BE0262BC000/README.md) — opening and Sector 0 tested with the Mac development build
- [FINAL FANTASY VII REMAKE INTERGRADE](dm/games/040093D0233B0000/README.md)
- [Fire Emblem Fortune's Weave](dm/games/04007EF01F8AE000/README.md) — up to 120 fps
- [Hades II – Nintendo Switch 2 Edition](dm/games/0400A00019DE0000/README.md)
- [Harvest Moon: Echoes of Teradea – Nintendo Switch 2 Edition](dm/games/0400839022642001/README.md)
- [High On Life 2](dm/games/0400410024C4E000/README.md) — opening alley first-person gameplay tested with the Mac development build
- [HITMAN World of Assassination – Signature Edition](dm/games/04006CC0223D2000/README.md)
- [Hogwarts Legacy](dm/games/04009570209F8000/README.md)
- [Hollow Knight: Silksong – Nintendo Switch 2 Edition](dm/games/040013C00E930000/README.md)
- [HOT WHEELS INFINITE RUSH](dm/games/0400DBB02626E000/README.md) — title, 3D Garage, Hot Wheels City flyover and opening driving tested with the Mac development build
- [Hyrule Warriors: Age of Imprisonment](dm/games/04003F40232DE000/README.md)
- [Indiana Jones and the Great Circle](dm/games/0400C11023B5A000/README.md) — title, 3D main menu, and opening Peru gameplay tested with the Mac development build
- [It Takes Two](dm/games/0400D5302788C000/README.md) — title, 3D main menu, opening cutscenes and two-player split-screen in The Shed tested with the Mac development build
- [Kirby Air Riders](dm/games/040077201BE50000/README.md)
- [Kirby and the Forgotten Land – Nintendo Switch 2 Edition + Star-Crossed World](dm/games/04004D300C5AE001/README.md)
- [Kunitsu-Gami: Path of the Goddess](dm/games/04000470212CE000/README.md)
- [Lies of P: Complete Edition](dm/games/0400F0E024D46000/README.md)
- [Mario Kart 8 Deluxe](dm/games/0400152000022000/README.md)
- [Mario Kart World](dm/games/0400C3F00006E000/README.md)
- [Mario Tennis Fever](dm/games/0400D4201C6EA000/README.md)
- [Metroid Prime 4: Beyond – Nintendo Switch 2 Edition](dm/games/040019A01E2F2001/README.md)
- [Mewgenics](dm/games/04009B802881A000/README.md)
- [Mina the Hollower – Nintendo Switch 2 Edition](dm/games/0400DCD01F306000/README.md) — up to 120 fps
- [Minecraft Dungeons II](dm/games/04000D9025B16000/README.md) — title, lobby, intro cutscene and Escape from Squid Coast tested with the Mac development build
- [Minecraft: Nintendo Switch 2 Edition](dm/games/04008A90274EC000/README.md) — Vibrant Visuals world tested with the Mac development build
- [MONSTER HUNTER STORIES 3: TWISTED REFLECTION](dm/games/0400D1E0237CC000/README.md)
- [Monster Hunter Wilds](dm/games/04000D2024A7C000/README.md) — title, Character Creation, and opening Windward Plains gameplay tested with the Mac development build
- [MOUSE: P.I. For Hire](dm/games/040094B02455C000/README.md)
- [Nintendo Switch 2 Welcome Tour](dm/games/040057C02159A000/README.md)
- [Nintendo Switch Sports Resort](dm/games/04008E001F098000/README.md)
- [Onimusha: Way of the Sword](dm/games/0400D940263CC000/README.md) — title, opening cutscene and Rendaino gameplay tested with the Mac development build
- [Orbitals](dm/games/040032B023CA4000/README.md) — two players: a controller for player 2
- [Order of the Sinking Star](dm/games/04002D6025C92000/README.md) — opening corridor, pause menu and archway courtyard tested with the Mac development build
- [Overcooked! 2 – Nintendo Switch 2 Edition](dm/games/04006FD0080B2001/README.md)
- [Persona 3 Reload](dm/games/040091C0232EE000/README.md)
- [Pikmin 4 – Nintendo Switch 2 Edition](dm/games/0400B7C00933A000/README.md)
- [Pokémon Legends: Z-A – Nintendo Switch 2 Edition](dm/games/0400F43008C44001/README.md)
- [Pokémon Pokopia](dm/games/0400A3A01EE4C000/README.md)
- [Pokémon Scarlet – Nintendo Switch 2 Edition](dm/games/0400A3D008C5C000/README.md)
- [PRAGMATA](dm/games/0400C76024710000/README.md)
- [RAIDOU Remastered: The Mystery of the Soulless Army](dm/games/04003FB022F4E000/README.md) — opening sequence and Kuzunoha Training Hall tested with the Mac development build
- [Red Dead Redemption: Nintendo Switch 2 Edition](dm/games/040000B0196AA000/README.md)
- [Resident Evil 4](dm/games/0400569027BF4000/README.md)
- [Resident Evil 7 Biohazard Gold Edition](dm/games/0400101024F7A000/README.md)
- [Resident Evil Requiem](dm/games/0400A58024718000/README.md)
- [Resident Evil Village Gold Edition](dm/games/0400B78024F7E000/README.md)
- [RIICHI MAHJONG](dm/games/0400BD002562A000/README.md) — title, menus and 3D Mahjong match tested with the Mac development build
- [SHINOBI: Art of Vengeance](dm/games/04008D30269A4000/README.md) — title, opening movie and Oboro Village tested with the Mac development build
- [SnowRunner](dm/games/0400B3E026C64000/README.md) — title, main menu and opening Michigan scene tested with the Mac development build
- [Sonic Racing: CrossWorlds Nintendo Switch 2 Edition](dm/games/04006E001823C001/README.md) — opening, 3D hub and E-Stadium Grand Prix race tested with the Mac development build
- [Splatoon Raiders](dm/games/0400380020056000/README.md)
- [Star Fox](dm/games/0400E88025B1A000/README.md)
- [Star Wars Outlaws](dm/games/0400FED0215A4000/README.md)
- [Starsand Island](dm/games/0400C3F0272EE000/README.md)
- [Stellar Blade Complete Edition](dm/games/0400341027E14000/README.md)
- [STREET FIGHTER 6](dm/games/040078001CCF6000/README.md) — title, Fighting Ground, and 3D Character Select / Versus entry tested with the Mac development build
- [Super Mario Bros. Wonder – Nintendo Switch 2 Edition + Meetup in Bellabel Park](dm/games/040015100B514001/README.md)
- [Super Mario Galaxy 2 – Nintendo Switch 2 Edition](dm/games/0400FD8022DAA000/README.md)
- [Super Mario Odyssey](dm/games/0400000000010000/README.md)
- [Super Mario Party Jamboree – Nintendo Switch 2 Edition + Jamboree TV](dm/games/0400965017338001/README.md)
- [Super Meat Boy 3D](dm/games/040062C02722A000/README.md) — title, World 1 overworld and Level 1 gameplay tested with the Mac development build
- [Teenage Mutant Ninja Turtles: Splintered Fate – Nintendo Switch 2 Edition](dm/games/04005CF01E784001/README.md) — opening movies, title screen and Chapter One: The Sewers opening tested with the Mac development build
- [The Adventures of Elliot: The Millennium Tales](dm/games/0400B6302227E000/README.md)
- [The Elder Scrolls IV: Oblivion Remastered](dm/games/0400A71024D16000/README.md)
- [The Elder Scrolls V: Skyrim Anniversary Edition](dm/games/04008C6024BB4000/README.md)
- [The Legend of Zelda: Breath of the Wild – Nintendo Switch 2 Edition](dm/games/04007EF00011E001/README.md)
- [The Legend of Zelda: Ocarina of Time](dm/games/0400486024DEC000/README.md)
- [The Legend of Zelda: Tears of the Kingdom – Nintendo Switch 2 Edition](dm/games/0400F2C0115B6001/README.md)
- [The Witcher 3: Wild Hunt – Nintendo Switch 2 Edition](dm/games/040012F028BC2000/README.md)
- [TRUXTON EXTREME](dm/games/0400E5502720C000/README.md) — opening movies, tutorial, title screen and Stage 1 combat tested with the Mac development build
- [Two Point Museum](dm/games/0400A02022D2A000/README.md) — opening movies, main menu, county map and Memento Mile tested with the Mac development build
- [Virtua Fighter 5 R.E.V.O. World Stage](dm/games/0400322024480000/README.md) — opening movie, title screen, Main Menu and Arcade Stage 1 combat tested with the Mac development build
- [Wo Long Fallen Dynasty Complete Edition](dm/games/04009360204A8000/README.md) — opening movies, character creation and Village of Calamity tested with the Mac development build
- [Xenoblade Chronicles: Definitive Edition – Nintendo Switch 2 Edition](dm/games/0400FF500E34A001/README.md)
- [Xenoblade Chronicles 2 – Nintendo Switch 2 Edition](dm/games/0400E95004038001/README.md)
- [Xenoblade Chronicles 3 – Nintendo Switch 2 Edition](dm/games/040074F013262001/README.md)
- [Xenoblade Chronicles X: Definitive Edition – Nintendo Switch 2 Edition](dm/games/0400453019AA8001/README.md)
- [Yakuza 0 Director's Cut](dm/games/0400BBB020FF0000/README.md)
- [Yakuza Kiwami](dm/games/0400F65024266000/README.md) — opening sequence and Kamurocho street tested with the Mac development build
- [Yakuza Kiwami 2](dm/games/04007D1024268000/README.md) — opening sequence and Chapter 1 cemetery tested with the Mac development build
- [Yoshi and the Mysterious Book](dm/games/0400245021D2C000/README.md)

## Community front ends

Community projects build on nxnative with tools to turn your games into apps for your iPhone, iPad or Mac without the command line, and libraries to organize and launch them. They are separate projects: questions and bugs about them go to their own pages.

- [NX2Apple](https://github.com/LNPANDY/NX2Apple) — Mac builder with a shared iPhone/iPad game library.
- [NX Play](https://github.com/varyform/nx-native-wrapper) — Mac library with device installs and save sync.
- [NxNative Launcher](https://github.com/rennan101us/nxnative_Launcher) — Mac launcher with guided builds and controller mapping.
- [nxnative Easy](https://github.com/nalancer08/nxnative-easy) — Mac game library with guided builds, iPhone and iPad installation and signature renewal, and iCloud save sync.
- [LumaNX](https://github.com/Xc1Ym/LumaNX) — Mac game builder with IPA export.
- [Cartouche](https://github.com/cartouche-app/Cartouche) — iPhone and iPad game library with storage installs, signature renewal and save sync, plus a Mac builder and launcher.
- [nxCompile](https://github.com/LowRezBandit/nxcompile) — Mac builder with batch builds, live logs, icon handling and `env.txt` editing.
- [nxLaunch](https://github.com/LowRezBandit/nxlaunch) — Fullscreen TV-mode Mac launcher with controller navigation, themes, audio and haptics.
- [Console](https://github.com/vTanco/nxnative-console) — Controller-driven Mac TV launcher with per-game settings, mods, cheats and player profiles.
- [Native Tactics](https://github.com/nativetactics/native-tactics) — Mac builder and game library with one-click nxnative setup, Switch 1/2 filtering, save import/sync and achievements.
- [Cartridge](https://github.com/Eriksrevenge1/cartridge) — Mac library and builder (nxnative fork) with a controller-driven full-screen mode, per-game settings, mods, cheats, and iPhone and iPad installation.

## Requirements

- **Mac:** Apple silicon, macOS 26.6 or later. Building games requires Xcode 27.0 or later (Xcode 27.2 recommended/tested).
- **iPhone:** A17 Pro chip or later, with iOS 26 or later.
- **iPad:** M1 chip or later, with iPadOS 26 or later.

The games' textures are BC-compressed, which older iPhones cannot read. Switch 2 builds are tested on the Mac; check each game's note for device-specific validation.

For a game without a profile, the script writes a survey and tries a provisional build with guessed settings. That build may not start; see [Port another game](docs/development.md#port-another-game).

## How to play

A minimal macOS GUI ([`gui/`](gui/README.md), prebuilt `.dmg` in [Releases](https://github.com/seedds/nxnative/releases)) is provided as a bare-minimum alternative to the command line. For a fuller library or launcher experience, see the [community front ends](#community-front-ends) above.

For a Switch 2 game, follow the [Switch 2 build instructions](#switch-2-games) with a `.nup` file or a dump folder.

### Build from the command line

You need a Mac with macOS 26.6 or later, [Xcode](https://developer.apple.com/download/all/?q=Xcode%2027.2) 27.2 (recommended; Xcode 27.0 or later minimum), [Homebrew](https://brew.sh) and an arm64 build of Python 3.12 or newer. To build an IPA, install Xcode's iOS platform (Xcode → Settings → Components).

The shaders are tested with Xcode 27.2's Metal compiler (minimum: Xcode 27.0 / Metal 32023.920; other versions at or above the minimum build with a note). Select Xcode before step 1: `sudo xcode-select -s /Applications/Xcode.app`. With several Xcode versions installed, name the recommended one `Xcode-27.2.app` and select it with `sudo xcode-select -s /Applications/Xcode-27.2.app`.

**1. Install the tools** (only once), in Terminal:

```
xcodebuild -downloadComponent MetalToolchain
git clone https://github.com/seedds/nxnative.git && cd nxnative
brew install xcodegen zstd glslang
python3 -m pip install lz4 "capstone>=5,<6" fonttools nsz zbic "backports.zstd; python_version < '3.14'"
```

**2. Put your Switch 1 game in a folder.** Include any updates and DLC you want to pack. The script reads `.nsp`, `.xci`, `.nsz` and `.xcz` files.

```
~/Games/MarioWonder/
  Super Mario Bros. Wonder [010015100B514000][v0].nsp
  Super Mario Bros. Wonder [010015100B514800][v327680].nsp
```

**3. Build**, with your game folder and your `prod.keys`:

```
python3 scripts/build_ipa_from_nsp.py ~/Games/MarioWonder -k ~/keys/prod.keys
```

For a Mac app, add `--platform mac-app` and open the resulting `.app` in Finder. By default, the script saves the IPA or Mac app in the game's folder. See [The packing script in detail](docs/development.md#the-packing-script-in-detail) for all options.

The first build takes 30–60 minutes and needs about twice the game's size plus 10 GB of free disk space. Rebuilding is much faster.

### Install

Install the IPA on your iPhone or iPad with a sideloading tool such as AltStore, Sideloadly or LiveContainer. If your tool offers **Increased Memory Limit**, turn it on: the bigger games need it. Note that LiveContainer disables Game Mode and caps apps at ~6 GB even on 12 GB iPhones (versus ~8 GB when installed directly, e.g. with `--prepare-xcode` and Xcode or a tool that enables Game Mode / Increased Memory Limit); for the heaviest games (such as *Ocarina of Time*), install directly rather than through LiveContainer.

Game too big to install? Build again with `--romfs separate`, and run the command the script prints once to copy the game files to your phone ([Quick reinstalls](docs/development.md#quick-reinstalls)). With AltServer, also add `--shader-files`: it cannot install a file of 2 GiB or more.

If a sideloading tool fails to extract a large IPA, try `--prepare-xcode` and [install from Xcode](docs/development.md#build-and-run-on-a-device-with-xcode).

Controls, saves and settings: [Playing](docs/playing.md).

### Switch 2 games

Build a Switch 2 game from one [NUP](https://github.com/a55uka/nup) container (a `.nup` file) or a dump folder. Both inputs work without `prod.keys`. If the game has no profile in this project, the script surveys it and creates a provisional profile. The resulting build may fail to boot. See [Port another game](docs/development.md#port-another-game).

**From a `.nup` file**, which holds the base game, its updates and DLC. Give the file, or a folder that holds it:

```
python3 scripts/build_ipa_from_nsp.py ~/Games/DonkeyKongBananza.nup --platform mac-app
```

[Hyrule Warriors: Age of Imprisonment](dm/games/04003F40232DE000/README.md) is played this way: its 47 GB NUP unpacks in under five minutes. A NUP that carries the game's control data (its NACP) and icon gives the app the game's name and icon; otherwise the name comes from the game's profile and the app has no icon unless you give it one with `--icon <image>` (`ICON` in Spyder; a JPEG or PNG of any size). The script also reads [NUPs with shifted metadata numbers](docs/reference/packing.md#a-nup-icon-is-written-as-control-data).

A Nintendo Switch 2 Edition of a Switch 1 game can hold both of its programs in one NUP: the Switch 1 program with the game data, and the Switch 2 program, which reads that data from the Switch 1 program and its Switch 2 files from the upgrade add-on. The script packs the Switch 2 program, with the Switch 1 program's game files beside its own and the add-on as DLC; `--program 0` packs the Switch 1 program instead.

The base game, its updates and its DLC can also be separate `.nup` files: put them in one folder, with no other game's, and give the folder. An update can hold the whole game or only the files that changed (`nupmngr diff`); for the second kind, add the base game and every update in between.

A NUP without the base game can have an empty base record or omit the base record entirely. With no base record, every update must be marked `standalone_update`. In either case, the script reports that it is using the selected update as the whole game. That update needs a complete ExeFS and RomFS. If files are missing, add the NUP with the base game to the folder. The script selects the newest update by default. Use `--package v<N>` to select another update. `v0` requires a base game. For a NUP without embedded DLC, pass `--aoc-dir <folder>` with numbered DLC RomFS images (`1.img`, `2.img`, …) ([Separate DLC for a NUP](docs/reference/packing.md#separate-dlc-for-a-nup)).

**From a folder of files**. The script expects this layout (`updates` and `dlc` are optional):

```
~/Games/DonkeyKongBananza/
  base/exefs/                     main, main.npdm, sdk, rtld
  base/romfs/
  updates/458752/exefs/           the update's version, as a decimal number
  updates/458752/romfs/           the patched RomFS, not a patch
  dlc/040074a01bf13001/0/romfs/   the DLC's title ID
```

```
python3 scripts/build_ipa_from_nsp.py ~/Games/DonkeyKongBananza --platform mac-app
```

You can also pass a complete update folder directly, for example `~/Games/DonkeyKongBananza/updates/458752`. The script treats a folder with `exefs/` and `romfs/` at its root as `base/`, including folders made by `nup extract`. Use `--icon <image>` (`ICON` in Spyder) to supply an icon for the app. To turn a dump folder into a NUP, run `nup pack ~/Games/DonkeyKongBananza game.nup`. See [The packing script in detail](docs/development.md#the-packing-script-in-detail) for more options.

## Discussions

Use [Discussions](https://github.com/seedds/nxnative/discussions) for questions, ideas and reports on how games run on your Mac or iPhone. File bug reports in [Issues](https://github.com/seedds/nxnative/issues) and include the log. Follow frame rate, resolution and which Macs hold 60 fps in [Ocarina of Time: state on main](https://github.com/seedds/nxnative/discussions/1789).

Packaged Mac and iOS apps for NVN games share new pipelines automatically and can download updated community lists from settings ([Prewarm contributions](docs/settings.md#prewarm-contributions)).

## For developers

[How it works](docs/development.md) · [Game notes](dm/games/README.md#games) · [Bring-up and debugging](docs/agents/README.md) · [Front ends](docs/frontends.md) · [Contributing](CONTRIBUTING.md)

## Acknowledgements

This project is built on other people's work ([licenses](dm/third_party/README.md)):

- **[d2r-mobile](https://github.com/jhaizhou-ops/d2r-mobile)** (MIT) developed this native-execution approach, for Diablo II: Resurrected. nxnative started as a copy of its generic parts: the NSO rewriter, the host that stands in for Horizon, the NVN-on-Metal layer and the iOS app shell. Fixes go both ways.
- **Ryujinx** (MIT): its shader translator (`Ryujinx.Graphics.Shader`, `Ryujinx.Common` and `Spv.Generator` 1.3.2, in `dm/third_party/ryujinx` with a few fixes listed in [its README](dm/third_party/ryujinx/README.md)) turns the games' shaders into SPIR-V. Its emulation of the kernel and system services is also a reference when the host's behaviour is in doubt.
- **[Atmosphère](https://github.com/Atmosphere-NX/Atmosphere)**: its kernel, mesosphère, is the reference for Horizon's synchronization semantics (address arbiter, condition variables).
- **[LibHac](https://github.com/Thealexbarney/LibHac)**: reads NSPs and layers updates over the base game in `dm/tools/nx_extract`.
- **[SPIRV-Cross](https://github.com/KhronosGroup/SPIRV-Cross)**: SPIR-V to Metal Shading Language.
- **[glslang](https://github.com/KhronosGroup/glslang)** compiles the GLSL of OpenGL games to SPIR-V for it.
- **[MacNativeGames](https://github.com/ly05010419/MacNativeGames)** (MIT): the GPU widening of 8-bit indices and in-pass clears in `dm/gfx/nvn/nvn_mtl.m`, and the visibility-counter lowering in the shader translator.

## License

MIT ([LICENSE](LICENSE)). Third-party code keeps its own license ([dm/third_party](dm/third_party/README.md)).
