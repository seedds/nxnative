# SONIC FORCES (`0100111004460000`)

Switch update 1.1.0 (`v65536`), Hedgehog Engine 2 with Havok and CRIWARE, on Nintendo SDK 1.5.0 and NVN. The profile loads `main`, `subsdk0` (libcurl), `subsdk1` (NVN), `subsdk2` (`nn::sf`) and `sdk`.

## What it needs

- [The profile](game.tsv) uses the 4 GiB layout. The game sets a 3.14 GiB heap in the 3.25 GiB heap region, and its NPDM declares zero system resource.
- The game selects an upper-left window origin and near depth of zero. The pipeline prebuild uses `depth_mode zero` to match the vertex shader entries the host selects at runtime.

## Shaders

The RomFS holds three CRI CPKs. The split finds 12,288 distinct Needle shaders across `main` and the CPK entries (1,563 vertex, 10,724 pixel, one compute). A [control span with trailing data](../../../docs/reference/shaders.md#needle-nvn1-control-spans-with-trailing-data) in the update originally caused the extractor to skip the batch holding all 5,695 shaders from `wars_patch.cpk`.

## Found on this game

- Resolved the incomplete shader split by reading [Needle NVN1 control spans with trailing data](../../../docs/reference/shaders.md#needle-nvn1-control-spans-with-trailing-data).
- Resolved the startup GPU address fault by [invalidating the package's cached views when its backing changes](../../../docs/reference/rendering.md#a-usage-upgrade-invalidates-an-uploaded-textures-cached-views).
- The NVN loader queries `nvnDeviceWaitForError` during startup. It stores the result in `main+0x2984a30` through the GOT at `main+0x1c327f0`. The host returns NULL and logs the lookup. A scan of direct references to the slot and its GOT entry found only the loader's store, and the game continued through startup.
- At the first draw of fragment shader `5dc679e0bf31a5c4` in Lost Valley, the key dump shows uniform slot 9 unbound. Both reads are masked by that slot's size in the translated shader and return zero. The host uses its [zero bank](../../../docs/reference/rendering.md#an-unbound-uniform-slot-reads-the-zero-bank).

## Mac validation

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac-app`, or use `--platform mac` and its printed command. From a fresh save, confirm the notices, select New Game and Normal, then let the intro play or press Plus and A to skip it. Keep the game window in focus through the start of the stage. The game pauses itself when it loses focus.

The signed Mac app booted on an Apple M6 running macOS 27.2.1 with Xcode 27.2. The shader build compiled all 12,288 shaders. The host mounted all six add-ons and opened six-channel AudioOut, downmixed to the Mac's stereo output. A brief test reached Lost Valley in Green Hill and let Sonic stand in the active stage with the HUD enabled. There were no missing shaders, residency errors or GPU faults. A steady 300-frame sample at 1280×720 had median frame time 32.86 ms and p95 34.52 ms, with 1.7 GiB resident. The first stage load included first-use pipeline compilation and a 191 ms residency commit.

## Open

- The unsigned iOS IPA includes the RomFS, all six add-ons and all 12,288 shaders. Gameplay on an iPhone or iPad awaits testing.
- Later stages, DLC gameplay and the standalone base build are untested.
