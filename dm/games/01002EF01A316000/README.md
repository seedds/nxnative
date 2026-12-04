# Brotato (`01002EF01A316000`)

Update `v851968` displays version 1.1.15.4. This Switch build uses Seaven's Godot 3.6.1 port, Nintendo SDK 20.5.17, and NVN. The [profile](game.tsv) loads `main` and `sdk`. The NPDM declares no system resource and the profile uses the standard Switch application pool. The supplied add-on (index 1) mounted during boot.

## What it needs

- The build splits 115 NVN shader stages from `main` and 29 from `boot.hvp`. The latter need the [HVP effect reader](../../../docs/reference/shaders.md#nvn-effects-in-lzo1x-compressed-hvp-archives) and the `lzo` library (`brew install lzo` on macOS).
- Before reaching the menu, the game reads a full touch history after its splash screens. It needs the [host's initialized touch history](../../../docs/reference/services.md#touch-history-starts-at-initialization).
- The game creates its window in lower-left mode before switching the device to upper-left. Presentation uses the [origin captured at window creation](../../../docs/reference/rendering.md#window-origin-belongs-to-the-presented-frame).

## Mac testing

An Apple M6 Mac mini on macOS 27.2.1 with Xcode 27.2 (27B52) compiled all 144 NVN stages. The visible 1280×720 run showed the upright title and menus, loaded Wave 1 on Danger 0, and showed enemies, auto-attacks and damage while the character stood still. The host recorded **59.9 FPS** over eight seconds of the wave (479 frames, p95 frame time 17.17 ms) and **60.0 FPS** in a 1.2-second menu interval. The game requested a one-refresh present interval during these samples.

The run had zero red host diagnostics and ended cleanly. A separate headless boot captured title-screen audio. Godot logged errors for its custom mouse cursor and window icon. Controller navigation and the game's own UI worked. Later waves, co-op, and the add-on's gameplay remain untested. Final Mac and iOS builds were skipped.

## Running on the Mac

Pass the game's NSP folder to [`scripts/build_ipa_from_nsp.py`](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`. Add `DM_METAL_HUD=1` to the printed launch command to show the performance HUD. Press A (J on Mac) through **Start**, the character and weapon selections, and the difficulty to enter Wave 1.
