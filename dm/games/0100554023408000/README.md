# Pokémon FireRed Version (`0100554023408000`)

The [game profile](game.tsv) registers Switch 1.0.0 (`v0`) on Nintendo SDK 20.5.19. The Switch program runs the bundled Game Boy Advance ROM and presents through NVN. The shared host and rewriter load `main`, `subsdk0` (GLSLC) and `sdk`.

## Profile and shaders

- The NPDM declares 2 MiB of system resource memory. The initial heap check measured a 3.14 GiB request. A 1.25 GiB alias region in the 5 GiB profile reservation leaves 3.25 GiB for the heap. The rechecked request fit with the standard application pool. [Earlier provisional heap check](../../../docs/reference/memory.md#the-heap-check-stopped-before-the-app-pool-check)
- At startup the game compiles one vertex and one pixel shader from its own GLSL. The NSP packer captures both through the shared GLSLC path and generates the shader tables from those outputs. Both stages compiled for macOS on chain `8f4a2cba9d0c` with Metal `32023.922`. The game uses the default GL depth range.

## On the Mac

The Mac development build ran on an Apple M6 with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52). A 90-second smoke test reached the animated title, accepted Start and A, and displayed the opening New Game screens. The window presented at about 60 fps (16.67 ms median in the last 300-frame sample). The audio renderer produced non-silent frames with zero logged device underruns. The run exited cleanly with zero runtime `[RED]` lines.

A separate 31-second Mac run with `DM_ALIAS_SIZE=0x50000000` reached Professor Oak's introduction and exited cleanly with zero runtime `[RED]` lines. It reproduced both GLSLC outputs byte for byte.

On the Mac keyboard, Return is Start, J is A and K is B. Press Start at the title, then A to start a new game and advance the opening text.

On 2026-12-04 a Mac app built at `1603397c` on an Apple M1 (8 GB) with Xcode 27.1 (`--allow-other-metal`) showed a black window with no sound and never presented. The game's texture pool has the device's maximum size, which the host had refused since `8f33ecac`. [A texture pool of the device's maximum size](../../../docs/reference/nvn-objects.md#a-texture-pool-of-the-devices-maximum-size) With the fix, a headless run reached the opening animation at frame 1200.

## Open

Later gameplay, save and reload, and link features remain untested. The final Mac app and iOS IPA were skipped. iOS gameplay remains untested.
