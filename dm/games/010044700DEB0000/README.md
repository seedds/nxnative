# Assassin’s Creed The Rebel Collection (`010044700DEB0000`)

The Switch release 1.0.0 (`v0`) has two AArch64 programs. Both use Nintendo SDK 8.2.0, NVN, Wwise and Bink. The [collection profile](game.tsv) registers both programs for the host’s [program handover](../../../docs/reference/services.md#multi-program-applications-oeexecuteprogram) and shared save.

- Program 0 contains the selector and Assassin’s Creed IV Black Flag. The base RomFS includes the Caribbean, Aveline and Freedom Cry data.
- Program 1 runs [Assassin’s Creed Rogue](../010044700DEB0001/README.md). Keep add-on `010044700DEB1001` beside the base NSP when building to include its game data.

Both NPDMs declare zero system-resource memory. Each program uses the standard 4 GiB layout with a 3.25 GiB heap region.

## Shaders

The base RomFS has 28 Scimitar v27 archives and the Rogue add-on has 15. The [forge reader](../../../docs/reference/shaders.md#control-sections-and-code-areas-in-scimitar--anvil-forge-archives) uses liblzo2 to decode the blocks containing BNSH shaders.

Rogue keeps the 17-byte block header but doubles the size of each chunk table row. The old reader rejected those blocks and found only the 427 shaders in Rogue’s executable. Reading the 17 chunks of its Solid Color Material Template produced 4,350,968 bytes with 218 BNSH records and ended exactly at the entry boundary.

With the add-on installed, program 0’s scan includes both sets of archives and finds 147,601 distinct keys. For a short Mac development build, use `--platform mac --seen-shaders`. The two lists cover the opening scenes and pipeline prewarming. Later scenes may need [additional shaders](../../../docs/development.md#building-selected-mac-shaders).

## Frame rate

Black Flag and [Rogue](../010044700DEB0001/README.md#frame-rate) request two display ticks per frame. Both profiles use the host’s [display pacing](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode) to present every tick by default. The launcher’s **Frame rate** setting offers 60 and 30 fps across both programs. Neither profile needs a build-specific patch.

In both opening saves the engine clock ran in mode 2, which computes the step from elapsed system ticks. Other modes in the same code can take a fixed step, so the engine name alone cannot establish that changing presentation is safe.

On Black Flag v0, a diagnostic probe at `main+0xc8f6c0` read the accumulated clock at `x19+0x88` in units of 10 µs. At the 60 fps default, 120 updates advanced it by 1.998 s in 1.999 s of wall time. At the launcher’s 30 fps setting, 60 updates advanced it by 2.000 s in 2.000 s. The window was covered during the first clock check, so the display measurements below use separate visible runs without probes.

## Mac validation

On an Apple M4 Pro with macOS 27.3 (26C62), the selector relaunched program 0 for Black Flag and passed control to program 1 for Rogue. Both games created saves. The development runs used Metal 32023.922 and shader chain `66275447bbe9`.

In the selector, confirm the installation message if shown, then choose Black Flag or move right for Rogue. Press + at the game title, choose Story Mode and select a slot. The software keyboard offers Abstergo as the default name.

The development build compiled the 2,121 keys in [the program 0 list](shader_seen.tsv). For timing, the host replayed the selector’s launch parameters and loaded the opening save with the Metal HUD on. On the deck at Cape Bonavista with “reach the ship’s wheel” on screen, Black Flag went from 30.0 fps at the original interval to 59.9 fps with display pacing at 1920 × 1080. The median display interval fell from 33.33 to 16.67 ms over paired ten-second samples. The host reported 1.25 W of CPU power at 30 fps and 2.68 W at 60 fps. There were no shader misses on the retest. Audio underruns occurred in the first ten seconds of startup and stopped before gameplay.

## Open

Later missions, Freedom Cry and Aveline remain untested. Full shader compilation, packaged Mac and iOS builds and iPhone testing were skipped.

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports a short check of Assassin's Creed IV: Black Flag on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main`: **60 fps** on the ship deck in the storm. Longer play remains untested.
