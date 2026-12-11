# Arcade Archives TETRIS THE ABSOLUTE THE GRAND MASTER 2 PLUS (`0100EE601A408000`)

Update 1.0.1 (`v65536`) runs ARIKA's arcade game in HAMSTER's Arcade Archives emulator on Nintendo SDK 14.3.0 and NVN. At boot the game compiles its shaders through `subsdk2`. The packer captured three compiler outputs and built two vertex and two pixel shaders for Metal. [Game profile](game.tsv) · [Runtime shader capture](../../../docs/reference/shaders.md#built-in-shaders-compiled-with-the-games-own-glslc)

## Mac gameplay

Run `python3 scripts/build_ipa_from_nsp.py "<NSP folder>" -k "<prod.keys>" --platform mac`, then launch the game with the command it prints. Select **Original Mode** and press **A** to advance through the controls. At the arcade title screen, **L** inserts a credit and **R** starts one player. Choose **Normal**. Left and right move the piece, **Y** rotates it left, and **A** rotates it right.

On an Apple M4 Pro, two pieces locked and the board reached level 2. With the Metal HUD enabled, the Mac displayed **60.0 FPS** during active play. Frames 8,401 through 9,300 accounted for 900 displayed frames in 15.00 seconds, with a median on-screen interval of 16.67 ms and zero discarded frames.

The base game alone, later levels, other modes and iOS gameplay remain untested.
