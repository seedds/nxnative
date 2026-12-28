# Ocarina Of Time (Ascension)

An Apple silicon build of the Switch 2 edition, based on [nxnative](https://github.com/seedds/nxnative). [Read the plain-text project summary](ASCENSION.txt).

## Ascension 2.0 · build 27

Choose Match Display + Frame Generation to use the display aspect ratio
with a 30 FPS base target and optional intermediate frames. Keep 3D at
full resolution selects the docked scene at 100% and disables dynamic
scaling. Expect 1920 × 1080 at 16:9 or 1920 × 1200 at 16:10 in supported
scenes. Check the log for actual dimensions before MetalFX. Higher
resolution can reduce frame rate. Movies and effects may use other sizes.

The scene filter smooths diagonal edges before upscaling when frame
generation is requested. The final display filter limits contrast changes
during enlargement. Frame generation can skip frames under GPU load.
This build adapts NXNative changes 26a805041 and b5c4430d6 to reduce
redundant memory mapping and keep display and upload work independent
of the main graphics encoder.

Use WASD to move, the mouse to look, Space for A, left click for B,
right click for R and Shift for ZL. Press Option to release the pointer.
Use a controller button or move a stick to switch back to the gamepad.
Bindings and camera sensitivity can be changed in the launcher.

### Build 18

Temporal AA defaults on for new profiles. With MetalFX Spatial, frame generation
off and sharpness below 100%, it reprojects the previous resolved scene using
camera and depth before HUD composition. It rejects inconsistent depth and
color and resets on gaps. A fixed spatial filter follows contours even when
depth or camera data is missing. The log tracks input and output sizes, history
use, resets and fallback counts. A Metal motion pass estimates backward
vectors on 4×4 footprints from the current scene and previous linear history.
Each edge pixel chooses between camera reprojection and nearby motion candidates
using color, depth and match confidence. These are image-derived vectors, not
per-mesh data. Fast movement, repeated textures and disocclusions can still
cause trails. Choose Spatial to disable history.

Gameplay depth of field defaults off on supported MainField profiles. Enable it
in Graphics to restore the original field lens effect.

Three other Graphics controls use private settings generated from the
local game at packaging time. Foliage uses original files by default. The optional distance control only
changes existing float values in place, preserving resource sizes and key tables.
The main shadow maps request 1536 per side, and the water option requests
reflections, full updates and a 256 cube map limit. Scene support varies.
The original game image stays intact.

Graphics → Stabilized uses a single previous linear input before HUD composition.
It limits history to consecutive frames of matching size and rejects large color
changes. This is a screen-space filter without motion vectors. Spatial disables
history. Display → HDR highlights follows screen headroom. Automatic display
profiles offer four rendering budgets. Balanced is the default.

The 1.7 update improved Metal render-target clears, texture tracking, pass synchronization
and OoT pipeline prewarm list from nxnative b8938182a. The installer detects
1.1.1 or 1.1.3 by program module IDs. It builds the revision you supply.
Changing Ascension versions alone does not update the game data.

Performance → Automatic display profile selects 30 FPS on an external TV
and 40 FPS on the built-in 120 Hz ProMotion panel at launch. A fixed
60 Hz laptop mode falls back to 30. Disable automation for manual settings.
Both profiles disable frame generation and apply edge smoothing before the HUD.
Balanced uses 16× anisotropic filtering and renders at 100% on the built-in
display and 90% on TV. Quality also uses 100% on the laptop and 95% on TV.
Turn off **100% render scale on MacBook** under Scene detail to restore 80%
for Balanced or 90% for Quality on 120 Hz ProMotion. The percentage applies
to the game image before MetalFX. Performance keeps 8× filtering with 80%
on TV and 70% on ProMotion. Ultra always uses 100% on both. MetalFX sharpness at
maximum bypasses the mixed scene pass and edge smoothing.

To exercise the scene filter under Metal validation, run
`make -C dm/gfx/tests GAME=0400486024DEC000 check_ascension_stable`.

### Ascension 1.6 · build 10

Choose Performance → Smooth 60 for a 16:9 TV. This targets 30 rendered
frames plus up to 30 MetalFX intermediate frames. The scene uses 80%
linear render scale, 8× surface filtering and MetalFX reconstruction.
Direct 60 targets 60 native frames at 70% scale. Neither guarantees 60 FPS.
Build 27 also supports Match Display with interpolation.

Sound → Center Head Tracking uses an optional local Core Motion stream
on supported headphones. Face forward before choosing it. The first
sample sets center. Direct tracking disables the mixer's own rotation
while it supplies angles. Stale data returns control to Apple. No motion
samples are saved. Use Apple Automatic Tracking to leave calibrated mode.

Diagnostics reports the connected device and save state. A provider error
keeps play local until a later successful comparison. A pending iCloud
upload is never labeled up to date.

### Ascension 1.5.2 · build 9

Automatic routes the six-channel game mix through Apple SpatialMixer on
AirPods Pro 3 and AirPods 4 and requests head tracking. Switching outputs
rechecks the route. The Sound menu shows the rendering mode. Headphones
receive two spatially rendered channels. Fixed and Stereo remain available.

### Ascension 1.5.1 save sync

The Mac launcher shows iCloud Drive status above the settings. Click the
status to check again. The game keeps a local save and syncs committed
progress through iCloud Drive → nxnative Saves → 0400486024DEC000.
If both copies changed, choose which save to use when starting the game.
Play Offline keeps progress on this Mac until a later sync. Use the same
iCloud account and title on each Mac, and finish saving before switching.

### Ascension 1.5 rendering changes

This update combines Ascension’s Mac launcher and native MetalFX interpolation with
nxnative at 87100a3e3. The full shader build uses translation chain 61b12039b76a.
The build prepares GPU-specific pipelines from the title profile. Save paths,
application identifiers and existing launcher choices remain unchanged.

Choose 30 fps for the default pace, 40 fps for a 120 Hz screen, or 60 fps when
the GPU can keep up. The new render scale adjusts the scene independently of
the display. Match Display keeps the taller camera and HUD on supported screens.
The game’s PQ signal is converted to linear extended range for macOS HDR displays.

Experimental MetalFX interpolation needs 30 fps, Original 16:9 and MetalFX scene
reconstruction. It skips generated frames when depth, camera data, colour mapping
or timing are unsuitable. Hardware support and scene complexity matter.
No gameplay performance figure is implied by the offline pipeline count.

## Install Ocarina of Time Ascension on a Mac

1. [Download Ascension Installer](dm/mac/ascension-installer/Ascension-Installer.zip?raw=true), unzip it, and open **Ascension Installer.app**.
2. Choose your own Switch 2 Ocarina of Time `.nup` for 1.1.1 (v131072) or 1.1.3 (complete base package), then choose an installation folder.
3. Click **Build & Install**. The app builds locally and appears in the folder you chose. A compatible Ascension install in that folder keeps its saves and preferences.

The installer includes the Ascension build source. Your NUP is the game input and stays on your Mac. An Apple silicon Mac with macOS 26.6 or later, full Xcode with the Metal Toolchain, and [Homebrew](https://brew.sh) tools are required. The first build can take several hours. [Installer setup and source](dm/mac/ascension-installer/README.md).

## Upstream nxnative project

Play your own Nintendo Switch and Switch 2 games natively on Apple silicon Macs, iPhone and iPad. One script packs your game into a Mac app or an unsigned IPA that you sideload.

It is not an emulator: the game's own code runs directly on the Apple chip, with Switch graphics rebuilt on Metal. Nothing from any game is in this repository, and the project is not affiliated with Nintendo or any game publisher.

[Games](#games) · [Community front ends](#community-front-ends) · [Requirements](#requirements) · [How to play](#how-to-play) · [Discussions](#discussions) · [For developers](#for-developers)

## Games

Browse the community [Game Compatibility List](https://heyflorin.github.io/nx-game-list/) ([source](https://github.com/heyflorin/nx-game-list)) to filter games by platform and status or check your own games folder against the expected updates.

The full [tested games table](dm/games/README.md#games) includes original Switch games, tested builds, engines and graphics APIs. Each game's note records its tested platforms, progress and known issues.

These Switch 2 games have passed Mac gameplay testing. Build them from a [`.nup` file or a dump folder](#switch-2-games):

- [Animal Crossing: New Horizons – Nintendo Switch 2 Edition](dm/games/04006F8002326000/README.md)
- [Bravely Default Flying Fairy HD Remaster](dm/games/0400DC401FCE6000/README.md)
- [Cyberpunk 2077](dm/games/0400DDB020648000/README.md)
- [DELTARUNE](dm/games/0400303021AAC000/README.md)
- [Devil May Cry 5](dm/games/0400CA902660C000/README.md)
- [Donkey Kong Bananza](dm/games/040074A01BF12000/README.md)
- [EA SPORTS FC 26](dm/games/0400C460219B2000/README.md)
- [eFootball Kick-Off!](dm/games/0400984020BE8000/README.md)
- [ELDEN RING Tarnished Edition](dm/games/0400F5802371E000/README.md)
- [Fast Fusion](dm/games/040041E0212AE000/README.md)
- [FINAL FANTASY VII REBIRTH](dm/games/04008BE0262BC000/README.md) — opening and Sector 0 tested with the Mac development build
- [FINAL FANTASY VII REMAKE INTERGRADE](dm/games/040093D0233B0000/README.md)
- [Fire Emblem Fortune's Weave](dm/games/04007EF01F8AE000/README.md) — up to 120 fps
- [Harvest Moon: Echoes of Teradea – Nintendo Switch 2 Edition](dm/games/0400839022642001/README.md)
- [HITMAN World of Assassination – Signature Edition](dm/games/04006CC0223D2000/README.md)
- [Hogwarts Legacy](dm/games/04009570209F8000/README.md)
- [Hollow Knight: Silksong – Nintendo Switch 2 Edition](dm/games/040013C00E930000/README.md)
- [Hyrule Warriors: Age of Imprisonment](dm/games/04003F40232DE000/README.md)
- [Kirby Air Riders](dm/games/040077201BE50000/README.md)
- [Kirby and the Forgotten Land – Nintendo Switch 2 Edition + Star-Crossed World](dm/games/04004D300C5AE001/README.md)
- [Kunitsu-Gami: Path of the Goddess](dm/games/04000470212CE000/README.md)
- [Lies of P: Complete Edition](dm/games/0400F0E024D46000/README.md)
- [Mario Kart 8 Deluxe](dm/games/0400152000022000/README.md)
- [Mario Kart World](dm/games/0400C3F00006E000/README.md)
- [Mario Tennis Fever](dm/games/0400D4201C6EA000/README.md)
- [Metroid Prime 4: Beyond – Nintendo Switch 2 Edition](dm/games/040019A01E2F2001/README.md)
- [Mina the Hollower – Nintendo Switch 2 Edition](dm/games/0400DCD01F306000/README.md) — up to 120 fps
- [Nintendo Switch 2 Welcome Tour](dm/games/040057C02159A000/README.md)
- [Nintendo Switch Sports Resort](dm/games/04008E001F098000/README.md)
- [Orbitals](dm/games/040032B023CA4000/README.md) — two players: a controller for player 2
- [Overcooked! 2 – Nintendo Switch 2 Edition](dm/games/04006FD0080B2001/README.md)
- [Persona 3 Reload](dm/games/040091C0232EE000/README.md)
- [Pikmin 4 – Nintendo Switch 2 Edition](dm/games/0400B7C00933A000/README.md)
- [Pokémon Legends: Z-A – Nintendo Switch 2 Edition](dm/games/0400F43008C44001/README.md)
- [Pokémon Pokopia](dm/games/0400A3A01EE4C000/README.md)
- [Pokémon Scarlet – Nintendo Switch 2 Edition](dm/games/0400A3D008C5C000/README.md)
- [PRAGMATA](dm/games/0400C76024710000/README.md)
- [Red Dead Redemption: Nintendo Switch 2 Edition](dm/games/040000B0196AA000/README.md)
- [Resident Evil 4](dm/games/0400569027BF4000/README.md)
- [Resident Evil 7 Biohazard Gold Edition](dm/games/0400101024F7A000/README.md)
- [Resident Evil Requiem](dm/games/0400A58024718000/README.md)
- [Splatoon Raiders](dm/games/0400380020056000/README.md)
- [Star Fox](dm/games/0400E88025B1A000/README.md)
- [Stellar Blade Complete Edition](dm/games/0400341027E14000/README.md)
- [Super Mario Bros. Wonder – Nintendo Switch 2 Edition + Meetup in Bellabel Park](dm/games/040015100B514001/README.md)
- [Super Mario Odyssey](dm/games/0400000000010000/README.md)
- [Super Mario Party Jamboree – Nintendo Switch 2 Edition + Jamboree TV](dm/games/0400965017338001/README.md)
- [The Adventures of Elliot: The Millennium Tales](dm/games/0400B6302227E000/README.md)
- [The Elder Scrolls IV: Oblivion Remastered](dm/games/0400A71024D16000/README.md)
- [The Elder Scrolls V: Skyrim Anniversary Edition](dm/games/04008C6024BB4000/README.md)
- [The Legend of Zelda: Breath of the Wild – Nintendo Switch 2 Edition](dm/games/04007EF00011E001/README.md)
- [The Legend of Zelda: Ocarina of Time](dm/games/0400486024DEC000/README.md)
- [The Legend of Zelda: Tears of the Kingdom – Nintendo Switch 2 Edition](dm/games/0400F2C0115B6001/README.md)
- [The Witcher 3: Wild Hunt – Nintendo Switch 2 Edition](dm/games/040012F028BC2000/README.md)
- [Xenoblade Chronicles: Definitive Edition – Nintendo Switch 2 Edition](dm/games/0400FF500E34A001/README.md)
- [Xenoblade Chronicles 2 – Nintendo Switch 2 Edition](dm/games/0400E95004038001/README.md)
- [Xenoblade Chronicles 3 – Nintendo Switch 2 Edition](dm/games/040074F013262001/README.md)
- [Xenoblade Chronicles X: Definitive Edition – Nintendo Switch 2 Edition](dm/games/0400453019AA8001/README.md)
- [Yakuza 0 Director's Cut](dm/games/0400BBB020FF0000/README.md)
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

**From a `.nup` file**, which holds the base game, its updates and DLC in one file. Give the file, or a folder that holds it:

```
python3 scripts/build_ipa_from_nsp.py ~/Games/DonkeyKongBananza.nup --platform mac-app
```

[Hyrule Warriors: Age of Imprisonment](dm/games/04003F40232DE000/README.md) is played this way: its 47 GB NUP unpacks in under five minutes. A NUP that carries the game's control data (its NACP) and icon gives the app the game's name and icon; otherwise the name comes from the game's profile and the app has no icon unless you give it one with `--icon <image>` (`ICON` in Spyder; a JPEG or PNG of any size). The script also reads [NUPs with shifted metadata numbers](docs/reference/packing.md#a-nup-icon-is-written-as-control-data).

A Nintendo Switch 2 Edition of a Switch 1 game can hold both of its programs in one NUP: the Switch 1 program with the game data, and the Switch 2 program, which reads that data from the Switch 1 program and its Switch 2 files from the upgrade add-on. The script packs the Switch 2 program, with the Switch 1 program's game files beside its own and the add-on as DLC; `--program 0` packs the Switch 1 program instead.

A NUP without the base game can have an empty base record or omit the base record entirely. With no base record, every update must be marked `standalone_update`. In either case, the script reports that it is using the selected update as the whole game. That update needs a complete ExeFS and RomFS. If files are missing, pack a NUP with the base game. The script selects the newest update by default. Use `--package v<N>` to select another update. `v0` requires a base game. For a NUP without embedded DLC, pass `--aoc-dir <folder>` with numbered DLC RomFS images (`1.img`, `2.img`, …) ([Separate DLC for a NUP](docs/reference/packing.md#separate-dlc-for-a-nup)).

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
