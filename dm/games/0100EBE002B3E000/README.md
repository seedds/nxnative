# ACA NEOGEO METAL SLUG (`0100EBE002B3E000`)

Update 1.0.2 over the base game (`v131072`), Nintendo SDK 6.4.0. HAMSTER’s ACA NEOGEO emulator uses NVN on Switch.

The [profile](game.tsv) records the module build IDs and checks for `c1.bin.gz` in RomFS. The packer captures one vertex shader and one pixel shader compiled through `subsdk0` and builds their Metal libraries. [Runtime shader capture](../../../docs/reference/shaders.md#built-in-shaders-compiled-with-the-games-own-glslc)

## Mac gameplay

Mission 1 reached the ruins. The player fired under the carved stone face and the score reached 200. Tested in the Mac host’s windowless mode with a fresh save folder and the user selector dismissed.

## Arcade controls

Build the title's NSP folder with `scripts/build_ipa_from_nsp.py` and `--platform mac`. Run the command it prints. The command opens the game in a window with sound. For the Metal HUD, set `DM_METAL_HUD=1` in the environment.

On the ACA menu, highlight **Original Mode** in the language you want and press **+** or **−**. Choose the local **Player** in the user selector to enable saving. Press Switch **A** to advance the first-run instructions. At the arcade title screen, **L** inserts a credit and **R** starts one player. Switch **Y** is the default red Neo Geo **A** button. It confirms a fighter or fires the gun in Metal Slug.

With the default Mac keyboard mapping, use the arrow keys to select the mode, Return to open it and **J** for the instructions. Press **Q** to insert a credit, **E** to start, and **I** for the red arcade button.

## iOS and remaining validation

The unsigned `AcaNeogeoMetalSlug.ipa` contains the matching game modules, RomFS and iOS Metal shader library. Later missions, two-player play, save reload and gameplay on an iPhone remain unverified.
