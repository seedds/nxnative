# Assassin's Creed The Ezio Collection, Revelations (`0100670014482002`)

Program 2 of [Assassin's Creed The Ezio Collection](../0100670014482000/README.md). Update 1.3, Nintendo SDK 11.4.3, Ubisoft's Scimitar / Anvil engine on NVN. Its own RomFS holds only `placeholder.txt`; its game data is add-on content index 2, `aoc/2.img`, which the host mounts as `DLC_EZIO_ACR`.

The hub starts it with `oe::ExecuteProgram(2)`, and it reached its main menu on an Apple M5 Max Mac running macOS 27.0.1. Its shader library holds 58,714 shaders; the split reads the add-on images because Revelations keeps its `.forge` archives there.
