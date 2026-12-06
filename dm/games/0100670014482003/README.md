# Assassin's Creed The Ezio Collection, second Revelations program (`0100670014482003`)

Program 3 of [Assassin's Creed The Ezio Collection](../0100670014482000/README.md). Update 1.3, Nintendo SDK 11.4.3, Ubisoft's Scimitar / Anvil engine on NVN. Its own RomFS holds only `ACR/penrose/placeholder.txt`, so its game data, like Revelations', is in add-on content.

Nothing in the tested route starts it: the hub calls `ExecuteProgram(1)` for Brotherhood and `ExecuteProgram(2)` for Revelations only. It is registered so that the host has an entry if the game ever asks for program 3; its shader library holds 58,718 shaders, and it has never been run.
