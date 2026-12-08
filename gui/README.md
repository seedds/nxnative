# nxnative macOS GUI

> [!NOTE]
> This GUI is provided as a **bare-minimum alternative to the CLI** (`scripts/build_ipa_from_nsp.py` and launching built Mac apps). It intentionally stays simple and single-page; for richer libraries, device sideloading, or advanced management features, see the [community front ends](../README.md#community-front-ends).

Single-page native SwiftUI macOS app for checking/repairing your build environment, building Switch / Switch 2 games into Mac apps or iOS IPAs, and organizing/launching your built Mac games. Built against [`docs/frontends.md`](../docs/frontends.md) and [`docs/launcher.schema.json`](../docs/launcher.schema.json).

## Features

- **Environment Check & Repair**: `NxNative.app` bundles the `nxnative` build files (`dm/`, `scripts/`, `LICENSE`, omitting per-game prewarm seed lists to keep the app small; games fetch their own list on demand via **Update prewarm list**) and unpacks them automatically into `~/Library/Application Support/nxnative/bundled-repo` on launch or after an app update, so no separate GitHub clone is required (Settings can still point at a custom local checkout). Automatically checks GitHub Releases for newer `NxNative.app` builds (also in **nxnative › Check for Updates…** and Settings), verifies the `.dmg` SHA-256 checksum, and updates and relaunches in place (or opens the `.dmg` when run outside a writable `.app` bundle). Automatically checks the repository, Xcode, Metal toolchain, Homebrew, CLI tools (`xcodegen`, `zstd`, `glslang`), arm64 Python 3.12+, and required Python packages (`lz4`, `capstone>=5,<6`, `fonttools`, `nsz`, `zbic`, `backports.zstd`). Offers one-click **Repair All** or per-item repair with live output streaming. Python is found in a virtual environment first (`$VIRTUAL_ENV`, `.venv` or `venv` in the checkout, `<checkout>-venv` or `venv` beside it, `venv` at the root of its drive); in Settings, choose the venv folder or its `bin/python3`, which is kept as the venv's path (the file panel would otherwise resolve it to the base interpreter, which lacks the venv's packages).
- **Game Builder (Mac `.app` & iOS `.ipa`)**: Drag-and-drop Switch 1 NSP/XCI folders (with `prod.keys`) or Switch 2 `.nup` / dump folders onto the page, track live stage/step/ETA progress via `scripts/build_ipa_from_nsp.py --progress json`, cancel via `SIGTERM`, and automatically add newly built Mac `.app` bundles to your library. Builds queue: while one runs, **Add to Queue** (the builder) and **Rebuild** (a game's right-click menu or view) put more behind it, each with the settings it had when added, and the build card lists what is up next (removable, **Clear Queue**) and what finished this session. A game waits in the queue once; **Cancel Build** stops only the running build; a queued Rebuild whose game is running when its turn comes is skipped rather than replace the app in use. Settings' **Build Folders** keep the game files, builds and apps on separate drives: the **Apps Folder** takes every app a build gives no Output (`-o <folder>/`, under the game's own name; it is also scanned for the library), and the **Builds Folder** every build folder a build gives no Work Dir (`--build-root`: `<folder>/<title ID>_build`). A folder that does not exist stops the build, so a disconnected drive is never replaced by a folder on the startup disk.
- **Your Games & Per-Game Inspector**: Grid of built Mac `.app` games with Play/Stop (`DM_LAUNCHER=0` + `DM_EVENTS` session tracking). A game played from here runs as the GUI's child, so macOS asks for nxnative (once per GUI build) when a game first uses Bluetooth (Switch 2 controllers), the microphone or the local network, and Input Monitoring is allowed for nxnative too; the GUI's `Info.plist` carries those usage strings ([Privacy permissions on Mac](../docs/frontends.md#privacy-permissions-on-mac)). **Rebuild** (a game's right-click menu, or its view) builds a game again over its app, in place, with its last build's settings (saved per title ID in `~/Library/Application Support/nxnative/<title ID>/last_build.json` by both `scripts/build_ipa_from_nsp.py --platform mac-app` and the GUI, with `UserDefaults` fallback), so after a pull nothing has to be entered again; an older app without saved settings prompts once to pick its source folder or `.nup` file and remembers it on success. **Rebuild Outdated** / **Rebuild All** in the Your Games header queues rebuilds for all outdated (or all) games sequentially. **Clean Build Folder…** (a game's right-click menu) deletes its `<title ID>_build` folder for space, as the script reported it (the game event's `build`), after a confirmation: the app keeps working, and the next build makes the folder again. A Work Dir named by hand is never deleted. **Delete build folder after build** (More Options) does it after each build that succeeds. Each app is compared with the checkout by the `DMCommit` and `DMChain` stamps it carries (again whenever the GUI comes to the front): **Rebuild** in orange when its shader chain differs from the checkout's, "N behind" when it was built from an older commit of the current branch, and "Other branch" when its commit is not in the current branch (its shaders may be newer than the checkout's, so it is not called stale). Clicking any game opens a sheet with dynamic `dm/launcher.json` settings (`CFPreferences` storage), the launcher window's Prewarm rows (**Update prewarm list**, run by the app itself with `--update-prewarm`, so an app packed before that command asks to be rebuilt first; and the community upload switch, `prewarm.upload`), Cloud Saves, Controls, `env.txt`, Atmosphère cheats, multi-user save backup, and live `.log` / `.prev.log` viewer.

## Quick Start

Build and launch `gui/dist/NxNative.app` (pass `--dmg` to also package a compressed `.dmg`):

```sh
./gui/build_app.sh
open gui/dist/NxNative.app

# Build app + drag-to-Applications .dmg:
./gui/build_app.sh --dmg
```

## Automated GitHub Releases

[`.github/workflows/gui-release.yml`](../.github/workflows/gui-release.yml) runs whenever `gui/` or any bundled build file (`dm/`, `scripts/`, `LICENSE`, excluding tests, per-game READMEs, and per-game prewarm seed lists) changes on `main` (and on `workflow_dispatch`), cancels any older in-progress release when a newer commit arrives, runs `swift test --package-path gui`, stamps a UTC datetime build number (`gui-v1.0.<YYYYMMDDHHMM>`), bundles the repository build files into `NxNative.app`, publishes `NxNative-1.0.<YYYYMMDDHHMM>.dmg`, and prunes older GUI releases so only the 10 most recent `.dmg` releases are kept.

Run tests:

```sh
swift test --package-path gui
```
