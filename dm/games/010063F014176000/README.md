# Danganronpa V3: Killing Harmony Anniversary Edition (`010063F014176000`)

Switch update 1.0.2 (`v131072`), Unity 2020.1.17f1 IL2CPP, Nintendo SDK 10.4.1, NVN 53.313 and FMOD. The game loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The NSP supports English and Japanese.

## What it needs

| Setting | Why |
|---|---|
| `sys_resource 0x1000000`, `mem_reserve 0x140000000`, `mem_alias 0x118000000` | The NPDM declares 16 MiB of system resource. In the startup probe the address regions reach +3.84 GiB within the 4.375 GiB alias region. |
| `depth_mode zero` | The first device sets near depth to zero. The pipeline prebuild uses that mode. |

The SDK and movie module use the same builds as [Danganronpa 2: Goodbye Despair](../010083A014174000/README.md). The SDK uses the existing [address-region rules](../../../docs/reference/memory.md#the-sdks-address-region-node-area).

## Shaders

The splitter finds 13,960 shaders, including 37 compute shaders, in the Unity resources, bundles and `main`. The NSP script generates the shader tables from the supplied game files.

## Mac controls

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and run the command it prints. `J` confirms and advances dialogue, `K` goes back, and the arrow keys select menu entries. Set `DM_METAL_HUD=1` for the Metal HUD.

## Frame rate

The profile targets 60 fps. The shared [Unity frame-rate locator](../../../docs/reference/frame-rate.md#unitys-vsynccount-and-targetframerate-found-through-the-internal-call-table) finds both settings through their internal-call names. The host changes `Application.targetFrameRate` from 30 to 60 and `QualitySettings.vSyncCount` from 2 to 1. The locator found both fields in the base 1.0.0 and update 1.0.2 executables. Set `DM_FPS_TARGET=0` to use stock timing.

On the M6 Mac mini with 1920 × 1080 guest output, median frame time went from 33.33 ms at stock timing to 16.67 ms at 60 fps on 1.0.2. The 60 fps smoke run reached the prologue classroom and advanced dialogue. The opening movie played at its source rate of 30 pictures per second and output the same 2,835 pictures in both runs. After rebuilding, the profile alone produced 16.67 ms frames through the difficulty menu.

## Testing

- On 2026-11-30, the Mac development build compiled all shaders with zero unresolved bindings on an Apple M6 Mac mini running macOS 27.2.1 and Xcode 27.2.
- A three-minute Mac smoke run with the profile's 4.375 GiB alias limit confirmed the startup movie, upright menus, New Game, the opening movie and advancing prologue dialogue. The run presented at about 30 fps and peaked at 1,617 MiB of reported resident memory. The host emitted zero `[RED]` diagnostics and exited cleanly. CoreAudio reported zero underruns over 34,000 logged callbacks.
- Base-only boot, save reload, later gameplay, the packaged Mac app and iOS remain untested.

## Found on this game

- [Window origin belongs to the presented frame](../../../docs/reference/rendering.md#window-origin-belongs-to-the-presented-frame)
- [Depth mode belongs to the program's device](../../../docs/reference/shaders.md#depth-mode-belongs-to-the-programs-device)
- [Stripped Unity 2020.1 shader types](../../../docs/reference/shaders.md#stripped-unity-20201-shader-types)
