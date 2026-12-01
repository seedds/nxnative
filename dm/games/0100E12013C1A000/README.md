# Tactics Ogre: Reborn (`0100E12013C1A000`)

The [game profile](game.tsv) registers Switch update 1.0.6 (`v393216`) over the base cartridge. The game's engine uses the `bl` namespace and Nintendo SDK 13.3.0 with NVN. The host loads `main`, `subsdk1` (NintendoSDK_movie) and `sdk`.

## Profile

The NPDM declares zero system resource memory. The game requests a 3.14 GiB heap and selects NVN near depth zero in the boot log.

## On the Mac

The development build passed on an Apple M6 Mac mini with macOS 27.2.1 (26B131), Xcode 27.2 (27B52) and shader chain `278b0460dff6`. Two fresh boots with the 4 GiB profile reservation (`DM_ALIAS_SIZE=0x10000000`), audio and the Metal HUD reached the title movie, the tarot choices and Chapter I. The longer run advanced the first in-engine dialogue with sprites, lighting and text visible. Both runs exited cleanly with no runtime `[RED]` lines. One callback in the first run zero-padded 0.3 ms of audio. The longer run logged no underruns.

After rebasing onto the updated splitter, all four shader packages and 1,450 Metal libraries matched the playtest build byte for byte. The host on chain `4ba3fa0aeef6` booted past 600 frames without runtime `[RED]` lines and exited cleanly.

Press J (Switch A) at the title screen, choose **New Game**, and confirm the character settings and tarot choices to start Chapter I. Press Return (Switch Plus) and then J to skip the chapter movie. J advances the dialogue.

## Found on this game

- [GLSLC outputs in a BL shader archive](../../../docs/reference/shaders.md#glslc-outputs-in-a-bl-shader-archive). The archive adds 43 distinct stages to the 497 in `main`. All five keys missing in the initial runs match the archive byte for byte.

## Open

- Final Mac app and iOS IPA builds were skipped. iOS gameplay still needs device testing.
- Combat, the standalone base build and other updates are untested.
