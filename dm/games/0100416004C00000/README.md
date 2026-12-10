# DOOM (2016) (`0100416004C00000`)

The [profile](game.tsv) registers Switch update 1.4.1 (`v327680`). It runs id Tech 6, with Wwise audio, Bink movies and NVN 53.310 on Nintendo SDK 6.4.0. The shared rewriter handles `main` and `sdk` without game-specific cuts. Startup requests a 3.10 GiB heap. The game selects NVN depth mode near = 0, which the profile uses for its offline pipeline bases.

## Shaders

The update's newest resource index lists 1,278 Switch shader binaries. The split finds 863 distinct stages (262 vertex, 560 pixel, 6 geometry and 35 compute) and 584 vertex–pixel pairs. The Mac development build compiled all 863 libraries and verified that all 584 graphics pipeline bases were available.

### Resolved: black triangles in the opening room

The first material pass already showed black triangles on the floor, arms and doorway. The pass used `EQUAL` against the depth prepass. The wedges persisted through the full geometry kernel. In the prepass, geometry shader `38d8127afde928b3` bound its 16-bit output index buffer at addresses ending in `0x3b9a` and `0xd602`, among others. The material pass reused those buffers for indirect draws. Substituting native halfword stores in the geometry kernels restored the surfaces with the original depth comparisons. [Switch footage of the same room](https://www.youtube.com/watch?v=8mZcptMmw7Q&t=41s)

## Mac validation

The first-run flow reached the agreement screen. The engine's `+map game/sp/intro/intro` command started the offline campaign on a separate save. The fixed build rendered the opening room at 1280×720 and wrote its first autosave. The live draws logged no missing shaders. The prewarm skipped one manifest entry from an earlier version.

On an Apple M6 Mac mini with macOS 27.2.1 and Xcode 27.2, the standing opening view averaged **30.0 fps** over 300 frame intervals using the stock present interval. The median was 33.33 ms and the 95th percentile was 35.26 ms. The same scene before the store fix averaged 30.0 fps, with a 33.32 ms median and 33.80 ms at the 95th percentile. These are game present-call intervals.

The normal menu-to-campaign path after the agreement, later missions, multiplayer and iOS remain untested.

## Found on this game

- [id Tech GLSLC programs in RES archives](../../../docs/reference/shaders.md#id-tech-glslc-programs-in-res-archives).
- [Subword stores into halfword-aligned storage buffers](../../../docs/reference/shaders.md#subword-stores-into-halfword-aligned-storage-buffers).
- [A UDP socket with SOCK_NONBLOCK in its type is refused offline](../../../docs/reference/services.md#a-udp-socket-with-sock_nonblock-in-its-type-is-refused-offline).
