# Avatar Legends: The Fighting Game (`0100CBB027BA4000`)

The [profile](game.tsv) registers the Switch update 1.0.5 (`v327680`, game build 6682) over the base NSP. The Abare Engine renders through bgfx's NVN backend and uses FMOD for audio. Nintendo SDK 21.4.1 provides the services and `subsdk1` provides the movie library.

## Offline startup

The game scans `rom:/nro/` and aborts if NRR registration or NRO loading fails. In this update, `Main.nrr` registers only Epic Online Services (EOS), which the host refuses, and the load loop already excludes the four Kitt modules. The failure from `RegisterModuleInfo` at `main+0x1e5894` produced abort result `0x216` with return address `main+0x1e5ac0`. The [build-bound patch](patches.py) takes the game's existing empty-list branch at `main+0x1e5780`. This works around the game's assumption that EOS must load at startup on an offline host. The loaded game build and its NRO contents must be checked again for an update. [Online SDK handling](../../../docs/reference/services.md#online-sdks-in-nros-are-never-loaded)

## Memory and shaders

- `nninitStartup` requests a 60 GiB `StandardAllocator` region. The existing host gate reduced it to 4.06 GiB when booted on the Mac with the profile's 4.375 GiB alias region. The SDK's matched node-area cut leaves 64 MiB at the front of that region. [StandardAllocator sizing](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space)
- The shared splitter reproduced the [shader map](shader_map.tsv) from 237 stages in `main` and 13 in the RomFS NROs. All 250 stages built with Metal 32023.922 on chain `cb83384d4e4b`, with zero unresolved binding slots. The 13 pairs in the [pair table](shader_pairs.tsv) provide vertex padding coverage.

## Mac verification

The HUD-enabled Mac development runs on Apple M6 with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52) rendered the startup movies and first-run setup with both the default Mac alias region and the profile's smaller region. The game wrote a local save.

After first-run setup, a windowed offline match with the default Mac layout reached Aang versus CPU Korra on Air Temple Island and played through a round finish. The fighters, stage, hit effects and match HUD rendered. The 300-frame gameplay sample ending at frame 6,000 measured 16.67 ms median and 16.70 ms p95 frame time. The run logged zero audio underruns or runtime `[RED]` lines through the match.

On a Mac keyboard, J is Switch A. On first launch, choose a language. The license screen uses the right arrow for the next page.

## Open

- Other fighters, stages and modes remain untested. Online play depends on EOS.
- Final Mac app and iOS IPA builds were skipped. Standalone `v0` and iPhone and iPad gameplay remain untested.
