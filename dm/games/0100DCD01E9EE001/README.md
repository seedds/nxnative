# LUNAR Silver Star Story (`0100DCD01E9EE001`)

Program 1 of [LUNAR Remastered Collection](../0100DCD01E9EE000/README.md), Switch 1.0.3 (`v196608`). Select it through the collection launcher. The [profile](game.tsv) reserves 3.5 GiB of address space to accommodate a 2,816 MiB heap region alongside 559 MiB of main BSS.

## Mac check

The shader split found 18 shaders in `data.cpk`. Choose **LUNAR Remastered Mode**, press Plus to skip the opening movie, then choose **New Game**. The title menu can default to Continue. The opening cliff scene showed Alex at the monument with English subtitles. After the [control memory fix](../0100DCD01E9EE000/README.md#separate-command-control-memory-from-blend-states), the final 300-frame sample reached 59.6 FPS, following 57.5 FPS during the transition. Before the fix the cliff scene ran at 59.6–60.0 FPS.

The allocator at `main+0x182220` supplies two 1 MiB blocks. The [patch](patches.py) changes the cursor load at `+0x184a60` and replaces the writeback at `+0x184a7c`. A watch at heap offset `0xa41000c0` showed the state changing from `0x482041828` to a command entry before the fix. Only blend setters wrote it on the retest.
