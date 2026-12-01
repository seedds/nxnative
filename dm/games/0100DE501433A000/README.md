# Tetris Effect: Connected (`0100DE501433A000`)

The [game profile](game.tsv) registers the Switch base release 1.0.0 (`v0`). It uses Unreal Engine 4.26.2, Nintendo SDK 10.4.0, NVN 53.313 and Wwise. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## Offline startup

The host declines to load `nro/EOSSDK-Switch-Shipping.nro`. The game mode looks up the `RedpointEOS` online subsystem and dereferences its null result at `main+0x9e44cc` to register a delegate. The unpatched game crashed there both in the memory probe and with the full shader library. The [1.0.0 rewriter stub](patches.py) checks the result before allocating the delegate and takes the original epilogue when the subsystem is absent. The registration path for a present subsystem is preserved. This works around the game's assumption that RedpointEOS is always available. The function has no unwind entry for the current matcher, so the stub is keyed to the reviewed main build. [Online SDK handling](../../../docs/reference/services.md#online-sdks-in-nros-are-never-loaded)

## Memory and shaders

The NPDM declares 80 MiB of system resources. Unreal requests a 62 GiB address region at startup. The shared region gate grants 4.0625 GiB with the profile's 4.375 GiB alias region, and the shared FMallocBinned3 replacement uses a host malloc zone. [Unreal's engine address region](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options) · [Unreal's allocator](../../../docs/reference/memory.md#unreals-fmallocbinned3-replaced-by-the-host-allocator)

`TetrisEffect/Content/Paks/` holds a version 11 pak and version 2 IoStore containers. The existing shader split extracted 12,162 unique stages from the game's files (2,160 vertex, 9,280 pixel, 683 compute and 39 geometry). All 12,162 passed the Mac shader build, with zero undecoded binding slots. The game sets NVN near depth to zero.

## On the Mac

Tested on Apple M6 with macOS 27.2.1 (26B131), Xcode 27.2 (27B52) and shader chain `4ba3fa0aeef6`, using the 4.375 GiB alias region. The development build booted with the Metal HUD and audio enabled. Journey Mode on Normal reached **The Deep**. The board, falling and preview pieces, timer and score rendered, and a hard drop scored 20 points. During the final 300 frames in the stage, median frame time was 16.63 ms and p95 was 17.84 ms. The run exited normally with no runtime red lines or recorded audio underruns.

After reviewing the first-run agreement, use J (Switch A) to select **Journey Mode** → **Play** → **Normal** → **The Deep**. Left and Right move the piece, and Up performs a hard drop.

## Open

- The supplied 2.0.2.2 update (`v1310720`) failed the NCA integrity check for `TetrisEffect/Content/Paks/TetrisEffect-Switch.ucas`. A clean copy is needed to verify and register the update. Use `--package v0` when packing from the folder that also contains the damaged update.
- The translator reports unhandled sample-mask operations in global pixel shader `9317b163ba8bb276`. It built successfully and did not appear in the recorded pipeline list. Its later gameplay use is unknown.
- Later gameplay and iOS are unverified. Final Mac app and iOS IPA builds were skipped.
