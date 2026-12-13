# LUNAR Remastered Collection (`0100DCD01E9EE000`)

Switch 1.0.3 (`v196608`), Nintendo SDK 18.3.2, NVN. Build from the collection's base and update together. The launcher uses the standard [program handoff](../../../docs/reference/services.md#multi-program-applications-oeexecuteprogram) to start one of two games.

| Program | RomFS marker | Modules |
|---|---|---|
| 0 · Collection launcher | `data_l.cpk` | `main sdk` |
| 1 · [LUNAR Silver Star Story](../0100DCD01E9EE001/README.md) | `data.cpk` | `main subsdk0 sdk` |
| 2 · [LUNAR 2 Eternal Blue](../0100DCD01E9EE002/README.md) | `data2.cpk` | `main subsdk0 sdk` |

Only the two games import functions that require NintendoSDK_movie (`subsdk0`). The launcher has five shaders. Its existing 1.0.0 prewarm list references shader keys still present in 1.0.3.

## Mac checks

On an Apple M4 Pro running macOS 27.2.1 the development host compiled all 43 shaders. Use the D-pad and A to select a game and mode. Both English Remastered selections started their respective programs with 20 bytes of launch parameters. The selector ran at about 59–60 FPS. The launcher and Eternal Blue look up the unsupported debug callback `nvnInstallGlobalDebugCallback` and continue without it.

The checks below used the same launch parameters after rewriting the two game modules. Rates are host presents over 300-frame windows, including repeated movie frames. Classic mode, extended play, saving and iOS remain untested.

## Separate command control memory from blend states

**Resolved in 1.0.3.** Eternal Blue presented a black screen even though its 2048×1080 intermediate target contained the movie. The final draw sampled that target with a corrupted blend state. Silver Star Story displayed its opening but had the same memory collision.

Each game allocates two 1 MiB blocks. It gives the first command buffer 1 KiB at the current cursor in the first block, then allocates persistent graphics states there without reserving those bytes. A write watch caught `ctl_put` replacing a live eight-byte blend state at `EndRecording` in both games. The [host stores recording handles in the supplied control memory](../../../docs/reference/nvn-objects.md#a-recordings-end-and-links-are-in-control-memory). Changing that contract for all games would hide the overlap.

The two instruction changes in each game use the second block, which serves only control memory. The second command buffer keeps bytes 0–1023 and the first takes bytes 1024–2047. Neither advances the other's cursor. The two ranges can be reused after submission as before. There is no new allocation.

The fixes are keyed to the two main build IDs. The recording functions have matchable fingerprints, but those alone do not verify the separate allocator or other uses of the second block. Recheck those and the cursor loads before carrying the changes to an update.

## Found on this game

- [CRI CPK archives with the table of contents at the end](../../../docs/reference/shaders.md#cri-cpk-archives-with-the-table-of-contents-at-the-end)
