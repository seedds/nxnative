# Voice of Cards: The Isle Dragon Roars (`010071400F836000`)

Switch update 1.0.3 (`v196608`) uses Unity 2019.4.18f1 IL2CPP with CRIWARE, Nintendo SDK 10.4.1, and NVN 53.313. The profile loads `main`, `subsdk0` (NintendoSDK_movie), and `sdk`.

## What it needs

- The NPDM declares 16 MiB of system resource. `nn::mem::StandardAllocator::Initialize` reserved 3.14 GiB, and the live regions reached alias +3.30 GiB in the first 15 seconds of `nnMain`, within the profile's 4.375 GiB alias region. The SDK matched the shared node-area and region-alignment rules. [Profile](game.tsv) · [SDK address-region rules](../../../docs/reference/memory.md#the-sdks-address-region-node-area)
- The game sets NVN near depth to zero, which the pipeline prebuild uses to select the same vertex entry as live draws. The NSP script generates shader tables from the supplied files. It split 10,607 stages from `Data/` and 11 from `main`, including 55 compute stages in total.
- The supplied DLC packages are licences for indices 1–7 and 9–11. The existing add-on content service reported all ten to the game.

## Mac controls

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`, then run the command it prints. Press `J` to dismiss DLC notices, confirm New Game, and advance dialogue. Set `DM_METAL_HUD=1` to show the Metal HUD.

## Mac validation

- On 2026-12-02, the development build compiled all 10,618 shader stages with zero unresolved bindings. Pipeline prebuild produced all 585 bases with zero failures. Xcode 27.2 supplied Metal compiler `32023.922` (`metalfe-32023.922.4`), matching the shader chain lock. The build with the registered profile reused the complete shader library and prebuilt pipelines.
- An Apple M6 Mac mini on macOS 27.2.1 rendered the DLC notices, title screen, New Game narration, and opening Dank Cave board at 1920×1080. Two brief windowed runs exited cleanly with zero runtime `[RED]` diagnostics or audio underruns in 30,000 reported callbacks.
- With the profile's 4.375 GiB alias limit applied on the Mac, the highest live region ended at +3.307 GiB. Peak reported resident memory was 3,296 MiB. During the 632 frames entering the opening board, the registered profile averaged 59.53 fps with a median frame interval of 16.67 ms.

The standalone base version, later gameplay, gameplay save reload, and iOS device testing remain unverified. The final Mac app and iOS builds were skipped.
