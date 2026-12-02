# Danganronpa S: Ultimate Summer Camp (`0100DF3014170000`)

Switch update 1.0.3 (`v196608`), Unity 2020.1.17f1 IL2CPP, Nintendo SDK 10.4.1, NVN 53.313 and FMOD. The game loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The NSP supports English and Japanese.

## What it needs

| Setting | Why |
|---|---|
| `sys_resource 0x1000000`, `mem_reserve 0x140000000`, `mem_alias 0x118000000` | The NPDM declares 16 MiB of system resource. StandardAllocator reserved 3.14 GiB and the startup regions reached +3.84 GiB within the 4.375 GiB alias region. |
| `depth_mode zero` | The startup device sets near depth to zero. The pipeline prebuild uses its vertex entry point. The game initializes another device with GL depth after the first-run settings, and the host selects each program's shader entry from its own device. |

The SDK and movie module use the same builds as [Danganronpa V3: Killing Harmony](../010063F014176000/README.md). The existing SDK rules shrink the address-region node area and align large regions to 2 MiB. [The SDK's address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area)

## Shaders

The splitter finds 16,648 shaders, including 37 compute shaders and one geometry shader, in the Unity resources, bundles and `main`. It uses the existing layouts for [stripped Unity 2020.1 shader types](../../../docs/reference/shaders.md#stripped-unity-20201-shader-types). The NSP script generates the shader tables from the supplied game files during the build.

## Mac controls

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and run the command it prints. `J` confirms and advances dialogue, `K` goes back, and the arrow keys select menu entries. Set `DM_METAL_HUD=1` to show the Metal HUD.

On a fresh save, confirm the initial settings prompt, move down to **Apply Settings**, and confirm. Press `J` at the title screen to begin the prologue.

## Testing

- On 2026-11-30, the Mac development build compiled all 16,648 shaders with zero unresolved bindings on an Apple M6 Mac mini running macOS 27.2.1 and Xcode 27.2.
- A Mac smoke run of about 2 minutes 37 seconds used the profile's 4.375 GiB alias limit. It played the startup movie, applied the initial settings, showed the 1.0.3 title screen and advanced through the opening dialogue. The log had zero `[RED]` diagnostics, zero underruns across 30,000 logged audio callbacks and a clean exit. The prologue had a median displayed frame interval of about 16.7 ms at 1920 × 1080, and the host reported a peak sampled footprint of 1,785 MiB.
- Base-only boot, the board game, save reload and on-device iOS gameplay remain untested. Final packaged Mac and iOS builds were skipped.

## Found on this game

- [Depth mode belongs to the program's device](../../../docs/reference/shaders.md#depth-mode-belongs-to-the-programs-device)
