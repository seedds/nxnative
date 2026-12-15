# Assassin’s Creed The Rebel Collection (`010044700DEB0000`)

The Switch release 1.0.0 (`v0`) has two AArch64 programs. Both use Nintendo SDK 8.2.0, NVN, Wwise and Bink. The [collection profile](game.tsv) registers both programs for the host’s [program handover](../../../docs/reference/services.md#multi-program-applications-oeexecuteprogram) and shared save.

- Program 0 contains the selector and Assassin’s Creed IV Black Flag. The base RomFS includes the Caribbean, Aveline and Freedom Cry data.
- Program 1 runs [Assassin’s Creed Rogue](../010044700DEB0001/README.md). Keep add-on `010044700DEB1001` beside the base NSP when building to include its game data.

Both NPDMs declare zero system-resource memory. Each program uses the standard 4 GiB layout with a 3.25 GiB heap region.

## Shaders

The base RomFS has 28 Scimitar v27 archives and the Rogue add-on has 15. The [forge reader](../../../docs/reference/shaders.md#control-sections-and-code-areas-in-scimitar--anvil-forge-archives) uses liblzo2 to decode the blocks containing BNSH shaders.

Rogue keeps the 17-byte block header but doubles the size of each chunk table row. The old reader rejected those blocks and found only the 427 shaders in Rogue’s executable. Reading the 17 chunks of its Solid Color Material Template produced 4,350,968 bytes with 218 BNSH records and ended exactly at the entry boundary.

With the add-on installed, program 0’s scan includes both sets of archives and finds 147,601 distinct keys. For a short Mac development build, use `--platform mac --seen-shaders`. The two lists cover the opening scenes and pipeline prewarming. Later scenes may need [additional shaders](../../../docs/development.md#building-selected-mac-shaders).

## Mac validation

On an Apple M4 Pro with macOS 27.3 (26C62), the selector relaunched program 0 for Black Flag and passed control to program 1 for Rogue. Both games created saves. The development runs used Metal 32023.922 and shader chain `66275447bbe9`. Both games request a present interval of two. The profiles keep that setting.

In the selector, confirm the installation message if shown, then choose Black Flag or move right for Rogue. Press + at the game title, choose Story Mode and select a slot. The software keyboard offers Abstergo as the default name.

The development build compiled the 2,121 keys in [the program 0 list](shader_seen.tsv). For timing, the host replayed the selector’s launch parameters and loaded the opening save with the Metal HUD on. Standing on the deck at Cape Bonavista with “reach the ship’s wheel” on screen, Black Flag displayed 300 frames in 10 seconds at 1920 × 1080 (30.0 fps, median 33.33 ms). No frames dropped in the sample. There were no shader misses on the retest. Audio underruns occurred in the first ten seconds of startup and stopped before gameplay.

## Open

Later missions, Freedom Cry and Aveline remain untested. Full shader compilation, packaged Mac and iOS builds and iPhone testing were skipped.
