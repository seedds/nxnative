# Vampire Crawlers (`010040502453E000`)

Switch update v1.5.1 (`v262144`) uses Unity 6000.0.62f1 IL2CPP with FMOD, Nintendo SDK 20.5.19 and NVN.

## What it needs

- The profile loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The packer collects and rewrites `Plugins/cimgui.nro`, and the game registers its `dynamic.nrr` at startup. [Profile](game.tsv)
- The NPDM declares 16 MiB of system resource. The common SDK node-area rule matched, and Unity's live regions reached +2.11 GiB in the opening with the profile's 4.375 GiB alias limit enforced. The optional `ALLOC_BUCKET` matcher left the allocator's reservation intact because the name reference did not load `x1` directly. The opening fit with the original reservation. [SDK address-region rules](../../../docs/reference/memory.md#the-sdks-address-region-node-area)
- The game sets NVN near depth to zero. The offline pipeline prebuild uses that mode to select the same vertex entry as live draws.

## Mac controls

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`, then run the command it prints. A fresh save reaches the opening crawl after the intro. `J` maps to the Switch A button. Set `DM_METAL_HUD=1` to show the Metal HUD.

## Mac validation

- On 2026-12-02, the development build compiled all 3,337 shader stages with zero unresolved bindings using Xcode 27.2 (Metal `32023.922`, `metalfe-32023.922.4`). The pipeline prebuild produced 1,616 bases with zero failures and deferred 13 pairs to live draws.
- A brief windowed run on an Apple M6 Mac mini with macOS 27.2.1 rendered the intro and opening crawl at 1920×1080 and about 60 fps. The 85-second run with the prepared archive had zero runtime `[RED]` lines, zero underruns across 16,000 reported stereo audio callbacks, and a clean exit. Resident memory settled around 1,905 MB. A separate run with an empty archive had audio underruns during startup pipeline compilation. Audio settled once compilation completed.

The standalone base version, later gameplay, save reload and iOS device testing remain unverified. The final Mac app and iOS builds were skipped.
