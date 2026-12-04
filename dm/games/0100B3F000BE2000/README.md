# Pokkén Tournament DX (`0100B3F000BE2000`)

The Switch update `v458752` displays version 1.3.3. The [profile](game.tsv) loads `main`, `subsdk0` (GLSLC), `subsdk1` (NintendoSDK_movie), and `sdk`. The game uses Bandai Namco's engine, Nintendo SDK 4.4.1 and NVN 53.313.

## What it needs

- The game requests a 3.14 GiB heap, which fits in the profile's 3.25 GiB heap region. Its NPDM declares no system resource for virtual address memory. The rewriter applies the existing SDK 4 VammManager rules. The game module needs no cuts.
- The game sets NVN depth to near zero. The profile uses the same convention for pipeline prebuilds. It keeps the game's own present interval.
- The two supplied Battle Pack licenses were recognized and mounted by the existing add-on handling.

## Found on this game

- [GLSLC outputs in Bandai Namco DRP archives](../../../docs/reference/shaders.md#glslc-outputs-in-bandai-namco-drp-archives) (resolved). The shaders in `NX/shader/effect.drp`, `NX/shader/shader.drp` and `NX/font/font.drp` restore the opening movie and the startup dialog text. All 201 shader stages built for the Mac.
- [An unbound uniform slot reads the zero bank](../../../docs/reference/rendering.md#an-unbound-uniform-slot-reads-the-zero-bank) (open). The host reports slot 8 unbound for several opening and title shaders and supplies its zero bank. The Switch-side binding values and any visual effect remain unverified.

## Mac testing

The development build ran on an Apple M6 Mac mini with macOS 27.2.1 and Xcode 27.2 (27B52), using a 1280×720 window, the Metal HUD and a 60 Hz display. The opening movie averaged **59.7 FPS** over 13.4 seconds, the title averaged **59.7 FPS** over 7.6 seconds and the 3D partner selection averaged **59.7 FPS** over 12.6 seconds. Measurements use on-screen display intervals.

The run covered trainer dialogue, the name-entry applet, avatar registration, 3D partner selection and arrival at the Ferrum Region map with audio enabled. Combat, the base version and the iOS runtime remain unverified. Final Mac and iOS packages were skipped.

## Running on the Mac

Pass the game's NSP folder to [`scripts/build_ipa_from_nsp.py`](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`. Add `DM_METAL_HUD=1` to its launch command to show the Metal HUD. The title screen prompts for **L + R**.
