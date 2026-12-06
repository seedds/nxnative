# nxnative macOS GUI

> [!NOTE]
> This GUI is provided as a **bare-minimum alternative to the CLI** (`scripts/build_ipa_from_nsp.py` and launching built Mac apps). It intentionally stays simple and single-page; for richer libraries, device sideloading, or advanced management features, see the [community front ends](../README.md#community-front-ends).

Single-page native SwiftUI macOS app for checking/repairing your build environment, building Switch / Switch 2 games into Mac apps or iOS IPAs, and organizing/launching your built Mac games. Built against [`docs/frontends.md`](../docs/frontends.md) and [`docs/launcher.schema.json`](../docs/launcher.schema.json).

## Features

- **Environment Check & Repair**: Automatically checks your `nxnative` checkout, Xcode, Metal toolchain, Homebrew, CLI tools (`xcodegen`, `zstd`, `glslang`), arm64 Python 3.12+, and required Python packages (`lz4`, `capstone>=5,<6`, `fonttools`, `nsz`, `zbic`, `backports.zstd`). Offers one-click **Repair All** or per-item repair with live output streaming.
- **Game Builder (Mac `.app` & iOS `.ipa`)**: Drag-and-drop Switch 1 NSP/XCI folders (with `prod.keys`) or Switch 2 `.nup` / dump folders onto the page, track live stage/step/ETA progress via `scripts/build_ipa_from_nsp.py --progress json`, cancel via `SIGTERM`, and automatically add newly built Mac `.app` bundles to your library.
- **Your Games & Per-Game Inspector**: Grid of built Mac `.app` games with Play/Stop (`DM_LAUNCHER=0` + `DM_EVENTS` session tracking). Clicking any game opens a sheet with dynamic `dm/launcher.json` settings (`CFPreferences` storage), Cloud Saves, Controls, `env.txt`, Atmosphère cheats, multi-user save backup, and live `.log` / `.prev.log` viewer.

## Quick Start

Build and launch `gui/dist/NxNative.app` (pass `--dmg` to also package a compressed `.dmg`):

```sh
./gui/build_app.sh
open gui/dist/NxNative.app

# Build app + drag-to-Applications .dmg:
./gui/build_app.sh --dmg
```

## Automated GitHub Releases

[`.github/workflows/gui-release.yml`](../.github/workflows/gui-release.yml) runs on every push to `main` (and `workflow_dispatch`), cancels any older in-progress release when a newer commit arrives, runs `swift test --package-path gui`, stamps a UTC datetime build number (`gui-v1.0.<YYYYMMDDHHMM>`), publishes `NxNative-1.0.<YYYYMMDDHHMM>.dmg`, and prunes older GUI releases so only the 10 most recent `.dmg` releases are kept.

Run tests:

```sh
swift test --package-path gui
```
