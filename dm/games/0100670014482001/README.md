# Assassin's Creed The Ezio Collection, Brotherhood (`0100670014482001`)

Program 1 of [Assassin's Creed The Ezio Collection](../0100670014482000/README.md). Update 1.3, Nintendo SDK 11.4.3, Ubisoft's Scimitar / Anvil engine on NVN. Its own RomFS holds only `ACB_PATCH` (a patch font); its game data is add-on content index 1, `aoc/1.img`, which the host mounts as `DLC_EZIO_ACB`.

The hub starts it with `oe::ExecuteProgram(1)`, and it reached its main menu on an Apple M5 Max Mac running macOS 27.0.1. Its shader library holds 58,700 shaders: the split reads the add-on images because Brotherhood keeps its 29 v25 `.forge` archives there.
