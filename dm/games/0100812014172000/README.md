# Danganronpa: Trigger Happy Havoc Anniversary Edition (`0100812014172000`)

Switch update 1.0.1 (`v65536`), Unity 2020.1.17f1 IL2CPP, SDK 10.4.1, NVN and FMOD. The game loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The NSP supports English and Japanese.

## What it needs

| Setting | Why |
|---|---|
| `sys_resource 0x1000000`, `mem_reserve 0x140000000`, `mem_alias 0x118000000` | The NPDM declares 16 MiB of system resource. The game uses address regions. In the startup probe, StandardAllocator reserved 3.14 GiB and the live regions reached +3.59 GiB within the 4.375 GiB alias region. |
| `depth_mode zero` | The game sets near depth to zero. The pipeline prebuild uses the same vertex entry point as live draws. |

The existing SDK rules shrink the address-region node area and align large regions to 2 MiB. [The SDK's address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area)

## Shaders

The splitter finds 905 shaders in the serialized Unity files and `main`, including 37 compute shaders. The NSP script generates the shader tables from the supplied game files during the build.

## Mac controls

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and run the command it prints. `J` confirms and advances dialogue, `K` goes back, and the arrow keys select menu entries. Set `DM_METAL_HUD=1` to show the Metal HUD.

## Testing

- On 2026-11-30, an Apple M6 Mac mini on macOS 27.2.1 with Xcode 27.2 built all 905 shaders for Mac and iOS. The 2.39 GiB unsigned IPA passed archive integrity and bundle metadata checks.
- A Mac run of just under five minutes reached the title, accepted New Game and the difficulty selection, played the opening movie, and advanced through the prologue dialogue. The run used the profile's 4.375 GiB alias limit. Live regions reached +3.61 GiB, with 1,413 MiB peak reported resident memory.
- The prologue presented at about 60 fps while the window was visible. Display-link interruptions while the window was covered recovered when it became visible. CoreAudio reported zero underruns across 56,000 callbacks. The game log had no `[RED]` diagnostics and the host exited cleanly.
- The base version alone, later gameplay, save reload and on-device iOS gameplay remain untested.

## Found on this game

- The shader split needed the layouts for [stripped Unity 2020.1 shader types](../../../docs/reference/shaders.md#stripped-unity-20201-shader-types).
