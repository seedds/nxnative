# Assassin’s Creed Rogue (`010044700DEB0001`)

Program 1 of [The Rebel Collection](../010044700DEB0000/README.md) has its own executable and reports display version 1.0. Its RomFS contains ten videos and `localization.lang`. The world archives and shaders come from add-on index 1, counted from the collection’s application ID. See [program add-on content](../../../docs/reference/packing.md#a-program-of-a-multi-program-game-mounts-the-wrong-dlc).

Build the collection from program 0. The [Rogue profile](game.tsv) links it back to that application through `program_of`.

## Shaders

The [Scimitar reader](../../../docs/reference/shaders.md#control-sections-and-code-areas-in-scimitar--anvil-forge-archives) reads the add-on’s v2 LZO1X blocks. The shader split finds 114,881 unique keys including the executable. See [the collection’s Mac checks](../010044700DEB0000/README.md#mac-validation) for the test setup and controls.

## Frame rate

Rogue uses the [collection’s display pacing](../010044700DEB0000/README.md#frame-rate) and defaults to 60 fps. The launcher’s 30 fps option restores two display ticks per frame.

On Rogue v0, a diagnostic probe at `main+0xd65800` read the accumulated clock at `x19+0x88` in units of 10 µs. At 60 fps, 120 updates advanced it by 2.018 s in 2.019 s of wall time. At 30 fps, 60 updates advanced it by 2.000 s in 2.000 s.

## Mac validation

The selector launched program 1, which mounted add-on 1 as `AOCGame:` and read `DataNX_NorthAtlantic.forge`. The development build used [2,726 shader keys](shader_seen.tsv). With the selector’s launch parameters and the opening save, the playable forest scene went from 30.0 fps at the original interval to 59.9 fps with display pacing at 1920 × 1080 on the M4 Pro. The median display interval fell from 33.33 to 16.67 ms over paired ten-second samples. The host reported 1.49 W of CPU power at 30 fps and 3.16 W at 60 fps. The retest had no shader misses. Audio underruns occurred during startup and stopped before gameplay.

## Open

One windowed run with the 60 fps default averaged 39.9 fps over ten seconds. The display link alternated between 16.7 and 33.3 ms callbacks even though 391 of 397 displayed frames reached their target within 1 ms. Repeating the same save and settings gave 59.8 fps with no callback gap over 18 ms in the sample. The cause of the intermittent change in callback rate is unknown.

Later missions and iPhone gameplay remain untested.
