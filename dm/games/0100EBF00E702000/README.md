# STAR OCEAN First Departure R (`0100EBF00E702000`)

Switch base 1.0.0 (`v0`), Nintendo SDK 8.2.1, the game's own engine on NVN, and CRIWARE. The host loads `main`, `subsdk0` (GLSLC), `subsdk1` (NintendoSDK_movie), and `sdk`. The last three have the same build IDs as [Catherine: Full Body](../0100BF00112C0000/README.md).

## Build and boot

The NSP has one 4.08 GiB `so1_en_data0.cpk` archive beside 145 debug scenario files. The shader split found 13 vertex and 25 pixel shaders in `main`. The Mac development build translated all 38 stages and prebuilt all 29 pipeline bases. The guest uses a 3.02 GiB heap in the 3.25 GiB heap region. Its NPDM declares no system resource.

The Mac development host reached the title, portrait and voice options, name entry, the opening movie, and Roddick's first room. VideoToolbox decoded H.264. The game opened six-channel AudioOut, and the host mixed it to stereo. The opening checks produced no red diagnostic or missing shader.

## Frame rate

The opening already uses 60 Hz updates and one display tick per present. Two paths in `main` select a 30 Hz update rate and a two-tick present interval together. Animation code at `main+0xd5774` divides 30 by the selected update rate to compute its per-frame step. Forcing the NVN present interval alone would leave that step at its 30 Hz value.

The profile's function-matched patch changes the temporary 30 Hz selection to 60 Hz and one tick, and takes the existing 60 Hz branch at the second selector. The matcher requires both functions to match uniquely before either is patched. Rewriting a copy of 1.0.0 with a different build ID produced identical code. An ARM64 instruction test exercised both selectors, both values of the second selector's mode flag, and restoration after the temporary selection. The tested animation advanced 30 units over 60 display ticks both with stock pacing and with the patch.

The stock and patched Mac development builds each averaged 60.0 fps over 10 seconds standing still in Defense Force HQ. Both had a 16.7 ms median and a 17.0 ms 95th percentile on the Apple M6 Mac (macOS 27.2.1, Xcode 27.2, 1920 × 1080 game output in a 1280 × 720 window drawable).

## Input

Press A for New Game, move down twice to Confirm the portrait and voice selections, then press A on OK to keep the default name. To skip the opening movie, press +, move left to Yes, and press A. Advance the dialogue with A to reach the first playable room.

## Found on this game

- [A jump-table index from the high nibble of a byte](../../../docs/reference/rewriter.md#a-jump-table-index-from-the-high-nibble-of-a-byte).

## Open

- Later gameplay, including a live comparison in scenes that select 30 Hz, and iPhone validation remain open. The final Mac app and iOS builds were skipped.
