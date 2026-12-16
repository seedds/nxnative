# NBA 2K26 (`0100CBF022E18000`)

Switch update 1.10 (`v655360`), Visual Concepts, Nintendo SDK 19.3.11 and NVN 55.15. The game loads `main`, `subsdk0` (NintendoSDK_NVN), `subsdk1` (GLSLC) and `sdk`.

## What it needs

The NPDM declares no system resource. The game requests a 3.01 GiB heap at startup, which fits in the profile's 3.25 GiB heap region. The NVN device sets near depth to zero and the window origin to upper left.

## Frame rate

The engine initializes its default `FrameLock` channel to two vsyncs. Its effective interval governs both the native NVN present interval and the engine's locked time step. [The profile's patch](patches.py) changes that initial channel to one vsync, targeting 60 fps. The engine still controls its explicit locks for pregame presentation, camera cuts, pause and replay. All 40 gameplay camera entries request one vsync in both supplied builds.

The rewriter locates `FrameLock_InitModule` structurally via its exported `_Z20FrameLock_InitModulev` symbol (with a stripped-image channel-init fallback), verifies the channel-table stores (`#0x100000001` and `#0x200000000`), channel-max reduction, clamp, and tail branch, and rewrites the derived `mov x<R>, #0x200000000` to `#0x100000000`. The locator resolved at `main+0xffa154` in the 1.00 cartridge and `main+0x1009364` in update 1.10 with byte-identical rewritten output to the earlier fingerprinted rule. Builds without a unique match keep their original setting. [Function-matched cuts](../../../docs/reference/rewriter.md#function-matched-cuts-for-unregistered-builds)

On an M6 Mac mini, stock 1.10 ran Pacers at Thunder at 30.1 fps over 150 first-quarter frames, with a 33.33 ms median. The rewritten build averaged 59.2 fps over 770 first-quarter frames, with a 16.66 ms median. Both headless runs used the same save, input sequence and partial shader library. During live play the quarter clock advanced by 2.29 s in 2.12 s on stock and 22.48 s in 20.65 s with the patch. The windowed test also reached live play at interval 1. The cartridge was checked by rewriting, and iOS performance remains untested.

## Shaders

The update's 57.09 GiB RomFS contains 94 numbered stores. The splitter found 63,479 unique shaders, including 62 compute and five geometry shaders. The NSP script generates the shader tables from the supplied game files. [Visual Concepts ZIP shader records](../../../docs/reference/shaders.md#visual-concepts-zip-shader-records)

The two player-lighting dispatches from the 1.00 prototype compile in 1.10 with writable image bindings in uniform slot 12 at byte 320. The third shader from that report resolves to slot 12 at byte 48. The Mac diagnostic build compiled all three without translator losses.

## Mac controls

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and run the printed command with `DM_METAL_HUD=1`. For offline gameplay, pass the startup prompts and choose **Play Now → Quick Play**. The [1.00 prototype](../../../docs/reports/nba-2k26-player-lighting.md) used Dallas at Boston to check player lighting.

## Testing

- On 2026-11-30, a development build on an Apple M6 Mac mini with macOS 27.2.1 and Xcode 27.2 reproduced the startup crash and then reached the NVN frame loop with the runtime-linker fix. The 1.10 update advanced from its cover screen to the autosave prompt after the `GetInfo` fix. The diagnostic library compiled 3,332 startup, compute and geometry shaders.
- In Quick Play, the court floor was black during Pacers at Thunder warmups because the diagnostic library lacked shaders that the game's draws requested. All 1,673 keys collected from that run were present in the extracted map and compiled successfully. The same matchup with 5,005 compiled shaders showed the wood floor, painted key, court markings and lit players at 5:48 in the first quarter.
- Later draws requested additional shaders outside the diagnostic library. Testing covered one matchup. The 1.00 cartridge reached the language prompt in a diagnostic boot. A separate cartridge shader build and iOS gameplay remain untested. Final Mac app and iOS builds were skipped.

## Found on this game

- [Runtime linker callback and caller-relative symbol lookup](../../../docs/reference/services.md#runtime-linker-callback-and-caller-relative-symbol-lookup)
- [Invalid GetInfo types preserve the value register](../../../docs/reference/memory.md#invalid-getinfo-types-preserve-the-value-register)
- [Visual Concepts ZIP shader records](../../../docs/reference/shaders.md#visual-concepts-zip-shader-records)
