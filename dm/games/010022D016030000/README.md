# Voice of Cards: The Beasts of Burden (`010022D016030000`)

Switch update 1.0.1 (`v65536`), Unity 2019.4.36f1 IL2CPP with CRIWARE, Nintendo SDK 13.3.5 and NVN 55.15. The profile loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

- The NPDM declares 16 MiB of system resource. `nn::mem::StandardAllocator::Initialize` reserved 3.14 GiB, and the live regions reached alias +3.59 GiB in the first 15 seconds of `nnMain`, within the profile's 4.375 GiB alias region. The SDK matched the shared node-area and alignment rules. [Profile](game.tsv) · [SDK address-region rules](../../../docs/reference/memory.md#the-sdks-address-region-node-area)
- The game sets NVN near depth to zero, which the pipeline prebuild uses for the vertex entry point. The shader splitter found 8,612 stages in `Data/` and 11 in `main`, including 55 compute stages in total. The NSP script generates the shader tables from the supplied game files.
- The supplied DLC packages are licences for indices 1–8, 10 and 11. The existing add-on content service reports them to the game when their packages are present.

## Mac controls

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`, then run the command it prints. `J` dismisses the first-run DLC notices, confirms New Game and advances dialogue. `K` goes back, and the arrow keys select menu entries. Set `DM_METAL_HUD=1` to show the Metal HUD.

## Mac validation

- On 2026-12-02, the development build compiled all 8,623 stages and prebuilt 741 pipeline bases with Xcode 27.2. Both steps reported zero failures. The Metal compiler matched the chain lock with `TOOLCHAINS=Metal` selected for the build.
- An Apple M6 Mac mini on macOS 27.2.1 rendered the DLC notices, title menu, New Game prologue, first board and opening slime encounter at 1920×1080. Over 610 frames from the board into the encounter, the host averaged 56.4 fps with a median frame interval of 16.67 ms. The run ended cleanly with zero runtime `[RED]` diagnostics.
- With the profile's 4.375 GiB alias limit applied on the Mac, the last live region ended at +4.373 GiB. The region table still had 418 MiB in gaps beyond the SDK's first 64 MiB, with a largest gap of 146 MiB. Peak reported resident memory was 2,595 MiB.
- The first run logged 262 audio underruns across 24,000 callbacks (655 ms of silence inserted in total). The run into the opening encounter logged 36 across 20,000 callbacks (90 ms). The cause of those underruns remains unconfirmed.

The standalone base version, later gameplay, gameplay save reload and iOS device testing remain unverified. The final Mac and iOS builds were skipped.
