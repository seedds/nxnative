# Assassin’s Creed Rogue (`010044700DEB0001`)

Program 1 of [The Rebel Collection](../010044700DEB0000/README.md) has its own executable and reports display version 1.0. Its RomFS contains ten videos and `localization.lang`. The world archives and shaders come from add-on index 1, counted from the collection’s application ID. See [program add-on content](../../../docs/reference/packing.md#a-program-of-a-multi-program-game-mounts-the-wrong-dlc).

Build the collection from program 0. The [Rogue profile](game.tsv) links it back to that application through `program_of`.

## Shaders

The [Scimitar reader](../../../docs/reference/shaders.md#control-sections-and-code-areas-in-scimitar--anvil-forge-archives) reads the add-on’s v2 LZO1X blocks. The shader split finds 114,881 unique keys including the executable. See [the collection’s Mac checks](../010044700DEB0000/README.md#mac-validation) for the test setup and controls.

## Mac validation

The selector launched program 1, which mounted add-on 1 as `AOCGame:` and read `DataNX_NorthAtlantic.forge`. The development build used [2,726 shader keys](shader_seen.tsv). With the selector’s launch parameters and the opening save, the playable forest scene displayed 300 frames in 10 seconds at 1920 × 1080 on the M4 Pro (30.0 fps, median 33.33 ms). No frames dropped in the sample. The retest had no shader misses. The audio renderer logged 25 ms of silence during startup and no further underruns during play.

Later missions and iPhone gameplay remain untested.
