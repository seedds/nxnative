# No More Heroes 2: Desperate Struggle (`010071400F204000`)

Switch update 1.2.0 (`v196608`), SDK 9.6.0. The [profile](game.tsv) selects ARM32 ahead-of-time translation for `nmh2.nss`, the movie module (`subsdk0`), GLSLC (`subsdk1`) and the SDK. NVN uses a 1600×900 swap chain at interval 1. The game sets the near plane to zero, so `depth_mode zero` selects matching pipeline bases. No game code patches or frame-rate override.

## Mac verification

The Mac development build compiled all 870 shaders. In a window on Apple M6 with audio and Metal HUD enabled, the publisher logos, intro, title, difficulty selection and first rooftop encounter rendered. A save file was created. Use Plus to bring up Skip and hold Plus to skip the opening, then A through the title and difficulty screens. Skip the next cutscene the same way. A advances tutorial prompts.

Standing on the rooftop on Sweet difficulty, frames 3301–4800 averaged **59.7 fps** over about 25 seconds. The five 300-frame windows measured 59.4, 60.0, 59.4, 60.0 and 59.6 fps, including captures and tutorial prompts. Median frame times ranged from 16.66 to 16.68 ms.

The first run to the rooftop logged 77 audio underruns (385 ms of silence) in the same ten-second window as a 476 ms display-link stall during the title sequence. The cause is unknown. The repeat run had zero underruns over 16,000 reported callbacks and no red diagnostics. Combat controls, later scenes, save reload, the base release and iOS remain untested. Final Mac and iOS packages were skipped.

## Found on this game

- [VFS3 archives with 64-bit file offsets](../../../docs/reference/shaders.md#vfs3-archives-with-64-bit-file-offsets). `data.vfs` uses 32-byte alignment and contains 857 GLSLC outputs in `pipeline.nx32.cache` plus 13 individual stages. `world.vfs` uses 16-byte alignment.
- [ARM32 shift accumulation and interleaved triples](../../../docs/reference/rewriter.md#arm32-shift-accumulation-and-interleaved-triples). Startup stopped at `main+0x528c` (VSRA.S32), `main+0x1f768` (UHADD8) and `main+0x1d9b54` (VST3.32).
- [Separate handle returns on ARM32](../../../docs/reference/nvn-objects.md#separate-handle-returns-on-arm32). Fixed the black picture during the logos and opening sequence.

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports **60 fps** on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main` (title, menu or intro only; gameplay remains untested).
