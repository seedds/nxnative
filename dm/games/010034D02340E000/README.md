# Pokémon LeafGreen Version (`010034D02340E000`)

The [game profile](game.tsv) registers Switch 1.0.0 (`v0`) on Nintendo SDK 20.5.19. The Switch program runs the bundled Game Boy Advance ROM and presents through NVN. Its `sdk` and GLSLC `subsdk0` modules are byte-identical to those in [Pokémon FireRed Version](../0100554023408000/README.md).

## Profile and shaders

- The NPDM declares 2 MiB of system resource memory. The startup check measured a 3.14 GiB heap request. A 1.25 GiB alias region in the 5 GiB reservation leaves 3.25 GiB for the heap. The rechecked request fit with the standard application pool. [Earlier provisional heap check](../../../docs/reference/memory.md#the-heap-check-stopped-before-the-app-pool-check)
- At startup the game compiles one vertex and one pixel shader from GLSL. The NSP packer captures both through the shared GLSLC path and generates the shader tables from those outputs. The registered profile reproduced the development shader tables, and the windowed test reproduced both captures byte for byte. Both shaders compiled for macOS on chain `cb83384d4e4b` with Metal `32023.922`. The game uses the default GL depth range.

## On the Mac

The Mac development build ran on an Apple M6 with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52). A 32-second windowed smoke test using the profile's alias size reached Professor Oak's introduction and advanced the dialogue with scripted button presses. The last 300-frame sample had a median frame time of 16.67 ms. The captured audio had non-silent samples, the device logged zero underruns, and the host exited cleanly with zero runtime `[RED]` lines.

On the Mac keyboard, Return is Start, J is A and K is B. Press Start at the title, then A to start a new game and advance the opening text.

## Open

Later gameplay, saving and reloading, and link features remain untested. The final Mac app and iOS IPA were skipped. iOS gameplay remains untested.
