# FINAL FANTASY X/X-2 HD Remaster, cartridge release (`0100B3600AE9A000`)

Cartridge base game 1.0.0 (`v0`), SDK 5.4.0: the same collection as the eShop release ([0100BC300CB48000](../0100BC300CB48000/README.md)), whose note covers the engine, the NRO loading, the VBF archives and the shared host fixes. Square Enix / Virtuos PhyreEngine, FMOD, NVN. Modules `main`, `subsdk0` (NintendoSDK_movie) and `sdk`; `subsdk0` (`41097c43…`) and `sdk` (`26ffb122…`) are the eShop release's builds, `main` (`f7d7c90d…`) is not. The profile uses the shared host and rewriter, with no per-build cuts.

## What it needs

The eShop profile's keys, unchanged ([its note](../0100BC300CB48000/README.md#what-it-needs)): the 4 GB address layout with `sys_resource 0x0`, `modules main subsdk0 sdk`, `mem_used 0x8000000` and the `zip_store` list. Only the identity, the `build` row and `shader_note` differ.

Without this profile, `scripts/build_ipa_from_nsp.py` does not recognise the cartridge: its title ID and its `main` are not registered ("no profile registers its main build"), so it surveys the game and would guess a provisional profile.

## Files and shaders

- No add-on content. The cartridge's base RomFS holds both games: `data/FFX_Data.vbf`, `data/FFX2_Data.vbf` (in the eShop release, DLC index 1), `data/Common_Data.vbf`, `data/metamenu.vbf`, the movies under `FFX_Data/`, `FFX-2_Data/` and `MetaMenu/`, and the same 1,432 NROs registered by 1,432 NRR files. 3,057 files, 26.9 GB.
- The split of the cartridge, made at build time: 5,752 unique programs (974 vertex, 4,778 pixel) and 1,948 padding pairs, the same keys as the eShop release's, found in the base RomFS instead of `/aoc/1/`; all 5,752 translated for the Mac and for iOS.

## On the Mac

Use the command printed by `scripts/build_ipa_from_nsp.py --platform mac`. On an Apple M2 Max Mac Studio (32 GB, macOS 27.0.1 `26A434`, Xcode 27.2 `27B52`), headless and without sound, driven through `DM_CTL`:

- the collection launcher, about 25 seconds after start;
- FFX, fresh save: the opening sequence with its credits up to the ruined Zanarkand scene, then the title's Load with "There is no saved data." The `smoke.tsv` route (the eShop one) reaches the same scene at 62–70 s;
- FFX from saves loaded from the title's Load list: the field at Mushroom Rock and the Djose Highroad, the main menu, the Sphere Grid, and a random battle (two Basilisks) with attacks, damage, Stone Gaze petrification and the return to the field;
- X-2 from the launcher (`Down`, `Down`, `A`): its title (New Game / Load), New Game and the start of its opening movie.

The game sets its own present interval: 30 fps in the field, the opening and the Sphere Grid, 60 fps in the main menu and in that battle (the random battles below, on the Mac and the iPhone, stayed at 30 fps). The host followed every change; no frame of the battle was a long frame, with 2–3 ms of GPU time per frame. After loading a save and fighting, the host reported about 4.0 GB resident and 1.0 GB of Metal allocations. The build had no `[RED]` line; the runs had one each when opening the Sphere Grid and when starting X-2's movie (Open). With the Mac build of 2026-11-28 (this profile on `main` of that day), the launcher, FFX from a save (field and a random battle at 30 fps) and X-2's title were played again, without a `[RED]` line (the Sphere Grid and X-2's movie were not opened).

## iPhone

- **Plays at 30 fps** on an iPhone 17 Pro Max (A19 Pro, iOS 27.2.1) with the IPA of 2026-11-28 (this profile on `main` of that day, `--romfs separate`, 454 MB, signed with a test bundle ID that carries the increased memory limit and extended virtual addressing entitlements; the 28.9 GB RomFS image copied with `scripts/push_romfs.sh`): the collection launcher, FFX's title and Load, a save at the Djose Highroad, the field and a random battle with attacks, then after a relaunch X-2 from the launcher to its title. About 8 minutes over two runs, driven through `DM_CTL`. Every 300-frame window had a median frame time of 33.31 to 33.38 ms; about 1.5 GB resident and 1.0 GB of Metal allocations in the field and the battle; no `[RED]` line.

## Found on this game

- The eShop release's findings hold for this one ([its list](../0100BC300CB48000/README.md#found-on-this-game)); nothing new was needed for the cartridge.

## Open

- One `[RED] no render target could get an MTLTexture` line when the Sphere Grid opens, and one when X-2's opening movie starts (as on the eShop release); the Sphere Grid and the movie then display normally.
- X-2 beyond the start of its opening movie, Eternal Calm, Last Mission and the bonus movies were not checked.
- On an iPhone, the unmodified app was played only as above (launcher, FFX from a save to a battle, X-2's title), and no iPad was tried. On an iPhone 17 Pro Max and an iPhone Duo, FFX from this cartridge was played for many hours (field, battles, menus, saves) with an earlier `main` (`c56ec4d`) and a locally modified app.
- That locally modified app (touch controls laid out for this game, other changes outside nxnative's standard interface) is kept as patches in a separate personal repository: [optimisation-ios-final-fantasy-x-nxnative](https://github.com/LEBRUNtho/optimisation-ios-final-fantasy-x-nxnative).
