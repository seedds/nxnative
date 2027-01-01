# Tetris Effect: Connected (`0100DE501433A000`)

The [game profile](game.tsv) registers Switch base 1.0.0 (`v0`, Unreal Engine 4.26.2, Nintendo SDK 10.4.0, NVN 53.313) and update 2.0.2.2 (`v1310720`, Unreal Engine 4.27, Nintendo SDK 13.3.2, NVN 55.15). Both use Wwise and need no game-specific patch. The host loads `main`, `subsdk0` (NintendoSDK_movie), `sdk` and the registered NRO `nro/EOSSDK-Switch-Shipping.nro`.

## Offline startup

Earlier builds refused `nro/EOSSDK-Switch-Shipping.nro`, causing the game mode to dereference a null `RedpointEOS` online subsystem during startup and requiring a rewriter stub to skip delegate registration. With [online SDK NRO loading](../../../docs/reference/services.md#online-sdks-in-nros) enabled, `nro/EOSSDK-Switch-Shipping.nro` loads on both 1.0.0 (223 imports bound) and 2.0.2.2 (274 imports bound), `RedpointEOS` returns a non-null subsystem pointer on both builds, and both start cleanly without the stub. The game-specific stub has been retired.

## Memory and shaders

The NPDM declares 80 MiB of system resources on both builds. Unreal requests a 62 GiB address region at startup. The shared region gate grants 4.0625 GiB with the profile's 4.375 GiB alias region, and the shared FMallocBinned3 replacement uses a host malloc zone. [Unreal's engine address region](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options) · [Unreal's allocator](../../../docs/reference/memory.md#unreals-fmallocbinned3-replaced-by-the-host-allocator)

`TetrisEffect/Content/Paks/` holds a version 11 pak and version 2 IoStore containers. On 1.0.0, the shader split extracted 12,162 unique stages (2,160 vertex, 9,280 pixel, 683 compute and 39 geometry); all 12,162 passed the Mac shader build with zero undecoded binding slots. Both builds set NVN near depth to zero.

## Update 2.0.2.2

Update 2.0.2.2 (`v1310720`) moves to Unreal Engine 4.27, Nintendo SDK 13.3.2 and NVN 55.15 while keeping `sys_resource` at 80 MiB, `depth_mode zero`, `subsdk0` (`NintendoSDK_movie`) and `nro/EOSSDK-Switch-Shipping.nro`. All five update NCAs match their SHA-256 names. The shared SDK-wide `AddressRegionManager` node-area and 2 MiB large-region alignment patches apply automatically to `sdk`.

The shader split extracted 11,923 unique stages (2,402 vertex, 8,782 pixel, 704 compute and 35 geometry). All 11,923 compiled for macOS with chain `4fdff8d65177` (zero undecoded binding slots and zero lost branches; the 1.0.0 sample-mask pixel shader `9317b163ba8bb276` is absent). The pipeline prebuild compiled 973 matching lines of the existing 1,754-line prewarm list (942 render across 751 bases and 18 compute, zero failed).

On Apple M6 running macOS 27.3 (`26C62`, Xcode 27.3), the 2.0.2.2 Mac development build booted with the Metal HUD and audio enabled to `Version. 2.0.2`, completed the first-run EULA, wrote `GAME` save data, entered Journey Mode on Normal → **The Deep**, and accepted piece movement and hard drop through Game Over. Steady gameplay in **The Deep** ran at 60.0 fps (frame time p50 16.65–16.68 ms, p95 16.92–17.01 ms; GPU p50 2.42–2.91 ms) with zero `[RED]` lines and zero audio underruns.

## On the Mac (1.0.0)

Tested on Apple M6 with macOS 27.2.1 (26B131), Xcode 27.2 (27B52) and shader chain `4ba3fa0aeef6`, using the 4.375 GiB alias region. The development build booted with the Metal HUD and audio enabled. Journey Mode on Normal reached **The Deep**. The board, falling and preview pieces, timer and score rendered, and a hard drop scored 20 points. During the final 300 frames in the stage, median frame time was 16.63 ms and p95 was 17.84 ms. The run exited normally with no runtime red lines or recorded audio underruns. Retesting 1.0.0 rewritten without the retired stub on macOS 27.3 confirmed `nro/EOSSDK-Switch-Shipping.nro` loads and `RedpointEOS` returns non-null, running past frame 7,200 cleanly.

After reviewing the first-run agreement, use J (Switch A) to select **Journey Mode** → **Play** → **Normal** → **The Deep**. Left and Right move the piece, and Up performs a hard drop.

## Open

- On 1.0.0, the translator reports unhandled sample-mask operations in global pixel shader `9317b163ba8bb276` (absent in 2.0.2.2); it built successfully and did not appear in the recorded pipeline list.
- Later gameplay, multiplayer, and iOS are unverified. Final Mac app and iOS IPA builds were skipped.

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports **60 fps** on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main` (title, menu or intro only; gameplay remains untested).
